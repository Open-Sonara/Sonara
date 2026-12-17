"""The recycle bin (owner: recycle builder, decisions §12): deleting an entity moves it here (a rowgraph snapshot
plus its media), so it can be restored until it expires or is purged.

**Recordings, albums, artists, audio files** (``library.manage``) are soft-deleted: ``tracks.deleted_at`` folds
into ``available`` (gone from browsing, search, playback, Subsonic apps and Flow), while playlists, likes, ratings,
play counts and history stay attached to the row. An album or artist is one entry grouping an entry per recording
(``group_id``). With ``remove_files`` the files of managed, writable libraries move to
``<library>/.sonara-trash/<entry id>/`` (a verified local move, or a copy and delete on a storage location;
``audio_files.status = 'trashed'``); files of read-only or unmanaged libraries, and files other recordings are cut
from (compilation parts), stay where they are and the entry says why. More than :data:`INLINE_MOVES` files, or files
on storage locations, move in a ``trash`` job.

**Everything else** (``recycle_entities.ENTITIES``) goes through :func:`bin_delete`, called by the owning service's
delete function before its existing hard delete: a rowgraph snapshot of the rows the delete removes, kept until the
entry expires. Demo guests' and module accounts' things don't go to the bin (VG4).

**Restore** puts recordings back (files moved back, to a numbered name when the path was taken meanwhile) or the
snapshot back with the same ids (``mode="copy"`` makes a copy when the id or a unique key is taken). Library items
need ``vault.restore``, personal things their owner (``vault.use``) or ``vault.manage``.

Permanent deletion and expiry: ``recycle_purge.py``.
"""

from __future__ import annotations

import contextlib
import logging
import os
import uuid
from collections.abc import Iterable, Sequence
from datetime import datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from sonara.core.errors import BadRequest, Conflict, Forbidden, NotFound
from sonara.core.paths import safe_join
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    AudioFile,
    LibraryRoot,
    PlaylistEntry,
    Track,
    TrackArtist,
    User,
    VaultRecycleBin,
    VaultSnapshot,
)
from sonara.services.vault import config, events, jobs, rowgraph
from sonara.services.vault.recycle_entities import ENTITIES, EntitySpec

logger = logging.getLogger("sonara.vault.recycle")

TRASH_DIR = ".sonara-trash"  # the scanner's TRASH_DIR (services/library/scanner.py)
LIBRARY_TYPES = ("track", "album", "artist", "audio_file")
GROUP_TYPES = ("album", "artist")
SHARED_TYPES = ("tag", "genre")  # library-wide metadata: restored with vault.restore
OPEN_STATES = ("trashed", "expired")
INLINE_MOVES = 20  # files moved in the request; more (or any on a storage location) move in a ``trash`` job
_CREATED_KEY = "vault_bin_created"
_JOB_KEY = "vault_bin_trash_job"

__all__ = [
    "GROUP_TYPES",
    "LIBRARY_TYPES",
    "TRASH_DIR",
    "bin_delete",
    "can_purge",
    "can_restore",
    "detail",
    "get_entry",
    "list_entries",
    "refresh_eligibility",
    "restore",
    "restore_many",
    "trash",
]


# --- entries ------------------------------------------------------------------------------------------------------


def _expires(db: Session) -> datetime:
    return utcnow() + timedelta(days=config.settings(db).recycle_bin_days)


def _person(db: Session, user_id: uuid.UUID | None) -> bool:
    user = db.get(User, user_id) if user_id else None
    return user is not None and user.kind == "person"


def _new_entry(db: Session, *, entity_type: str, entity_id: str, label: str, owner_id: uuid.UUID | None,
               actor_id: uuid.UUID | None, reason: str | None, operation_id: uuid.UUID | None,
               group_id: uuid.UUID | None = None, relationships: dict[str, Any] | None = None,
               expires_at: datetime | None = None) -> VaultRecycleBin:  # fmt: skip
    entry = VaultRecycleBin(id=uuid.uuid4(), entity_type=entity_type, entity_id=str(entity_id), label=label[:500],
                            owner_id=owner_id, deleted_by_id=actor_id, reason=(reason or "").strip()[:500] or None,
                            operation_id=operation_id, relationships=relationships or {}, media=[], group_id=group_id,
                            state="trashed", restorable=True, expires_at=expires_at or _expires(db),
                            created_at=utcnow())  # fmt: skip
    db.add(entry)
    db.flush()
    db.info.setdefault(_CREATED_KEY, []).append(entry.id)
    return entry


def publish(db: Session, entry: VaultRecycleBin) -> None:
    """Realtime ``vault.bin`` to the owner, whoever deleted it and the ``vault.manage`` holders."""
    users = [u for u in (entry.owner_id, entry.deleted_by_id) if u]
    events.publish(db, "vault.bin", {"entry_id": entry.id, "state": entry.state, "entity_type": entry.entity_type},
                   user_ids=users)  # fmt: skip


