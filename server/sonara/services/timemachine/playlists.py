"""Playlist time travel (decisions §8.1, spec 56.14; owned by BV): the versions Sonara Vault keeps of a person's own
playlists, read through Vault's revision services (``vault.revisions``; owner scope kept), shown as Time Machine items.

**What a version is (TI1).** A Vault revision holds the state a playlist had *until* the revision was made: it was
captured just before a change. So revision ``n`` was live from revision ``n - 1``'s ``created_at`` (unknown for the
oldest one kept) until its own ``created_at``, and the playlist as it is now (or, once deleted, as the recycle bin
holds it) is the newest state. Edits within Vault's revision window fold into one revision, and versions are kept
from 1.12.0 on (warning ``revisions_start_1_12``): nothing older is ever reconstructed from entry dates or activity.

* :func:`list_playlists`: the person's own playlists with how many versions exist and when the oldest was replaced,
  plus their deleted playlists still in the recycle bin.
* :func:`versions`: every known state with its valid span. :func:`version_items`: one version's entries in order
  (duplicates kept) through ``items.resolve`` (restrictions hidden and counted, unavailable recordings as references).
* :func:`at`: the state live at an instant. :func:`removed`: entries removed over time, found by walking consecutive
  states (``revisions_playlists.playlist_diff`` for each step's summary).
* :func:`save_version`: a new private playlist from a version (``create_playlist`` + ``bulk_add_entries`` +
  ``_recount``); the original is never touched. Restoring stays Vault's (``POST /vault/revisions/{id}/restore``).

Smart playlists keep their rules in their revisions, not their tracks: their versions are listed, their contents are
not (re-running old rules over today's library isn't what the playlist held).

Ownership only: another person's playlist, revision or bin entry answers 404, ``vault.manage`` included.
"""

from __future__ import annotations

import calendar
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound, ValidationFailed
from sonara.models import Playlist, User, VaultRecycleBin, VaultRevision, VaultSnapshot
from sonara.services.timemachine import items, keys, preferences, registry, stats

__all__ = [
    "ENTITY_TYPES",
    "at",
    "list_playlists",
    "removed",
    "save_version",
    "version_items",
    "versions",
]

ENTITY_TYPES = ("playlist", "smart_playlist")
OPEN_BIN_STATES = ("trashed", "expired")
MAX_REVISIONS = 10_000  # vault.revision_max_per_entity's upper bound
_PAGE = 500
SMART_NOTE = (
    "Versions of a smart playlist keep its rules, not its tracks, so what it held then can't be shown."
)
FOLD_NOTE = "Edits made within {minutes} minutes of each other are kept as one version."
UNKNOWN_START = "Sonara doesn't know when this version began: it is the earliest one kept."


# --- the playlist and its revisions ---------------------------------------------------------------------------------


@dataclass
class _Target:
    """An own playlist: live (``playlist``), or deleted and still in the recycle bin (``bin_entry``), or known only
    from its revisions."""

    playlist_id: uuid.UUID
    entity_type: str
    name: str
    playlist: Playlist | None = None
    bin_entry: VaultRecycleBin | None = None

    @property
    def smart(self) -> bool:
        return self.entity_type == "smart_playlist"

    @property
    def deleted(self) -> bool:
        return self.playlist is None

    def out(self) -> dict[str, Any]:
        playlist, entry = self.playlist, self.bin_entry
        return {"id": str(self.playlist_id), "name": self.name, "smart": self.smart, "deleted": self.deleted,
                "kind": playlist.kind if playlist is not None else None,
                "created_at": playlist.created_at.isoformat() if playlist is not None else None,
                "entries": playlist.entry_count if playlist is not None else None,
                "deleted_at": entry.created_at.isoformat() if entry is not None else None,
                "bin_entry_id": str(entry.id) if entry is not None else None,
                "restorable": bool(entry.restorable) if entry is not None else None,
                "expires_at": entry.expires_at.isoformat() if entry is not None and entry.expires_at else None}  # fmt: skip


