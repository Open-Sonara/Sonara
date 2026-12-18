"""Revisions of playlists, smart playlists and playlist folders (Phase 40, spec 55.24): the owner's history of a
playlist, captured by the playlist service before each change (:func:`capture_playlist`).

* A manual playlist's state holds its details (name, description, visibility, folder, cover, owner, sharing) and its
  entries in order, duplicates included: entry id, track, order key, who added it and when, the title/artist
  snapshot (filled from the track when the entry has none) and the outside recording an empty slot waits for.
* A smart playlist's state holds its details and its rules, sort and limits: its entries are rebuilt from the rules
  (with new ids, VG24), so rematerializing is not a revision. Release Radar is built from its own settings.
* A folder's state holds its name, parent and order.

Restore modes for a manual playlist: ``entries`` (the default) puts back the revision's entries the playlist no
longer holds (all, or the selected ``entry_ids``) at their old places, keeping newer edits; ``replace`` makes the
playlist exactly what the revision holds (details, sharing and entries: kept entries keep their ids, so what refers to
them stays linked); ``duplicate`` makes a new private playlist for the owner from the revision, and works after the
playlist was deleted. Entries are written directly (never through ``add_tracks``, which refuses unavailable tracks,
VG21): a track deleted since leaves the slot's snapshot, and every entry that won't play is listed. Nothing is
downloaded; slots waiting for an outside recording fill in when it is imported, as before.
"""

from __future__ import annotations

import uuid
from bisect import bisect_right
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, String, cast, delete, func, select, text, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.ids import uuid7
from sonara.core.ordering import key_between, keys_after
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Artwork,
    Playlist,
    PlaylistEntry,
    PlaylistFolder,
    PlaylistMember,
    SmartPlaylist,
    User,
    VaultRevision,
)
from sonara.services import playlists as playlist_service
from sonara.services.vault import revisions

UNAVAILABLE_LISTED = 200  # entries that won't play, listed in a restore's answer (the rest are counted)
DIFF_LISTED = 500


def _uuid(value: Any) -> uuid.UUID | None:
    if value is None or value == "":
        return None
    try:
        return value if isinstance(value, uuid.UUID) else uuid.UUID(str(value))
    except ValueError:
        return None


def entity_type_of(playlist: Playlist) -> str:
    return "smart_playlist" if playlist.kind == "smart" else "playlist"


# --- capture ----------------------------------------------------------------------------------------------------


def capture_playlist(db: Session, playlist: Playlist, actor: User | uuid.UUID | None, summary: str, *,
                     significant: bool = False, source: str = "user") -> None:  # fmt: skip
    """Keep the playlist's state before a change (folded into the newest revision within the revision window)."""
    revisions.capture(db, entity_type=entity_type_of(playlist), entity_id=str(playlist.id),
                      owner_id=playlist.owner_id, actor_id=actor.id if isinstance(actor, User) else actor,
                      source=source, significant=significant, summary=summary)  # fmt: skip


def capture_folder(db: Session, folder: PlaylistFolder, actor: User | None, summary: str) -> None:
    revisions.capture(db, entity_type="playlist_folder", entity_id=str(folder.id), owner_id=folder.owner_id,
                      actor_id=actor.id if actor else None, source="user", summary=summary)  # fmt: skip


@contextmanager
def replacing(db: Session, playlist: Playlist, actor: User | None, summary: str, *,
              source: str = "user") -> Iterator[None]:  # fmt: skip
    """A replacement made of several service calls (remove everything, add the new list): one significant revision
    before it, none of the intermediate states."""
    capture_playlist(db, playlist, actor, summary, significant=True, source=source)
    with revisions.quiet(entity_type_of(playlist), str(playlist.id)):
        yield


# --- state ------------------------------------------------------------------------------------------------------

# Title and display artists (primary, then featured) of tracks whose entries hold no snapshot. Plain SQL: content
# restrictions of the person making the change don't apply to the owner's history.
_NAMES = text(
    "SELECT t.id, t.title, (SELECT string_agg(a.name, ', ' ORDER BY CASE ta.role WHEN 'primary' THEN 0 ELSE 1 END, "
    "ta.position) FROM track_artists ta JOIN artists a ON a.id = ta.artist_id WHERE ta.track_id = t.id "
    "AND ta.role IN ('primary', 'featured')) AS artists FROM tracks t WHERE t.id = ANY(:ids)"
)