def bin_delete(
    db: Session,
    entity_type: str,
    row: Any,
    *,
    actor_id: uuid.UUID | None,
    reason: str | None = None,
    group_id: uuid.UUID | None = None,
    operation_id: uuid.UUID | None = None,
) -> VaultRecycleBin | None:
    """Put ``row`` (an entity of ``recycle_entities.ENTITIES``) in the recycle bin before its owning service deletes
    it: a rowgraph snapshot of everything its delete removes and the entry. Call it first in the delete function,
    after the permission checks, in the same transaction; the service then deletes as it always did. Returns None
    (nothing kept) for things of demo guests and module accounts."""
    spec = ENTITIES[entity_type]
    owner_id = spec.owner(row)
    if owner_id is not None and not _person(db, owner_id):
        return None
    db.flush()
    try:
        snapshot = rowgraph.capture(db, spec.table, [row.id], skip_tables=spec.skip_tables)
    except rowgraph.SnapshotTooLarge as exc:
        raise Conflict(f"This {spec.noun} is too large for the recycle bin, so it wasn't deleted.",
                       details={"reason": "too_large"}) from exc  # fmt: skip
    relationships = dict(spec.relationships(db, row)) if spec.relationships else {}
    rows = {t: n for t, n in snapshot.counts().items() if spec.counted is None or t in spec.counted}
    relationships.update(personal=owner_id is not None, rows=rows, referrers=len(snapshot.referrers))
    entry = _new_entry(db, entity_type=entity_type, entity_id=str(row.id), label=spec.label(row), owner_id=owner_id,
                       actor_id=actor_id, reason=reason, operation_id=operation_id, group_id=group_id,
                       relationships=relationships)  # fmt: skip
    stored = rowgraph.store(db, snapshot, owner_kind="recycle_bin", owner_id=entry.id, entity_type=entity_type,
                            entity_id=str(row.id))  # fmt: skip
    entry.snapshot_id = stored.id
    db.flush()
    publish(db, entry)
    return entry


def created_since(db: Session, mark: int) -> list[uuid.UUID]:
    """Entries created in this session since ``mark`` (``len`` of the list before)."""
    return list(db.info.get(_CREATED_KEY, [])[mark:])


# --- trashing library items ---------------------------------------------------------------------------------------


def _artist_names(track: Track) -> list[str]:
    links = sorted(
        (link for link in track.artist_links if link.role == "primary"), key=lambda link: link.position
    )
    return [link.artist.name for link in links if link.artist is not None]


def _track_label(track: Track) -> str:
    names = _artist_names(track)
    return f"{track.title} — {', '.join(names)}" if names else track.title


def _track_relationships(db: Session, track: Track) -> dict[str, Any]:
    from sonara.models import VirtualTrack

    slots = db.execute(select(func.count(PlaylistEntry.id), func.count(func.distinct(PlaylistEntry.playlist_id)))
                       .where(PlaylistEntry.track_id == track.id)).one()  # fmt: skip
    virtual = db.get(VirtualTrack, track.id)
    return {
        "album_id": str(track.album_id) if track.album_id else None,
        "album": track.album.title if track.album is not None else None,
        "artist_ids": [str(link.artist_id) for link in track.artist_links],
        "playlist_slots": int(slots[0] or 0),
        "playlists": int(slots[1] or 0),
        "source_track_id": str(virtual.source_track_id) if virtual is not None else None,
    }


def _file_fact(audio: AudioFile) -> dict[str, Any]:
    return {"audio_file_id": str(audio.id), "root_id": str(audio.library_root_id), "root": audio.library_root.name,
            "relative_path": audio.relative_path, "size": int(audio.size_bytes or 0),
            "sha256": audio.content_hash.hex() if audio.content_hash else None,
            "mtime": audio.mtime.isoformat() if audio.mtime else None, "etag": audio.object_etag,
            "status": audio.status, "state": "in_place"}  # fmt: skip


_KEEP_NOTES = {
    "read_only": "The library is read-only: Sonara never writes to it, so the file stays where it is.",
    "not_managed": "Sonara doesn't manage this library's files, so the file stays where it is.",
    "shared": "Other recordings are cut from this file (compilation parts), so it stays where it is.",
    "not_present": "The file isn't there to move (missing or unreadable).",
}


def _why_kept(db: Session, audio: AudioFile, batch: set[uuid.UUID]) -> str | None:
    """Why a file can't move to the recycle bin folder (None: it can)."""
    from sonara.models import VirtualTrack

    root = audio.library_root
    if root.read_only:
        return "read_only"
    if not root.managed:
        return "not_managed"
    if audio.status != "present":
        return "not_present"
    if audio.track_id is not None:
        parts = db.scalars(select(VirtualTrack.track_id).join(Track, Track.id == VirtualTrack.track_id)
                           .where(VirtualTrack.source_track_id == audio.track_id, Track.deleted_at.is_(None)))  # fmt: skip
        if any(part not in batch for part in parts):
            return "shared"
    return None


def _plan_files(db: Session, entry: VaultRecycleBin, files: Sequence[AudioFile], *, remove_files: bool,
                batch: set[uuid.UUID], moves: list[tuple[uuid.UUID, uuid.UUID]]) -> None:  # fmt: skip
    facts = []
    for audio in files:
        fact = _file_fact(audio)
        if remove_files:
            kept = _why_kept(db, audio, batch)
            if kept is None:
                fact["state"] = "moving"
                moves.append((entry.id, audio.id))
            else:
                fact["state"], fact["note"] = kept, _KEEP_NOTES[kept]
        facts.append(fact)
    entry.media = facts


def _trash_track(db: Session, track: Track, *, actor: User, reason: str | None, operation_id: uuid.UUID | None,
                 group_id: uuid.UUID | None, remove_files: bool, batch: set[uuid.UUID],
                 moves: list[tuple[uuid.UUID, uuid.UUID]], now: datetime, expires: datetime) -> VaultRecycleBin:  # fmt: skip
    entry = _new_entry(db, entity_type="track", entity_id=str(track.id), label=_track_label(track), owner_id=None,
                       actor_id=actor.id, reason=reason, operation_id=operation_id, group_id=group_id,
                       relationships=_track_relationships(db, track), expires_at=expires)  # fmt: skip
    files = list(db.scalars(select(AudioFile).where(AudioFile.track_id == track.id,
                                                    AudioFile.status.notin_(("retired", "trashed")))
                            .order_by(AudioFile.created_at)))  # fmt: skip
    _plan_files(db, entry, files, remove_files=remove_files, batch=batch, moves=moves)
    track.deleted_at, track.deleted_by_id, track.deleted_reason = now, actor.id, entry.reason
    track.available = False
    return entry


