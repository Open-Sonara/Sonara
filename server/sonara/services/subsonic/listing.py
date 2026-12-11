"""Lists for Subsonic apps (Phase 39, B1): album lists, random songs, songs by genre, starred items and search.

Apps page through whole libraries with these (``getAlbumList2`` by name, ``search3`` with an empty query), so pages
are found in two steps: a narrow query for the page's ids, then the rows for those ids. The id queries are Core
statements on the tables (the restriction rule written out with ``visibility.core_track_clause``, as uncorrelated
``IN`` sets the planner hashes once), because the ORM's per-row restriction checks on albums and artists make deep
pages slow. They say exactly what the ORM says: a visible album or artist has a visible available track. The rows
are then loaded through the ORM, which applies the restrictions again. Orderings are total (an id breaks ties) and
follow indexed columns where one exists; per-person orderings (plays, ratings, favorites) aggregate the person's own
rows only.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import ColumnElement, Select, and_, func, or_, select

from sonara.core.sql import in_values
from sonara.models import Album, Artist, Favorite, Track, TrackArtist, UserRating, UserTrackStatistics
from sonara.services.subsonic import catalog, visibility
from sonara.services.subsonic.context import Ctx

MAX_SIZE = 500
MAX_SEARCH_RESULTS = 500  # per type, for a search with words (relevance ranked)
MAX_QUERY_LENGTH = 200

ALBUM_LIST_TYPES = ("random", "newest", "highest", "frequent", "recent", "alphabeticalByName",
                    "alphabeticalByArtist", "starred", "byYear", "byGenre")  # fmt: skip
PERSONAL_LIST_TYPES = frozenset({"highest", "frequent", "recent", "starred"})

# The tables (Core: no ORM loader criteria; the restriction rule is added by hand).
_TRACKS = Track.__table__
_ALBUMS = Album.__table__
_ARTISTS = Artist.__table__
_CREDITS = TrackArtist.__table__
_FAVORITES = Favorite.__table__
_RATINGS = UserRating.__table__
_STATS = UserTrackStatistics.__table__


@dataclass(slots=True)
class AlbumListQuery:
    type: str
    size: int = 10
    offset: int = 0
    root_id: uuid.UUID | None = None
    from_year: int | None = None
    to_year: int | None = None
    genre: str | None = None


# --- ids of visible things (Core) ---------------------------------------------------------------------------------


def _track_visible(ctx: Ctx, root_id: uuid.UUID | None) -> ColumnElement[bool]:
    """A ``tracks`` row the person may see, available, in the root when given."""
    clause = visibility.core_track_clause(ctx, _TRACKS)
    if root_id is not None:
        clause = and_(clause, visibility.track_in_root(root_id))
    return clause


def _album_has_track(ctx: Ctx, root_id: uuid.UUID | None, *extra: ColumnElement[bool]) -> ColumnElement[bool]:
    """``albums.id`` has a visible available track (matching ``extra``)."""
    tracks = select(_TRACKS.c.album_id).where(
        _track_visible(ctx, root_id), _TRACKS.c.album_id.isnot(None), *extra
    )
    return _ALBUMS.c.id.in_(tracks)


def _artist_visible(ctx: Ctx, root_id: uuid.UUID | None) -> ColumnElement[bool]:
    """``artists.id`` is credited on a visible available track or is the album artist of an album with one (which
    implies the ORM's restriction rule for artists)."""
    visible = _track_visible(ctx, root_id)
    credited = select(_CREDITS.c.artist_id).join(_TRACKS, _TRACKS.c.id == _CREDITS.c.track_id).where(visible)
    album_artists = (
        select(_ALBUMS.c.album_artist_id).join(_TRACKS, _TRACKS.c.album_id == _ALBUMS.c.id).where(visible)
    )
    return or_(_ARTISTS.c.id.in_(credited), _ARTISTS.c.id.in_(album_artists))


def _ids(ctx: Ctx, stmt: Select[Any]) -> list[uuid.UUID]:
    return list(ctx.db.scalars(stmt))


def load_albums(ctx: Ctx, album_ids: Sequence[uuid.UUID]) -> list[Album]:
    """Albums for these ids in their order (the ORM: restrictions apply again)."""
    if not album_ids:
        return []
    found = {a.id: a for a in ctx.db.scalars(select(Album).where(in_values(Album.id, list(album_ids))))}
    return [found[a] for a in album_ids if a in found]


def load_artists(ctx: Ctx, artist_ids: Sequence[uuid.UUID]) -> list[Artist]:
    if not artist_ids:
        return []
    found = {a.id: a for a in ctx.db.scalars(select(Artist).where(in_values(Artist.id, list(artist_ids))))}
    return [found[a] for a in artist_ids if a in found]


# --- album lists --------------------------------------------------------------------------------------------------


def _album_year() -> ColumnElement[Any]:
    return func.coalesce(_ALBUMS.c.release_year, func.extract("year", _ALBUMS.c.release_date))


def album_list(ctx: Ctx, q: AlbumListQuery) -> list[Album]:
    """The albums of one ``getAlbumList`` page (``type`` already checked)."""
    if q.size <= 0:
        return []
    if q.type in ("newest", "highest", "frequent", "recent"):
        stmt = _by_track_figure(ctx, q)
    else:
        title_order = (_ALBUMS.c.title_normalized, _ALBUMS.c.id)
        stmt = select(_ALBUMS.c.id).where(_album_has_track(ctx, q.root_id))
        if q.type == "random":
            return load_albums(ctx, _ids(ctx, stmt.order_by(func.random()).limit(q.size)))
        if q.type == "alphabeticalByName":
            stmt = stmt.order_by(*title_order)
        elif q.type == "alphabeticalByArtist":
            stmt = stmt.outerjoin(_ARTISTS, _ARTISTS.c.id == _ALBUMS.c.album_artist_id).order_by(
                _ARTISTS.c.sort_name, func.coalesce(_ALBUMS.c.release_year, 0), *title_order
            )
        elif q.type == "starred":
            stmt = stmt.join(_FAVORITES, and_(_FAVORITES.c.entity_id == _ALBUMS.c.id,
                                              _FAVORITES.c.user_id == ctx.user.id,
                                              _FAVORITES.c.entity_type == "album"))  # fmt: skip
            stmt = stmt.order_by(_FAVORITES.c.created_at.desc(), _ALBUMS.c.id.desc())
        elif q.type == "byYear":
            low, high = sorted((q.from_year or 0, q.to_year or 0))
            year = _album_year()
            stmt = stmt.where(year >= low, year <= high)
            descending = (q.from_year or 0) > (q.to_year or 0)
            stmt = stmt.order_by(year.desc() if descending else year.asc(), *title_order)
        elif q.type == "byGenre":
            condition = catalog.genre_filter(ctx, q.genre or "")
            if condition is None:
                return []
            stmt = (
                select(_ALBUMS.c.id).where(_album_has_track(ctx, q.root_id, condition)).order_by(*title_order)
            )
        else:  # pragma: no cover - the handler checks the type
            raise ValueError(q.type)
    return load_albums(ctx, _ids(ctx, stmt.offset(q.offset).limit(q.size)))


def _by_track_figure(ctx: Ctx, q: AlbumListQuery) -> Select[Any]:
    """Album ids ordered by a figure of their visible available tracks: when tracks were added (``newest``), or the
    person's ratings (``highest``), plays (``frequent``) or last play (``recent``); only rated or played albums for
    those."""
    t = _TRACKS
    visible = and_(_track_visible(ctx, q.root_id), t.c.album_id.isnot(None))
    if q.type == "newest":
        agg = select(t.c.album_id, func.max(t.c.added_at).label("figure")).where(visible)
    elif q.type == "highest":
        agg = (
            select(t.c.album_id, func.avg(_RATINGS.c.rating).label("figure"))
            .join(_RATINGS, and_(_RATINGS.c.track_id == t.c.id, _RATINGS.c.user_id == ctx.user.id))
            .where(visible)
        )
    else:
        figure = func.sum(_STATS.c.play_count) if q.type == "frequent" else func.max(_STATS.c.last_played_at)
        agg = (
            select(t.c.album_id, figure.label("figure"))
            .join(_STATS, and_(_STATS.c.track_id == t.c.id, _STATS.c.user_id == ctx.user.id))
            .where(visible, _STATS.c.play_count > 0)
        )
    sub = agg.group_by(t.c.album_id).subquery("album_figure")
    return (
        select(sub.c.album_id)
        .join(_ALBUMS, _ALBUMS.c.id == sub.c.album_id)
        .order_by(sub.c.figure.desc().nulls_last(), _ALBUMS.c.title_normalized, _ALBUMS.c.id)
    )


# --- songs --------------------------------------------------------------------------------------------------------

# Total and close to ix_tracks_album (album_id, disc_number, track_number): stable pages for apps that sync.
_SONG_ORDER = (_TRACKS.c.album_id, _TRACKS.c.disc_number, _TRACKS.c.track_number, _TRACKS.c.id)


def _track_ids(ctx: Ctx, root_id: uuid.UUID | None) -> Select[Any]:
    return select(_TRACKS.c.id).where(_track_visible(ctx, root_id))


def random_songs(
    ctx: Ctx,
    *,
    size: int,
    root_id: uuid.UUID | None = None,
    genre: str | None = None,
    from_year: int | None = None,
    to_year: int | None = None,
) -> list[Track]:
    if size <= 0:
        return []
    stmt = _track_ids(ctx, root_id)
    if genre:
        condition = catalog.genre_filter(ctx, genre)
        if condition is None:
            return []
        stmt = stmt.where(condition)
    if from_year is not None or to_year is not None:
        year = func.coalesce(_TRACKS.c.release_year, _ALBUMS.c.release_year)
        stmt = stmt.outerjoin(_ALBUMS, _ALBUMS.c.id == _TRACKS.c.album_id)
        if from_year is not None:
            stmt = stmt.where(year >= from_year)
        if to_year is not None:
            stmt = stmt.where(year <= to_year)
    return catalog.visible_in_order(ctx, _ids(ctx, stmt.order_by(func.random()).limit(size)))


def songs_by_genre(
    ctx: Ctx, genre: str, *, count: int, offset: int, root_id: uuid.UUID | None = None
) -> list[Track]:
    """A genre's songs (with its sub-genres) in album, disc and track order (the album index)."""
    condition = catalog.genre_filter(ctx, genre)
    if condition is None or count <= 0:
        return []
    stmt = _track_ids(ctx, root_id).where(condition).order_by(*_SONG_ORDER).offset(offset).limit(count)
    return catalog.visible_in_order(ctx, _ids(ctx, stmt))


# --- starred ------------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Starred:
    artists: list[Artist] = field(default_factory=list)
    albums: list[Album] = field(default_factory=list)
    songs: list[Track] = field(default_factory=list)


def _favorite(entity_type: str, column: Any, user_id: uuid.UUID) -> ColumnElement[bool]:
    return and_(
        Favorite.entity_id == column, Favorite.user_id == user_id, Favorite.entity_type == entity_type
    )


def starred(ctx: Ctx, root_id: uuid.UUID | None = None) -> Starred:
    """The person's favorite artists, albums and songs they can see, most recently starred first."""
    db, me = ctx.db, ctx.user.id
    artists = db.scalars(
        select(Artist).join(Favorite, _favorite("artist", Artist.id, me))
        .where(visibility.artist_visible(root_id)).order_by(Favorite.created_at.desc(), Artist.id)
    )  # fmt: skip
    albums = db.scalars(
        select(Album).join(Favorite, _favorite("album", Album.id, me))
        .where(visibility.album_visible(root_id)).order_by(Favorite.created_at.desc(), Album.id)
    )  # fmt: skip
    songs = db.scalars(
        visibility.visible_tracks_query(ctx, root_id=root_id).join(Favorite, _favorite("track", Track.id, me))
        .order_by(Favorite.created_at.desc(), Track.id)
    )  # fmt: skip
    return Starred(list(artists), list(albums), list(songs))


# --- search -------------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Page:
    count: int = 20
    offset: int = 0

    @property
    def end(self) -> int:
        return self.offset + self.count


@dataclass(slots=True)
class SearchResult:
    artists: list[Artist] = field(default_factory=list)
    albums: list[Album] = field(default_factory=list)
    songs: list[Track] = field(default_factory=list)


def is_everything(query: str | None) -> bool:
    """An empty query (also ``""`` sent as two quote marks) asks for everything (OpenSubsonic: offline sync)."""
    text = (query or "").strip()
    return text in ("", '""', "''")


def search(
    ctx: Ctx, query: str | None, *, artists: Page, albums: Page, songs: Page, root_id: uuid.UUID | None = None
) -> SearchResult:
    if is_everything(query):
        return _everything(ctx, artists=artists, albums=albums, songs=songs, root_id=root_id)
    return _matching(ctx, (query or "").strip()[:MAX_QUERY_LENGTH], artists=artists, albums=albums, songs=songs,
                     root_id=root_id)  # fmt: skip


def _everything(
    ctx: Ctx, *, artists: Page, albums: Page, songs: Page, root_id: uuid.UUID | None
) -> SearchResult:
    """Everything the person can see, one page of each kind: artists by sort name, albums by title, songs in album,
    disc and track order (indexed orderings, so deep pages stay quick)."""
    out = SearchResult()
    if artists.count > 0:
        stmt = (select(_ARTISTS.c.id).where(_artist_visible(ctx, root_id))
                .order_by(_ARTISTS.c.sort_name, _ARTISTS.c.id).offset(artists.offset).limit(artists.count))  # fmt: skip
        out.artists = load_artists(ctx, _ids(ctx, stmt))
    if albums.count > 0:
        stmt = (select(_ALBUMS.c.id).where(_album_has_track(ctx, root_id))
                .order_by(_ALBUMS.c.title_normalized, _ALBUMS.c.id).offset(albums.offset).limit(albums.count))  # fmt: skip
        out.albums = load_albums(ctx, _ids(ctx, stmt))
    if songs.count > 0:
        stmt = _track_ids(ctx, root_id).order_by(*_SONG_ORDER).offset(songs.offset).limit(songs.count)
        out.songs = catalog.visible_in_order(ctx, _ids(ctx, stmt))
    return out


def _matching(ctx: Ctx, query: str, *, artists: Page, albums: Page, songs: Page,
              root_id: uuid.UUID | None) -> SearchResult:  # fmt: skip
    """Sonara's own search (``browse.search``: ranked by how well names match and what the person plays), one page
    of each kind out of the first 500 results."""
    from sonara.services.library import browse
    from sonara.services.versions import prefs as version_prefs

    wanted = max(artists.end if artists.count > 0 else 0, albums.end if albums.count > 0 else 0,
                 songs.end if songs.count > 0 else 0)  # fmt: skip
    if wanted <= 0:
        return SearchResult()
    limit = MAX_SEARCH_RESULTS if root_id is not None else min(wanted, MAX_SEARCH_RESULTS)
    found = browse.search(
        ctx.db, query, limit=limit, prefs=version_prefs.load(ctx.db, ctx.user), user_id=ctx.user.id
    )
    found_artists = [a.artist for a in found.artists]
    found_albums = [a.album for a in found.albums]
    found_songs = list(found.tracks)
    if root_id is not None:
        found_artists = _keep(ctx, found_artists, _ARTISTS, _artist_visible(ctx, root_id))
        found_albums = _keep(ctx, found_albums, _ALBUMS, _album_has_track(ctx, root_id))
        found_songs = _keep(ctx, found_songs, _TRACKS, _track_visible(ctx, root_id))
    return SearchResult(
        artists=_page(found_artists, artists),
        albums=_page(found_albums, albums),
        songs=_page(found_songs, songs),
    )


def _keep(ctx: Ctx, items: Sequence[Any], table: Any, condition: ColumnElement[bool]) -> list[Any]:
    if not items:
        return []
    kept = set(
        ctx.db.scalars(select(table.c.id).where(in_values(table.c.id, [i.id for i in items]), condition))
    )
    return [i for i in items if i.id in kept]


def _page(items: Sequence[Any], page: Page) -> list[Any]:
    if page.count <= 0:
        return []
    return list(items[page.offset : page.end])
