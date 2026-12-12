"""Metadata revisions (Phase 40, spec 55.23): the field history Sonara already keeps (``metadata_change_sets`` with
per-field ``metadata_history`` entries) grows more recorded fields, restores of single fields or whole change sets
with conflict detection, and retention. The history is the editor's, so the owner of an entry is the library: restoring
needs ``metadata.edit`` and ``vault.restore``.

* More writers are recorded as fields of the track: ``lyrics`` (text, timing, language, source; its lock is the
  lyrics' ``locked`` flag), ``lyrics_offset``, ``tags``, ``version_types`` (the confirmed ones), ``credits`` (with
  their origin and verification; lock ``credits``) and ``relationships`` (recording links with status and origin).
  :func:`recording` wraps a writer: the fields' values before and after, one change set when something changed.
* :func:`restore` puts back the old (or new) value of selected entries, through the editor's own field application,
  and locks each restored field so scans and re-resolution keep it (VG15); provenance kept in the value (a credit's
  origin and verification, the lyrics' source) comes back with it. Before that it looks for **later changes people
  made** to the same fields (change sets with an actor, source ``user``, not undone): with ``on_conflict`` ``refuse``
  (the default) nothing is restored and the conflicts are listed (409 ``restore_conflict``), ``skip`` restores the
  others, ``overwrite`` restores all. The restore is itself a change set (action ``restore``, ``restored_from_id``),
  which can be undone or restored like any other.
* Change sets carry ``operation_id``: the one passed in, else the protected operation of :func:`operation`, else the
  Flow run or migration job doing the work, so a bulk automated change shares one id.
* Retention (daily ``vault.maintenance`` step ``metadata_history.trim``): with ``vault.metadata_history_days`` above 0,
  change sets older than that go, except those a migration journal references, migration change sets (their locks tell
  migration locks from people's, VG13) and change sets that set or removed a lock that is still held.
"""

from __future__ import annotations

import functools
import inspect
import logging
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import timedelta
from typing import Any, ParamSpec, TypeVar

from sqlalchemy import delete, select, text, tuple_
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Composition,
    MetadataChangeSet,
    MetadataHistory,
    MetadataLock,
    RecordingArtistCredit,
    RecordingRelationship,
    RecordingVersionAssignment,
    Tag,
    Track,
    TrackLyrics,
    TrackTag,
    User,
)

logger = logging.getLogger("sonara.vault.revisions")

EXTRA_FIELDS = ("lyrics", "lyrics_offset", "tags", "version_types", "credits", "relationships")
RESTORE_VALUES = ("old", "new")
ON_CONFLICT = ("refuse", "skip", "overwrite")
MAX_ENTRIES = 1000  # entries one restore may bring back

_off: ContextVar[bool] = ContextVar("metadata_recording_off", default=False)
_operation: ContextVar[uuid.UUID | None] = ContextVar("metadata_operation", default=None)

Value = tuple[Any, bool | None]  # (value, locked: None when the field has no lock)
P = ParamSpec("P")
R = TypeVar("R")


# --- operation ids ----------------------------------------------------------------------------------------------


@contextmanager
def operation(operation_id: uuid.UUID | None) -> Iterator[None]:
    """Change sets made inside the block belong to this protected operation."""
    token = _operation.set(operation_id)
    try:
        yield
    finally:
        _operation.reset(token)


def current_operation() -> uuid.UUID | None:
    """The operation id a new change set gets: :func:`operation`'s, else the Flow run's, else the migration job's."""
    explicit = _operation.get()
    if explicit is not None:
        return explicit
    from sonara.services.flow.context import current_migration, current_origin

    origin = current_origin.get()
    if origin is not None:
        return origin.execution_id
    migration = current_migration.get()
    return migration.job_id if migration is not None else None


# --- values of the recorded fields ------------------------------------------------------------------------------