def _live_tracks(db: Session, ids: Iterable[uuid.UUID]) -> list[Track]:
    wanted = list(dict.fromkeys(ids))
    tracks = {t.id: t for t in db.scalars(select(Track).where(Track.id.in_(wanted)))} if wanted else {}
    missing = [str(i) for i in wanted if i not in tracks]
    if missing:
        raise NotFound("Recording not found.", details={"ids": missing[:20]})
    trashed = [str(t.id) for t in tracks.values() if t.deleted_at is not None]
    if trashed:
        raise Conflict("Already in the recycle bin.", details={"ids": trashed[:20]})
    return [tracks[i] for i in wanted]


def _group_tracks(db: Session, entity_type: str, entity_id: uuid.UUID) -> tuple[str, list[Track]]:
    if entity_type == "album":
        album = db.get(Album, entity_id)
        if album is None:
            raise NotFound("Album not found.")
        artist = db.get(Artist, album.album_artist_id)
        label = f"{album.title} — {artist.name}" if artist is not None else album.title
        stmt = select(Track).where(Track.album_id == album.id)
    else:
        found = db.get(Artist, entity_id)
        if found is None:
            raise NotFound("Artist not found.")
        label = found.name
        primary = select(TrackArtist.track_id).where(
            TrackArtist.artist_id == found.id, TrackArtist.role == "primary"
        )
        stmt = select(Track).where(or_(Track.id.in_(primary),
                                       Track.album_id.in_(select(Album.id).where(Album.album_artist_id == found.id))))  # fmt: skip
    tracks = list(db.scalars(stmt.where(Track.deleted_at.is_(None))
                             .order_by(Track.album_id, Track.disc_number, Track.track_number, Track.id)))  # fmt: skip
    if not tracks:
        raise Conflict("It has no recordings outside the recycle bin.")
    return label, tracks


def _parse_ids(ids: Sequence[str]) -> list[uuid.UUID]:
    try:
        return list(dict.fromkeys(uuid.UUID(str(i)) for i in ids))
    except ValueError as exc:
        raise BadRequest("Invalid id.") from exc


def _trash_library(db: Session, entity_type: str, ids: list[uuid.UUID], *, actor: User, reason: str | None,
                   remove_files: bool, operation_id: uuid.UUID | None) -> list[VaultRecycleBin]:  # fmt: skip
    if not actor.has_permission("library.manage"):
        raise Forbidden("You do not have permission to do that.", details={"missing": ["library.manage"]})
    now, expires = utcnow(), _expires(db)
    entries: list[VaultRecycleBin] = []
    moves: list[tuple[uuid.UUID, uuid.UUID]] = []
    trashed: list[Track] = []
    touched: set[uuid.UUID] = set()  # tracks whose files changed (audio_file entries)
    if entity_type in ("track", *GROUP_TYPES):
        groups: list[tuple[VaultRecycleBin | None, list[Track]]] = []
        if entity_type == "track":
            groups.append((None, _live_tracks(db, ids)))
        else:
            for entity_id in ids:
                label, tracks = _group_tracks(db, entity_type, entity_id)
                root = _new_entry(db, entity_type=entity_type, entity_id=str(entity_id), label=label, owner_id=None,
                                  actor_id=actor.id, reason=reason, operation_id=operation_id, expires_at=expires,
                                  relationships={"recordings": len(tracks)})  # fmt: skip
                entries.append(root)
                groups.append((root, tracks))
        batch = {t.id for _, tracks in groups for t in tracks}
        for group_root, tracks in groups:
            for track in tracks:
                if track.deleted_at is not None:  # taken with another group of this call already
                    continue
                entry = _trash_track(db, track, actor=actor, reason=reason, operation_id=operation_id,
                                     group_id=group_root.id if group_root else None, remove_files=remove_files,
                                     batch=batch, moves=moves, now=now, expires=expires)  # fmt: skip
                trashed.append(track)
                if group_root is None:
                    entries.append(entry)
    elif entity_type == "audio_file":
        for audio_id in ids:
            audio = db.get(AudioFile, audio_id)
            if audio is None or audio.status in ("retired", "trashed"):
                raise NotFound("Audio file not found.")
            of_track = db.get(Track, audio.track_id) if audio.track_id else None
            name = PurePosixPath(audio.relative_path).name
            entry = _new_entry(db, entity_type="audio_file", entity_id=str(audio.id),
                               label=f"{name} ({_track_label(of_track)})" if of_track is not None else name, owner_id=None,
                               actor_id=actor.id, reason=reason, operation_id=operation_id, expires_at=expires,
                               relationships={"track_id": str(audio.track_id) if audio.track_id else None})  # fmt: skip
            _plan_files(db, entry, [audio], remove_files=remove_files, batch=set(), moves=moves)
            fact = entry.media[0]
            if fact["state"] != "moving":  # kept in place, out of the catalog until restored
                audio.status = "trashed"
                entry.media = [
                    {**fact, "state": "trashed_in_place", "kept": fact["state"] if remove_files else None}
                ]
            if audio.track_id:
                touched.add(audio.track_id)
            entries.append(entry)
    else:
        raise BadRequest(f"{entity_type} isn't a library item.")
    db.flush()
    _after_trash(db, trashed, touched)
    if moves:
        _start_moves(db, moves, actor)
    for entry in entries:
        publish(db, entry)
    return entries


def _after_trash(db: Session, tracks: list[Track], touched: set[uuid.UUID]) -> None:
    from sonara.services import hooks
    from sonara.services.discovery.smart import mark_dirty
    from sonara.services.library import catalog

    ids = [t.id for t in tracks]
    if ids:
        catalog.refresh_virtual(db, ids)  # compilation parts cut from them can't play either
        for track in tracks:
            hooks.emit(db, "track.removed", {"track_id": str(track.id), "title": track.title, "reason": "trashed",
                                             "merged_into": None})  # fmt: skip
    if touched:
        catalog.refresh_availability(db, sorted(touched))
        catalog.refresh_virtual(db, sorted(touched))
    if ids or touched:
        mark_dirty(db)