def entries_state(db: Session, playlist_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = playlist_service.entry_rows(db, playlist_id)
    unnamed = list({r["track_id"] for r in rows if r["track_id"] is not None and not r["title_snapshot"]})
    names: dict[uuid.UUID, tuple[str, str | None]] = {}
    for start in range(0, len(unnamed), 5000):
        for row in db.execute(_NAMES, {"ids": unnamed[start : start + 5000]}):
            names[row.id] = (row.title, row.artists)
    out = []
    for r in rows:
        title, artist = r["title_snapshot"], r["artist_snapshot"]
        if not title and r["track_id"] in names:
            title, artist = names[r["track_id"]]
        out.append({"id": r["id"], "track_id": r["track_id"], "position": r["position"],
                    "added_by_id": r["added_by_id"], "added_at": r["added_at"], "title": title and title[:500],
                    "artist": artist and artist[:500], "external_recording_id": r["external_recording_id"]})  # fmt: skip
    return out


def _members_state(db: Session, playlist_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = db.execute(
        select(
            PlaylistMember.user_id, PlaylistMember.role, PlaylistMember.can_remove, PlaylistMember.can_reorder
        )
        .where(PlaylistMember.playlist_id == playlist_id)
        .order_by(PlaylistMember.user_id)
    )
    return [{"user_id": r.user_id, "role": r.role, "can_remove": r.can_remove, "can_reorder": r.can_reorder}
            for r in rows]  # fmt: skip


def playlist_state(db: Session, playlist: Playlist) -> dict[str, Any]:
    folder = db.get(PlaylistFolder, playlist.folder_id) if playlist.folder_id is not None else None
    state: dict[str, Any] = {
        "name": playlist.name, "description": playlist.description, "kind": playlist.kind,
        "visibility": playlist.visibility, "folder_id": playlist.folder_id, "folder": folder.name if folder else None,
        "artwork_id": playlist.artwork_id, "owner_id": playlist.owner_id, "collaborative": playlist.collaborative,
        "members": _members_state(db, playlist.id),
    }  # fmt: skip
    if playlist.kind == "smart":
        sp = db.get(SmartPlaylist, playlist.id)
        state["rules"] = None if sp is None else {
            "rules": sp.rules, "sort": sp.sort, "sort_direction": sp.sort_direction, "limit_tracks": sp.limit_tracks,
            "limit_minutes": sp.limit_minutes, **({"question": sp.question} if sp.question is not None else {})}  # fmt: skip
    else:
        state["entries"] = entries_state(db, playlist.id)
    return state


def folder_state(db: Session, folder: PlaylistFolder) -> dict[str, Any]:
    parent = db.get(PlaylistFolder, folder.parent_id) if folder.parent_id is not None else None
    return {"name": folder.name, "parent_id": folder.parent_id, "parent": parent.name if parent else None,
            "position": folder.position, "owner_id": folder.owner_id}  # fmt: skip


def _load_playlist(db: Session, entity_id: str) -> Playlist | None:
    playlist_id = _uuid(entity_id)
    playlist = db.get(Playlist, playlist_id) if playlist_id is not None else None
    return playlist if playlist is not None and playlist.kind != "smart" else None


def _load_smart(db: Session, entity_id: str) -> Playlist | None:
    playlist_id = _uuid(entity_id)
    playlist = db.get(Playlist, playlist_id) if playlist_id is not None else None
    return playlist if playlist is not None and playlist.kind == "smart" else None


def _load_folder(db: Session, entity_id: str) -> PlaylistFolder | None:
    folder_id = _uuid(entity_id)
    return db.get(PlaylistFolder, folder_id) if folder_id is not None else None


def _own(user: User) -> ColumnElement[bool]:
    return VaultRevision.owner_id == user.id


def _details(state: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"visibility": state.get("visibility")}
    if "_entry_count" in state:  # a list's light copy (revisions.list_revisions)
        out["entries"] = state["_entry_count"]
    elif "entries" in state:
        out["entries"] = len(state.get("entries") or [])
    return out


# --- compare ----------------------------------------------------------------------------------------------------


def _moved(before: list[str], after: list[str]) -> int:
    """Entries kept in both whose order changed: the kept ones outside the longest run left in the same order."""
    index = {entry_id: i for i, entry_id in enumerate(before)}
    sequence = [index[e] for e in after if e in index]
    tails: list[int] = []
    for value in sequence:
        at = bisect_right(tails, value)
        if at == len(tails):
            tails.append(value)
        else:
            tails[at] = value
    return len(sequence) - len(tails)


def _entry_out(entry: dict[str, Any]) -> dict[str, Any]:
    return {"id": entry.get("id"), "track_id": entry.get("track_id"), "title": entry.get("title"),
            "artist": entry.get("artist")}  # fmt: skip


def playlist_diff(a: dict[str, Any], b: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"fields": revisions.field_diff(a, b, skip=("entries", "members", "folder"))}
    before_members = {m["user_id"]: m for m in a.get("members") or []}
    after_members = {m["user_id"]: m for m in b.get("members") or []}
    out["members"] = {
        "added": [m for uid, m in after_members.items() if uid not in before_members],
        "removed": [m for uid, m in before_members.items() if uid not in after_members],
        "changed": [
            m for uid, m in after_members.items() if uid in before_members and before_members[uid] != m
        ],
    }
    if "entries" in a or "entries" in b:
        before = a.get("entries") or []
        after = b.get("entries") or []
        before_ids = {e["id"] for e in before}
        after_ids = {e["id"] for e in after}
        added = [e for e in after if e["id"] not in before_ids]
        removed = [e for e in before if e["id"] not in after_ids]
        out["entries"] = {
            "before": len(before), "after": len(after), "added_count": len(added), "removed_count": len(removed),
            "moved": _moved([e["id"] for e in before], [e["id"] for e in after]),
            "added": [_entry_out(e) for e in added[:DIFF_LISTED]],
            "removed": [_entry_out(e) for e in removed[:DIFF_LISTED]],
            "truncated": len(added) > DIFF_LISTED or len(removed) > DIFF_LISTED,
        }  # fmt: skip
    return out


# --- writing entries --------------------------------------------------------------------------------------------


def _existing(db: Session, sql: str, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, Any]:
    """``{id: value}`` for the ids that exist (plain SQL: the person's content restrictions don't apply)."""
    found: dict[uuid.UUID, Any] = {}
    unique = list(dict.fromkeys(ids))
    for start in range(0, len(unique), 5000):
        for row in db.execute(text(sql), {"ids": unique[start : start + 5000]}):
            found[row[0]] = row[1]
    return found


def _insert_rows(db: Session, playlist: Playlist, placed: Sequence[tuple[dict[str, Any], str]], *,
                 new_ids: bool) -> tuple[list[uuid.UUID], list[dict[str, Any]]]:  # fmt: skip
    """Insert revision entries at the given order keys. Ids are kept unless taken (or ``new_ids``); a track,
    outside recording or person deleted since is left out of the slot. Returns the new ids and the entries that
    won't play (``reason``: ``missing`` = its track was deleted, ``unavailable`` = in the recycle bin or its files are
    missing, ``not_matched`` = an empty slot)."""
    if not placed:
        return [], []
    rows = [row for row, _ in placed]
    tracks = _existing(db, "SELECT id, available AND deleted_at IS NULL FROM tracks WHERE id = ANY(:ids)",
                       [t for r in rows if (t := _uuid(r.get("track_id"))) is not None])  # fmt: skip
    recordings = _existing(db, "SELECT id, true FROM external_recordings WHERE id = ANY(:ids)",
                           [x for r in rows if (x := _uuid(r.get("external_recording_id"))) is not None])  # fmt: skip
    people = _existing(db, "SELECT id, true FROM users WHERE id = ANY(:ids)",
                       [u for r in rows if (u := _uuid(r.get("added_by_id"))) is not None])  # fmt: skip
    wanted_ids = [i for r in rows if (i := _uuid(r.get("id"))) is not None]
    taken = (
        set()
        if new_ids
        else _existing(db, "SELECT id, true FROM playlist_entries WHERE id = ANY(:ids)", wanted_ids)
    )
    now = utcnow()
    values: list[dict[str, Any]] = []
    unplayable: list[dict[str, Any]] = []
    for row, position in placed:
        entry_id = _uuid(row.get("id"))
        if new_ids or entry_id is None or entry_id in taken:
            entry_id = uuid7()
        track_id = _uuid(row.get("track_id"))
        reason = None
        if track_id is not None and track_id not in tracks:
            track_id, reason = None, "missing"
        elif track_id is not None and not tracks[track_id]:
            reason = "unavailable"
        elif track_id is None:
            reason = "not_matched"
        recording = _uuid(row.get("external_recording_id"))
        recording = recording if recording in recordings else None
        added_by = _uuid(row.get("added_by_id"))
        added_at = row.get("added_at")
        when = datetime.fromisoformat(added_at) if isinstance(added_at, str) else now
        values.append({"id": entry_id, "playlist_id": playlist.id, "track_id": track_id, "position": position,
                       "added_by_id": added_by if added_by in people else None, "added_at": min(when, now),
                       "title_snapshot": (row.get("title") or None) and str(row["title"])[:500],
                       "artist_snapshot": (row.get("artist") or None) and str(row["artist"])[:500],
                       "external_recording_id": recording})  # fmt: skip
        if reason is not None:
            unplayable.append({"entry_id": entry_id, "track_id": _uuid(row.get("track_id")), "title": row.get("title"),
                               "artist": row.get("artist"), "external_recording_id": recording, "reason": reason})  # fmt: skip
    for start in range(0, len(values), 1000):
        db.execute(pg_insert(PlaylistEntry).values(values[start : start + 1000]))
    db.flush()
    return [v["id"] for v in values], unplayable


def _expire_entries(db: Session, playlist: Playlist) -> None:
    """Entries loaded in the session are stale after the bulk statements."""
    for obj in list(db.identity_map.values()):
        if isinstance(obj, PlaylistEntry) and obj.playlist_id == playlist.id:
            db.expire(obj)


def _current_positions(db: Session, playlist: Playlist) -> dict[str, str]:
    rows = db.execute(select(PlaylistEntry.id, PlaylistEntry.position).where(
        PlaylistEntry.playlist_id == playlist.id, ~PlaylistEntry.position.startswith(playlist_service._PARKED)))  # fmt: skip
    return {str(entry_id): position for entry_id, position in rows}


def put_back(db: Session, playlist: Playlist, rows: Sequence[dict[str, Any]],
             wanted: set[str] | None) -> dict[str, Any]:  # fmt: skip
    """Insert the revision entries the playlist no longer holds (only ``wanted`` ids when given), each run of them
    after the nearest earlier revision entry the playlist still holds (at the start when none): the playlist's other
    entries, newer ones included, stay as they are."""
    current = _current_positions(db, playlist)
    keys = sorted(current.values())
    groups: list[tuple[str | None, list[dict[str, Any]]]] = []
    anchor: str | None = None
    pending: list[dict[str, Any]] = []
    for row in rows:
        if row["id"] in current:
            if pending:
                groups.append((anchor, pending))
                pending = []
            anchor = current[row["id"]]
        elif wanted is None or row["id"] in wanted:
            pending.append(row)
    if pending:
        groups.append((anchor, pending))
    count = sum(len(group) for _, group in groups)
    if len(current) + count > playlist_service.MAX_ENTRIES:
        raise ValidationFailed({"entry_ids": [f"a playlist can hold at most {playlist_service.MAX_ENTRIES} tracks; "
                                              "select fewer entries"]})  # fmt: skip
    placed: list[tuple[dict[str, Any], str]] = []
    for low, group in groups:
        at = bisect_right(keys, low) if low is not None else 0
        high = keys[at] if at < len(keys) else None
        placed.extend(zip(group, keys_after(low, len(group), before=high), strict=True))
    ids, unplayable = _insert_rows(db, playlist, placed, new_ids=False)
    present = len(wanted & set(current)) if wanted is not None else 0
    return {"restored": len(ids), "already_present": present, "unavailable": unplayable}


def replace_entries(db: Session, playlist: Playlist, rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    """Make the playlist hold exactly the revision's entries in their order. Entries it still holds keep their ids
    (and the import or subscription records pointing at them); the others are removed; missing ones come back."""
    current = {
        str(i): i
        for i in db.scalars(select(PlaylistEntry.id).where(PlaylistEntry.playlist_id == playlist.id))
    }
    keep = [row for row in rows if row["id"] in current]
    keep_ids = {row["id"] for row in keep}
    gone = [entry_id for key, entry_id in current.items() if key not in keep_ids]
    for start in range(0, len(gone), 5000):
        db.execute(delete(PlaylistEntry).where(in_values(PlaylistEntry.id, gone[start : start + 5000]))
                   .execution_options(synchronize_session=False))  # fmt: skip
    if keep:
        # park the kept entries on unique keys outside the normal range, then give each its old key
        db.execute(update(PlaylistEntry).where(PlaylistEntry.playlist_id == playlist.id)
                   .values(position=func.concat(playlist_service._PARKED, cast(PlaylistEntry.id, String)))
                   .execution_options(synchronize_session=False))  # fmt: skip
        db.execute(
            update(PlaylistEntry),
            [{"id": current[row["id"]], "position": str(row["position"])} for row in keep],
        )
    missing = [(row, str(row["position"])) for row in rows if row["id"] not in current]
    ids, unplayable = _insert_rows(db, playlist, missing, new_ids=False)
    _expire_entries(db, playlist)
    unplayable_kept = _unplayable_kept(db, keep)
    return {"restored": len(ids), "removed": len(gone), "kept": len(keep),
            "unavailable": unplayable_kept + unplayable}  # fmt: skip


def _unplayable_kept(db: Session, rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    track_ids = [t for r in rows if (t := _uuid(r.get("track_id"))) is not None]
    available = _existing(
        db, "SELECT id, available AND deleted_at IS NULL FROM tracks WHERE id = ANY(:ids)", track_ids
    )
    out = []
    for row in rows:
        track_id = _uuid(row.get("track_id"))
        reason = ("not_matched" if track_id is None else "missing" if track_id not in available
                  else None if available[track_id] else "unavailable")  # fmt: skip
        if reason is not None:
            out.append({"entry_id": _uuid(row.get("id")), "track_id": track_id, "title": row.get("title"),
                        "artist": row.get("artist"), "external_recording_id": _uuid(row.get("external_recording_id")),
                        "reason": reason})  # fmt: skip
    return out


# --- restore ----------------------------------------------------------------------------------------------------


def _owner(db: Session, owner_id: Any) -> User:
    owner = db.get(User, _uuid(owner_id)) if _uuid(owner_id) is not None else None
    if owner is None or not owner.is_active:
        raise Conflict(
            "The playlist's owner no longer has an active account.", details={"reason": "owner_gone"}
        )
    return owner


def _apply_details(db: Session, playlist: Playlist, state: dict[str, Any], owner: User) -> list[str]:
    notes: list[str] = []
    playlist.name = playlist_service._validate_name(str(state.get("name") or playlist.name))
    playlist.description = str(state.get("description") or "").strip()[:2000]
    folder_id = _uuid(state.get("folder_id"))
    if folder_id != playlist.folder_id:
        folder = db.get(PlaylistFolder, folder_id) if folder_id is not None else None
        if folder_id is not None and (folder is None or folder.owner_id != playlist.owner_id):
            notes.append(
                f"Its folder “{state.get('folder') or ''}” no longer exists, so it stays where it is."
            )
        else:
            playlist.folder_id = folder_id
            playlist.position = key_between(
                playlist_service._last_playlist_position(db, owner, folder_id), None
            )
    artwork_id = _uuid(state.get("artwork_id"))
    if artwork_id != playlist.artwork_id:
        if artwork_id is None or db.get(Artwork, artwork_id) is not None:
            playlist.artwork_id = artwork_id
        else:
            notes.append("Its cover image no longer exists, so the current cover stays.")
    return notes


def _apply_members(db: Session, playlist: Playlist, state: dict[str, Any], owner: User) -> list[str]:
    notes: list[str] = []
    wanted = {str(m["user_id"]): m for m in state.get("members") or []}
    current = {str(m.user_id): m for m in playlist_service.members(db, playlist)}
    for key, member in current.items():
        if key not in wanted:
            playlist_service.remove_member(db, playlist, owner, member.user_id)
    for key, m in wanted.items():
        now = current.get(key)
        if now is not None and (now.role, now.can_remove, now.can_reorder) == (m["role"], m["can_remove"],
                                                                                m["can_reorder"]):  # fmt: skip
            continue
        try:
            with db.begin_nested():
                playlist_service.set_member(db, playlist, owner, uuid.UUID(key), role=str(m["role"]),
                                            can_remove=bool(m["can_remove"]), can_reorder=bool(m["can_reorder"]))  # fmt: skip
        except ValidationFailed:
            notes.append("Someone it was shared with can't be added back (their account is gone or can't edit "
                         "playlists).")  # fmt: skip
    visibility = str(state.get("visibility") or playlist.visibility)
    playlist.visibility = playlist_service._validate_visibility(visibility, owner)
    return notes


def _smart_config(db: Session, state: dict[str, Any]) -> Any:
    from sonara.services.discovery import smart

    rules = state.get("rules")
    if not isinstance(rules, dict):
        raise ValidationFailed({"rules": ["this revision holds no rules"]})
    if isinstance(rules.get("question"), dict):  # Phase 43: Insights fills it, there are no rules
        return smart.Config({"match": "all", "rules": []}, "added", "desc", rules.get("limit_tracks"), None,
                            question=rules["question"])  # fmt: skip
    return smart.validate_config(db, rules=rules.get("rules"), sort=str(rules.get("sort")),
                                 sort_direction=str(rules.get("sort_direction")),
                                 limit_tracks=rules.get("limit_tracks"), limit_minutes=rules.get("limit_minutes"))  # fmt: skip


def _finish(db: Session, playlist: Playlist, user: User, revision: VaultRevision, mode: str,
            result: dict[str, Any], notes: list[str]) -> dict[str, Any]:  # fmt: skip
    db.flush()
    playlist_service._touch(db, playlist)
    playlist_service.record_activity(db, playlist, user, "restored",
                                     {"revision": revision.number, "mode": mode,
                                      "count": int(result.get("restored", 0))})  # fmt: skip
    unplayable = list(result.pop("unavailable", []))
    return {"entity_id": str(playlist.id), "playlist_id": playlist.id, **result,
            "unavailable_count": len(unplayable), "unavailable": unplayable[:UNAVAILABLE_LISTED], "notes": notes}  # fmt: skip


def _duplicate(db: Session, user: User, revision: VaultRevision) -> dict[str, Any]:
    from sonara.services.discovery import smart

    state = revision.state or {}
    owner = _owner(db, revision.owner_id)
    base = str(state.get("name") or "Playlist")
    name = f"{base[:189]} (restored)"
    folder_id = _uuid(state.get("folder_id"))
    folder = db.get(PlaylistFolder, folder_id) if folder_id is not None else None
    if folder is None or folder.owner_id != owner.id:
        folder_id = None
    description = str(state.get("description") or "")[:2000]
    result: dict[str, Any] = {"restored": 0}
    if revision.entity_type == "smart_playlist":
        config = _smart_config(db, state)
        playlist, _ = smart.create(db, owner, name=name, description=description, folder_id=folder_id,
                                   visibility="private", config=config)  # fmt: skip
        result["unavailable"] = []
    else:
        playlist = playlist_service.create_playlist(db, owner, name=name, description=description,
                                                    folder_id=folder_id)  # fmt: skip
        rows = list(state.get("entries") or [])
        ids, unplayable = _insert_rows(db, playlist, list(zip(rows, keys_after(None, len(rows)), strict=True)),
                                       new_ids=True)  # fmt: skip
        result = {"restored": len(ids), "unavailable": unplayable}
    notes = ["The copy is private and shared with nobody."]
    return _finish(db, playlist, user, revision, "duplicate", result, notes)


def _restore_playlist(db: Session, user: User, playlist: Playlist | None, revision: VaultRevision,
                      request: revisions.RestoreRequest) -> dict[str, Any]:  # fmt: skip
    if request.mode == "duplicate":
        return _duplicate(db, user, revision)
    assert playlist is not None
    playlist_service.ensure_manual(playlist)
    locked = playlist_service._locked(db, playlist.id)
    if locked is None:
        raise NotFound("Playlist not found.")
    state = revision.state or {}
    rows = list(state.get("entries") or [])
    notes: list[str] = []
    if request.mode == "entries":
        wanted = {str(i) for i in request.entry_ids} or None
        if wanted is not None and wanted - {str(row["id"]) for row in rows}:
            raise ValidationFailed({"entry_ids": ["select entries of this revision"]})
        result = put_back(db, locked, rows, wanted)
    else:
        owner = _owner(db, locked.owner_id)
        notes += _apply_members(db, locked, state, owner)
        notes += _apply_details(db, locked, state, owner)
        result = replace_entries(db, locked, rows)
    return _finish(db, locked, user, revision, request.mode, result, notes)


def _restore_smart(db: Session, user: User, playlist: Playlist | None, revision: VaultRevision,
                   request: revisions.RestoreRequest) -> dict[str, Any]:  # fmt: skip
    from sonara.services.discovery import smart

    if request.mode == "duplicate":
        return _duplicate(db, user, revision)
    assert playlist is not None
    state = revision.state or {}
    sp = db.get(SmartPlaylist, playlist.id)
    if sp is None:
        raise NotFound("Smart playlist not found.")
    owner = _owner(db, playlist.owner_id)
    config = _smart_config(db, state)
    notes = _apply_members(db, playlist, state, owner)
    notes += _apply_details(db, playlist, state, owner)
    smart.update_config(db, playlist, sp, config)
    return _finish(db, playlist, user, revision, "replace", {"restored": 0, "unavailable": []}, notes)


def _restore_folder(db: Session, user: User, folder: PlaylistFolder | None, revision: VaultRevision,
                    request: revisions.RestoreRequest) -> dict[str, Any]:  # fmt: skip
    from sonara.services import workspace

    assert folder is not None
    state = revision.state or {}
    owner = _owner(db, folder.owner_id)
    notes: list[str] = []
    name = str(state.get("name") or "").strip()
    if not name or len(name) > 100:
        raise ValidationFailed({"name": ["must be 1-100 characters"]})
    folder.name = name
    parent_id = _uuid(state.get("parent_id"))
    if parent_id != folder.parent_id:
        parent = db.get(PlaylistFolder, parent_id) if parent_id is not None else None
        if parent_id is not None and (parent is None or parent.owner_id != owner.id):
            notes.append(
                f"Its parent folder “{state.get('parent') or ''}” no longer exists, so it stays where it is."
            )
        else:
            try:
                with db.begin_nested():
                    workspace.move(db, owner, f"folder:{folder.id}", folder_id=parent_id, change_folder=True)
            except (ValidationFailed, NotFound) as exc:
                notes.append(f"It couldn't go back into “{state.get('parent') or ''}”: {exc.message}")
    if state.get("position"):
        folder.position = str(state["position"])
    db.flush()
    return {"entity_id": str(folder.id), "notes": notes}


# --- registration -----------------------------------------------------------------------------------------------

revisions.register(revisions.Kind(
    entity_type="playlist", label="Playlist", load=_load_playlist, state=playlist_state,
    owner_of=lambda playlist: playlist.owner_id, scope=_own, restorer=_restore_playlist,
    modes=("entries", "replace", "duplicate"), diff=playlist_diff, details=_details, scan=False))  # fmt: skip
revisions.register(revisions.Kind(
    entity_type="smart_playlist", label="Smart playlist", load=_load_smart, state=playlist_state,
    owner_of=lambda playlist: playlist.owner_id, scope=_own, restorer=_restore_smart,
    modes=("replace", "duplicate"), diff=playlist_diff, details=_details, scan=False))  # fmt: skip
revisions.register(revisions.Kind(
    entity_type="playlist_folder", label="Playlist folder", load=_load_folder, state=folder_state,
    owner_of=lambda folder: folder.owner_id, scope=_own, restorer=_restore_folder, scan=False))  # fmt: skip