def _lyrics(db: Session, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, dict[str, Value]]:
    rows = {
        r.track_id: r for r in db.scalars(select(TrackLyrics).where(in_values(TrackLyrics.track_id, ids)))
    }
    out: dict[uuid.UUID, dict[str, Value]] = {}
    for track_id in ids:
        row = rows.get(track_id)
        if row is None or row.status not in ("found", "instrumental"):
            out[track_id] = {"lyrics": (None, bool(row and row.locked)), "lyrics_offset": (0, None)}
            continue
        value = {"status": row.status, "synced": row.synced_lrc, "plain": row.plain_text, "language": row.language,
                 "source": row.source, "provider_id": row.provider_id}  # fmt: skip
        out[track_id] = {"lyrics": (value, row.locked),
                         "lyrics_offset": (row.offset_ms if row.synced_lrc else 0, None)}  # fmt: skip
    return out


def _tags(db: Session, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, dict[str, Value]]:
    found: dict[uuid.UUID, list[tuple[str, str]]] = defaultdict(list)
    for track_id, tag_id, name in db.execute(select(TrackTag.track_id, Tag.id, Tag.name)
                                             .join(Tag, Tag.id == TrackTag.tag_id)
                                             .where(in_values(TrackTag.track_id, ids))):  # fmt: skip
        found[track_id].append((str(tag_id), name))
    out: dict[uuid.UUID, dict[str, Value]] = {}
    for track_id in ids:
        tags = sorted(found.get(track_id, []))
        out[track_id] = {"tags": ({"ids": [t[0] for t in tags], "names": [t[1] for t in tags]}, None)}
    return out


def _version_types(db: Session, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, dict[str, Value]]:
    found: dict[uuid.UUID, list[str]] = defaultdict(list)
    for track_id, slug in db.execute(select(RecordingVersionAssignment.track_id, RecordingVersionAssignment.version_slug)
                                     .where(in_values(RecordingVersionAssignment.track_id, ids),
                                            RecordingVersionAssignment.status == "confirmed")):  # fmt: skip
        found[track_id].append(slug)
    return {track_id: {"version_types": (sorted(found.get(track_id, [])), None)} for track_id in ids}


def _credits(db: Session, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, dict[str, Value]]:
    found: dict[uuid.UUID, list[dict[str, Any]]] = defaultdict(list)
    for c in db.scalars(select(RecordingArtistCredit).where(in_values(RecordingArtistCredit.track_id, ids))
                        .order_by(RecordingArtistCredit.role, RecordingArtistCredit.position)):  # fmt: skip
        found[c.track_id].append({"name": c.name, "role": c.role, "artist_id": str(c.artist_id) if c.artist_id else None,
                                  "origin": c.origin, "verified": c.verified, "confidence": c.confidence,
                                  "evidence": c.evidence})  # fmt: skip
    locked = set(db.scalars(select(MetadataLock.entity_id).where(
        MetadataLock.entity_type == "track", in_values(MetadataLock.entity_id, ids), MetadataLock.field == "credits")))  # fmt: skip
    return {track_id: {"credits": (found.get(track_id, []), track_id in locked)} for track_id in ids}


def _relationships(db: Session, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, dict[str, Value]]:
    found: dict[uuid.UUID, list[dict[str, Any]]] = defaultdict(list)
    for r in db.scalars(select(RecordingRelationship).where(in_values(RecordingRelationship.track_id, ids))
                        .order_by(RecordingRelationship.id)):  # fmt: skip
        found[r.track_id].append({"id": str(r.id), "kind": r.kind,
                                  "composition_id": str(r.composition_id) if r.composition_id else None,
                                  "related_track_id": str(r.related_track_id) if r.related_track_id else None,
                                  "status": r.status, "origin": r.origin})  # fmt: skip
    return {track_id: {"relationships": (found.get(track_id, []), None)} for track_id in ids}


_READERS: dict[str, Callable[[Session, Sequence[uuid.UUID]], dict[uuid.UUID, dict[str, Value]]]] = {
    "lyrics": _lyrics, "lyrics_offset": _lyrics, "tags": _tags, "version_types": _version_types,
    "credits": _credits, "relationships": _relationships,
}  # fmt: skip


def values(
    db: Session, track_ids: Sequence[uuid.UUID], fields: Sequence[str]
) -> dict[uuid.UUID, dict[str, Value]]:
    """The recorded fields' values (and lock states) of tracks, read in one query per field family."""
    ids = list(dict.fromkeys(track_ids))
    out: dict[uuid.UUID, dict[str, Value]] = {track_id: {} for track_id in ids}
    done: set[Callable[..., Any]] = set()
    for name in fields:
        reader = _READERS[name]
        if reader in done:
            continue
        done.add(reader)
        for track_id, found in reader(db, ids).items():
            out[track_id].update(found)
    for track_id in ids:
        out[track_id] = {k: v for k, v in out[track_id].items() if k in fields}
    return out