def _start_moves(db: Session, moves: list[tuple[uuid.UUID, uuid.UUID]], actor: User) -> None:
    from sonara.services.storage import media

    remote = any(
        media.is_remote_root(audio.library_root)
        for audio in (db.get(AudioFile, audio_id) for _, audio_id in moves)
        if audio is not None
    )
    if len(moves) <= INLINE_MOVES and not remote:
        _move_entries(db, list(dict.fromkeys(entry_id for entry_id, _ in moves)))
        return
    entry_ids = list(dict.fromkeys(str(entry_id) for entry_id, _ in moves))
    job = jobs.create(db, "trash", job_key=f"trash:{entry_ids[0]}", origin="manual", actor_id=actor.id,
                      params={"entry_ids": entry_ids})  # fmt: skip
    db.info[_JOB_KEY] = job.id


def moving_job(db: Session) -> uuid.UUID | None:
    """The ``trash`` job the last :func:`trash` of this session started to move files (None: they moved at once)."""
    value = db.info.get(_JOB_KEY)
    return value if isinstance(value, uuid.UUID) else None


def _trash_path(entry_id: uuid.UUID, relative: str) -> str:
    return f"{TRASH_DIR}/{entry_id}/{PurePosixPath(relative).name}"


def _move_one(db: Session, entry: VaultRecycleBin, fact: dict[str, Any]) -> None:
    """Move one planned file to ``.sonara-trash/<entry id>/`` (its own savepoint: a failure leaves it in place)."""
    from sonara.services.storage import media

    audio = db.get(AudioFile, uuid.UUID(fact["audio_file_id"]))
    if audio is None or audio.status != "present":
        fact["state"], fact["note"] = "not_present", _KEEP_NOTES["not_present"]
        return
    try:
        with db.begin_nested():
            used = media.move_within(db, audio, _trash_path(entry.id, audio.relative_path))
            audio.status = "trashed"
            db.flush()
    except Exception as exc:  # the file stays where it was; the recording is in the bin all the same
        logger.warning("a file couldn't move to the recycle bin", extra={"audio_file_id": str(audio.id),
                                                                          "error": type(exc).__name__})  # fmt: skip
        fact["state"], fact["note"] = "move_failed", "The file couldn't be moved, so it stays where it is."
        return
    fact.update(state="held", trash_path=used, status="trashed")


def _move_entries(db: Session, entry_ids: list[uuid.UUID]) -> dict[str, int]:
    from sonara.services.library import catalog

    moved = failed = 0
    tracks: set[uuid.UUID] = set()
    for entry_id in entry_ids:
        entry = db.get(VaultRecycleBin, entry_id, with_for_update=True)
        if entry is None:
            continue
        facts = [dict(f) for f in entry.media or []]
        for fact in facts:
            if fact.get("state") != "moving":
                continue
            if entry.state not in OPEN_STATES:  # restored before its files moved: they never left
                fact["state"] = "in_place"
                continue
            _move_one(db, entry, fact)
            moved += fact["state"] == "held"
            failed += fact["state"] != "held"
            if entry.entity_type == "audio_file":
                tracks.update(uuid.UUID(t) for t in [entry.relationships.get("track_id")] if t)
                if fact["state"] != "held":  # a file entry is out of the catalog even when it stays in place
                    audio = db.get(AudioFile, uuid.UUID(fact["audio_file_id"]))
                    if audio is not None and audio.status == "present":
                        audio.status = "trashed"
                    fact.update(kept=fact["state"], state="trashed_in_place")
        entry.media = facts
        flag_modified(entry, "media")
    db.flush()
    if tracks:
        catalog.refresh_availability(db, sorted(tracks))
        catalog.refresh_virtual(db, sorted(tracks))
    return {"moved": moved, "failed": failed}


def _trash_job(ctx: jobs.JobContext) -> dict[str, Any]:
    """Move the files of recycle bin entries aside, one entry per checkpoint."""
    entry_ids = [uuid.UUID(i) for i in ctx.params.get("entry_ids") or []]
    start = int(ctx.progress.get("cursor") or 0)
    moved, failed = int(ctx.progress.get("moved") or 0), int(ctx.progress.get("failed") or 0)
    for index in range(start, len(entry_ids)):
        counts = _move_entries(ctx.db, [entry_ids[index]])
        moved, failed = moved + counts["moved"], failed + counts["failed"]
        entry = ctx.db.get(VaultRecycleBin, entry_ids[index])
        if entry is not None:
            publish(ctx.db, entry)
        ctx.checkpoint(cursor=index + 1, moved=moved, failed=failed, total=len(entry_ids))
    return {"moved": moved, "failed": failed, "entries": len(entry_ids)}


jobs.register("trash", _trash_job)


def trash(
    db: Session,
    *,
    entity_type: str,
    entity_ids: list[str],
    actor: User,
    reason: str | None = None,
    remove_files: bool = False,
    operation_id: uuid.UUID | None = None,
) -> list[VaultRecycleBin]:
    """Move entities (``BIN_ENTITIES``) to the recycle bin: capture their rowgraph, keep their media (moved aside or
    stored as objects; deleted from the library only with ``remove_files``), delete the rows. Returns one bin entry
    per entity. Permission per entity is the caller's and this function's.

    Recordings, albums, artists and audio files need ``library.manage`` (albums and artists: one entry each, grouping
    an entry per recording). Other types go through their owning service's delete (its own permission checks, the
    same as deleting it in Sonara), which puts them here."""
    ids = _parse_ids(entity_ids)
    if not ids:
        raise BadRequest("Nothing to move to the recycle bin.")
    db.info.pop(_JOB_KEY, None)
    if entity_type in LIBRARY_TYPES:
        return _trash_library(db, entity_type, ids, actor=actor, reason=reason, remove_files=remove_files,
                              operation_id=operation_id)  # fmt: skip
    spec = ENTITIES.get(entity_type)
    if spec is None or spec.delete is None:
        raise BadRequest(f"{entity_type} can't go to the recycle bin.")
    entries: list[VaultRecycleBin] = []
    for entity_id in ids:
        mark = len(db.info.get(_CREATED_KEY, []))
        spec.delete(db, actor, entity_id)
        created = [db.get(VaultRecycleBin, i) for i in created_since(db, mark)]
        for entry in created:
            if entry is None:
                continue
            entry.reason = entry.reason or ((reason or "").strip()[:500] or None)
            entry.operation_id = entry.operation_id or operation_id
            if entry.entity_type == entity_type and entry.entity_id == str(entity_id):
                entries.append(entry)
    db.flush()
    return entries