def _own_bin_entry(db: Session, user: User, playlist_id: uuid.UUID) -> VaultRecycleBin | None:
    return db.scalar(select(VaultRecycleBin).where(
        VaultRecycleBin.entity_type == "playlist", VaultRecycleBin.entity_id == str(playlist_id),
        VaultRecycleBin.owner_id == user.id, VaultRecycleBin.state.in_(OPEN_BIN_STATES))
        .order_by(VaultRecycleBin.created_at.desc()).limit(1))  # fmt: skip


def check_access(user: User) -> None:
    """Playlist versions and the recycle bin are Sonara Vault's: they need ``vault.use`` here too, and demo guests
    can't use them (as on ``/vault``; TI19)."""
    from sonara.services import demo

    if not user.has_permission("vault.use"):
        raise Forbidden("You do not have permission to do that.", details={"missing": ["vault.use"]})
    demo.refuse(user, "vault")


def _target(db: Session, user: User, playlist_id: uuid.UUID) -> _Target:
    """The person's own playlist (404 for anyone else's, live or deleted)."""
    check_access(user)
    playlist = db.get(Playlist, playlist_id)
    if playlist is not None:
        if playlist.owner_id != user.id:
            raise NotFound("Playlist not found.")
        kind = "smart_playlist" if playlist.kind == "smart" else "playlist"
        return _Target(playlist_id, kind, playlist.name, playlist=playlist)
    entry = _own_bin_entry(db, user, playlist_id)
    newest = db.execute(select(VaultRevision.entity_type, VaultRevision.state["name"].astext)
                        .where(VaultRevision.entity_type.in_(ENTITY_TYPES),
                               VaultRevision.entity_id == str(playlist_id), VaultRevision.owner_id == user.id)
                        .order_by(VaultRevision.number.desc()).limit(1)).first()  # fmt: skip
    if entry is None and newest is None:
        raise NotFound("Playlist not found.")
    entity_type = newest[0] if newest is not None else "playlist"
    if entry is not None and (entry.relationships or {}).get("kind") == "smart":
        entity_type = "smart_playlist"
    name = (
        (entry.label if entry is not None else None)
        or (newest[1] if newest is not None else None)
        or "Playlist"
    )
    return _Target(playlist_id, entity_type, name, bin_entry=entry)


def _revisions(db: Session, user: User, target: _Target) -> list[tuple[VaultRevision, dict[str, Any]]]:
    """The playlist's own revisions, oldest first, each with Vault's light state (no entries; ``_entry_count``)."""
    from sonara.services.vault import revisions

    found: list[tuple[VaultRevision, dict[str, Any]]] = []
    after: tuple[datetime, uuid.UUID] | None = None
    while len(found) < MAX_REVISIONS:
        page = revisions.list_revisions(db, user, entity_type=target.entity_type,
                                        entity_id=str(target.playlist_id), mine=True, after=after, limit=_PAGE)  # fmt: skip
        found.extend(page)
        if len(page) < _PAGE:
            break
        after = (page[-1][0].created_at, page[-1][0].id)
    found.sort(key=lambda pair: pair[0].number)
    return found


def _revision(db: Session, user: User, target: _Target, revision_id: uuid.UUID) -> VaultRevision:
    """One revision of the target, owned by the person (404 otherwise; ``get_visible`` keeps Vault's scope)."""
    from sonara.services.vault import revisions

    try:
        revision = revisions.get_visible(db, user, revision_id)
    except NotFound:
        raise NotFound("Version not found.") from None
    if (revision.owner_id != user.id or revision.entity_id != str(target.playlist_id)
            or revision.entity_type not in ENTITY_TYPES):  # fmt: skip
        raise NotFound("Version not found.")
    return revision