def _same(name: str, current: Any, expected: Any) -> bool:
    if name == "tags":
        return bool((current or {}).get("ids") == (expected or {}).get("ids"))
    return bool(current == expected)


# --- recording --------------------------------------------------------------------------------------------------


@contextmanager
def quiet() -> Iterator[None]:
    """No recording inside the block (an undo or restore records its own change set)."""
    token = _off.set(True)
    try:
        yield
    finally:
        _off.reset(token)


@contextmanager
def recording(db: Session, actor: User | None, track_ids: Sequence[uuid.UUID], fields: Sequence[str], *,
              action: str, summary: str) -> Iterator[None]:  # fmt: skip
    """Record what the block changes in ``fields`` of ``track_ids`` as one change set (none when nothing changed)."""
    if _off.get() or not track_ids:
        yield
        return
    ids = list(dict.fromkeys(track_ids))
    before = values(db, ids, fields)
    with quiet():  # a writer calling another recorded writer makes one change set
        yield
    db.flush()
    after = values(db, ids, fields)
    changed = [(track_id, name) for track_id in ids for name in fields
               if before[track_id].get(name) != after[track_id].get(name)]  # fmt: skip
    if not changed:
        return
    from sonara.services.flow.context import current_migration
    from sonara.services.metadata import history

    # a migration's writes are the migration's (they never count as someone's later change), like its own edits
    source = "migration" if current_migration.get() is not None else "user"
    change_set = history.new_change_set(
        db, actor, action=action, entity_type="track", summary=summary, source=source
    )
    for track_id, name in changed:
        (old, old_locked), (new, new_locked) = before[track_id][name], after[track_id][name]
        history.record(db, change_set, "track", track_id, name, old, new, old_locked=old_locked,
                       new_locked=new_locked)  # fmt: skip
    history.finish(db, change_set)


def recorded(fields: Sequence[str], *, action: str, summary: str,
             tracks: Callable[[dict[str, Any]], Sequence[uuid.UUID]]) -> Callable[[Callable[P, R]], Callable[P, R]]:  # fmt: skip
    """Decorate a writer whose arguments include ``db`` and ``user``: :func:`recording` around each call, for the
    tracks ``tracks(arguments)`` names."""

    def decorate(fn: Callable[P, R]) -> Callable[P, R]:
        signature = inspect.signature(fn)

        @functools.wraps(fn)
        def inner(*args: P.args, **kwargs: P.kwargs) -> R:
            arguments = signature.bind(*args, **kwargs).arguments
            with recording(arguments["db"], arguments.get("user"), tracks(arguments), fields, action=action,
                           summary=summary):  # fmt: skip
                return fn(*args, **kwargs)

        return inner

    return decorate


# --- applying values --------------------------------------------------------------------------------------------


def _set_lock(db: Session, track_id: uuid.UUID, name: str, locked: bool, user: User | None) -> None:
    from sonara.services.metadata import history

    history.set_lock(db, "track", track_id, name, locked, user.id if user else None)