# --- permissions and listing --------------------------------------------------------------------------------------


def _manager(user: User) -> bool:
    return user.has_permission("vault.manage")


def _library_item(entry: VaultRecycleBin) -> bool:
    return entry.entity_type in LIBRARY_TYPES or entry.entity_type in SHARED_TYPES


def _personal(entry: VaultRecycleBin) -> bool:
    return bool((entry.relationships or {}).get("personal"))


def can_see(user: User, entry: VaultRecycleBin) -> bool:
    if _manager(user):
        return True
    if entry.owner_id is not None and entry.owner_id == user.id:
        return user.has_permission("vault.use")
    return _library_item(entry) and user.has_permission("vault.restore")


def can_restore(user: User, entry: VaultRecycleBin) -> bool:
    """Library items: ``vault.restore``; personal things: their owner (``vault.use``); anything: ``vault.manage``."""
    return can_see(user, entry)


def can_purge(user: User, entry: VaultRecycleBin) -> bool:
    """Library items and other people's things: ``vault.manage``; owners may purge their own (decisions §2)."""
    if _manager(user):
        return True
    return entry.owner_id is not None and entry.owner_id == user.id and user.has_permission("vault.use")


def get_entry(db: Session, user: User, entry_id: uuid.UUID, *, lock: bool = False) -> VaultRecycleBin:
    entry = db.get(VaultRecycleBin, entry_id, with_for_update=lock or None)
    if entry is None or not can_see(user, entry):
        raise NotFound("Recycle bin entry not found.")
    return entry


def _visible(user: User) -> Any:
    if _manager(user):
        return VaultRecycleBin.id.isnot(None)
    clauses: list[Any] = [VaultRecycleBin.owner_id == user.id]
    if user.has_permission("vault.restore"):
        clauses.append(VaultRecycleBin.entity_type.in_((*LIBRARY_TYPES, *SHARED_TYPES)))
    return or_(*clauses)


def _names_people(user: User) -> Any:
    """Entries that say whose they are: nobody but its owner learns who runs a Blend (they may take part without their
    name, and ``GET /blends/administration`` doesn't say it then either)."""
    return or_(VaultRecycleBin.entity_type != "blend", VaultRecycleBin.owner_id == user.id)


def list_entries(db: Session, user: User, *, entity_type: str | None = None, owner_id: uuid.UUID | None = None,
                 deleted_by_id: uuid.UUID | None = None, since: datetime | None = None, until: datetime | None = None,
                 state: str | None = None, q: str | None = None, group_id: uuid.UUID | None = None,
                 limit: int = 50, cursor: tuple[datetime, uuid.UUID] | None = None) -> list[VaultRecycleBin]:  # fmt: skip
    """Entries the person may see, newest first. Without ``group_id`` only top-level entries (an album, not its
    recordings); ``state`` ``trashed``, ``expired``, ``restored``, ``purged``, ``open`` (default: in the bin) or
    ``all``."""
    stmt = select(VaultRecycleBin).where(_visible(user))
    stmt = stmt.where(VaultRecycleBin.group_id == group_id) if group_id else stmt.where(
        VaultRecycleBin.group_id.is_(None))  # fmt: skip
    if entity_type:
        stmt = stmt.where(VaultRecycleBin.entity_type == entity_type)
    if owner_id:
        stmt = stmt.where(VaultRecycleBin.owner_id == owner_id, _names_people(user))
    if deleted_by_id:
        stmt = stmt.where(VaultRecycleBin.deleted_by_id == deleted_by_id, _names_people(user))
    if since:
        stmt = stmt.where(VaultRecycleBin.created_at >= since)
    if until:
        stmt = stmt.where(VaultRecycleBin.created_at < until)
    if state in (None, "", "open"):
        stmt = stmt.where(VaultRecycleBin.state.in_(OPEN_STATES))
    elif state != "all":
        stmt = stmt.where(VaultRecycleBin.state == state)
    if q:
        pattern = f"%{q.strip().lower().replace('%', r'\%').replace('_', r'\_')}%"
        stmt = stmt.where(func.lower(VaultRecycleBin.label).like(pattern))
    if cursor is not None:
        created, row_id = cursor
        stmt = stmt.where(or_(VaultRecycleBin.created_at < created,
                              and_(VaultRecycleBin.created_at == created, VaultRecycleBin.id < row_id)))  # fmt: skip
    stmt = stmt.order_by(VaultRecycleBin.created_at.desc(), VaultRecycleBin.id.desc()).limit(limit)
    return list(db.scalars(stmt))


def _names(db: Session, ids: Iterable[uuid.UUID | None]) -> dict[uuid.UUID, str]:
    wanted = {i for i in ids if i}
    if not wanted:
        return {}
    return {u.id: u.display_name for u in db.scalars(select(User).where(User.id.in_(wanted)))}


def _children_counts(db: Session, ids: list[uuid.UUID]) -> dict[uuid.UUID, dict[str, int]]:
    counts: dict[uuid.UUID, dict[str, int]] = {}
    if not ids:
        return counts
    for group, state, n in db.execute(select(VaultRecycleBin.group_id, VaultRecycleBin.state, func.count())
                                      .where(VaultRecycleBin.group_id.in_(ids))
                                      .group_by(VaultRecycleBin.group_id, VaultRecycleBin.state)):  # fmt: skip
        if group is not None:
            counts.setdefault(group, {})[state] = int(n)
    return counts