def _fold_note(db: Session) -> str | None:
    from sonara.services.vault import config

    minutes = config.settings(db).revision_window_min
    return FOLD_NOTE.format(minutes=minutes) if minutes > 0 else None


# --- states ---------------------------------------------------------------------------------------------------------


def _bin_state(db: Session, entry: VaultRecycleBin) -> dict[str, Any] | None:
    """The deleted playlist's last state from its recycle bin snapshot (the rows its delete removed), shaped like a
    revision state; None when the snapshot is gone."""
    from sonara.services.vault import rowgraph

    if entry.snapshot_id is None:
        return None
    row = db.get(VaultSnapshot, entry.snapshot_id)
    if row is None:
        return None
    try:
        snapshot = rowgraph.load(row)
    except rowgraph.RowgraphError:
        return None
    playlists_ = snapshot.rows("playlists")
    head = playlists_[0] if playlists_ else {}
    entries = sorted(snapshot.rows("playlist_entries"), key=lambda r: str(r.get("position") or ""))
    return {"name": head.get("name") or entry.label, "kind": head.get("kind"), "entries": [
        {"id": e.get("id"), "track_id": e.get("track_id"), "position": e.get("position"),
         "added_by_id": e.get("added_by_id"), "added_at": e.get("added_at"), "title": e.get("title_snapshot"),
         "artist": e.get("artist_snapshot"), "external_recording_id": e.get("external_recording_id")}
        for e in entries]}  # fmt: skip


def _current_state(db: Session, target: _Target) -> dict[str, Any] | None:
    """The newest state: the live playlist (Vault's own serializer) or the recycle bin's copy of a deleted one."""
    from sonara.services.vault import revisions, revisions_playlists

    if target.playlist is not None:
        return revisions.normalize(revisions_playlists.playlist_state(db, target.playlist))
    if target.bin_entry is not None:
        return _bin_state(db, target.bin_entry)
    return None


def _state_of(db: Session, revision_id: uuid.UUID) -> dict[str, Any]:
    """A revision's full state, read as a value (not kept in the session: a state can hold 10,000 entries)."""
    state = db.scalar(select(VaultRevision.state).where(VaultRevision.id == revision_id))
    return dict(state or {})


def day_label(day: date) -> str:
    """``12 June 2026``."""
    return f"{day.day} {calendar.month_name[day.month]} {day.year}"


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _version_out(
    revision: VaultRevision, light: dict[str, Any], previous: VaultRevision | None
) -> dict[str, Any]:
    entries = light.get("_entry_count")
    return {"id": str(revision.id), "kind": "revision", "number": revision.number,
            "name": str(light.get("name") or ""), "entries": int(entries) if entries is not None else None,
            "valid_from": _iso(previous.created_at) if previous is not None else None,
            "valid_until": revision.created_at.isoformat(), "from_known": previous is not None,
            "source": revision.source, "summary": revision.summary, "significant": revision.significant}  # fmt: skip


def _current_out(
    target: _Target, newest: VaultRevision | None, state: dict[str, Any] | None
) -> dict[str, Any]:
    entry = target.bin_entry
    count: int | None
    if target.playlist is not None:
        count = target.playlist.entry_count
    else:
        count = len(state.get("entries") or []) if state is not None and "entries" in state else None
    return {"id": None, "kind": "deleted" if target.deleted else "current", "number": None,
            "name": target.playlist.name if target.playlist is not None else str((state or {}).get("name") or target.name),
            "entries": count, "valid_from": _iso(newest.created_at) if newest is not None else None,
            "valid_until": _iso(entry.created_at) if target.deleted and entry is not None else None,
            "from_known": newest is not None, "source": None, "summary": None, "significant": None,
            "available": state is not None}  # fmt: skip


def _notes(db: Session, target: _Target) -> list[str]:
    notes = [n for n in (_fold_note(db),) if n]
    if target.smart:
        notes.append(SMART_NOTE)
    return notes


# --- listing --------------------------------------------------------------------------------------------------------