def apply(db: Session, user: User, track: Track, name: str, value: Any, *, locked: bool | None) -> list[str]:
    """Put a recorded value back on a track (``locked``: the lock state to leave, None = as it is). Returns notes."""
    from sonara.services.library import lyrics as lyrics_service

    notes: list[str] = []
    if name == "lyrics":
        row = db.get(TrackLyrics, track.id)
        if value is None:
            if row is not None:
                db.delete(row)
                db.flush()
            lyrics_service.sync_status(track, None)
            return notes
        if row is None:
            row = TrackLyrics(track_id=track.id, status="none")
            db.add(row)
        if row.synced_lrc != value.get("synced"):
            row.offset_ms = 0
        row.status = "instrumental" if value.get("status") == "instrumental" else "found"
        row.synced_lrc, row.plain_text = value.get("synced"), value.get("plain")
        row.language, row.source, row.provider_id = (
            value.get("language"),
            value.get("source"),
            value.get("provider_id"),
        )
        row.error, row.next_retry_at = None, None
        row.locked = True if locked is None else locked
        lyrics_service.sync_status(track, row)
    elif name == "lyrics_offset":
        row = db.get(TrackLyrics, track.id)
        if row is None or not row.synced_lrc:
            notes.append("The track has no synced lyrics now, so its timing offset can't come back.")
        else:
            row.offset_ms = int(value or 0)
    elif name == "tags":
        wanted = [uuid.UUID(t) for t in (value or {}).get("ids", [])]
        known = set(db.scalars(select(Tag.id).where(in_values(Tag.id, wanted)))) if wanted else set()
        if len(known) < len(wanted):
            notes.append("Some tags no longer exist, so they're left out.")
        db.execute(delete(TrackTag).where(TrackTag.track_id == track.id))
        for tag_id in [t for t in wanted if t in known]:
            db.add(TrackTag(track_id=track.id, tag_id=tag_id, created_by_id=user.id))
    elif name == "version_types":
        from sonara.services.versions import service as versions

        known_types = versions.types_map(db)
        slugs = [s for s in value or [] if s in known_types]
        if len(slugs) < len(value or []):
            notes.append("Some version types no longer exist, so they're left out.")
        versions.set_types(db, user, track, slugs)
    elif name == "credits":
        from sonara.models import Artist

        db.execute(delete(RecordingArtistCredit).where(RecordingArtistCredit.track_id == track.id))
        db.flush()
        positions: dict[str, int] = defaultdict(int)
        for credit in value or []:
            artist_id = credit.get("artist_id")
            artist = db.get(Artist, uuid.UUID(artist_id)) if artist_id else None
            role = str(credit.get("role"))
            # the credit's origin and verification come back with it (a verified credit stays verified)
            db.add(RecordingArtistCredit(track_id=track.id, name=str(credit.get("name"))[:500], role=role,
                                         position=positions[role], origin=str(credit.get("origin") or "user"),
                                         verified=bool(credit.get("verified")),
                                         confidence=float(credit.get("confidence") or 0),
                                         evidence=credit.get("evidence"), artist_id=artist.id if artist else None))  # fmt: skip
            positions[role] += 1
        _set_lock(db, track.id, "credits", True if locked is None else locked, user)
    elif name == "relationships":
        notes += _apply_relationships(db, user, track, [dict(item) for item in value or []])
    else:  # pragma: no cover - callers only pass EXTRA_FIELDS
        raise ValidationFailed({name: ["not a recorded field"]})
    db.flush()
    return notes


def _apply_relationships(db: Session, user: User, track: Track, wanted: list[dict[str, Any]]) -> list[str]:
    from sonara.services.versions import service as versions

    notes: list[str] = []
    current = {str(r.id): r for r in db.scalars(select(RecordingRelationship)
                                                .where(RecordingRelationship.track_id == track.id))}  # fmt: skip
    # a link made again since (another id, same target) stands for the one in the history
    by_target = {(r.kind, str(r.composition_id or r.related_track_id)): r for r in current.values()}
    for item in wanted:
        same = by_target.get((item["kind"], str(item.get("composition_id") or item.get("related_track_id"))))
        if item["id"] not in current and same is not None:
            item["id"] = str(same.id)
    keep = {item["id"] for item in wanted}
    for key, existing in current.items():
        if key not in keep and existing.status != "rejected":
            versions.delete_relationship(db, user, existing)  # hand-made: deleted; detected: rejected
    for item in wanted:
        found = current.get(item["id"])
        if found is not None:
            row = found
        else:
            composition_id, related_id = item.get("composition_id"), item.get("related_track_id")
            if (composition_id and db.get(Composition, uuid.UUID(composition_id)) is None) or (
                    related_id and db.get(Track, uuid.UUID(related_id)) is None):  # fmt: skip
                notes.append("A link to a song or recording that no longer exists is left out.")
                continue
            row = RecordingRelationship(id=uuid.UUID(item["id"]), track_id=track.id, kind=item["kind"],
                                        composition_id=uuid.UUID(composition_id) if composition_id else None,
                                        related_track_id=uuid.UUID(related_id) if related_id else None,
                                        status="suggested", origin=item.get("origin") or "user", method="restore",
                                        confidence=1.0)  # fmt: skip
            db.add(row)
            db.flush()
        if row.status != item.get("status") and item.get("status") in ("confirmed", "rejected"):
            try:
                with db.begin_nested():
                    versions.review_relationship(db, user, row, str(item["status"]))
            except ValidationFailed as exc:
                notes.append(f"A link couldn't be confirmed again: {exc.message}")
        elif row.status != item.get("status"):
            row.status = str(item.get("status") or row.status)
    return notes


