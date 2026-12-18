"""Custom playlists, folders and entry ordering."""

from __future__ import annotations

import csv
import io
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import ColumnElement, and_, delete, exists, func, or_, select, update
from sqlalchemy.orm import Session, selectinload

from sonara.core.errors import BadRequest, Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.ordering import key_between, keys_after
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    AudioFile,
    BlendMember,
    Notification,
    Playlist,
    PlaylistActivity,
    PlaylistEntry,
    PlaylistFolder,
    PlaylistMember,
    Track,
    TrackArtist,
    User,
)

MAX_ENTRIES = 10_000
MAX_FOLDER_DEPTH = 4
EXPORT_FORMATS = ("m3u8", "json", "csv")
_PARKED = "~tmp"


# --- access ------------------------------------------------------------------------------------------------
#
# Who can do what with a playlist:
# * the owner can do everything (entries of smart and source-managed playlists are filled automatically);
# * with visibility ``authenticated`` every signed-in user can open it;
# * members can open it unless it is ``private``; collaborators can also add tracks, remove the ones they
#   added (or any, with ``can_remove``) and reorder (with ``can_reorder``).
# Changing details, sharing and deleting stay with the owner.
# A playlist a Blend keeps for someone (kind ``blend``, Phase 42) is filled by the Blend and only its owner can open it:
# it shows what several people like, and they agreed to share that with the Blend, not with others.

MANUAL_KINDS = ("custom", "imported")
KEPT_BY_BLEND = "This playlist is kept by a Blend. Change it on the Blend's page."


@dataclass(frozen=True, slots=True)
class Access:
    role: str  # owner | collaborator | viewer | public
    view: bool = True
    edit: bool = False  # rename, description, folder, delete
    share: bool = False  # visibility and members
    add: bool = False
    remove_any: bool = False
    remove_own: bool = False
    reorder: bool = False


def _member(db: Session, playlist_id: uuid.UUID, user_id: uuid.UUID) -> PlaylistMember | None:
    return db.get(PlaylistMember, (playlist_id, user_id))


def access_for(playlist: Playlist, user: User, member: PlaylistMember | None) -> Access | None:
    """The user's rights on ``playlist`` given their membership row, or None if they can't open it."""
    manual = playlist.kind in MANUAL_KINDS
    if playlist.owner_id == user.id:
        return Access("owner", edit=playlist.kind != "source_managed", share=playlist.kind != "blend", add=manual,
                      remove_any=manual, remove_own=manual, reorder=manual)  # fmt: skip
    if member is not None and playlist.visibility != "private":
        if member.role == "collaborator" and manual and user.has_permission("playlists.create"):
            return Access("collaborator", add=True, remove_any=member.can_remove, remove_own=True,
                          reorder=member.can_reorder)  # fmt: skip
        return Access("viewer")
    if playlist.visibility == "authenticated":
        return Access("public")
    return None


def access(db: Session, playlist: Playlist, user: User) -> Access | None:
    member = None if playlist.owner_id == user.id else _member(db, playlist.id, user.id)
    return access_for(playlist, user, member)


def access_map(db: Session, playlists: Sequence[Playlist], user: User) -> dict[uuid.UUID, Access]:
    others = [p.id for p in playlists if p.owner_id != user.id]
    members: dict[uuid.UUID, PlaylistMember] = {}
    if others:
        members = {
            m.playlist_id: m
            for m in db.scalars(
                select(PlaylistMember).where(
                    PlaylistMember.user_id == user.id, PlaylistMember.playlist_id.in_(others)
                )
            )
        }
    result: dict[uuid.UUID, Access] = {}
    for p in playlists:
        a = access_for(p, user, members.get(p.id))
        if a is not None:
            result[p.id] = a
    return result


def member_counts(db: Session, playlist_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, int]:
    if not playlist_ids:
        return {}
    return {
        pid: int(n)
        for pid, n in db.execute(
            select(PlaylistMember.playlist_id, func.count())
            .where(PlaylistMember.playlist_id.in_(playlist_ids))
            .group_by(PlaylistMember.playlist_id)
        ).all()
    }


def visible_clause(user: User) -> ColumnElement[bool]:
    """SQL condition: playlists ``user`` can open."""
    shared = exists().where(PlaylistMember.playlist_id == Playlist.id, PlaylistMember.user_id == user.id)
    return or_(
        Playlist.owner_id == user.id,
        Playlist.visibility == "authenticated",
        and_(Playlist.visibility == "shared", shared),
    )


def can_view(db: Session, playlist: Playlist, user: User) -> bool:
    return access(db, playlist, user) is not None


def get_visible(db: Session, playlist_id: uuid.UUID, user: User) -> Playlist:
    playlist = db.get(Playlist, playlist_id)
    if playlist is None or not can_view(db, playlist, user):
        raise NotFound("Playlist not found.")
    return playlist


def ensure_manual(playlist: Playlist) -> None:
    if playlist.kind == "smart":
        raise Forbidden(
            "Smart playlists are filled by their rules. Change the rules, or duplicate the playlist."
        )
    if playlist.kind == "source_managed":
        raise Forbidden("This playlist is managed by a synchronized source and cannot be edited directly.")
    if playlist.kind == "blend":
        raise Forbidden(KEPT_BY_BLEND)


def _ensure_shareable(playlist: Playlist) -> None:
    if playlist.kind == "blend":
        raise Forbidden(
            "This playlist is kept by a Blend, so only you can open it. Invite people to the Blend instead."
        )


def _check_version(playlist: Playlist, expected_version: int | None) -> None:
    if expected_version is not None and expected_version != playlist.version:
        raise Conflict(
            "This playlist was changed elsewhere. Reload it and try again.",
            details={"current_version": playlist.version},
        )


def _locked(db: Session, playlist_id: uuid.UUID) -> Playlist | None:
    """Load the playlist holding its row lock, so concurrent edits by collaborators apply one at a time."""
    db.execute(select(Playlist.id).where(Playlist.id == playlist_id).with_for_update())
    return db.get(Playlist, playlist_id, populate_existing=True)


def get_editable(
    db: Session, playlist_id: uuid.UUID, user: User, expected_version: int | None = None
) -> Playlist:
    """A playlist whose details the user may change (the owner, and not a source-managed playlist)."""
    playlist = get_visible(db, playlist_id, user)
    if playlist.owner_id != user.id:
        raise Forbidden("Only the owner can change this playlist.")
    if playlist.kind == "source_managed":
        raise Forbidden("This playlist is managed by a synchronized source and cannot be edited directly.")
    _check_version(playlist, expected_version)
    return playlist


def get_shareable(db: Session, playlist_id: uuid.UUID, user: User) -> Playlist:
    playlist = get_visible(db, playlist_id, user)
    if playlist.owner_id != user.id:
        raise Forbidden("Only the owner can change who this playlist is shared with.")
    _ensure_shareable(playlist)
    return playlist


def get_for_entries(
    db: Session, playlist_id: uuid.UUID, user: User, need: str, expected_version: int | None = None
) -> tuple[Playlist, Access]:
    """Lock a playlist for an entry change (``need`` = add | remove | reorder) and return the user's rights."""
    playlist = _locked(db, playlist_id)
    rights = access(db, playlist, user) if playlist is not None else None
    if playlist is None or rights is None:
        raise NotFound("Playlist not found.")
    allowed = {
        "add": rights.add,
        "remove": rights.remove_any or rights.remove_own,
        "reorder": rights.reorder,
    }[need]
    if not allowed:
        if rights.role == "owner":
            ensure_manual(playlist)
        if rights.role in ("viewer", "public"):
            raise Forbidden("Only the owner and collaborators can change this playlist.")
        ensure_manual(playlist)
        raise Forbidden("The owner hasn't allowed you to do that in this playlist.")
    _check_version(playlist, expected_version)
    return playlist, rights