def list_playlists(
    db: Session, user: User, *, q: str | None = None, limit: int = 50, offset: int = 0
) -> dict[str, Any]:
    """The person's own playlists (by name) with ``versions`` (how many Vault keeps), ``oldest_version_at`` /
    ``newest_version_at`` (when those versions were replaced), and ``deleted``: own playlists in the recycle bin
    (newest first, at most 100), each with its versions too."""
    check_access(user)
    query = select(Playlist).where(Playlist.owner_id == user.id)
    if q:
        pattern = "%" + q.strip().lower().replace("\\", "\\\\").replace("%", r"\%").replace("_", r"\_") + "%"
        query = query.where(func.lower(Playlist.name).like(pattern, escape="\\"))
    total = int(db.scalar(select(func.count()).select_from(query.subquery())) or 0)
    rows = list(
        db.scalars(query.order_by(func.lower(Playlist.name), Playlist.id).limit(limit).offset(offset))
    )
    bin_rows = list(db.scalars(select(VaultRecycleBin).where(
        VaultRecycleBin.entity_type == "playlist", VaultRecycleBin.owner_id == user.id,
        VaultRecycleBin.state.in_(OPEN_BIN_STATES)).order_by(VaultRecycleBin.created_at.desc()).limit(100)))  # fmt: skip
    ids = [str(p.id) for p in rows] + [e.entity_id for e in bin_rows]
    counts: dict[str, tuple[int, datetime, datetime]] = {}
    if ids:
        for entity_id, n, oldest, newest in db.execute(
            select(VaultRevision.entity_id, func.count(), func.min(VaultRevision.created_at),
                   func.max(VaultRevision.created_at))
            .where(VaultRevision.entity_type.in_(ENTITY_TYPES), VaultRevision.owner_id == user.id,
                   VaultRevision.entity_id.in_(ids))
            .group_by(VaultRevision.entity_id)
        ):  # fmt: skip
            counts[entity_id] = (int(n), oldest, newest)

    def versions_of(entity_id: str) -> dict[str, Any]:
        n, oldest, newest = counts.get(entity_id, (0, None, None))
        return {"versions": n, "oldest_version_at": _iso(oldest), "newest_version_at": _iso(newest)}

    items_ = [{"id": str(p.id), "name": p.name, "kind": p.kind, "smart": p.kind == "smart",
               "entries": p.entry_count, "created_at": p.created_at.isoformat(), **versions_of(str(p.id))}
              for p in rows]  # fmt: skip
    deleted = [{"id": e.entity_id, "name": e.label, "bin_entry_id": str(e.id), "deleted_at": e.created_at.isoformat(),
                "expires_at": _iso(e.expires_at), "restorable": bool(e.restorable), **versions_of(e.entity_id)}
               for e in bin_rows]  # fmt: skip
    return {"items": items_, "total": total, "deleted": deleted,
            "warnings": [registry.warning("revisions_start_1_12")]}  # fmt: skip


def versions(db: Session, user: User, playlist_id: uuid.UUID) -> dict[str, Any]:
    """Every known state of an own playlist, newest first: the live (or deleted) state, then the revisions, each with
    ``valid_from`` (None when unknown) and ``valid_until`` (when it was replaced)."""
    target = _target(db, user, playlist_id)
    revs = _revisions(db, user, target)
    state = _current_state(db, target) if target.deleted else None
    out = [_current_out(target, revs[-1][0] if revs else None, state if target.deleted else {})]
    for i in range(len(revs) - 1, -1, -1):
        revision, light = revs[i]
        out.append(_version_out(revision, light, revs[i - 1][0] if i > 0 else None))
    warnings = [registry.warning("revisions_start_1_12")]
    return {"playlist": target.out(), "versions": out, "count": len(revs), "warnings": warnings,
            "notes": _notes(db, target)}  # fmt: skip


# --- items ----------------------------------------------------------------------------------------------------------