# --- undo of recorded fields ------------------------------------------------------------------------------------


def undo_fields(db: Session, user: User, track: Track, items: list[MetadataHistory], revert: MetadataChangeSet,
                conflicts: list[dict[str, str]]) -> list[MetadataHistory]:  # fmt: skip
    """Undo the entries of the fields recorded here (the editor undoes the others): those whose field still holds
    the value the change left. Returns the entries left for the editor."""
    from sonara.services.metadata import history

    mine = [e for e in items if e.field in EXTRA_FIELDS]
    if not mine:
        return items
    fields = sorted({e.field for e in mine})
    before = values(db, [track.id], fields)[track.id]
    with quiet():
        for entry in reversed(mine):
            if not _same(entry.field, before[entry.field][0], entry.new_value):
                conflicts.append({"entity_type": "track", "entity_id": str(track.id), "field": entry.field,
                                  "reason": "changed again since"})  # fmt: skip
                continue
            apply(db, user, track, entry.field, entry.old_value, locked=entry.old_locked)
    after = values(db, [track.id], fields)[track.id]
    for name in fields:
        (old, old_locked), (new, new_locked) = before[name], after[name]
        history.record(
            db, revert, "track", track.id, name, old, new, old_locked=old_locked, new_locked=new_locked
        )
    return [e for e in items if e.field not in EXTRA_FIELDS]


# --- restore ----------------------------------------------------------------------------------------------------


def conflicts(db: Session, entries: Sequence[MetadataHistory]) -> list[dict[str, Any]]:
    """Later changes people made to the same fields (an actor, source ``user``, not undone, not the undo of the
    entry's own change), oldest first."""
    out: list[dict[str, Any]] = []
    seen: set[tuple[uuid.UUID, uuid.UUID]] = set()
    for entry in entries:
        change_set = db.get(MetadataChangeSet, entry.change_set_id)
        assert change_set is not None
        rows = db.execute(
            select(MetadataHistory.id, MetadataChangeSet.id, MetadataChangeSet.actor_id, MetadataChangeSet.action,
                   MetadataChangeSet.summary, MetadataChangeSet.created_at)
            .join(MetadataChangeSet, MetadataChangeSet.id == MetadataHistory.change_set_id)
            .where(MetadataHistory.entity_type == entry.entity_type, MetadataHistory.entity_id == entry.entity_id,
                   MetadataHistory.field == entry.field, MetadataChangeSet.actor_id.is_not(None),
                   MetadataChangeSet.source == "user", MetadataChangeSet.undone_at.is_(None),
                   # the undo of this very change isn't a conflict: restoring its new value redoes it
                   MetadataChangeSet.reverts_id.is_distinct_from(change_set.id),
                   MetadataHistory.old_value.is_distinct_from(MetadataHistory.new_value),
                   tuple_(MetadataChangeSet.created_at, MetadataChangeSet.id)
                   > tuple_(change_set.created_at, change_set.id))
            .order_by(MetadataChangeSet.created_at, MetadataChangeSet.id))  # fmt: skip
        for history_id, set_id, actor_id, action, summary, created_at in rows:
            if (entry.id, set_id) in seen:
                continue
            seen.add((entry.id, set_id))
            out.append({"entry_id": entry.id, "entity_type": entry.entity_type, "entity_id": entry.entity_id,
                        "field": entry.field, "change_set_id": set_id, "history_id": history_id, "actor_id": actor_id,
                        "action": action, "summary": summary, "created_at": created_at})  # fmt: skip
    return out