def _media_out(fact: dict[str, Any]) -> dict[str, Any]:
    return {k: fact.get(k) for k in ("audio_file_id", "root_id", "root", "relative_path", "size", "sha256", "state",
                                     "note", "trash_path", "restored_path")}  # fmt: skip


def entries_out(db: Session, entries: list[VaultRecycleBin], user: User) -> list[dict[str, Any]]:
    """The API view of entries for ``user`` (names of owners and of who deleted them, except of a Blend; children counts
    of groups)."""
    names = _names(db, [u for e in entries for u in (e.owner_id, e.deleted_by_id)])
    children = _children_counts(db, [e.id for e in entries])
    out = []
    for entry in entries:
        spec = ENTITIES.get(entry.entity_type)
        told = entry.entity_type != "blend" or entry.owner_id == user.id  # as _names_people
        owner_id, deleted_by_id = (entry.owner_id, entry.deleted_by_id) if told else (None, None)
        out.append({
            "id": entry.id, "entity_type": entry.entity_type, "entity_id": entry.entity_id, "label": entry.label,
            "owner_id": owner_id, "owner": names.get(owner_id) if owner_id else None,
            "personal": _personal(entry), "deleted_by_id": deleted_by_id,
            "deleted_by": names.get(deleted_by_id) if deleted_by_id else None, "reason": entry.reason,
            "operation_id": entry.operation_id, "state": entry.state, "restorable": entry.restorable,
            "blocker": entry.blocker, "deleted_at": entry.created_at, "expires_at": entry.expires_at,
            "restored_at": entry.restored_at, "purged_at": entry.purged_at, "group_id": entry.group_id,
            "children": children.get(entry.id, {}), "has_snapshot": entry.snapshot_id is not None,
            "copy_possible": bool(spec and spec.copyable and entry.snapshot_id),
            "files": len(entry.media or []),
            "held_files": sum(1 for f in entry.media or [] if f.get("state") in ("held", "moving")),
        })  # fmt: skip
    return out


def detail(db: Session, user: User, entry_id: uuid.UUID) -> dict[str, Any]:
    """One entry with its original relationships, its media and (groups) its entries."""
    entry = get_entry(db, user, entry_id)
    refresh_eligibility(db, entry)
    base = entries_out(db, [entry], user)[0]
    children: list[dict[str, Any]] = []
    if entry.entity_type in GROUP_TYPES or base["children"]:
        rows = list(db.scalars(select(VaultRecycleBin).where(VaultRecycleBin.group_id == entry.id)
                               .order_by(VaultRecycleBin.created_at, VaultRecycleBin.label).limit(500)))  # fmt: skip
        children = entries_out(db, rows, user)
    return {**base, "relationships": dict(entry.relationships or {}),
            "media": [_media_out(f) for f in entry.media or []], "entries": children}  # fmt: skip


# --- eligibility --------------------------------------------------------------------------------------------------


def _root_problem(db: Session, root_id: Any) -> str | None:
    root = db.get(LibraryRoot, uuid.UUID(str(root_id))) if root_id else None
    if root is None:
        return "The library it was in no longer exists."
    if root.read_only or not root.managed:
        return (
            f"The library “{root.name}” doesn't accept files from Sonara any more (read-only or not managed)."
        )
    return None


def refresh_eligibility(db: Session, entry: VaultRecycleBin) -> None:
    """Keep ``restorable`` and ``blocker`` current: the owner's account deleted, the recording or snapshot gone, a
    held file's library removed or made read-only."""
    if entry.state not in OPEN_STATES:
        return
    restorable, blocker = True, None
    if _personal(entry) and entry.owner_id is None:
        restorable, blocker = False, "The account it belonged to was deleted."
    elif entry.entity_type in ENTITIES:
        if entry.snapshot_id is None or db.get(VaultSnapshot, entry.snapshot_id) is None:
            restorable, blocker = False, "Its saved copy is gone."
    elif entry.entity_type in ("track", "audio_file"):
        model = Track if entry.entity_type == "track" else AudioFile
        if db.get(model, uuid.UUID(entry.entity_id)) is None:
            restorable, blocker = False, "It was deleted permanently."
        else:
            problems = [p for p in (_root_problem(db, f.get("root_id")) for f in entry.media or []
                                    if f.get("state") == "held") if p]  # fmt: skip
            blocker = problems[0] if problems else None
    if (entry.restorable, entry.blocker) != (restorable, blocker):
        entry.restorable, entry.blocker = restorable, blocker
        db.flush()


# --- restoring ----------------------------------------------------------------------------------------------------


def _free_path(db: Session, audio: AudioFile, wanted: str) -> str:
    """``wanted``, or ``name (2).ext``… when another catalogued file of the library uses it (files on disk or objects
    are numbered by the move itself)."""
    from sonara.services.storage.media import _numbered

    candidate, counter = wanted, 2
    while db.scalar(select(AudioFile.id).where(AudioFile.library_root_id == audio.library_root_id,
                                               AudioFile.relative_path == candidate, AudioFile.id != audio.id)):  # fmt: skip
        candidate, counter = _numbered(wanted, counter), counter + 1
    return candidate


def _held_source_exists(audio: AudioFile) -> bool:
    from sonara.services.storage import media

    if media.is_remote_root(audio.library_root):
        return True  # the move itself finds out; a missing object fails it
    with contextlib.suppress(Exception):
        return safe_join(Path(audio.library_root.path), audio.relative_path).is_file()
    return False


def _cleanup_trash_dir(audio_root: LibraryRoot, entry_id: uuid.UUID) -> None:
    from sonara.services.storage import media

    if media.is_remote_root(audio_root):
        return
    with contextlib.suppress(Exception):
        folder = safe_join(Path(audio_root.path), f"{TRASH_DIR}/{entry_id}")
        if folder.is_dir() and not any(folder.iterdir()):
            os.rmdir(folder)


