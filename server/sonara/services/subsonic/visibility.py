"""What the signed-in person may see on ``/rest``.

After sign-in the request's session carries the person's restrictions (``restrictions.apply``): every ORM SELECT on
``Track``, ``Album`` and ``Artist`` gets their loader criteria (explicit tracks hidden, library folders limited),
including subqueries. Core statements (``text()``, ``Table`` columns) don't: add :func:`core_track_clause` by hand.

On top of that, lists show **available** tracks only, and albums and artists only when they have a visible available
track. An id that is hidden, unavailable or unknown answers code 70, the same for all three.

Music folders (``musicFolderId``) are library roots by ``folder_number``: a track is in a folder when its file is (a
virtual track: when its source track's file is). An unknown, disabled or not-allowed folder → 70.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from sqlalchemy import ColumnElement, Select, and_, exists, or_, select, true
from sqlalchemy.orm import selectinload

from sonara.core.errors import NotFound
from sonara.core.sql import in_values
from sonara.models import Album, Artist, AudioFile, LibraryRoot, Playlist, Track, TrackArtist, VirtualTrack
from sonara.services import playlists as playlist_service
from sonara.services import restrictions
from sonara.services.subsonic import ids
from sonara.services.subsonic.context import Ctx
from sonara.services.subsonic.errors import not_found

FOLDER_PARAM = "musicFolderId"


# --- music folders ------------------------------------------------------------------------------------------------


def visible_folders(ctx: Ctx) -> list[LibraryRoot]:
    """Enabled library roots the person may see (their ``library_root_ids``; none set = all), by folder number."""
    allowed = restrictions.of(ctx.user).library_root_ids
    stmt = select(LibraryRoot).where(LibraryRoot.enabled.is_(True)).order_by(LibraryRoot.folder_number)
    if allowed:
        stmt = stmt.where(LibraryRoot.id.in_(list(allowed)))
    return list(ctx.db.scalars(stmt))


def folder_root(ctx: Ctx, number: int) -> LibraryRoot:
    """The library root with this folder number, if enabled and allowed; else code 70."""
    root = ctx.db.scalar(select(LibraryRoot).where(LibraryRoot.folder_number == number))
    allowed = restrictions.of(ctx.user).library_root_ids
    if root is None or not root.enabled or (allowed and root.id not in allowed):
        raise not_found("Music folder")
    return root


def folder_param(ctx: Ctx, name: str = FOLDER_PARAM) -> LibraryRoot | None:
    """The root named by ``musicFolderId`` (None when the parameter is missing); malformed → 10, unknown → 70."""
    number = ctx.params.int(name)
    return folder_root(ctx, number) if number is not None else None


def track_in_root(root_id: uuid.UUID) -> ColumnElement[bool]:
    """``Track`` is in this library root: its file is there, or (a virtual track) its source track's file is."""
    files = select(AudioFile.id).where(AudioFile.library_root_id == root_id)
    sources = select(Track.__table__.c.id).where(Track.__table__.c.primary_audio_file_id.in_(files))
    return or_(
        Track.primary_audio_file_id.in_(files),
        Track.id.in_(select(VirtualTrack.track_id).where(VirtualTrack.source_track_id.in_(sources))),
    )


def folder_clause(ctx: Ctx, name: str = FOLDER_PARAM) -> ColumnElement[bool] | None:
    """The ``Track`` condition for ``musicFolderId``, or None when the parameter is missing."""
    root = folder_param(ctx, name)
    return track_in_root(root.id) if root is not None else None


# --- queries ------------------------------------------------------------------------------------------------------


def visible_tracks_query(ctx: Ctx, *, root_id: uuid.UUID | None = None) -> Select[Track]:
    """``SELECT tracks`` the person may see and that are available (artist links loaded), optionally in one library
    root. Restrictions come from the session; add ordering, filters and paging."""
    del ctx  # the session carries the restrictions; kept for a uniform signature
    stmt = select(Track).where(Track.available.is_(True)).options(selectinload(Track.artist_links))
    if root_id is not None:
        stmt = stmt.where(track_in_root(root_id))
    return stmt


