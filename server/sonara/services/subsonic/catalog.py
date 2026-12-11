"""Browsing for Subsonic apps (Phase 39, B1): music folders, the artist indexes, directories, artists, albums, songs,
genres, artist and album information, similar songs and top songs.

Every query runs in the request's session, which carries the signed-in person's restrictions, and lists available
tracks only (``visibility``); response shapes come from ``mappers``. Similar artists and songs come from the
discovery index (cached per process, built for whoever asked first): their ids are looked up again here, so anything
the person can't see is dropped. Nothing here calls an outside service.
"""

from __future__ import annotations

import unicodedata
import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, and_, exists, extract, func, or_, select
from sqlalchemy.orm import aliased

from sonara.core.errors import NotFound
from sonara.core.net import request_is_https
from sonara.core.sql import in_values
from sonara.models import Album, Artist, Genre, Track, TrackArtist, TrackGenre, UserTrackStatistics
from sonara.services import restrictions
from sonara.services.subsonic import ids, mappers, visibility
from sonara.services.subsonic.context import Ctx
from sonara.services.subsonic.envelope import iso
from sonara.services.subsonic.errors import not_found

Payload = dict[str, Any]

IGNORED_ARTICLES = "The El La Los Las Le Les"
_ARTICLES = tuple(f"{a.lower()} " for a in IGNORED_ARTICLES.split())
OTHER_INDEX = "#"
IMAGE_SIZES = {"smallImageUrl": 64, "mediumImageUrl": 256, "largeImageUrl": 512}
MAX_SIMILAR_ARTISTS = 100
MAX_SONGS = 500
_USER_GENRE_SOURCE = "user"  # sonara.services.metadata.genres.USER_SOURCE


# --- music folders and indexes ------------------------------------------------------------------------------------


def music_folders(ctx: Ctx) -> list[Payload]:
    return [{"id": root.folder_number, "name": root.name} for root in visibility.visible_folders(ctx)]


def index_key(artist: Artist) -> str:
    """The name an artist is filed under: its sort name (else its name) without a leading ignored article."""
    name = (artist.sort_name or artist.name or "").strip()
    folded = name.lower()
    for article in _ARTICLES:
        if folded.startswith(article) and len(name) > len(article):
            return name[len(article) :].lstrip()
    return name


def index_letter(key: str) -> str:
    """The index an artist is listed under: the first letter (accents removed, upper case), ``#`` for anything that
    isn't a letter."""
    if not key:
        return OTHER_INDEX
    first = key[0]
    base = unicodedata.normalize("NFKD", first)[0].upper()
    if "A" <= base <= "Z":
        return base
    return first.upper() if first.isalpha() else OTHER_INDEX


def index_artists(ctx: Ctx, root_id: uuid.UUID | None = None) -> list[Artist]:
    """Album artists of albums with a visible available track (in the root, when given)."""
    album_artists = select(Album.album_artist_id).where(visibility.album_visible(root_id))
    return list(ctx.db.scalars(select(Artist).where(Artist.id.in_(album_artists))))


def grouped_index(ctx: Ctx, artists: Sequence[Artist]) -> list[Payload]:
    """``index: [{name, artist: [ArtistID3]}]``: letters A to Z, then other letters, then ``#``; artists by the name
    they're filed under."""
    keyed = sorted(((index_key(a), a) for a in artists), key=lambda p: (p[0].casefold(), p[1].name.casefold(),
                                                                         str(p[1].id)))  # fmt: skip
    shaped = mappers.artists(ctx, [a for _, a in keyed])
    buckets: dict[str, list[Payload]] = defaultdict(list)
    for (key, _), payload in zip(keyed, shaped, strict=True):
        buckets[index_letter(key)].append(payload)
    names = sorted(buckets, key=lambda n: (n == OTHER_INDEX, not ("A" <= n <= "Z"), n))
    return [{"name": name, "artist": buckets[name]} for name in names]


def _ms(value: datetime | None) -> int:
    return int(value.timestamp() * 1000) if value is not None else 0


def last_modified(ctx: Ctx, root_id: uuid.UUID | None = None) -> int:
    """When the artists the person can see last changed, in ms: the newest change to a track they may see (available
    or not, so a track that went missing counts), an album or an artist."""
    tracks = select(func.max(Track.updated_at))
    if root_id is not None:
        tracks = tracks.where(visibility.track_in_root(root_id))
    newest = ctx.db.execute(
        select(tracks.scalar_subquery(), select(func.max(Album.updated_at)).scalar_subquery(),
               select(func.max(Artist.updated_at)).scalar_subquery())
    ).one()  # fmt: skip
    stamps = [s for s in newest if s is not None]
    return _ms(max(stamps)) if stamps else 0