def _recount(db: Session, playlist: Playlist) -> None:
    """Recompute denormalized counters, bump the version (optimistic concurrency) and refresh open views of the
    playlist (owner and members), without the ``playlist.updated`` hook (:func:`_touch` adds it)."""
    entry_count, duration = db.execute(
        select(func.count(PlaylistEntry.id), func.coalesce(func.sum(Track.duration_ms), 0))
        .select_from(PlaylistEntry)
        .outerjoin(Track, Track.id == PlaylistEntry.track_id)
        .where(PlaylistEntry.playlist_id == playlist.id)
    ).one()
    playlist.entry_count = int(entry_count)
    playlist.duration_ms = int(duration or 0)
    playlist.version += 1
    db.flush()
    from sonara.models import PlaylistMember
    from sonara.services import events

    members = list(
        db.scalars(select(PlaylistMember.user_id).where(PlaylistMember.playlist_id == playlist.id))
    )
    events.after_commit(db, [playlist.owner_id, *members], "playlist.updated",
                        {"playlist_id": str(playlist.id), "version": playlist.version,
                         "entry_count": playlist.entry_count})  # fmt: skip


def _revision(
    db: Session, playlist: Playlist, actor: User | None, summary: str, *, significant: bool = False
) -> None:
    """Keep the playlist's state before a change (Phase 40: Sonara Vault revisions)."""
    from sonara.services.vault import revisions_playlists

    revisions_playlists.capture_playlist(db, playlist, actor, summary, significant=significant)


def _touch(db: Session, playlist: Playlist) -> None:
    """Recompute denormalized counters and bump the version (optimistic concurrency)."""
    _recount(db, playlist)
    from sonara.services import hooks

    hooks.emit(db, "playlist.updated", {"playlist_id": str(playlist.id), "version": playlist.version,
                                        "entry_count": playlist.entry_count}, user_id=playlist.owner_id)  # fmt: skip


# --- playlists -----------------------------------------------------------------------------------------------


def _one_line(value: str) -> str:
    """Control characters (newlines, tabs, ...) become spaces: names end up in file formats such as M3U."""
    return "".join(" " if ord(ch) < 32 or ord(ch) == 127 else ch for ch in value)


def _validate_name(name: str) -> str:
    value = _one_line(name).strip()
    if not value or len(value) > 200:
        raise ValidationFailed({"name": ["must be 1-200 characters"]})
    return value


def _validate_visibility(visibility: str, user: User | None = None) -> str:
    if visibility not in ("private", "shared", "authenticated"):
        raise ValidationFailed({"visibility": ["must be 'private', 'shared' or 'authenticated'"]})
    if visibility != "private" and user is not None and user.kind == "demo":
        from sonara.services import demo

        demo.refuse(user, "public_sharing")
    return visibility


def _own_folder(db: Session, folder_id: uuid.UUID | None, user: User) -> PlaylistFolder | None:
    if folder_id is None:
        return None
    folder = db.get(PlaylistFolder, folder_id)
    if folder is None or folder.owner_id != user.id:
        raise ValidationFailed({"folder_id": ["folder not found"]})
    return folder


def folder_for(
    db: Session, user: User, *, folder_id: uuid.UUID | None = None, folder_name: str | None = None
) -> uuid.UUID | None:
    """The folder a new playlist goes into: one of the user's folders, or a top-level one found or made by name.

    A name matches an existing top-level folder regardless of case, so importing "November 2026 Playlist" and
    "December 2026 Playlist" into "2026 Playlist" one after the other fills one folder.
    """
    if folder_id is not None and folder_name:
        raise ValidationFailed({"folder_name": ["choose a folder or name a new one, not both"]})
    if folder_id is not None:
        _own_folder(db, folder_id, user)
        return folder_id
    name = (folder_name or "").strip()
    if not name:
        return None
    existing = db.scalar(
        select(PlaylistFolder.id)
        .where(
            PlaylistFolder.owner_id == user.id,
            PlaylistFolder.parent_id.is_(None),
            func.lower(PlaylistFolder.name) == name.lower(),
        )
        .order_by(PlaylistFolder.position, PlaylistFolder.id)
        .limit(1)
    )
    return existing if existing is not None else create_folder(db, user, name=name, parent_id=None).id


def _last_playlist_position(db: Session, user: User, folder_id: uuid.UUID | None) -> str | None:
    cond = Playlist.folder_id.is_(None) if folder_id is None else Playlist.folder_id == folder_id
    return db.scalar(select(func.max(Playlist.position)).where(Playlist.owner_id == user.id, cond))


def containing(db: Session, user: User, track_id: uuid.UUID, *, editable: bool = False) -> list[Playlist]:
    """Playlists the user can open that hold ``track_id`` (only those they can add to with ``editable``)."""
    holding = exists().where(PlaylistEntry.playlist_id == Playlist.id, PlaylistEntry.track_id == track_id)
    playlists = [p for p in list_playlists(db, user) if p.kind != "smart"]
    ids = set(db.scalars(select(Playlist.id).where(Playlist.id.in_([p.id for p in playlists]), holding)))
    found = [p for p in playlists if p.id in ids]
    if editable:
        rights = access_map(db, found, user)
        found = [p for p in found if rights.get(p.id) is not None and rights[p.id].add]
    return found


def list_playlists(db: Session, user: User) -> list[Playlist]:
    """The user's own playlists (in sidebar order), then playlists shared with them, then ones others made
    visible to everyone."""
    own = list(db.scalars(select(Playlist).where(Playlist.owner_id == user.id).order_by(Playlist.position)))
    member_of = exists().where(PlaylistMember.playlist_id == Playlist.id, PlaylistMember.user_id == user.id)
    shared = list(
        db.scalars(
            select(Playlist)
            .where(Playlist.owner_id != user.id, Playlist.visibility != "private", member_of)
            .order_by(func.lower(Playlist.name))
        )
    )
    others = list(
        db.scalars(
            select(Playlist)
            .where(Playlist.owner_id != user.id, Playlist.visibility == "authenticated", ~member_of)
            .order_by(func.lower(Playlist.name))
        )
    )
    return own + shared + others


def create_playlist(
    db: Session,
    user: User,
    *,
    name: str,
    description: str = "",
    folder_id: uuid.UUID | None = None,
    visibility: str = "private",
) -> Playlist:
    _own_folder(db, folder_id, user)
    playlist = Playlist(
        owner_id=user.id,
        name=_validate_name(name),
        description=description.strip()[:2000],
        folder_id=folder_id,
        visibility=_validate_visibility(visibility, user),
        position=key_between(_last_playlist_position(db, user, folder_id), None),
    )
    playlist.owner = user
    db.add(playlist)
    db.flush()
    record_activity(db, playlist, user, "created", {"name": playlist.name})
    from sonara.services import hooks

    hooks.emit(
        db, "playlist.created", {"playlist_id": str(playlist.id), "name": playlist.name}, user_id=user.id
    )
    return playlist


def update_playlist(
    db: Session,
    playlist: Playlist,
    user: User,
    *,
    fields: dict[str, object],
) -> Playlist:
    _revision(db, playlist, user, "Before its details changed")
    if "name" in fields:
        name = _validate_name(str(fields["name"]))
        if name != playlist.name:
            record_activity(db, playlist, user, "renamed", {"from": playlist.name, "to": name})
            playlist.name = name
    if "description" in fields:
        description = str(fields["description"] or "").strip()[:2000]
        if description != playlist.description:
            record_activity(db, playlist, user, "description_changed", {})
            playlist.description = description
    if "visibility" in fields:
        visibility = _validate_visibility(str(fields["visibility"]), user)
        if visibility != playlist.visibility:
            _ensure_shareable(playlist)
            record_activity(
                db, playlist, user, "visibility_changed", {"from": playlist.visibility, "to": visibility}
            )
            playlist.visibility = visibility
    if "folder_id" in fields:
        folder_id = fields["folder_id"]
        folder = _own_folder(db, folder_id if isinstance(folder_id, uuid.UUID) else None, user)
        playlist.folder_id = folder.id if folder else None
        playlist.position = key_between(_last_playlist_position(db, user, playlist.folder_id), None)
    playlist.version += 1
    db.flush()
    return playlist