def _restore_track(db: Session, user: User, track: Track, items: list[tuple[MetadataHistory, Any, bool | None]],
                   change_set: MetadataChangeSet, cache: Any) -> list[str]:  # fmt: skip
    from sonara.services import hooks
    from sonara.services.library.catalog import role_ids
    from sonara.services.metadata import editor, history

    notes: list[str] = []
    before = editor.track_snapshot(db, track)
    locks_before = history.locked_fields(db, "track", track.id)
    old_album_id = track.album_id
    old_artists = set(role_ids(track, "primary")) | set(role_ids(track, "featured"))
    extra = sorted({e.field for e, _, _ in items if e.field in EXTRA_FIELDS})
    extra_before = values(db, [track.id], extra)[track.id] if extra else {}
    for entry, value, locked in items:
        if entry.field in EXTRA_FIELDS:
            notes += apply(db, user, track, entry.field, value, locked=True if locked is None else locked)
            continue
        if entry.old_value != entry.new_value:
            editor._restore_track_field(db, track, entry.field, value, cache)
            db.flush()
        # a restored value only sticks when it's locked (scans rewrite unlocked fields)
        history.set_lock(db, "track", track.id, entry.field, True if locked is None else locked, user.id)
    editor._finish_track(db, user, track, change_set, before, locks_before, cache, reresolve=False,
                         old_album_id=old_album_id, old_artist_ids=old_artists)  # fmt: skip
    if extra:
        after = values(db, [track.id], extra)[track.id]
        for name in extra:
            (old, old_locked), (new, new_locked) = extra_before[name], after[name]
            history.record(db, change_set, "track", track.id, name, old, new, old_locked=old_locked,
                           new_locked=new_locked)  # fmt: skip
    hooks.emit(db, "track.metadata_updated", {"track_id": str(track.id), "fields": sorted({e.field for e, _, _ in items}),
                                              "source": "restore"})  # fmt: skip
    return notes


def _restore_entity(db: Session, user: User, entity_type: str, entity_id: uuid.UUID,
                    items: list[tuple[MetadataHistory, Any, bool | None]], change_set: MetadataChangeSet,
                    cache: Any) -> list[str]:  # fmt: skip
    from sonara.models import Album, Artist
    from sonara.services.metadata import editor, history

    entity: Album | Artist | None = (
        db.get(Album, entity_id) if entity_type == "album" else db.get(Artist, entity_id)
    )
    if entity is None:
        return [f"The {entity_type} no longer exists."]
    notes: list[str] = []
    snapshot = editor.album_snapshot(entity) if isinstance(entity, Album) else editor.artist_snapshot(entity)
    locks_before = history.locked_fields(db, entity_type, entity_id)
    for entry, value, locked in items:
        if entry.old_value != entry.new_value:
            try:
                with db.begin_nested():
                    if isinstance(entity, Album):
                        editor._restore_album_field(db, entity, entry.field, value, cache)
                    else:
                        editor._apply_artist_change(db, entity, entry.field, value, locks_before)
            except (Conflict, ValidationFailed) as exc:
                notes.append(f"{entry.field}: {exc.message}")
                continue
        history.set_lock(db, entity_type, entity_id, entry.field, True if locked is None else locked, user.id)
    db.flush()
    if isinstance(entity, Album):
        editor._refresh_album_tracks(db, entity.id)
        after = editor.album_snapshot(entity)
    else:
        editor._refresh_artist_tracks(db, entity.id)
        after = editor.artist_snapshot(entity)
    editor._record_entity(db, change_set, entity_type, entity_id, snapshot, after, locks_before)
    return notes


def _current(db: Session, entry: MetadataHistory) -> Any:
    """The field's value now (None when its entity is gone)."""
    from sonara.models import Album, Artist
    from sonara.services.metadata import editor

    if entry.entity_type == "track":
        if entry.field in EXTRA_FIELDS:
            return values(db, [entry.entity_id], [entry.field])[entry.entity_id][entry.field][0]
        track = db.get(Track, entry.entity_id)
        return editor.track_snapshot(db, track).get(entry.field) if track is not None else None
    if entry.entity_type == "album":
        album = db.get(Album, entry.entity_id)
        return editor.album_snapshot(album).get(entry.field) if album is not None else None
    artist = db.get(Artist, entry.entity_id)
    return editor.artist_snapshot(artist).get(entry.field) if artist is not None else None


def _same_value(name: str, current: Any, expected: Any) -> bool:
    from sonara.services.metadata import editor

    return _same(name, current, expected) if name in EXTRA_FIELDS else editor._same(name, current, expected)


