"""Custom playlists, folders and entry ordering."""

from __future__ import annotations

import csv
import io
import json
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import PurePosixPath

from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.orm import Session, selectinload

from sonara.core.errors import BadRequest, Conflict, Forbidden, NotFound, ValidationFailed
from sonara.core.ordering import key_between, keys_after
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.models import Album, AudioFile, Playlist, PlaylistEntry, PlaylistFolder, Track, TrackArtist, User

MAX_ENTRIES = 10_000
MAX_FOLDER_DEPTH = 4
EXPORT_FORMATS = ("m3u8", "json", "csv")
_PARKED = "~tmp"


# --- access ------------------------------------------------------------------------------------------------


def can_view(playlist: Playlist, user: User) -> bool:
    return playlist.owner_id == user.id or playlist.visibility == "authenticated"


def get_visible(db: Session, playlist_id: uuid.UUID, user: User) -> Playlist:
    playlist = db.get(Playlist, playlist_id)
    if playlist is None or not can_view(playlist, user):
        raise NotFound("Playlist not found.")
    return playlist


def ensure_manual(playlist: Playlist) -> None:
    if playlist.kind == "smart":
        raise Forbidden(
            "Smart playlists are filled by their rules. Change the rules, or duplicate the playlist."
        )


def get_editable(
    db: Session, playlist_id: uuid.UUID, user: User, expected_version: int | None = None
) -> Playlist:
    playlist = get_visible(db, playlist_id, user)
    if playlist.owner_id != user.id:
        raise Forbidden("Only the owner can change this playlist.")
    if playlist.kind == "source_managed":
        raise Forbidden("This playlist is managed by a synchronized source and cannot be edited directly.")
    if expected_version is not None and expected_version != playlist.version:
        raise Conflict(
            "This playlist was changed elsewhere. Reload it and try again.",
            details={"current_version": playlist.version},
        )
    return playlist


def _touch(db: Session, playlist: Playlist) -> None:
    """Recompute denormalized counters and bump the version (optimistic concurrency)."""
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


# --- playlists -----------------------------------------------------------------------------------------------


def _validate_name(name: str) -> str:
    value = name.strip()
    if not value or len(value) > 200:
        raise ValidationFailed({"name": ["must be 1-200 characters"]})
    return value


def _validate_visibility(visibility: str) -> str:
    if visibility == "shared":
        raise ValidationFailed({"visibility": ["sharing with selected users arrives in Phase 9"]})
    if visibility not in ("private", "authenticated"):
        raise ValidationFailed({"visibility": ["must be 'private' or 'authenticated'"]})
    return visibility


def _own_folder(db: Session, folder_id: uuid.UUID | None, user: User) -> PlaylistFolder | None:
    if folder_id is None:
        return None
    folder = db.get(PlaylistFolder, folder_id)
    if folder is None or folder.owner_id != user.id:
        raise ValidationFailed({"folder_id": ["folder not found"]})
    return folder


def _last_playlist_position(db: Session, user: User, folder_id: uuid.UUID | None) -> str | None:
    cond = Playlist.folder_id.is_(None) if folder_id is None else Playlist.folder_id == folder_id
    return db.scalar(select(func.max(Playlist.position)).where(Playlist.owner_id == user.id, cond))


def list_playlists(db: Session, user: User) -> list[Playlist]:
    """The user's own playlists (in sidebar order) followed by playlists others made visible."""
    own = list(db.scalars(select(Playlist).where(Playlist.owner_id == user.id).order_by(Playlist.position)))
    others = list(
        db.scalars(
            select(Playlist)
            .where(Playlist.owner_id != user.id, Playlist.visibility == "authenticated")
            .order_by(Playlist.name)
        )
    )
    return own + others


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
        visibility=_validate_visibility(visibility),
        position=key_between(_last_playlist_position(db, user, folder_id), None),
    )
    playlist.owner = user
    db.add(playlist)
    db.flush()
    return playlist


def update_playlist(
    db: Session,
    playlist: Playlist,
    user: User,
    *,
    fields: dict[str, object],
) -> Playlist:
    if "name" in fields:
        playlist.name = _validate_name(str(fields["name"]))
    if "description" in fields:
        playlist.description = str(fields["description"] or "").strip()[:2000]
    if "visibility" in fields:
        playlist.visibility = _validate_visibility(str(fields["visibility"]))
    if "folder_id" in fields:
        folder_id = fields["folder_id"]
        folder = _own_folder(db, folder_id if isinstance(folder_id, uuid.UUID) else None, user)
        playlist.folder_id = folder.id if folder else None
        playlist.position = key_between(_last_playlist_position(db, user, playlist.folder_id), None)
    playlist.version += 1
    db.flush()
    return playlist


def delete_playlist(db: Session, playlist: Playlist) -> None:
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
        found = set(db.scalars(select(Track.id).where(Track.id.in_(track_ids), Track.available.is_(True))))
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
                .where(PlaylistEntry.playlist_id == source.id, PlaylistEntry.track_id.isnot(None))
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
) -> AddResult:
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
    return AddResult(len(ids), skipped, entry_ids)


def remove_entries(db: Session, playlist: Playlist, entry_ids: Sequence[uuid.UUID]) -> int:
    ensure_manual(playlist)
    if not entry_ids:
        raise ValidationFailed({"entry_ids": ["at least one entry is required"]})
    result = db.execute(
        delete(PlaylistEntry).where(PlaylistEntry.playlist_id == playlist.id, PlaylistEntry.id.in_(entry_ids))
    )
    removed = int(getattr(result, "rowcount", 0) or 0)
    if removed:
        _touch(db, playlist)
    return removed