def delete_playlist(db: Session, playlist: Playlist, *, actor: User | None = None) -> None:
    """Delete a playlist. Phase 40: it goes to its owner's recycle bin first (restorable until it expires)."""
    from sonara.services.vault import recycle

    recycle.bin_delete(db, "playlist", playlist, actor_id=actor.id if actor else None)
    if playlist.kind == "blend":  # Phase 42: they don't want the Blend to keep one anymore
        db.execute(
            update(BlendMember).where(BlendMember.playlist_id == playlist.id).values(keep_playlist=False)
        )
    db.delete(playlist)
    db.flush()


# --- entries -------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AddResult:
    added: int
    skipped_duplicates: int
    entry_ids: list[uuid.UUID]


def _resolve_track_ids(
    db: Session,
    user: User,
    *,
    track_ids: Sequence[uuid.UUID],
    album_id: uuid.UUID | None,
    artist_id: uuid.UUID | None,
    playlist_id: uuid.UUID | None,
) -> list[uuid.UUID]:
    ids: list[uuid.UUID] = []
    if track_ids:
        found = set(
            db.scalars(select(Track.id).where(in_values(Track.id, track_ids), Track.available.is_(True)))
        )
        missing = [str(t) for t in track_ids if t not in found]
        if missing:
            raise ValidationFailed(
                {"track_ids": [f"unknown or unavailable track(s): {', '.join(missing[:5])}"]}
            )
        ids.extend(track_ids)
    if album_id is not None:
        if db.get(Album, album_id) is None:
            raise ValidationFailed({"album_id": ["album not found"]})
        ids.extend(
            db.scalars(
                select(Track.id)
                .where(Track.album_id == album_id, Track.available.is_(True))
                .order_by(
                    func.coalesce(Track.disc_number, 1), func.coalesce(Track.track_number, 0), Track.title
                )
            )
        )
    if artist_id is not None:
        ids.extend(
            db.scalars(
                select(Track.id)
                .join(TrackArtist, TrackArtist.track_id == Track.id)
                .outerjoin(Album, Album.id == Track.album_id)
                .where(TrackArtist.artist_id == artist_id, Track.available.is_(True))
                .distinct()
                .order_by(Track.id)
            )
        )
    if playlist_id is not None:
        source = get_visible(db, playlist_id, user)
        ids.extend(
            t
            for t in db.scalars(
                select(PlaylistEntry.track_id)
                .join(Track, Track.id == PlaylistEntry.track_id)  # through Track, so restrictions apply
                .where(PlaylistEntry.playlist_id == source.id)
                .order_by(PlaylistEntry.position)
            )
            if t is not None
        )
    return ids


def _neighbors(
    db: Session, playlist: Playlist, *, before: uuid.UUID | None, after: uuid.UUID | None
) -> tuple[str | None, str | None]:
    """Order keys bracketing the insertion point (end of playlist by default)."""
    if before is not None and after is not None:
        raise BadRequest("Specify either before_entry_id or after_entry_id, not both.")

    def entry_position(entry_id: uuid.UUID) -> str:
        position = db.scalar(
            select(PlaylistEntry.position).where(
                PlaylistEntry.id == entry_id, PlaylistEntry.playlist_id == playlist.id
            )
        )
        if position is None:
            raise ValidationFailed({"position": ["reference entry is not in this playlist"]})
        return position

    # Entries being moved are parked on "~tmp" keys, which sort after every real key; ignore them.
    parked = PlaylistEntry.position.startswith(_PARKED)
    base = select(PlaylistEntry.position).where(PlaylistEntry.playlist_id == playlist.id, ~parked)
    if before is not None:
        high = entry_position(before)
        low = db.scalar(
            base.where(PlaylistEntry.position < high).order_by(PlaylistEntry.position.desc()).limit(1)
        )
        return low, high
    if after is not None:
        after_key = entry_position(after)
        upper = db.scalar(
            base.where(PlaylistEntry.position > after_key).order_by(PlaylistEntry.position).limit(1)
        )
        return after_key, upper
    return db.scalar(
        select(func.max(PlaylistEntry.position)).where(PlaylistEntry.playlist_id == playlist.id, ~parked)
    ), None


def add_tracks(
    db: Session,
    playlist: Playlist,
    user: User,
    *,
    track_ids: Sequence[uuid.UUID] = (),
    album_id: uuid.UUID | None = None,
    artist_id: uuid.UUID | None = None,
    from_playlist_id: uuid.UUID | None = None,
    before_entry_id: uuid.UUID | None = None,
    after_entry_id: uuid.UUID | None = None,
    skip_duplicates: bool = False,
    change_source: str | None = "native",
) -> AddResult:
    """``change_source``: what the person's preference changes say did it (Phase 43); None: the caller writes them."""
    ensure_manual(playlist)
    ids = _resolve_track_ids(
        db, user, track_ids=track_ids, album_id=album_id, artist_id=artist_id, playlist_id=from_playlist_id
    )
    if not ids:
        raise ValidationFailed({"track_ids": ["nothing to add"]})
    skipped = 0
    if skip_duplicates:
        existing = set(
            db.scalars(select(PlaylistEntry.track_id).where(PlaylistEntry.playlist_id == playlist.id))
        )
        unique: list[uuid.UUID] = []
        for track_id in ids:
            if track_id in existing:
                skipped += 1
                continue
            existing.add(track_id)
            unique.append(track_id)
        ids = unique
    if playlist.entry_count + len(ids) > MAX_ENTRIES:
        raise ValidationFailed({"track_ids": [f"a playlist can hold at most {MAX_ENTRIES} tracks"]})
    entry_ids: list[uuid.UUID] = []
    if ids:
        _revision(db, playlist, user, "Before tracks were added")
        low, high = _neighbors(db, playlist, before=before_entry_id, after=after_entry_id)
        positions = keys_after(low, len(ids), before=high)
        # Snapshots let a slot keep showing "Title — Artist" if the track later disappears.
        snapshots = {
            t.id: (t.title, ", ".join(a.name for a in t.display_artists)[:500])
            for t in db.scalars(
                select(Track).where(Track.id.in_(set(ids))).options(selectinload(Track.artist_links))
            ).unique()
        }
        for track_id, position in zip(ids, positions, strict=True):
            title, artists = snapshots.get(track_id, (None, None))
            entry = PlaylistEntry(
                playlist_id=playlist.id,
                track_id=track_id,
                position=position,
                added_by_id=user.id,
                title_snapshot=title,
                artist_snapshot=artists,
            )
            db.add(entry)
            db.flush()
            entry_ids.append(entry.id)
        _touch(db, playlist)
        if change_source is not None:
            log_changes(db, user, playlist.id, added=ids, source=change_source)
        sample = [{"title": snapshots[i][0], "artist": snapshots[i][1]} for i in ids[:5] if i in snapshots]
        record_activity(db, playlist, user, "tracks_added", {"count": len(ids), "tracks": sample}, merge=True)
        _tell_owner(db, playlist, user, "added", len(ids))
        from sonara.services import hooks

        for track_id, entry_id in zip(ids, entry_ids, strict=True):
            hooks.emit(db, "playlist.track_added", {"playlist_id": str(playlist.id), "track_id": str(track_id),
                                                    "entry_id": str(entry_id), "added_by_id": str(user.id)},
                       user_id=playlist.owner_id)  # fmt: skip
    return AddResult(len(ids), skipped, entry_ids)