def restore(db: Session, user: User, source: MetadataChangeSet, entries: Sequence[MetadataHistory], *,
            value: str = "old", on_conflict: str = "refuse") -> dict[str, Any]:  # fmt: skip
    """Restore ``entries`` (of ``source``) to their ``old`` or ``new`` value. Only the selected fields change."""
    from sonara.models import Album, Artist
    from sonara.services import audit
    from sonara.services.library.catalog import CatalogCache
    from sonara.services.metadata import history

    if value not in RESTORE_VALUES:
        raise ValidationFailed({"value": ["old or new"]})
    if on_conflict not in ON_CONFLICT:
        raise ValidationFailed({"on_conflict": ["refuse, skip or overwrite"]})
    if not entries:
        raise ValidationFailed({"entry_ids": ["nothing to restore"]})
    if len(entries) > MAX_ENTRIES:
        raise ValidationFailed({"entry_ids": [f"restore at most {MAX_ENTRIES} fields at once"]})
    found = conflicts(db, entries)
    if found and on_conflict == "refuse":
        raise Conflict("Someone changed these fields since. Restore anyway, or skip the fields they changed.",
                       details={"reason": "restore_conflict", "conflicts": [_jsonable(c) for c in found]})  # fmt: skip
    conflicted = {c["entry_id"] for c in found} if on_conflict == "skip" else set()
    chosen = [e for e in entries if e.id not in conflicted]
    unchanged: list[dict[str, Any]] = []
    grouped: dict[tuple[str, uuid.UUID], list[tuple[MetadataHistory, Any, bool | None]]] = defaultdict(list)
    for entry in chosen:
        target = entry.old_value if value == "old" else entry.new_value
        if entry.old_value != entry.new_value:
            if _same_value(entry.field, _current(db, entry), target):
                unchanged.append({"entry_id": entry.id, "field": entry.field})
                continue
            locked: bool | None = (
                True  # a restored value only sticks when it's locked (scans rewrite the rest)
            )
        else:  # a lock change only: the lock goes back to how it was
            locked = entry.old_locked if value == "old" else entry.new_locked
            if locked is None:
                continue
        grouped[(entry.entity_type, entry.entity_id)].append((entry, target, locked))
    notes: list[str] = []
    change_set = history.new_change_set(db, user, action="restore", entity_type=source.entity_type,
                                        summary=f"Restore: {source.summary}"[:300])  # fmt: skip
    change_set.restored_from_id = source.id
    cache = CatalogCache()
    with quiet():
        for (entity_type, entity_id), items in grouped.items():
            if entity_type == "track":
                track = db.get(Track, entity_id)
                if track is None:
                    notes.append("A track of this change no longer exists.")
                    continue
                notes += _restore_track(db, user, track, items, change_set, cache)
            elif entity_type in ("album", "artist"):
                kind = Album if entity_type == "album" else Artist
                if db.get(kind, entity_id) is None:
                    notes.append(f"An {entity_type} of this change no longer exists.")
                    continue
                notes += _restore_entity(db, user, entity_type, entity_id, items, change_set, cache)
    history.finish(db, change_set)
    if change_set.entity_count == 0:
        db.delete(change_set)
        db.flush()
        out_set: MetadataChangeSet | None = None
    else:
        out_set = change_set
    audit.record(db, "metadata.restore", actor=user, target_type="metadata_change_set", target_id=source.id,
                 details={"value": value, "fields": len(chosen), "change_set_id": str(out_set.id) if out_set else None})  # fmt: skip
    return {"change_set": out_set, "restored": [{"entry_id": e.id, "field": e.field} for _, items in grouped.items()
                                                 for e, _, _ in items],
            "unchanged": unchanged, "skipped": [_jsonable(c) for c in found if c["entry_id"] in conflicted],
            "notes": sorted(set(notes))}  # fmt: skip


def _jsonable(conflict: dict[str, Any]) -> dict[str, Any]:
    return {k: (str(v) if isinstance(v, uuid.UUID) else v.isoformat() if hasattr(v, "isoformat") else v)
            for k, v in conflict.items()}  # fmt: skip