def move_entries(
    db: Session,
    playlist: Playlist,
    entry_ids: Sequence[uuid.UUID],
    *,
    before_entry_id: uuid.UUID | None,
    after_entry_id: uuid.UUID | None,
) -> None:
    ensure_manual(playlist)
    """Move ``entry_ids`` (in the given order) to sit before/after a reference entry, or to the end."""
    if not entry_ids or len(set(entry_ids)) != len(entry_ids):
        raise ValidationFailed({"entry_ids": ["provide distinct entries to move"]})
    if before_entry_id in entry_ids or after_entry_id in entry_ids:
        raise ValidationFailed({"entry_ids": ["the reference entry cannot be one of the moved entries"]})
    entries = {
        e.id: e
        for e in db.scalars(
            select(PlaylistEntry).where(
                PlaylistEntry.playlist_id == playlist.id, PlaylistEntry.id.in_(entry_ids)
            )
        )
    }
    if len(entries) != len(entry_ids):
        raise ValidationFailed({"entry_ids": ["one or more entries are not in this playlist"]})
    # Park moved entries on temporary keys outside the normal range so neighbor lookup ignores them.
    for index, entry_id in enumerate(entry_ids):
        entries[entry_id].position = f"{_PARKED}{index:06d}"
    db.flush()
    low, high = _neighbors(db, playlist, before=before_entry_id, after=after_entry_id)
    for entry_id, position in zip(entry_ids, keys_after(low, len(entry_ids), before=high), strict=True):
        entries[entry_id].position = position
    _touch(db, playlist)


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
) -> tuple[list[PlaylistEntry], str | None]:
    stmt = (
        select(PlaylistEntry)
        .where(PlaylistEntry.playlist_id == playlist.id)
        .options(selectinload(PlaylistEntry.track).selectinload(Track.artist_links))
    )
    if q:
        from sonara.services.library.text import search_key

        needle = f"%{search_key(q)}%"
        stmt = stmt.outerjoin(Track, Track.id == PlaylistEntry.track_id).where(
            or_(Track.search_text.like(needle), PlaylistEntry.title_snapshot.ilike(f"%{q}%"))
        )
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
    if cursor:
        raise BadRequest("Only position order is paginated; other orders return the whole playlist.")
    rows = list(db.scalars(stmt.limit(MAX_ENTRIES)).unique())

    def key(entry: PlaylistEntry) -> tuple[int, object]:
        t = entry.track
        if t is None:
            return (1, "")
        match sort:
            case "title":
                return (0, t.title_normalized)
            case "artist":
                return (0, (t.display_artists[0].sort_name if t.display_artists else "", t.title_normalized))
            case "album":
                return (
                    0,
                    ((t.album.title_normalized if t.album else ""), t.disc_number or 1, t.track_number or 0),
                )
            case "duration":
                return (0, t.duration_ms or 0)
            case _:
                return (0, entry.added_at)

    rows.sort(key=key, reverse=descending)
    return rows, None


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
    return copy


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
    safe_name = (
        "".join(ch if ch.isalnum() or ch in " -_" else "_" for ch in playlist.name).strip() or "playlist"
    )
    rows = []
    for entry in entries:
        track = entry.track
        artists = ", ".join(a.name for a in track.display_artists) if track else (entry.artist_snapshot or "")
        audio = (
            db.get(AudioFile, track.primary_audio_file_id) if track and track.primary_audio_file_id else None
        )
        location = None
        if audio is not None:
            if paths == "relative":
                location = audio.relative_path
            elif paths == "url":
                location = f"/api/v1/tracks/{track.id}/stream" if track else None
            else:
                location = str(
                    PurePosixPath(audio.library_root.path.replace("\\", "/")) / audio.relative_path
                )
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
                {k: (f"'{v}" if isinstance(v, str) and v[:1] in "=+-@" else v) for k, v in row.items()}
            )
        return ExportFile(buffer.getvalue(), "text/csv", f"{safe_name}.csv")
    lines = ["#EXTM3U", f"#PLAYLIST:{playlist.name}"]
    for row in rows:
        if not row["location"]:
            continue
        duration_ms = row["duration_ms"]
        seconds = round(duration_ms / 1000) if isinstance(duration_ms, int) and duration_ms else -1
        lines.append(f"#EXTINF:{seconds},{row['artists']} - {row['title']}".replace("\n", " "))
        lines.append(str(row["location"]))
    return ExportFile("\n".join(lines) + "\n", "audio/x-mpegurl", f"{safe_name}.m3u8")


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
    folder.name = value
    db.flush()
    return folder


def delete_folder(db: Session, user: User, folder_id: uuid.UUID) -> None:
    """Delete a folder (and sub-folders). Playlists inside move to the top level; none are deleted."""
    folder = _own_folder(db, folder_id, user)
    assert folder is not None
    descendant_ids = [folder.id]
    frontier = [folder.id]
    while frontier:
        children = list(db.scalars(select(PlaylistFolder.id).where(PlaylistFolder.parent_id.in_(frontier))))
        descendant_ids.extend(children)
        frontier = children
    db.execute(update(Playlist).where(Playlist.folder_id.in_(descendant_ids)).values(folder_id=None))
    db.delete(folder)
    db.flush()