# --- albums, songs and directories --------------------------------------------------------------------------------


def _album_year() -> ColumnElement[Any]:
    return func.coalesce(Album.release_year, extract("year", Album.release_date))


def artist_albums(ctx: Ctx, artist_id: uuid.UUID) -> list[Album]:
    """The artist's albums (as album artist) with a visible available track, by year and title. An artist who is
    nobody's album artist gets the albums of the tracks credited to them."""
    order = (_album_year().asc().nulls_last(), Album.title_normalized, Album.id)
    rows = list(ctx.db.scalars(
        select(Album).where(Album.album_artist_id == artist_id, visibility.album_visible()).order_by(*order)
    ))  # fmt: skip
    if rows:
        return rows
    credited = (
        select(Track.album_id)
        .join(TrackArtist, TrackArtist.track_id == Track.id)
        .where(TrackArtist.artist_id == artist_id, Track.available.is_(True), Track.album_id.isnot(None))
    )
    return list(ctx.db.scalars(
        select(Album).where(Album.id.in_(credited), visibility.album_visible()).order_by(*order)
    ))  # fmt: skip


def album_tracks(ctx: Ctx, album_id: uuid.UUID) -> list[Track]:
    """The album's own visible available tracks by disc and track number."""
    return list(ctx.db.scalars(
        visibility.visible_tracks_query(ctx).where(Track.album_id == album_id)
        .order_by(func.coalesce(Track.disc_number, 1), Track.track_number.asc().nulls_last(), Track.title_normalized,
                  Track.id)
    ))  # fmt: skip


def album_with_songs(ctx: Ctx, album: Album) -> Payload:
    return {**mappers.album(ctx, album), "song": mappers.songs(ctx, album_tracks(ctx, album.id))}


def artist_with_albums(ctx: Ctx, artist: Artist) -> Payload:
    """``getArtist``: the artist with its albums (``albumCount`` is the number listed)."""
    albums = artist_albums(ctx, artist.id)
    payload = mappers.artist(ctx, artist)
    payload["albumCount"] = len(albums)
    payload["album"] = mappers.albums(ctx, albums)
    return payload


def directory(ctx: Ctx, value: str | None) -> Payload:
    """``getMusicDirectory``: an album id lists its songs; an artist id lists its albums as folders."""
    item_id = ids.parse(value, "Directory")
    album = ctx.db.scalar(select(Album).where(Album.id == item_id, visibility.album_visible()))
    if album is not None:
        facts = mappers.album_facts(ctx, [album])
        starred = facts.starred.get(album.id)
        return {
            "id": str(album.id),
            "parent": str(album.album_artist_id),
            "name": album.title,
            "starred": iso(starred) if starred is not None else None,
            "playCount": facts.plays.get(album.id, (0, None))[0],
            "child": mappers.songs(ctx, album_tracks(ctx, album.id)),
        }
    artist = ctx.db.scalar(select(Artist).where(Artist.id == item_id, visibility.artist_visible()))
    if artist is None:
        raise not_found("Directory")
    starred = mappers.artist_facts(ctx, [artist]).starred.get(artist.id)
    return {
        "id": str(artist.id),
        "name": artist.name,
        "starred": iso(starred) if starred is not None else None,
        "child": mappers.album_dirs(ctx, artist_albums(ctx, artist.id)),
    }


# --- genres -------------------------------------------------------------------------------------------------------


def _effective_genre() -> ColumnElement[bool]:
    """A ``TrackGenre`` row counts for its track: a person's own choice replaces every automatic genre of that track
    (``genres.track_genres``)."""
    chosen = aliased(TrackGenre, name="chosen_genre")
    return or_(
        TrackGenre.source == _USER_GENRE_SOURCE,
        ~exists().where(chosen.track_id == Track.id, chosen.source == _USER_GENRE_SOURCE),
    )


def genres(ctx: Ctx) -> list[Payload]:
    """Genres of visible available tracks by name, with their song and album counts (a song counts for the genres it
    shows: its own, not their parents)."""
    rows = ctx.db.execute(
        select(Genre.name, func.count(func.distinct(Track.id)), func.count(func.distinct(Track.album_id)))
        .select_from(TrackGenre)
        .join(Genre, Genre.id == TrackGenre.genre_id)
        .join(Track, Track.id == TrackGenre.track_id)
        .where(Track.available.is_(True), _effective_genre())
        .group_by(Genre.name)
        .order_by(func.lower(Genre.name), Genre.name)
    )
    return [
        {"songCount": int(songs), "albumCount": int(albums), "value": name} for name, songs, albums in rows
    ]