def restore_entry(db: Session, user: User, entry_id: uuid.UUID, *, value: str = "old",
                  on_conflict: str = "refuse") -> dict[str, Any]:  # fmt: skip
    """One field of one entity, to the value it had before (``old``) or after (``new``) the change."""
    entry = db.get(MetadataHistory, entry_id)
    if entry is None:
        raise NotFound("History entry not found.")
    source = db.get(MetadataChangeSet, entry.change_set_id)
    assert source is not None
    return restore(db, user, source, [entry], value=value, on_conflict=on_conflict)


def restore_change_set(db: Session, user: User, change_set_id: uuid.UUID, *, value: str = "old",
                       on_conflict: str = "refuse", entry_ids: Sequence[uuid.UUID] = ()) -> dict[str, Any]:  # fmt: skip
    """The fields of one change set (all, or the selected entries)."""
    from sonara.services.metadata import history

    source = history.get_change_set(db, change_set_id)
    entries = history.entries(db, change_set_id)
    if entry_ids:
        wanted = set(entry_ids)
        if wanted - {e.id for e in entries}:
            raise ValidationFailed({"entry_ids": ["select entries of this change"]})
        entries = [e for e in entries if e.id in wanted]
    return restore(db, user, source, entries, value=value, on_conflict=on_conflict)


def field_history(db: Session, *, entity_type: str, entity_id: uuid.UUID, field: str | None, limit: int,
                  before: tuple[Any, uuid.UUID] | None = None) -> list[tuple[MetadataHistory, MetadataChangeSet]]:  # fmt: skip
    """An entity's history entries (one field's, or all), newest first."""
    query = (select(MetadataHistory, MetadataChangeSet)
             .join(MetadataChangeSet, MetadataChangeSet.id == MetadataHistory.change_set_id)
             .where(MetadataHistory.entity_type == entity_type, MetadataHistory.entity_id == entity_id))  # fmt: skip
    if field is not None:
        query = query.where(MetadataHistory.field == field)
    if before is not None:
        query = query.where(tuple_(MetadataHistory.created_at, MetadataHistory.id) < tuple_(*before))
    rows = db.execute(
        query.order_by(MetadataHistory.created_at.desc(), MetadataHistory.id.desc()).limit(limit)
    )
    return [(h, c) for h, c in rows]


def restorable(entry: MetadataHistory) -> bool:
    """Whether a field-level restore can put this entry's value back."""
    from sonara.services.metadata import editor

    allowed = {"track": (*editor.TRACK_FIELDS, *EXTRA_FIELDS), "album": editor.ALBUM_FIELDS,
               "artist": editor.ARTIST_FIELDS}.get(entry.entity_type, ())  # fmt: skip
    return entry.field in allowed


# --- retention --------------------------------------------------------------------------------------------------

_TRIM = text(
    "DELETE FROM metadata_change_sets WHERE id IN (SELECT c.id FROM metadata_change_sets c "
    "WHERE c.created_at < :cutoff AND c.source <> 'migration' "
    "AND NOT EXISTS (SELECT 1 FROM migration_journal j WHERE j.change_set_id = c.id) "
    "AND NOT EXISTS (SELECT 1 FROM metadata_history h JOIN metadata_locks l ON l.entity_type = h.entity_type "
    "AND l.entity_id = h.entity_id AND l.field = h.field WHERE h.change_set_id = c.id "
    "AND h.new_locked IS NOT NULL AND h.old_locked IS DISTINCT FROM h.new_locked) "
    "ORDER BY c.created_at LIMIT :batch)"
)


def trim_history(db: Session, *, batch: int = 2000, max_batches: int = 50) -> dict[str, Any]:
    """Daily: change sets older than ``vault.metadata_history_days`` (0 = keep everything), in batches."""
    from sonara.services.vault import config

    days = config.settings(db).metadata_history_days
    if days <= 0:
        return {"deleted": 0, "kept": "all"}
    cutoff = utcnow() - timedelta(days=days)
    deleted = 0
    for _ in range(max_batches):
        result = db.execute(_TRIM, {"cutoff": cutoff, "batch": batch})
        count = int(getattr(result, "rowcount", 0) or 0)
        deleted += count
        db.flush()
        if count < batch:
            break
    return {"deleted": deleted}


def _register_steps() -> None:
    from sonara.services.vault import maintenance

    maintenance.register("metadata_history.trim", trim_history, order=61)


_register_steps()