def remove_entries(
    db: Session,
    playlist: Playlist,
    entry_ids: Sequence[uuid.UUID],
    *,
    actor: User | None = None,
    rights: Access | None = None,
    change_source: str | None = "native",
) -> int:
    """Remove entries. A collaborator without ``can_remove`` may only remove entries they added. ``change_source``:
    see :func:`add_tracks`."""
    ensure_manual(playlist)
    if not entry_ids:
        raise ValidationFailed({"entry_ids": ["at least one entry is required"]})
    rows = db.execute(
        select(PlaylistEntry.id, PlaylistEntry.added_by_id, PlaylistEntry.title_snapshot,
               PlaylistEntry.artist_snapshot, PlaylistEntry.track_id)
        .where(PlaylistEntry.playlist_id == playlist.id, in_values(PlaylistEntry.id, entry_ids))
    ).all()  # fmt: skip
    own_only = rights is not None and not rights.remove_any and actor is not None
    if own_only and any(r.added_by_id != actor.id for r in rows):  # type: ignore[union-attr]
        raise Forbidden("You can only remove tracks you added to this playlist.")
    if not rows:
        return 0
    _revision(db, playlist, actor, "Before tracks were removed")
    db.execute(delete(PlaylistEntry).where(PlaylistEntry.id.in_([r.id for r in rows])))
    _touch(db, playlist)
    if actor is not None:
        if change_source is not None:
            log_changes(db, actor, playlist.id, removed=[r.track_id for r in rows], source=change_source)
        sample = [{"title": r.title_snapshot, "artist": r.artist_snapshot} for r in rows[:5]]
        record_activity(
            db, playlist, actor, "tracks_removed", {"count": len(rows), "tracks": sample}, merge=True
        )
        _tell_owner(db, playlist, actor, "removed", len(rows))
    return len(rows)


def log_changes(db: Session, user: User, playlist_id: uuid.UUID, *, added: Sequence[uuid.UUID | None] = (),
                removed: Sequence[uuid.UUID | None] = (), source: str = "native") -> None:  # fmt: skip
    """The person put tracks into a playlist or took them out (Phase 43, ``preference_changes``)."""
    from sonara.services import preference_changes as changes

    changes.log_many(db, user.id, [*changes.tracks("playlist_removed", removed, playlist_id),
                                   *changes.tracks("playlist_added", added, playlist_id)], source=source)  # fmt: skip


def move_entries(
    db: Session,
    playlist: Playlist,
    entry_ids: Sequence[uuid.UUID],
    *,
    before_entry_id: uuid.UUID | None,
    after_entry_id: uuid.UUID | None,
    actor: User | None = None,
) -> None:
    """Move ``entry_ids`` (in the given order) to sit before/after a reference entry, or to the end."""
    ensure_manual(playlist)
    if not entry_ids or len(set(entry_ids)) != len(entry_ids):
        raise ValidationFailed({"entry_ids": ["provide distinct entries to move"]})
    if before_entry_id in entry_ids or after_entry_id in entry_ids:
        raise ValidationFailed({"entry_ids": ["the reference entry cannot be one of the moved entries"]})
    entries = {
        e.id: e
        for e in db.scalars(
            select(PlaylistEntry).where(
                PlaylistEntry.playlist_id == playlist.id, in_values(PlaylistEntry.id, entry_ids)
            )
        )
    }
    if len(entries) != len(entry_ids):
        raise ValidationFailed({"entry_ids": ["one or more entries are not in this playlist"]})
    _revision(db, playlist, actor, "Before tracks were reordered")
    # Park moved entries on temporary keys outside the normal range so neighbor lookup ignores them.
    for index, entry_id in enumerate(entry_ids):
        entries[entry_id].position = f"{_PARKED}{index:06d}"
    db.flush()
    low, high = _neighbors(db, playlist, before=before_entry_id, after=after_entry_id)
    for entry_id, position in zip(entry_ids, keys_after(low, len(entry_ids), before=high), strict=True):
        entries[entry_id].position = position
    _touch(db, playlist)
    if actor is not None:
        record_activity(db, playlist, actor, "reordered", {"count": len(entry_ids)}, merge=True)


ENTRY_SORTS = ("position", "title", "artist", "album", "duration", "added")


def list_entries(
    db: Session,
    playlist: Playlist,
    *,
    limit: int,
    cursor: str | None,
    sort: str = "position",
    descending: bool = False,
    q: str | None = None,
    genre_id: uuid.UUID | None = None,
    available_only: bool = False,
) -> tuple[list[PlaylistEntry], str | None]:
    stmt = (
        select(PlaylistEntry)
        .where(PlaylistEntry.playlist_id == playlist.id)
        .options(selectinload(PlaylistEntry.track).selectinload(Track.artist_links))
    )
    if q or genre_id is not None or available_only:
        stmt = stmt.outerjoin(Track, Track.id == PlaylistEntry.track_id)
    if (
        available_only
    ):  # leave out slots whose track isn't in the library (yet): not downloaded, removed, missing
        stmt = stmt.where(PlaylistEntry.track_id.is_not(None), Track.available.is_(True))
    if q:
        from sonara.services.library.text import search_key

        needle = f"%{search_key(q)}%"
        stmt = stmt.where(or_(Track.search_text.like(needle), PlaylistEntry.title_snapshot.ilike(f"%{q}%")))
    if genre_id is not None:
        from sonara.services.metadata.genres import effective_genre_filter

        stmt = stmt.where(effective_genre_filter(db, genre_id))
    if sort == "position":
        stmt = stmt.order_by(PlaylistEntry.position.desc() if descending else PlaylistEntry.position)
        if cursor:
            (last,) = decode_cursor(cursor, 1)
            stmt = stmt.where(
                PlaylistEntry.position < str(last) if descending else PlaylistEntry.position > str(last)
            )
        rows = list(db.scalars(stmt.limit(limit + 1)).unique())
        next_cursor = encode_cursor([rows[limit - 1].position]) if len(rows) > limit else None
        return rows[:limit], next_cursor
    if sort not in ENTRY_SORTS:
        raise BadRequest(f"sort must be one of {', '.join(ENTRY_SORTS)}")
    # Other orders are sorted by the database and paged by offset (a playlist holds at most 10 000 entries).
    if not (q or genre_id is not None or available_only):
        stmt = stmt.outerjoin(Track, Track.id == PlaylistEntry.track_id)
    keys: list[Any]
    match sort:
        case "title":
            keys = [Track.title_normalized]
        case "artist":
            first_artist = (
                select(Artist.sort_name)
                .join(TrackArtist, TrackArtist.artist_id == Artist.id)
                .where(TrackArtist.track_id == Track.id, TrackArtist.role == "primary")
                .order_by(TrackArtist.position)
                .limit(1)
                .correlate(Track)
                .scalar_subquery()
            )
            keys = [first_artist, Track.title_normalized]
        case "album":
            album_title = (
                select(Album.title_normalized)
                .where(Album.id == Track.album_id)
                .correlate(Track)
                .scalar_subquery()
            )
            keys = [album_title, func.coalesce(Track.disc_number, 1), func.coalesce(Track.track_number, 0)]
        case "duration":
            keys = [Track.duration_ms]
        case _:
            keys = [PlaylistEntry.added_at]
    order = [Track.id.is_(None)]  # slots whose track is gone come last either way
    order += [k.desc().nulls_last() if descending else k.asc().nulls_last() for k in keys]
    offset = 0
    if cursor:
        (value,) = decode_cursor(cursor, 1)
        try:
            offset = max(0, int(str(value)))
        except ValueError as exc:
            raise BadRequest("Invalid cursor.") from exc
    rows = list(
        db.scalars(stmt.order_by(*order, PlaylistEntry.position).offset(offset).limit(limit + 1)).unique()
    )
    next_cursor = encode_cursor([offset + limit]) if len(rows) > limit else None
    return rows[:limit], next_cursor


