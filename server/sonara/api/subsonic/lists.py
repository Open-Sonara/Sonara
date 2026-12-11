"""Lists (B1): getAlbumList, getAlbumList2, getRandomSongs, getSongsByGenre, getStarred, getStarred2.

Lists need ``library.view``; lists made of the person's own listening (favorites, plays, ratings) also need
``library.stream``, like Sonara's own favorites and statistics. The queries live in
``sonara.services.subsonic.listing``.
"""

from __future__ import annotations

from sonara.api.subsonic.registry import Payload, method
from sonara.services.subsonic import listing, mappers, visibility
from sonara.services.subsonic.context import Ctx
from sonara.services.subsonic.errors import invalid

VIEW = "library.view"
STREAM = "library.stream"
MAX_SIZE = listing.MAX_SIZE


@method("getAlbumList", "getAlbumList2")
def get_album_list(ctx: Ctx) -> Payload:
    """One page of albums: ``type`` random, newest, highest, frequent, recent, alphabeticalByName,
    alphabeticalByArtist, starred, byYear (``fromYear``, ``toYear``) or byGenre (``genre``); ``size`` 10 (at most
    500), ``offset``, ``musicFolderId``."""
    ctx.require(VIEW)
    params = ctx.params
    kind = params.required("type")
    if kind not in listing.ALBUM_LIST_TYPES:
        raise invalid("type", "must be one of " + ", ".join(listing.ALBUM_LIST_TYPES))
    if kind in listing.PERSONAL_LIST_TYPES:
        ctx.require(STREAM)
    query = listing.AlbumListQuery(type=kind, size=params.int("size", 10, min=0, max=MAX_SIZE) or 0,
                                   offset=params.int("offset", 0, min=0) or 0)  # fmt: skip
    if kind == "byYear":
        query.from_year = params.required_int("fromYear")
        query.to_year = params.required_int("toYear")
    elif kind == "byGenre":
        query.genre = params.required("genre")
    root = visibility.folder_param(ctx)
    query.root_id = root.id if root is not None else None
    albums = listing.album_list(ctx, query)
    if ctx.method == "getAlbumList2":
        return {"albumList2": {"album": mappers.albums(ctx, albums)}}
    return {"albumList": {"album": mappers.album_dirs(ctx, albums)}}


@method("getRandomSongs")
def get_random_songs(ctx: Ctx) -> Payload:
    ctx.require(VIEW)
    params = ctx.params
    root = visibility.folder_param(ctx)
    tracks = listing.random_songs(
        ctx,
        size=params.int("size", 10, min=0, max=MAX_SIZE) or 0,
        root_id=root.id if root is not None else None,
        genre=params.str("genre") or None,
        from_year=params.int("fromYear"),
        to_year=params.int("toYear"),
    )
    return {"randomSongs": {"song": mappers.songs(ctx, tracks)}}


@method("getSongsByGenre")
def get_songs_by_genre(ctx: Ctx) -> Payload:
    """A genre's songs, its sub-genres included (``genre`` by name, any case; an unknown genre gives an empty list),
    in album, disc and track order; ``count`` 10 (at most 500), ``offset``, ``musicFolderId``."""
    ctx.require(VIEW)
    params = ctx.params
    genre = params.required("genre")
    root = visibility.folder_param(ctx)
    tracks = listing.songs_by_genre(ctx, genre, count=params.int("count", 10, min=0, max=MAX_SIZE) or 0,
                                    offset=params.int("offset", 0, min=0) or 0,
                                    root_id=root.id if root is not None else None)  # fmt: skip
    return {"songsByGenre": {"song": mappers.songs(ctx, tracks)}}


@method("getStarred", "getStarred2")
def get_starred(ctx: Ctx) -> Payload:
    """The person's favorite artists, albums and songs (``musicFolderId`` honoured), most recently starred first."""
    ctx.require(VIEW, STREAM)
    root = visibility.folder_param(ctx)
    found = listing.starred(ctx, root.id if root is not None else None)
    songs = mappers.songs(ctx, found.songs)
    artists = mappers.artists(ctx, found.artists)
    if ctx.method == "getStarred2":
        return {"starred2": {"artist": artists, "album": mappers.albums(ctx, found.albums), "song": songs}}
    return {"starred": {"artist": artists, "album": mappers.album_dirs(ctx, found.albums), "song": songs}}