def _bring_back(db: Session, entry: VaultRecycleBin, fact: dict[str, Any]) -> str | None:
    """Move a held file back to where it was (a numbered name when that's taken). Returns a note when it couldn't."""
    from sonara.services.storage import media

    audio = db.get(AudioFile, uuid.UUID(fact["audio_file_id"]))
    if audio is None:
        fact["state"] = "gone"
        return "A file's catalog entry no longer exists."
    if not _held_source_exists(audio):
        audio.status, audio.missing_since = "missing", utcnow()
        note = "The file was no longer in the recycle bin folder."
        fact["state"], fact["note"] = "missing", note
        return note
    try:
        with db.begin_nested():
            used = media.move_within(db, audio, _free_path(db, audio, fact["relative_path"]))
            audio.status, audio.missing_since = "present", None
            db.flush()
    except Exception as exc:
        logger.warning("a held file couldn't move back", extra={"audio_file_id": str(audio.id),
                                                                "error": type(exc).__name__})  # fmt: skip
        raise Conflict(
            "A file couldn't be moved back to its library, so nothing was restored.",
            details={"reason": "move_failed", "audio_file_id": str(audio.id)},
        ) from exc
    fact.update(state="restored", restored_path=used, status="present")
    _cleanup_trash_dir(audio.library_root, entry.id)
    return None


def _refresh_tracks(db: Session, tracks: list[Track]) -> None:
    from sonara.models import VirtualTrack
    from sonara.services.discovery.smart import mark_dirty
    from sonara.services.library import catalog

    sources: set[uuid.UUID] = set()
    real: list[uuid.UUID] = []
    for track in tracks:
        virtual = db.get(VirtualTrack, track.id)
        if virtual is not None:
            sources.add(virtual.source_track_id)
        else:
            real.append(track.id)
    if real:
        catalog.refresh_availability(db, real)
    if real or sources:
        catalog.refresh_virtual(db, sorted({*real, *sources}))
    for track in tracks:
        db.refresh(track)
    mark_dirty(db)


def _check_files_can_return(db: Session, entries: list[VaultRecycleBin]) -> None:
    for entry in entries:
        for fact in entry.media or []:
            if fact.get("state") == "held":
                problem = _root_problem(db, fact.get("root_id"))
                if problem:
                    entry.blocker = problem
                    db.flush()
                    raise Conflict(
                        problem, details={"reason": "library_unavailable", "entry_id": str(entry.id)}
                    )


def _restore_library(db: Session, entry: VaultRecycleBin) -> list[str]:
    """A recording or audio file entry (or every open recording of an album/artist group)."""
    targets = [entry]
    if entry.entity_type in GROUP_TYPES:
        targets = list(db.scalars(select(VaultRecycleBin).where(VaultRecycleBin.group_id == entry.id,
                                                                VaultRecycleBin.state.in_(OPEN_STATES))
                                  .with_for_update()))  # fmt: skip
    _check_files_can_return(db, targets)
    notes: list[str] = []
    tracks: list[Track] = []
    now = utcnow()
    for target in targets:
        if target.entity_type == "track":
            track = db.get(Track, uuid.UUID(target.entity_id))
            if track is None:
                target.restorable, target.blocker = False, "It was deleted permanently."
                notes.append(f"{target.label}: deleted permanently, can't come back.")
                continue
        else:
            audio = db.get(AudioFile, uuid.UUID(target.entity_id))
            if audio is None:
                raise Conflict("The file was deleted permanently.")
            track = db.get(Track, audio.track_id) if audio.track_id else None
        facts = [dict(f) for f in target.media or []]
        for fact in facts:
            state = fact.get("state")
            if state == "held":
                note = _bring_back(db, target, fact)
                if note:
                    notes.append(f"{target.label}: {note}")
            elif state == "moving":
                fact["state"] = "in_place"
            elif state == "trashed_in_place":  # back in the catalog with the status it had
                audio = db.get(AudioFile, uuid.UUID(fact["audio_file_id"]))
                if audio is not None and audio.status == "trashed":
                    before = fact.get("status")
                    audio.status = before if before in ("present", "missing", "unreadable") else "present"
                fact["state"] = "restored"
        target.media = facts
        flag_modified(target, "media")
        if target.entity_type == "track" and track is not None and track.deleted_at is not None:
            track.deleted_at, track.deleted_by_id, track.deleted_reason = None, None, None
        if track is not None:
            tracks.append(track)
        target.state, target.restored_at, target.blocker = "restored", now, None
    db.flush()
    if tracks:
        _refresh_tracks(db, tracks)
    if entry.entity_type in GROUP_TYPES:
        entry.state, entry.restored_at, entry.blocker = "restored", now, None
    return notes


def _rename_copy(spec: EntitySpec, snapshot: rowgraph.Snapshot) -> None:
    """A copy is named "<name> (restored)" so it's told apart from the one that took its place."""
    table = snapshot.tables.get(spec.table)
    if table is None or "name" not in table.columns:
        return
    roots = {str(k.get("id")) for k in snapshot.root_keys}
    limit = spec.name_limit() or 200
    for row in table.rows:
        if str(row.get("id")) in roots and row.get("name"):
            row["name"] = f"{str(row['name'])[: max(1, limit - 11)]} (restored)"


def _drop_snapshot(db: Session, entry: VaultRecycleBin) -> None:
    snapshot_id = entry.snapshot_id
    entry.snapshot_id = None
    db.flush()
    if snapshot_id is not None:
        row = db.get(VaultSnapshot, snapshot_id)
        if row is not None:
            db.delete(row)
            db.flush()