def genre_filter(ctx: Ctx, name: str) -> ColumnElement[bool] | None:
    """The ``Track`` condition for a genre name (any case): the genre or one of its sub-genres, as Sonara's genre
    pages count them. None when no genre has that name (the list is empty, not an error)."""
    from sonara.services.metadata import genres as genre_service

    wanted = name.strip().lower()
    if not wanted:
        return None
    genre_ids = list(ctx.db.scalars(select(Genre.id).where(func.lower(Genre.name) == wanted)))
    conditions = []
    for genre_id in genre_ids:
        try:
            conditions.append(genre_service.effective_genre_filter(ctx.db, genre_id))
        except NotFound:  # removed since the lookup
            continue
    return or_(*conditions) if conditions else None


# --- artist and album information ---------------------------------------------------------------------------------


def resolve_artist(ctx: Ctx, value: str | None) -> Artist:
    """An artist from an artist, album or song id (``getArtistInfo``): the album's artist, the song's first artist."""
    item_id = ids.parse(value, "Artist")
    artist = ctx.db.scalar(select(Artist).where(Artist.id == item_id, visibility.artist_visible()))
    if artist is not None:
        return artist
    album = ctx.db.scalar(select(Album).where(Album.id == item_id, visibility.album_visible()))
    if album is not None:
        return album.album_artist
    track = ctx.db.scalar(visibility.visible_tracks_query(ctx).where(Track.id == item_id))
    if track is not None:
        credited = track.primary_artists or track.display_artists
        if credited:
            return credited[0]
        if track.album is not None:
            return track.album.album_artist
    raise not_found("Artist")


def resolve_album(ctx: Ctx, value: str | None) -> Album:
    """An album from an album or song id (``getAlbumInfo``)."""
    item_id = ids.parse(value, "Album")
    album = ctx.db.scalar(select(Album).where(Album.id == item_id, visibility.album_visible()))
    if album is not None:
        return album
    track = ctx.db.scalar(visibility.visible_tracks_query(ctx).where(Track.id == item_id))
    if track is not None and track.album is not None:
        return track.album
    raise not_found("Album")


def _base_url(ctx: Ctx) -> str:
    """The address apps reach Sonara at: ``SONARA_PUBLIC_URL`` when set, else this request's (https when a trusted
    proxy says so)."""
    from sonara.core.config import get_settings

    public = (get_settings().public_url or "").rstrip("/")
    if public:
        return public
    url = ctx.request.base_url
    if request_is_https(ctx.request) and url.scheme != "https":
        url = url.replace(scheme="https")
    return str(url).rstrip("/")


def image_links(ctx: Ctx, artwork_id: uuid.UUID | None) -> Payload:
    """``smallImageUrl``, ``mediumImageUrl``, ``largeImageUrl``: signed public artwork links (64, 256 and 512 px)
    that apps can load without signing in; nothing when there's no art."""
    from sonara.services import now_playing

    link = now_playing.artwork_link(artwork_id, public=True)
    if link is None:
        return {}
    if link.startswith("/"):
        link = _base_url(ctx) + link
    return {key: f"{link}&size={size}" for key, size in IMAGE_SIZES.items()}


def _artist_artwork(ctx: Ctx, artist: Artist) -> uuid.UUID | None:
    """The artist's picture as Sonara shows it: its own, else the cover of one of its albums the person can see."""
    if artist.artwork_id is not None:
        return artist.artwork_id
    return ctx.db.scalar(
        select(Album.artwork_id)
        .where(Album.album_artist_id == artist.id, Album.artwork_id.isnot(None), visibility.album_visible())
        .order_by(Album.id)
        .limit(1)
    )


def similar_artists(ctx: Ctx, artist: Artist, count: int) -> list[Artist]:
    """Artists alike (``recommend.related_artists``), best first, only those the person can see."""
    from sonara.services.discovery import recommend

    if count <= 0:
        return []
    try:
        found = recommend.related_artists(ctx.db, artist.id, limit=count + MAX_SIMILAR_ARTISTS)
    except NotFound:
        return []
    wanted = [artist_id for artist_id, _, _ in found if artist_id != artist.id]
    if not wanted:
        return []
    visible = {a.id: a for a in ctx.db.scalars(
        select(Artist).where(in_values(Artist.id, wanted), visibility.artist_visible())
    )}  # fmt: skip
    return [visible[a] for a in wanted if a in visible][:count]


def artist_info(ctx: Ctx, artist: Artist, count: int) -> Payload:
    return {
        "biography": artist.biography or "",
        "musicBrainzId": str(artist.musicbrainz_id) if artist.musicbrainz_id else "",
        **image_links(ctx, _artist_artwork(ctx, artist)),
        "similarArtist": mappers.artists(ctx, similar_artists(ctx, artist, count)),
    }