def cover_artwork_ids(db: Session, playlist_ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, list[uuid.UUID]]:
    """Up to four distinct album artworks per playlist, for a generated mosaic cover."""
    rows = db.execute(
        select(PlaylistEntry.playlist_id, Album.artwork_id, func.min(PlaylistEntry.position).label("pos"))
        .join(Track, Track.id == PlaylistEntry.track_id)
        .join(Album, Album.id == Track.album_id)
        .where(PlaylistEntry.playlist_id.in_(playlist_ids), Album.artwork_id.isnot(None))
        .group_by(PlaylistEntry.playlist_id, Album.artwork_id)
        .order_by(PlaylistEntry.playlist_id, "pos")
    ).all()
    covers: dict[uuid.UUID, list[uuid.UUID]] = {}
    for playlist_id, artwork_id, _pos in rows:
        bucket = covers.setdefault(playlist_id, [])
        if len(bucket) < 4 and artwork_id is not None:
            bucket.append(artwork_id)
    return covers


def duplicate_playlist(db: Session, playlist: Playlist, user: User, *, name: str | None = None) -> Playlist:
    copy = create_playlist(
        db,
        user,
        name=name or f"{playlist.name} (copy)"[:200],
        description=playlist.description,
        folder_id=playlist.folder_id if playlist.owner_id == user.id else None,
    )
    for entry in db.scalars(
        select(PlaylistEntry).where(PlaylistEntry.playlist_id == playlist.id).order_by(PlaylistEntry.position)
    ):
        if entry.track_id is not None and entry.track is None:
            continue  # hidden from this user by content restrictions
        db.add(
            PlaylistEntry(
                playlist_id=copy.id,
                track_id=entry.track_id,
                position=entry.position,
                added_by_id=user.id,
                title_snapshot=entry.title_snapshot,
                artist_snapshot=entry.artist_snapshot,
            )
        )
    db.flush()
    _touch(db, copy)
    record_activity(db, copy, user, "duplicated", {"from": playlist.name})
    return copy


# --- covers and merging --------------------------------------------------------------------------------------


def set_cover(db: Session, playlist: Playlist, user: User, data: bytes) -> Playlist:
    """Use an uploaded image as the cover instead of the generated mosaic."""
    from sonara.services.library import artwork as artwork_service

    try:
        art = artwork_service.store_image(db, data, source="user")
    except artwork_service.InvalidImage as exc:
        raise ValidationFailed({"file": [str(exc)]}) from exc
    # Sonara Blend drew it: it may show people's initials, and goes when they leave
    if art.source == "generated":
        raise Conflict("This picture is a Blend's cover. Upload a different one.")
    _revision(db, playlist, user, "Before its cover changed")
    playlist.artwork_id = art.id
    playlist.version += 1
    db.flush()
    record_activity(db, playlist, user, "cover_changed", {})
    return playlist


def reset_cover(db: Session, playlist: Playlist, user: User) -> Playlist:
    if playlist.artwork_id is not None:
        _revision(db, playlist, user, "Before its cover changed")
        playlist.artwork_id = None
        playlist.version += 1
        db.flush()
        record_activity(db, playlist, user, "cover_removed", {})
    return playlist


MAX_MERGE_SOURCES = 20


@dataclass(frozen=True, slots=True)
class MergeResult:
    added: int
    skipped_duplicates: int
    deleted: list[uuid.UUID]


def merge(
    db: Session,
    target: Playlist,
    user: User,
    source_ids: Sequence[uuid.UUID],
    *,
    skip_duplicates: bool = False,
    delete_sources: bool = False,
) -> MergeResult:
    """Append the entries of other playlists (in order, unavailable slots included) to ``target``.

    With ``delete_sources``, sources the user owns and may delete are removed afterwards; nothing else is.
    """
    ensure_manual(target)
    if not source_ids or len(source_ids) > MAX_MERGE_SOURCES or len(set(source_ids)) != len(source_ids):
        raise ValidationFailed({"playlist_ids": [f"give 1-{MAX_MERGE_SOURCES} different playlists"]})
    if target.id in source_ids:
        raise ValidationFailed({"playlist_ids": ["a playlist can't be merged into itself"]})
    sources = [get_visible(db, source_id, user) for source_id in source_ids]
    if delete_sources:
        for source in sources:
            if source.owner_id != user.id or source.kind in ("source_managed", "blend"):
                raise ValidationFailed(
                    {"delete_sources": [f"“{source.name}” isn't yours to delete; merge without deleting"]}
                )
    rows: list[Any] = []
    for source in sources:
        rows.extend(
            db.execute(
                select(PlaylistEntry.track_id, PlaylistEntry.title_snapshot, PlaylistEntry.artist_snapshot)
                .outerjoin(Track, Track.id == PlaylistEntry.track_id)
                # Slots without a track, or with one this user may see (restrictions apply through Track).
                .where(
                    PlaylistEntry.playlist_id == source.id,
                    (PlaylistEntry.track_id.is_(None)) | Track.id.isnot(None),
                )
                .order_by(PlaylistEntry.position)
            ).all()
        )
    skipped = 0
    if skip_duplicates:
        seen = {
            t
            for t in db.scalars(select(PlaylistEntry.track_id).where(PlaylistEntry.playlist_id == target.id))
            if t
        }
        kept = []
        for row in rows:
            if row.track_id is not None and row.track_id in seen:
                skipped += 1
                continue
            if row.track_id is not None:
                seen.add(row.track_id)
            kept.append(row)
        rows = kept
    if target.entry_count + len(rows) > MAX_ENTRIES:
        raise ValidationFailed({"playlist_ids": [f"a playlist can hold at most {MAX_ENTRIES} tracks"]})
    if rows:
        _revision(db, target, user, "Before playlists were merged into it", significant=True)
        low, _ = _neighbors(db, target, before=None, after=None)
        for row, position in zip(rows, keys_after(low, len(rows)), strict=True):
            db.add(PlaylistEntry(playlist_id=target.id, track_id=row.track_id, position=position, added_by_id=user.id,
                                 title_snapshot=row.title_snapshot, artist_snapshot=row.artist_snapshot))  # fmt: skip
        db.flush()
        _touch(db, target)
        log_changes(db, user, target.id, added=[row.track_id for row in rows])
    record_activity(db, target, user, "merged", {"from": [s.name for s in sources], "count": len(rows)})
    if rows:
        _tell_owner(db, target, user, "added", len(rows))
    deleted = []
    if delete_sources:
        for source in sources:
            deleted.append(source.id)
            delete_playlist(db, source, actor=user)
    return MergeResult(len(rows), skipped, deleted)


# --- sharing ---------------------------------------------------------------------------------------------------


def find_people(db: Session, user: User, q: str, *, limit: int = 20) -> list[User]:
    """Active users other than user whose username or display name contains q. Demo guests find nobody (and
    are never found: only people are listed)."""
    if user.kind == "demo":
        return []
    stmt = select(User).where(User.id != user.id, User.is_active.is_(True), User.kind == "person")
    needle = q.strip().lower()
    if needle:
        escaped = needle.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped}%"
        stmt = stmt.where(
            or_(
                func.lower(User.username).like(pattern, escape="\\"),
                func.lower(User.display_name).like(pattern, escape="\\"),
            )
        )
    return list(db.scalars(stmt.order_by(func.lower(User.display_name)).limit(limit)))


def members(db: Session, playlist: Playlist) -> list[PlaylistMember]:
    return list(
        db.scalars(
            select(PlaylistMember)
            .where(PlaylistMember.playlist_id == playlist.id)
            .order_by(PlaylistMember.role.desc(), PlaylistMember.created_at)
        )
    )