def _restore_snapshot(db: Session, entry: VaultRecycleBin, actor: User | None, mode: str) -> str:
    """Put a snapshot entry's rows back; returns the id it came back with."""
    spec = ENTITIES[entry.entity_type]
    stored = db.get(VaultSnapshot, entry.snapshot_id) if entry.snapshot_id else None
    if stored is None:
        raise Conflict("Its saved copy is gone, so it can't be restored.")
    snapshot = rowgraph.load(stored)
    if spec.before_restore:
        spec.before_restore(db, entry, snapshot)
    detached = rowgraph.detach_missing(db, snapshot)
    if detached.missing:
        raise Conflict(f"The {spec.noun} refers to something that no longer exists, so it can't come back.",
                       details={"reason": "missing_reference", "missing": detached.missing[:20]})  # fmt: skip
    working = detached.snapshot
    copy = mode == "copy"
    if copy:
        if not spec.copyable:
            raise BadRequest(f"A {spec.noun} can't be restored as a copy.")
        _rename_copy(spec, working)
    try:
        result = rowgraph.restore(db, working, mode="copy" if copy else "same_ids", conflicts="fail")
    except rowgraph.RestoreConflict as exc:
        raise Conflict(f"The {spec.noun} can't come back as it was: something else took its place.",
                       details={"reason": "conflict", "copy_possible": spec.copyable,
                                "conflicts": [{"table": c["table"], "constraint": c["constraint"]}
                                              for c in exc.conflicts[:20]]}) from exc  # fmt: skip
    except rowgraph.RowgraphError as exc:
        raise Conflict(str(exc), details={"reason": "restore_failed"}) from exc
    new_id = result.id_map.get(entry.entity_id, entry.entity_id) if copy else entry.entity_id
    db.expire_all()  # rows came back (and links were re-made) behind the ORM's back
    row = db.get(spec.model, uuid.UUID(new_id))
    if row is not None and spec.after_restore:
        spec.after_restore(db, entry, row, actor)
    if copy:
        entry.relationships = {**(entry.relationships or {}), "restored_as": new_id}
    _drop_snapshot(db, entry)
    return str(new_id)


def _restore_entry(db: Session, entry: VaultRecycleBin, actor: User, mode: str) -> dict[str, Any]:
    if entry.state not in OPEN_STATES:
        raise Conflict("It isn't in the recycle bin any more.", details={"state": entry.state})
    refresh_eligibility(db, entry)
    if not entry.restorable:
        raise Conflict(entry.blocker or "It can't be restored.", details={"reason": "not_restorable"})
    notes: list[str] = []
    restored_as = entry.entity_id
    if entry.entity_type in LIBRARY_TYPES:
        notes = _restore_library(db, entry)
    else:
        restored_as = _restore_snapshot(db, entry, actor, mode)
        for child in list(db.scalars(select(VaultRecycleBin).where(VaultRecycleBin.group_id == entry.id,
                                                                   VaultRecycleBin.state.in_(OPEN_STATES)))):  # fmt: skip
            try:  # a subscription's playlist comes back with it (same ids, re-linked)
                with db.begin_nested():
                    _restore_snapshot(db, child, actor, "same_ids")
                    child.state, child.restored_at = "restored", utcnow()
                    db.flush()
                publish(db, child)
            except Conflict as exc:
                notes.append(f"{child.label}: {exc.message}")
    entry.state, entry.restored_at, entry.blocker = "restored", utcnow(), None
    db.flush()
    publish(db, entry)
    return {"entry_id": entry.id, "state": entry.state, "restored_as": restored_as, "notes": notes}


def parent_open(db: Session, entry: VaultRecycleBin) -> VaultRecycleBin | None:
    """The open album/artist group of an entry (None for top-level entries)."""
    if entry.group_id is None:
        return None
    parent = db.get(VaultRecycleBin, entry.group_id)
    if parent is None or parent.entity_type not in GROUP_TYPES or parent.state not in OPEN_STATES:
        return None
    return parent


def settle_group(db: Session, parent: VaultRecycleBin | None) -> None:
    """A group whose entries are all restored or purged follows them."""
    if parent is None:
        return
    states = set(db.scalars(select(VaultRecycleBin.state).where(VaultRecycleBin.group_id == parent.id)))
    if states & set(OPEN_STATES):
        return
    now = utcnow()
    if "restored" in states:
        parent.state, parent.restored_at = "restored", now
    else:
        parent.state, parent.purged_at, parent.restorable = "purged", now, False
    db.flush()
    publish(db, parent)


def restore(db: Session, entry_id: uuid.UUID, *, actor: User, mode: str = "same_ids") -> dict[str, Any]:
    """``POST /vault/recycle-bin/{id}/restore``: put an entry back (a group with its entries). ``mode`` ``copy``
    restores a copy with new ids when the original id or a unique key is taken (playlists, folders, collections,
    profiles, workflows). Raises ``Conflict`` with ``details.reason`` when it can't."""
    if mode not in ("same_ids", "copy"):
        raise BadRequest("mode is same_ids or copy.")
    entry = get_entry(db, actor, entry_id, lock=True)
    if not can_restore(actor, entry):
        raise Forbidden("You can't restore this.")
    result = _restore_entry(db, entry, actor, mode)
    settle_group(db, parent_open(db, entry))
    return result


def restore_many(
    db: Session, entry_ids: list[uuid.UUID], *, actor: User, mode: str = "same_ids"
) -> list[dict[str, Any]]:
    """Bulk restore: each entry on its own (one failing leaves the others restored)."""
    results: list[dict[str, Any]] = []
    for entry_id in list(dict.fromkeys(entry_ids))[:500]:
        try:
            with db.begin_nested():
                results.append({**restore(db, entry_id, actor=actor, mode=mode), "ok": True})
        except (Conflict, NotFound, Forbidden, BadRequest) as exc:
            results.append({"entry_id": entry_id, "ok": False, "error": exc.message,
                            "reason": (exc.details or {}).get("reason") if isinstance(exc.details, dict) else None})  # fmt: skip
    return results