def _uuid(value: Any) -> uuid.UUID | None:
    if value in (None, ""):
        return None
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except ValueError:
        return None


def _row(entry: dict[str, Any], index: int, **evidence: Any) -> items.Row:
    """A version's entry as an item row: a library track the playlist held then (``owned_then``, evidence
    ``playlist``), or an empty slot (``reference``) known by its outside recording or its snapshot text."""
    track_id = _uuid(entry.get("track_id"))
    external = _uuid(entry.get("external_recording_id"))
    title, artist = entry.get("title"), entry.get("artist")
    key = keys.recording_key(track_id, external, title, artist)
    return items.Row(key=key, kind="owned_then" if track_id is not None else "reference",
                     evidence={"kinds": ["playlist"], "index": index, "entry_id": entry.get("id"),
                               "added_at": entry.get("added_at"), **evidence},
                     title=title, artist=artist)  # fmt: skip


def _resolved(db: Session, user: User, rows: list[items.Row], offset: int) -> dict[str, Any]:
    result = items.resolve(db, user, rows)
    out = []
    for item in result.items:
        data = item.out()
        data["position"] = offset + item.position
        out.append(data)
    return {
        "items": out,
        "hidden": result.hidden,
        "references": result.references,
        "warnings": result.warnings,
    }


def version_items(
    db: Session,
    user: User,
    playlist_id: uuid.UUID,
    revision_id: uuid.UUID,
    *,
    limit: int = 200,
    offset: int = 0,
) -> dict[str, Any]:
    """One version's entries, in order with duplicates (a page: ``offset``/``limit`` over the entries;
    ``evidence.index`` is the entry's place in the version)."""
    target = _target(db, user, playlist_id)
    revision = _revision(db, user, target, revision_id)
    revs = _revisions(db, user, target)
    previous = next((r for r, _ in reversed(revs) if r.number < revision.number), None)
    state = _state_of(db, revision.id)
    light = {k: v for k, v in state.items() if k != "entries"}
    light["_entry_count"] = len(state.get("entries") or []) if "entries" in state else None
    version = _version_out(revision, light, previous)
    if revision.entity_type == "smart_playlist" or "entries" not in state:
        return {"playlist": target.out(), "version": version, "rules_only": True, "rules": state.get("rules"),
                "items": [], "total": 0, "hidden": 0, "references": 0, "warnings": [], "notes": [SMART_NOTE]}  # fmt: skip
    entries = list(state.get("entries") or [])
    rows = [_row(e, i) for i, e in enumerate(entries[offset : offset + limit], start=offset)]
    page = _resolved(db, user, rows, offset)
    notes = [] if previous is not None else [UNKNOWN_START]
    return {"playlist": target.out(), "version": version, "rules_only": False, "rules": None, "total": len(entries),
            **page, "notes": notes}  # fmt: skip


def _end_of_day(day: date, tz: str) -> datetime:
    return datetime.combine(day + timedelta(days=1), time.min, tzinfo=ZoneInfo(tz)).astimezone(UTC)