def _member_details(member: PlaylistMember) -> dict[str, object]:
    return {
        "user": {"id": str(member.user_id), "name": member.user.display_name},
        "role": member.role,
        "can_remove": member.can_remove,
        "can_reorder": member.can_reorder,
    }


def set_member(
    db: Session,
    playlist: Playlist,
    owner: User,
    user_id: uuid.UUID,
    *,
    role: str,
    can_remove: bool = False,
    can_reorder: bool = False,
) -> PlaylistMember:
    """Share ``playlist`` with a user, or change what they can do. A private playlist becomes ``shared``."""
    _ensure_shareable(playlist)
    if role not in ("viewer", "collaborator"):
        raise ValidationFailed({"role": ["must be 'viewer' or 'collaborator'"]})
    if user_id == playlist.owner_id:
        raise ValidationFailed({"user_id": ["the owner already has full access"]})
    target = db.get(User, user_id)
    if (
        target is None or not target.is_active or target.kind != "person"
    ):  # never module accounts or demo guests
        raise ValidationFailed({"user_id": ["user not found"]})
    if role == "collaborator":
        if playlist.kind not in MANUAL_KINDS:
            raise ValidationFailed(
                {"role": ["this playlist is filled automatically, so it can only be shared to view"]}
            )
        if not target.has_permission("playlists.create"):
            raise ValidationFailed({"role": [f"{target.display_name} isn't allowed to edit playlists"]})
    else:
        can_remove = can_reorder = False
    member = _member(db, playlist.id, user_id)
    previous = member.role if member else None
    changed = member is None or (member.role, member.can_remove, member.can_reorder) != (
        role,
        can_remove,
        can_reorder,
    )
    if changed:
        _revision(db, playlist, owner, "Before its sharing changed")
    if member is None:
        member = PlaylistMember(playlist_id=playlist.id, user_id=user_id, added_by_id=owner.id)
        member.user = target
        db.add(member)
    member.role, member.can_remove, member.can_reorder = role, can_remove, can_reorder
    if playlist.visibility == "private":
        record_activity(db, playlist, owner, "visibility_changed", {"from": "private", "to": "shared"})
        playlist.visibility = "shared"
    db.flush()
    _sync_collaborative(db, playlist)
    if changed:
        record_activity(db, playlist, owner, "member_added" if previous is None else "member_updated",
                        _member_details(member))  # fmt: skip
        if previous != role and (previous is None or role == "collaborator"):
            from sonara.services import notifications

            verb = "invited you to collaborate on" if role == "collaborator" else "shared"
            title = f"{owner.display_name} {verb} \u201c{playlist.name}\u201d"
            if role == "viewer":
                title += " with you"
            notifications.notify(
                db, user_id, "playlists", title, data={"playlist_id": str(playlist.id), "role": role}
            )
    return member


def remove_member(db: Session, playlist: Playlist, actor: User, user_id: uuid.UUID) -> None:
    """The owner removes someone, or a member leaves."""
    if actor.id not in (playlist.owner_id, user_id):
        raise Forbidden("Only the owner can change who this playlist is shared with.")
    member = _member(db, playlist.id, user_id)
    if member is None:
        raise NotFound("That person isn't a member of this playlist.")
    details = _member_details(member)
    _revision(db, playlist, actor, "Before its sharing changed")
    db.delete(member)
    db.flush()
    _sync_collaborative(db, playlist)
    record_activity(db, playlist, actor, "member_left" if actor.id == user_id else "member_removed", details)


def _sync_collaborative(db: Session, playlist: Playlist) -> None:
    playlist.collaborative = bool(
        db.scalar(
            select(func.count())
            .select_from(PlaylistMember)
            .where(PlaylistMember.playlist_id == playlist.id, PlaylistMember.role == "collaborator")
        )
    )
    db.flush()


def _tell_owner(db: Session, playlist: Playlist, actor: User, verb: str, count: int) -> None:
    """Let the owner know when a collaborator changes their playlist (merged while unread)."""
    if actor.id == playlist.owner_id or count <= 0:
        return
    from sonara.services import notifications

    key = f"playlist:{playlist.id}:{actor.id}:{verb}"
    previous = db.scalar(
        select(Notification).where(
            Notification.user_id == playlist.owner_id,
            Notification.group_key == key,
            Notification.read_at.is_(None),
        )
    )
    total = count + (int(previous.data.get("tracks", 0)) if previous is not None else 0)
    noun = "track" if total == 1 else "tracks"
    preposition = "to" if verb == "added" else "from"
    notifications.notify(
        db, playlist.owner_id, "playlists",
        f"{actor.display_name} {verb} {total} {noun} {preposition} \u201c{playlist.name}\u201d",
        data={"playlist_id": str(playlist.id), "actor_id": str(actor.id), "tracks": total}, group_key=key,
    )  # fmt: skip


# --- activity --------------------------------------------------------------------------------------------------

MERGE_WINDOW = timedelta(minutes=10)
ACTIVITY_SAMPLE = 5


def record_activity(
    db: Session,
    playlist: Playlist,
    actor: User | None,
    action: str,
    details: dict[str, object],
    *,
    merge: bool = False,
) -> None:
    """Append to the playlist's history. With ``merge``, a repeat of the same change by the same person within
    ten minutes updates the previous row (counts add up, a few track names are kept)."""
    now = utcnow()
    if merge and actor is not None:
        last = db.scalar(
            select(PlaylistActivity)
            .where(PlaylistActivity.playlist_id == playlist.id)
            .order_by(PlaylistActivity.updated_at.desc(), PlaylistActivity.id.desc())
            .limit(1)
        )
        if (last is not None and last.actor_id == actor.id and last.action == action
                and last.updated_at >= now - MERGE_WINDOW):  # fmt: skip
            merged = dict(last.details)
            merged["count"] = int(merged.get("count", 0)) + int(details.get("count", 0))  # type: ignore[call-overload]
            tracks = list(merged.get("tracks", []))
            tracks.extend(details.get("tracks", []))  # type: ignore[arg-type]
            if tracks:
                merged["tracks"] = tracks[:ACTIVITY_SAMPLE]
            last.details = merged
            last.updated_at = now
            db.flush()
            return
    db.add(PlaylistActivity(playlist_id=playlist.id, actor_id=actor.id if actor else None, action=action,
                            details=details, created_at=now, updated_at=now))  # fmt: skip
    db.flush()


def activity(
    db: Session, playlist: Playlist, *, limit: int, cursor: str | None
) -> tuple[list[PlaylistActivity], str | None]:
    stmt = select(PlaylistActivity).where(PlaylistActivity.playlist_id == playlist.id)
    if cursor:
        stamp, last_id = decode_cursor(cursor, 2)
        try:
            when, last = datetime.fromisoformat(str(stamp)), uuid.UUID(str(last_id))
        except ValueError as exc:
            raise BadRequest("Invalid cursor.") from exc
        stmt = stmt.where(
            or_(PlaylistActivity.updated_at < when,
                and_(PlaylistActivity.updated_at == when, PlaylistActivity.id < last))
        )  # fmt: skip
    rows = list(
        db.scalars(
            stmt.order_by(PlaylistActivity.updated_at.desc(), PlaylistActivity.id.desc()).limit(limit + 1)
        )
    )
    next_cursor = None
    if len(rows) > limit:
        next_cursor = encode_cursor([rows[limit - 1].updated_at.isoformat(), str(rows[limit - 1].id)])
    return rows[:limit], next_cursor


ACTIVITY_KEEP = 1000


def trim_activity(db: Session) -> int:
    """Keep the newest 1000 history entries of each playlist."""
    ranked = select(
        PlaylistActivity.id,
        func.row_number()
        .over(
            partition_by=PlaylistActivity.playlist_id,
            order_by=(PlaylistActivity.updated_at.desc(), PlaylistActivity.id.desc()),
        )
        .label("rank"),
    ).subquery()
    result = db.execute(
        delete(PlaylistActivity).where(
            PlaylistActivity.id.in_(select(ranked.c.id).where(ranked.c.rank > ACTIVITY_KEEP))
        )
    )
    return int(getattr(result, "rowcount", 0) or 0)