def album_visible(root_id: uuid.UUID | None = None) -> ColumnElement[bool]:
    """``Album`` has a visible available track (in the root, when given)."""
    cond = and_(Track.album_id == Album.id, Track.available.is_(True))
    if root_id is not None:
        cond = and_(cond, track_in_root(root_id))
    return exists(select(Track.id).where(cond))


def artist_visible(root_id: uuid.UUID | None = None) -> ColumnElement[bool]:
    """``Artist`` is credited on a visible available track, or is the album artist of an album with one."""
    in_root: ColumnElement[bool] = track_in_root(root_id) if root_id is not None else true()
    credited = exists(
        select(TrackArtist.track_id)
        .join(Track, Track.id == TrackArtist.track_id)
        .where(TrackArtist.artist_id == Artist.id, Track.available.is_(True), in_root)
    )
    album_artist = exists(
        select(Album.id)
        .join(Track, Track.album_id == Album.id)
        .where(Album.album_artist_id == Artist.id, Track.available.is_(True), in_root)
    )
    return or_(credited, album_artist)


def core_track_clause(ctx: Ctx, track: object) -> ColumnElement[bool]:
    """For Core statements (no loader criteria): available, and within the person's restrictions. ``track`` is the
    ``tracks`` table or an alias of it."""
    cols = getattr(track, "c", track)
    r = restrictions.current(ctx.db)
    clause: ColumnElement[bool] = cols.available.is_(True)  # type: ignore[attr-defined]
    if r is not None and r.active:
        clause = and_(clause, restrictions.track_clause(r, track))
    return clause


# --- single items (unknown, hidden or unavailable → 70) -----------------------------------------------------------


def get_visible_track(ctx: Ctx, value: str | None) -> Track:
    track_id = ids.parse(value, "Song")
    track = ctx.db.scalar(visible_tracks_query(ctx).where(Track.id == track_id))
    if track is None:
        raise not_found("Song")
    return track


def get_visible_tracks(ctx: Ctx, values: Iterable[str]) -> list[Track]:
    """The tracks for these ids, in the order given (repeats kept); any unknown, hidden or unavailable one → 70."""
    track_ids = ids.parse_many(values, "Song")
    if not track_ids:
        return []
    found = {
        t.id: t for t in ctx.db.scalars(visible_tracks_query(ctx).where(in_values(Track.id, set(track_ids))))
    }
    missing = [t for t in track_ids if t not in found]
    if missing:
        raise not_found("Song")
    return [found[t] for t in track_ids]


def visible_tracks_by_position(ctx: Ctx, values: Iterable[str]) -> list[Track | None]:
    """The track for each id, in the order given (repeats kept), None for an id that is malformed, unknown, hidden or
    unavailable: for calls that skip what they can't use (a scrobble batch, a play queue saved from an app's cache)
    instead of failing on one stale id."""
    parsed: list[uuid.UUID | None] = []
    for value in values:
        try:
            parsed.append(uuid.UUID(value.strip()))
        except (ValueError, AttributeError):
            parsed.append(None)
    wanted = {t for t in parsed if t is not None}
    if not wanted:
        return [None] * len(parsed)
    found = {t.id: t for t in ctx.db.scalars(visible_tracks_query(ctx).where(in_values(Track.id, wanted)))}
    return [found.get(t) if t is not None else None for t in parsed]


def get_visible_album(ctx: Ctx, value: str | None) -> Album:
    album_id = ids.parse(value, "Album")
    album = ctx.db.scalar(select(Album).where(Album.id == album_id, album_visible()))
    if album is None:
        raise not_found("Album")
    return album


def get_visible_artist(ctx: Ctx, value: str | None) -> Artist:
    artist_id = ids.parse(value, "Artist")
    artist = ctx.db.scalar(select(Artist).where(Artist.id == artist_id, artist_visible()))
    if artist is None:
        raise not_found("Artist")
    return artist


def get_visible_playlist(ctx: Ctx, value: str | None) -> Playlist:
    """A playlist the person can open (``playlists.get_visible``: theirs, shared with them, or public)."""
    playlist_id = ids.parse(value, "Playlist")
    try:
        return playlist_service.get_visible(ctx.db, playlist_id, ctx.user)
    except NotFound as exc:
        raise not_found("Playlist") from exc