def at(
    db: Session,
    user: User,
    playlist_id: uuid.UUID,
    *,
    day: date | None = None,
    instant: datetime | None = None,
    limit: int = 200,
    offset: int = 0,
) -> dict[str, Any]:
    """The playlist as it was at ``instant`` (or as the person's local ``day`` ended): the first version replaced
    after it, else the newest state (TI1). ``exists`` is false before the playlist was created or once it was deleted;
    ``certain`` is false when the version found is the earliest one kept (it may have begun after the instant) or
    when no version is kept at all."""
    if (day is None) == (instant is None):
        raise ValidationFailed({"date": ["give a date or an instant"]})
    target = _target(db, user, playlist_id)
    if instant is None:
        assert day is not None
        instant = _end_of_day(day, preferences.zone_name(db, user))
    elif instant.tzinfo is None:
        instant = instant.replace(tzinfo=UTC)
    base: dict[str, Any] = {"playlist": target.out(), "instant": instant.isoformat()}
    if target.playlist is not None and target.playlist.created_at > instant:
        return {**base, "exists": False, "reason": "not_created", "version": None, "certain": True,
                "rules_only": False, "rules": None, "items": [],
                "total": 0, "hidden": 0, "references": 0, "warnings": [], "notes": []}  # fmt: skip
    if target.deleted and target.bin_entry is not None and target.bin_entry.created_at <= instant:
        return {**base, "exists": False, "reason": "deleted", "version": None, "certain": True,
                "rules_only": False, "rules": None, "items": [],
                "total": 0, "hidden": 0, "references": 0, "warnings": [], "notes": []}  # fmt: skip
    revs = _revisions(db, user, target)
    found = next((i for i, (r, _) in enumerate(revs) if r.created_at > instant), None)
    warnings: list[dict[str, str]] = []
    notes: list[str] = []
    if found is not None:
        revision, light = revs[found]
        previous = revs[found - 1][0] if found > 0 else None
        version = _version_out(revision, light, previous)
        state = _state_of(db, revision.id)
        certain = previous is not None
        if not certain:
            notes.append(UNKNOWN_START)
            warnings.append(registry.warning("revisions_start_1_12"))
    else:
        newest = revs[-1][0] if revs else None
        state = _current_state(db, target) or {}
        version = _current_out(target, newest, state)
        certain = newest is not None and newest.created_at <= instant
        if newest is None:
            warnings.append(registry.warning("revisions_start_1_12"))
    if target.smart or "entries" not in state:
        return {**base, "exists": True, "reason": None, "version": version, "certain": certain, "rules_only": True,
                "rules": state.get("rules"), "items": [], "total": 0, "hidden": 0, "references": 0,
                "warnings": warnings, "notes": [*notes, SMART_NOTE]}  # fmt: skip
    entries = list(state.get("entries") or [])
    rows = [_row(e, i) for i, e in enumerate(entries[offset : offset + limit], start=offset)]
    page = _resolved(db, user, rows, offset)
    return {**base, "exists": True, "reason": None, "version": version, "certain": certain, "rules_only": False,
            "rules": None, "total": len(entries), **page, "warnings": [*warnings, *page["warnings"]],
            "notes": notes}  # fmt: skip


# --- removed over time ----------------------------------------------------------------------------------------------


def _states(db: Session, user: User, target: _Target) -> Iterator[tuple[datetime | None, dict[str, Any]]]:
    """``(replaced_at, state)`` oldest first, the newest (live or deleted) state last with ``replaced_at`` None. One
    state is read at a time."""
    for revision, _ in _revisions(db, user, target):
        yield revision.created_at, _state_of(db, revision.id)
    yield None, _current_state(db, target) or {}