def users_by_id(db: Session, ids: Sequence[uuid.UUID | None]) -> dict[uuid.UUID, User]:
    wanted = {i for i in ids if i is not None}
    if not wanted:
        return {}
    return {u.id: u for u in db.scalars(select(User).where(User.id.in_(wanted)))}


# --- export ----------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ExportFile:
    content: str
    media_type: str
    filename: str


def export_playlist(db: Session, playlist: Playlist, fmt: str, *, paths: str = "absolute") -> ExportFile:
    if fmt not in EXPORT_FORMATS:
        raise BadRequest(f"format must be one of {', '.join(EXPORT_FORMATS)}")
    entries, _ = list_entries(db, playlist, limit=MAX_ENTRIES, cursor=None)
    from sonara.services import restrictions

    if restrictions.current(db) is not None:  # a hidden track doesn't load; leave its slot out entirely
        entries = [e for e in entries if e.track_id is None or e.track is not None]
    safe_name = (
        "".join(ch if ch.isalnum() or ch in " -_" else "_" for ch in playlist.name).strip() or "playlist"
    )
    from sonara.services.migrate import exports as migrate_exports

    rows = []
    in_library: list[bool] = []
    for entry in entries:
        track = entry.track
        artists = ", ".join(a.name for a in track.display_artists) if track else (entry.artist_snapshot or "")
        audio = (
            db.get(AudioFile, track.primary_audio_file_id) if track and track.primary_audio_file_id else None
        )
        location = None
        if audio is not None:
            if paths == "url":
                location = f"/api/v1/tracks/{track.id}/stream" if track else None
            else:
                # Sonara Migration's export rules (Phase 38): only a file that's present; a file in a remote
                # library (Phase 31) exports its storage key (storage://<location id>/<key>), which an M3U import
                # into this server matches again
                mode = "relative" if paths == "relative" else "absolute"
                location = migrate_exports._location(audio, {"paths": mode})
        rows.append(
            {
                "title": track.title if track else entry.title_snapshot,
                "artists": artists,
                "album": track.album.title if track and track.album else None,
                "duration_ms": track.duration_ms if track else None,
                "isrc": track.isrc if track else None,
                "musicbrainz_recording_id": str(track.musicbrainz_recording_id)
                if track and track.musicbrainz_recording_id
                else None,
                "added_at": entry.added_at.isoformat(),
                "location": location,
            }
        )
        in_library.append(track is not None)
    if fmt == "json":
        body = json.dumps(
            {"name": playlist.name, "description": playlist.description, "tracks": rows},
            ensure_ascii=False,
            indent=2,
        )
        return ExportFile(body, "application/json", f"{safe_name}.json")
    if fmt == "csv":
        buffer = io.StringIO()
        writer = csv.DictWriter(buffer, fieldnames=list(rows[0].keys()) if rows else ["title"])
        writer.writeheader()
        for row in rows:
            # Neutralize spreadsheet formula injection.
            writer.writerow(
                {k: (f"'{v}" if isinstance(v, str) and v[:1] in "=+-@\t\r" else v) for k, v in row.items()}
            )
        return ExportFile(buffer.getvalue(), "text/csv", f"{safe_name}.csv")
    # an entry without a file becomes a "# Missing:" comment line, never dropped (MD41)
    body = f"#EXTM3U\n#PLAYLIST:{_one_line(playlist.name)}\n"
    for row, known in zip(rows, in_library, strict=True):
        duration_ms = row["duration_ms"]
        body += migrate_exports.m3u8_entry(
            str(row["artists"] or ""), str(row["title"] or "Unknown recording"),
            duration_ms if isinstance(duration_ms, int) else None,
            str(row["location"]) if row["location"] else None, in_library=known,
        )  # fmt: skip
    return ExportFile(body, "audio/x-mpegurl", f"{safe_name}.m3u8")


# --- folders ---------------------------------------------------------------------------------------------------


def list_folders(db: Session, user: User) -> list[PlaylistFolder]:
    return list(
        db.scalars(
            select(PlaylistFolder).where(PlaylistFolder.owner_id == user.id).order_by(PlaylistFolder.position)
        )
    )


def create_folder(db: Session, user: User, *, name: str, parent_id: uuid.UUID | None) -> PlaylistFolder:
    parent = _own_folder(db, parent_id, user)
    depth = (parent.depth + 1) if parent else 0
    if depth >= MAX_FOLDER_DEPTH:
        raise ValidationFailed(
            {"parent_id": [f"folders can be nested at most {MAX_FOLDER_DEPTH} levels deep"]}
        )
    value = name.strip()
    if not value or len(value) > 100:
        raise ValidationFailed({"name": ["must be 1-100 characters"]})
    cond = PlaylistFolder.parent_id.is_(None) if parent_id is None else PlaylistFolder.parent_id == parent_id
    last = db.scalar(
        select(func.max(PlaylistFolder.position)).where(PlaylistFolder.owner_id == user.id, cond)
    )
    folder = PlaylistFolder(
        owner_id=user.id, parent_id=parent_id, name=value, depth=depth, position=key_between(last, None)
    )
    db.add(folder)
    db.flush()
    return folder


def rename_folder(db: Session, user: User, folder_id: uuid.UUID, name: str) -> PlaylistFolder:
    folder = _own_folder(db, folder_id, user)
    assert folder is not None
    value = name.strip()
    if not value or len(value) > 100:
        raise ValidationFailed({"name": ["must be 1-100 characters"]})
    from sonara.services.vault import revisions_playlists

    revisions_playlists.capture_folder(db, folder, user, "Before it was renamed")
    folder.name = value
    db.flush()
    return folder


def delete_folder(db: Session, user: User, folder_id: uuid.UUID) -> None:
    """Delete a folder (and sub-folders). Playlists inside move to the top level; none are deleted."""
    from sonara.services.vault import recycle

    folder = _own_folder(db, folder_id, user)
    assert folder is not None
    recycle.bin_delete(db, "playlist_folder", folder, actor_id=user.id)  # Phase 40, before playlists move out
    descendant_ids = [folder.id]
    frontier = [folder.id]
    while frontier:
        children = list(db.scalars(select(PlaylistFolder.id).where(PlaylistFolder.parent_id.in_(frontier))))
        descendant_ids.extend(children)
        frontier = children
    db.execute(update(Playlist).where(Playlist.folder_id.in_(descendant_ids)).values(folder_id=None))
    db.delete(folder)
    db.flush()


# --- bulk paths (Phase 38, Sonara Migration) ------------------------------------------------------------------------
#
# What migrations write playlists with: whole playlists and thousands of entries at once, in order with intentional
# duplicates, without per-entry hooks or activity (one count refresh per playlist), and slots that wait for a recording
# the library doesn't have yet (snapshot + external recording: references.reconcile fills them later).


@dataclass(slots=True)
class BulkEntry:
    """One entry to write in bulk: a library track, or an empty slot with a snapshot of what it was and the external
    recording it waits for."""

    track_id: uuid.UUID | None
    title: str | None = None
    artist: str | None = None
    external_recording_id: uuid.UUID | None = None
    added_at: datetime | None = None


def import_name(name: str | None, fallback: str = "Imported playlist") -> str:
    """A source's playlist name made valid here (one line, 1-200 characters)."""
    value = _one_line(name or "").strip()[:200].strip()
    return value or fallback