def album_info(ctx: Ctx, album: Album) -> Payload:
    return {
        "notes": "",
        "musicBrainzId": str(album.musicbrainz_release_id) if album.musicbrainz_release_id else "",
        **image_links(ctx, album.artwork_id),
    }


# --- similar and top songs ----------------------------------------------------------------------------------------


def visible_in_order(ctx: Ctx, track_ids: Sequence[uuid.UUID | str]) -> list[Track]:
    """The tracks for these ids that the person can see and that are available, in the given order (the rest
    dropped)."""
    wanted = list(dict.fromkeys(uuid.UUID(str(t)) for t in track_ids))
    if not wanted:
        return []
    found = {
        t.id: t
        for t in ctx.db.scalars(visibility.visible_tracks_query(ctx).where(in_values(Track.id, wanted)))
    }
    return [found[t] for t in wanted if t in found]


def similar_songs(ctx: Ctx, value: str | None, count: int) -> list[Track]:
    """``getSimilarSongs``: an artist id → that artist's radio; a song id → songs like it (without it); an album id →
    songs like its first song. Only songs the person can see."""
    from sonara.services.discovery import recommend

    item_id = ids.parse(value, "Item")
    restricted = restrictions.current(ctx.db) is not None  # hidden songs are dropped afterwards: ask for more
    fetch = min(MAX_SONGS, count * 2 if restricted else count)
    found: list[uuid.UUID] = []
    artist = ctx.db.scalar(select(Artist).where(Artist.id == item_id, visibility.artist_visible()))
    try:
        if artist is not None:
            found = recommend.artist_radio(ctx.db, ctx.user, artist.id, limit=fetch)
        else:
            seed = ctx.db.scalar(visibility.visible_tracks_query(ctx).where(Track.id == item_id))
            if seed is None:
                album = ctx.db.scalar(select(Album).where(Album.id == item_id, visibility.album_visible()))
                if album is None:
                    raise not_found("Item")
                tracks = album_tracks(ctx, album.id)
                seed = tracks[0] if tracks else None
            if seed is not None:
                found = recommend.track_radio(ctx.db, ctx.user, seed.id, limit=fetch, exclude={seed.id})
    except NotFound:  # not in the discovery index yet (it's rebuilt every few minutes)
        found = []
    return visible_in_order(ctx, found)[:count]


def top_songs(ctx: Ctx, artist_ids: Sequence[uuid.UUID], count: int) -> list[Track]:
    """The artists' songs (credited as an artist or featured) by plays on the whole server, then the person's own
    plays, then album year and track number. A narrow Core query finds the ids (the restriction rule written out),
    then the rows are loaded."""
    if not artist_ids or count <= 0:
        return []
    tracks, albums, stats = Track.__table__, Album.__table__, UserTrackStatistics.__table__
    credits = TrackArtist.__table__
    credited = select(credits.c.track_id).where(
        in_values(credits.c.artist_id, list(artist_ids)), credits.c.role.in_(("primary", "featured"))
    )
    server_plays = (
        select(stats.c.track_id, func.sum(stats.c.play_count).label("plays"))
        .where(stats.c.track_id.in_(credited))
        .group_by(stats.c.track_id)
        .subquery("server_plays")
    )
    mine = stats.alias("my_plays")
    year = func.coalesce(tracks.c.release_year, albums.c.release_year)
    stmt = (
        select(tracks.c.id)
        .outerjoin(server_plays, server_plays.c.track_id == tracks.c.id)
        .outerjoin(mine, and_(mine.c.track_id == tracks.c.id, mine.c.user_id == ctx.user.id))
        .outerjoin(albums, albums.c.id == tracks.c.album_id)
        .where(tracks.c.id.in_(credited), visibility.core_track_clause(ctx, tracks))
        .order_by(func.coalesce(server_plays.c.plays, 0).desc(), func.coalesce(mine.c.play_count, 0).desc(),
                  year.asc().nulls_last(), tracks.c.track_number.asc().nulls_last(), tracks.c.title_normalized,
                  tracks.c.id)
        .limit(count)
    )  # fmt: skip
    return visible_in_order(ctx, list(ctx.db.scalars(stmt)))


def artists_named(ctx: Ctx, name: str) -> list[uuid.UUID]:
    """Visible artists with exactly this name (any case)."""
    wanted = name.strip().lower()
    if not wanted:
        return []
    return list(ctx.db.scalars(
        select(Artist.id).where(func.lower(Artist.name) == wanted, visibility.artist_visible())
    ))  # fmt: skip