def removed(
    db: Session, user: User, playlist_id: uuid.UUID, *, limit: int = 200, offset: int = 0
) -> dict[str, Any]:
    """Entries the playlist held in one version and not in the next, newest removal first: each with ``removed_at``
    (when the version still holding it was replaced; edits within the revision window count as one change) and
    whether the same recording is in the playlist now. ``steps`` summarizes each change (counts and changed fields,
    from ``playlist_diff``)."""
    from sonara.services.vault import revisions_playlists

    target = _target(db, user, playlist_id)
    if target.smart:
        return {"playlist": target.out(), "items": [], "total": 0, "hidden": 0, "references": 0, "steps": [],
                "warnings": [registry.warning("revisions_start_1_12")], "notes": [SMART_NOTE]}  # fmt: skip
    gone: list[tuple[datetime, dict[str, Any]]] = []
    steps: list[dict[str, Any]] = []
    previous: tuple[datetime | None, dict[str, Any]] | None = None
    last_state: dict[str, Any] = {}
    for replaced_at, state in _states(db, user, target):
        if previous is not None and previous[0] is not None and "entries" in state:
            before = previous[1]
            after_ids = {e.get("id") for e in state.get("entries") or []}
            for entry in before.get("entries") or []:
                if entry.get("id") not in after_ids:
                    gone.append((previous[0], entry))
            diff = revisions_playlists.playlist_diff(before, state)
            change = diff.get("entries") or {}
            steps.append({"at": previous[0].isoformat(), "added": int(change.get("added_count") or 0),
                          "removed": int(change.get("removed_count") or 0), "moved": int(change.get("moved") or 0),
                          "fields": [f["field"] for f in diff.get("fields") or []]})  # fmt: skip
        previous = (replaced_at, state)
        last_state = state
    now_tracks = {str(e.get("track_id")) for e in last_state.get("entries") or [] if e.get("track_id")}
    gone.sort(key=lambda pair: pair[0], reverse=True)
    page = gone[offset : offset + limit]
    rows = [_row(entry, offset + i, removed_at=when.isoformat(),
                 in_playlist_now=bool(entry.get("track_id")) and str(entry.get("track_id")) in now_tracks)
            for i, (when, entry) in enumerate(page)]  # fmt: skip
    resolved = _resolved(db, user, rows, offset)
    steps.reverse()
    return {"playlist": target.out(), "total": len(gone), **resolved, "steps": steps,
            "warnings": [registry.warning("revisions_start_1_12"), *resolved["warnings"]],
            "notes": [n for n in (_fold_note(db),) if n]}  # fmt: skip


# --- saving a version as a new playlist -----------------------------------------------------------------------------


def _existing(db: Session, sql: str, ids: list[uuid.UUID]) -> set[uuid.UUID]:
    found: set[uuid.UUID] = set()
    unique = list(dict.fromkeys(ids))
    for start in range(0, len(unique), 5000):
        found.update(row[0] for row in db.execute(text(sql), {"ids": unique[start : start + 5000]}))
    return found


def bulk_entries(db: Session, user: User, rows: list[dict[str, Any]]) -> tuple[list[Any], int]:
    """Playlist entries for ``rows`` (``{track_id, title, artist, external_recording_id}``) in order, duplicates kept:
    tracks that still exist keep their id (one in the recycle bin too: it plays again once restored); tracks the
    person's restrictions hide are left out (counted); a track deleted since, or an empty slot, becomes a slot with
    its snapshot text and the outside recording it waits for (when that still exists). Returns ``(entries, hidden)``."""
    from sonara.models import Track
    from sonara.services import playlists as playlist_service
    from sonara.services import restrictions

    track_ids = [t for r in rows if (t := _uuid(r.get("track_id"))) is not None]
    existing = _existing(db, "SELECT id FROM tracks WHERE id = ANY(:ids)", track_ids)
    rules = restrictions.of(user)
    visible = set(existing)
    if rules.active and existing:
        allowed: set[uuid.UUID] = set()
        wanted = list(existing)
        for start in range(0, len(wanted), 5000):
            stmt = select(Track.id).where(Track.id.in_(wanted[start : start + 5000]),
                                          restrictions.track_clause(rules, Track))  # fmt: skip
            allowed.update(db.scalars(stmt))
        visible = allowed
    recordings = _existing(db, "SELECT id FROM external_recordings WHERE id = ANY(:ids)",
                           [x for r in rows if (x := _uuid(r.get("external_recording_id"))) is not None])  # fmt: skip
    out: list[Any] = []
    hidden = 0
    for r in rows:
        track_id = _uuid(r.get("track_id"))
        if track_id is not None and track_id in existing and track_id not in visible:
            hidden += 1
            continue
        if track_id is not None and track_id not in existing:
            track_id = None
        external = _uuid(r.get("external_recording_id"))
        title, artist = r.get("title"), r.get("artist")
        out.append(playlist_service.BulkEntry(
            track_id=track_id, title=str(title)[:500] if title and track_id is None else None,
            artist=str(artist)[:500] if artist and track_id is None else None,
            external_recording_id=external if external in recordings else None))  # fmt: skip
    return out, hidden