def bulk_create(db: Session, owner: User, *, name: str, description: str = "", folder_id: uuid.UUID | None = None,
                visibility: str = "private", kind: str = "imported", created_at: datetime | None = None) -> Playlist:  # fmt: skip
    """A playlist for an import: :func:`create_playlist` (activity and the ``playlist.created`` hook, which a migration
    holds back) with the import's kind and the source's creation date."""
    if kind not in MANUAL_KINDS:
        raise ValueError(f"imports create manual playlists, not {kind!r}")
    playlist = create_playlist(db, owner, name=import_name(name), description=_one_line_keep_breaks(description),
                               folder_id=folder_id, visibility=visibility)  # fmt: skip
    playlist.kind = kind
    if created_at is not None and created_at <= utcnow():
        playlist.created_at = created_at
    db.flush()
    return playlist


def _one_line_keep_breaks(value: str | None) -> str:
    """A description: control characters except line breaks removed, at most 2,000 characters."""
    text = "".join(ch for ch in (value or "") if ch in "\n" or (ord(ch) >= 32 and ord(ch) != 127))
    return text.strip()[:2000]


def room_left(db: Session, playlist: Playlist) -> int:
    """How many entries a playlist can still take (:data:`MAX_ENTRIES`)."""
    count = (
        db.scalar(select(func.count(PlaylistEntry.id)).where(PlaylistEntry.playlist_id == playlist.id)) or 0
    )
    return max(0, MAX_ENTRIES - int(count))


def bulk_add_entries(db: Session, playlist: Playlist, entries: Sequence[BulkEntry], *, added_by_id: uuid.UUID | None,
                     change_source: str | None = None) -> list[uuid.UUID]:  # fmt: skip
    """Append entries in their order (duplicates kept) in bulk statements. No hooks, activity or counters: call
    :func:`_recount` once afterwards. The caller keeps within :func:`room_left`. Returns the new entries' ids.
    ``change_source``: these are tracks the person put into a playlist, not a copy of a list Sonara made, and their
    preference changes say so (Phase 43), dated as the entries are."""
    if not entries:
        return []
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    from sonara.core.ids import uuid7

    last = db.scalar(select(func.max(PlaylistEntry.position)).where(PlaylistEntry.playlist_id == playlist.id))
    keys = keys_after(last, len(entries))
    now = utcnow()
    ids = [uuid7() for _ in entries]
    rows = [{"id": entry_id, "playlist_id": playlist.id, "track_id": e.track_id, "position": key,
             "added_by_id": added_by_id, "added_at": e.added_at if e.added_at is not None and e.added_at <= now else now,
             "title_snapshot": (e.title or None) and e.title[:500], "artist_snapshot": (e.artist or None) and e.artist[:500],
             "external_recording_id": e.external_recording_id}
            for entry_id, key, e in zip(ids, keys, entries, strict=True)]  # fmt: skip
    for start in range(0, len(rows), 1000):
        db.execute(pg_insert(PlaylistEntry).values(rows[start : start + 1000]))
    db.flush()
    if change_source is not None:
        from sonara.services import preference_changes as changes

        changes.log_many(db, added_by_id, [
            changes.Change("playlist_added", "track", e.track_id, playlist_id=playlist.id,
                           occurred_at=e.added_at if e.added_at is not None and e.added_at <= now else now,
                           date_known=e.added_at is not None and e.added_at <= now)
            for e in entries if e.track_id is not None], source=change_source)  # fmt: skip
    return ids


ENTRY_FIELDS = ("id", "track_id", "position", "added_by_id", "added_at", "title_snapshot", "artist_snapshot",
                "external_recording_id")  # fmt: skip


def entry_rows(db: Session, playlist_id: uuid.UUID) -> list[dict[str, Any]]:
    """A playlist's entries as plain values in order (what a replacement journals, to restore them)."""
    columns = [getattr(PlaylistEntry, name) for name in ENTRY_FIELDS]
    rows = db.execute(
        select(*columns).where(PlaylistEntry.playlist_id == playlist_id).order_by(PlaylistEntry.position)
    )
    return [dict(zip(ENTRY_FIELDS, row, strict=True)) for row in rows]


def restore_entries(db: Session, playlist: Playlist, rows: Sequence[dict[str, Any]]) -> None:
    """Put back entries saved by :func:`entry_rows` (their ids and positions), replacing what the playlist holds."""
    from sqlalchemy.dialects.postgresql import insert as pg_insert

    db.execute(delete(PlaylistEntry).where(PlaylistEntry.playlist_id == playlist.id))
    values = []
    for row in rows:
        values.append({"id": uuid.UUID(str(row["id"])), "playlist_id": playlist.id,
                       "track_id": uuid.UUID(str(row["track_id"])) if row.get("track_id") else None,
                       "position": str(row["position"]),
                       "added_by_id": uuid.UUID(str(row["added_by_id"])) if row.get("added_by_id") else None,
                       "added_at": datetime.fromisoformat(row["added_at"]) if isinstance(row.get("added_at"), str)
                       else row.get("added_at") or utcnow(),
                       "title_snapshot": row.get("title_snapshot"), "artist_snapshot": row.get("artist_snapshot"),
                       "external_recording_id": uuid.UUID(str(row["external_recording_id"]))
                       if row.get("external_recording_id") else None})  # fmt: skip
    if values:
        existing = set(db.scalars(select(Track.id).where(in_values(Track.id, [v["track_id"] for v in values
                                                                             if v["track_id"]]))))  # fmt: skip
        # a track deleted since keeps its slot (the snapshot), as a deletion would leave it
        for value in values:
            if value["track_id"] is not None and value["track_id"] not in existing:
                value["track_id"] = None
        for start in range(0, len(values), 1000):
            db.execute(pg_insert(PlaylistEntry).values(values[start : start + 1000]))
    db.flush()


def bulk_folder(db: Session, owner: User, names: Sequence[str], *,
                cache: dict[tuple[uuid.UUID | None, str], uuid.UUID] | None = None
                ) -> tuple[uuid.UUID | None, list[uuid.UUID], bool]:  # fmt: skip
    """The folder for a source's folder path (found by name under its parent regardless of case, else created):
    ``(folder id, ids of folders created, flattened)``. Folders nest :data:`MAX_FOLDER_DEPTH` levels deep: deeper
    levels are joined into the deepest one's name ("A / B"), and ``flattened`` says so."""
    cleaned = [n for n in (_one_line(str(x)).strip()[:100].strip() for x in names) if n]
    flattened = len(cleaned) > MAX_FOLDER_DEPTH
    if flattened:
        cleaned = [
            *cleaned[: MAX_FOLDER_DEPTH - 1],
            " / ".join(cleaned[MAX_FOLDER_DEPTH - 1 :])[:100].strip(),
        ]
    memo = cache if cache is not None else {}
    parent: uuid.UUID | None = None
    created: list[uuid.UUID] = []
    for name in cleaned:
        key = (parent, name.casefold())
        found = memo.get(key)
        if found is None:
            cond = (
                PlaylistFolder.parent_id.is_(None) if parent is None else PlaylistFolder.parent_id == parent
            )
            found = db.scalar(select(PlaylistFolder.id).where(PlaylistFolder.owner_id == owner.id, cond,
                                                              func.lower(PlaylistFolder.name) == name.lower())
                              .order_by(PlaylistFolder.position, PlaylistFolder.id).limit(1))  # fmt: skip
            if found is None:
                found = create_folder(db, owner, name=name, parent_id=parent).id
                created.append(found)
            memo[key] = found
        parent = found
    return parent, created, flattened


def import_cover(db: Session, playlist: Playlist, data: bytes) -> bool:
    """Use a source's artwork as the playlist's cover (as an uploaded cover would be). False when it isn't an image
    Sonara accepts."""
    from sonara.services.library import artwork as artwork_service

    try:
        art = artwork_service.store_image(db, data, source="user")
    except artwork_service.InvalidImage:
        return False
    if art.source == "generated":  # a Blend's cover (see set_cover)
        return False
    playlist.artwork_id = art.id
    db.flush()
    return True