def save_playlist(
    db: Session, user: User, name: str, description: str, rows: list[dict[str, Any]]
) -> dict[str, Any]:
    """A new private playlist holding ``rows`` (see :func:`bulk_entries`): one ``playlist.created`` hook, entries
    written in bulk, counters once. Returns ``{playlist_id, name, entries, slots, hidden, skipped}``."""
    from sonara.services import playlists as playlist_service

    entries, hidden = bulk_entries(db, user, rows)
    skipped = max(0, len(entries) - playlist_service.MAX_ENTRIES)
    entries = entries[: playlist_service.MAX_ENTRIES]
    playlist = playlist_service.create_playlist(db, user, name=playlist_service.import_name(name, "Playlist"),
                                                description=description)  # fmt: skip
    playlist_service.bulk_add_entries(db, playlist, entries, added_by_id=user.id)
    playlist_service._recount(db, playlist)
    return {"playlist_id": str(playlist.id), "name": playlist.name, "entries": len(entries),
            "slots": sum(1 for e in entries if e.track_id is None), "hidden": hidden, "skipped": skipped}  # fmt: skip


def save_version(
    db: Session, user: User, playlist_id: uuid.UUID, revision_id: uuid.UUID, *, name: str | None = None
) -> dict[str, Any]:
    """A new private playlist holding exactly what the version held (order and duplicates kept; see
    :func:`save_playlist`). The original playlist is never touched. Smart playlist versions hold rules (409)."""
    from sonara.services import audit

    target = _target(db, user, playlist_id)
    revision = _revision(db, user, target, revision_id)
    state = _state_of(db, revision.id)
    if revision.entity_type == "smart_playlist" or "entries" not in state:
        raise Conflict(SMART_NOTE, details={"reason": "smart_playlist"})
    local = revision.created_at.astimezone(ZoneInfo(preferences.zone_name(db, user))).date()
    base = str(state.get("name") or target.name or "Playlist")
    label = day_label(local)
    title = (name or "").strip() or f"{base[: 200 - len(label) - 10]} (as of {label})"
    description = f"Saved from Time Machine: how it was before the change on {label}."
    result = save_playlist(db, user, title[:200], description, list(state.get("entries") or []))
    audit.record(db, "timemachine.playlist.save_version", actor=user, target_type="playlist",
                 target_id=result["playlist_id"],
                 details={"from_playlist_id": str(playlist_id), "revision": revision.number})  # fmt: skip
    return result


# --- timeline markers -----------------------------------------------------------------------------------------------


def _created_markers(db: Session, user: User, sc: Any, first: date, last: date) -> list[stats.Marker]:
    """Days the person's own playlists were created (an import keeps the source's creation date): one marker a day,
    named when it is one playlist."""
    zone = ZoneInfo(sc.tz)
    lo = datetime.combine(first, time.min, tzinfo=zone).astimezone(UTC)
    hi = datetime.combine(last + timedelta(days=1), time.min, tzinfo=zone).astimezone(UTC)
    day = func.date(func.timezone(sc.tz, Playlist.created_at))
    rows = db.execute(
        select(day, func.count(), func.min(Playlist.name), func.array_agg(Playlist.id))
        .where(Playlist.owner_id == user.id, Playlist.created_at >= lo, Playlist.created_at < hi)
        .group_by(day)
    ).all()
    out = []
    for d, n, name, ids in rows:
        count = int(n)
        out.append(stats.Marker("playlist_created", d, f"{name} created" if count == 1 else f"{count} playlists created",
                                id=str(ids[0]) if count == 1 and ids else None, count=count))  # fmt: skip
    return out


stats.register_marker("playlists_created", _created_markers, order=55)
