"""Browsing (B1): getMusicFolders, getIndexes, getMusicDirectory, getGenres, getArtists, getArtist, getAlbum, getSong,
getArtistInfo, getArtistInfo2, getAlbumInfo, getAlbumInfo2, getSimilarSongs, getSimilarSongs2, getTopSongs.

Browsing needs ``library.view`` (like Sonara's catalog routes); similar songs need ``library.stream`` (like Sonara's
radio). The queries live in ``sonara.services.subsonic.catalog``.
"""

from __future__ import annotations

from sonara.api.subsonic.registry import Payload, method
from sonara.services.subsonic import catalog, mappers, visibility
from sonara.services.subsonic.context import Ctx
from sonara.services.subsonic.errors import missing

VIEW = "library.view"
MAX_SONGS = catalog.MAX_SONGS


@method("getMusicFolders")
def get_music_folders(ctx: Ctx) -> Payload:
    ctx.require(VIEW)
    return {"musicFolders": {"musicFolder": catalog.music_folders(ctx)}}


@method("getIndexes")
def get_indexes(ctx: Ctx) -> Payload:
    """Album artists by first letter (``ifModifiedSince`` at or after ``lastModified`` → no index, only the time)."""
    ctx.require(VIEW)
    root = visibility.folder_param(ctx)
    root_id = root.id if root is not None else None
    since = ctx.params.int("ifModifiedSince", min=0)
    modified = catalog.last_modified(ctx, root_id)
    out: Payload = {"ignoredArticles": catalog.IGNORED_ARTICLES, "lastModified": modified}
    if since is not None and since >= modified:
        return {"indexes": out}
    index = catalog.grouped_index(ctx, catalog.index_artists(ctx, root_id))
    return {"indexes": {**out, "shortcut": [], "index": index, "child": []}}


@method("getArtists")
def get_artists(ctx: Ctx) -> Payload:
    ctx.require(VIEW)
    root = visibility.folder_param(ctx)
    index = catalog.grouped_index(ctx, catalog.index_artists(ctx, root.id if root is not None else None))
    return {"artists": {"ignoredArticles": catalog.IGNORED_ARTICLES, "index": index}}


@method("getMusicDirectory")
def get_music_directory(ctx: Ctx) -> Payload:
    ctx.require(VIEW)
    return {"directory": catalog.directory(ctx, ctx.params.required("id"))}


@method("getArtist")
def get_artist(ctx: Ctx) -> Payload:
    ctx.require(VIEW)
    artist = visibility.get_visible_artist(ctx, ctx.params.required("id"))
    return {"artist": catalog.artist_with_albums(ctx, artist)}


@method("getAlbum")
def get_album(ctx: Ctx) -> Payload:
    ctx.require(VIEW)
    album = visibility.get_visible_album(ctx, ctx.params.required("id"))
    return {"album": catalog.album_with_songs(ctx, album)}


@method("getSong")
def get_song(ctx: Ctx) -> Payload:
    ctx.require(VIEW)
    return {"song": mappers.song(ctx, visibility.get_visible_track(ctx, ctx.params.required("id")))}


@method("getGenres")
def get_genres(ctx: Ctx) -> Payload:
    ctx.require(VIEW)
    return {"genres": {"genre": catalog.genres(ctx)}}


@method("getArtistInfo", "getArtistInfo2")
def get_artist_info(ctx: Ctx) -> Payload:
    """Biography, MusicBrainz id, picture links and similar artists from the library (``includeNotPresent`` is
    ignored: Sonara knows only the artists in the library)."""
    ctx.require(VIEW)
    artist = catalog.resolve_artist(ctx, ctx.params.required("id"))
    count = ctx.params.int("count", 20, min=0, max=catalog.MAX_SIMILAR_ARTISTS) or 0
    key = "artistInfo2" if ctx.method == "getArtistInfo2" else "artistInfo"
    return {key: catalog.artist_info(ctx, artist, count)}


@method("getAlbumInfo", "getAlbumInfo2")
def get_album_info(ctx: Ctx) -> Payload:
    ctx.require(VIEW)
    return {"albumInfo": catalog.album_info(ctx, catalog.resolve_album(ctx, ctx.params.required("id")))}


@method("getSimilarSongs", "getSimilarSongs2")
def get_similar_songs(ctx: Ctx) -> Payload:
    ctx.require(VIEW, "library.stream")
    count = ctx.params.int("count", 50, min=1, max=MAX_SONGS) or 50
    tracks = catalog.similar_songs(ctx, ctx.params.required("id"), count)
    key = "similarSongs2" if ctx.method == "getSimilarSongs2" else "similarSongs"
    return {key: {"song": mappers.songs(ctx, tracks)}}


@method("getTopSongs")
def get_top_songs(ctx: Ctx) -> Payload:
    """An artist's most played songs on this server (``id`` per ``topSongsByArtistId``, else ``artist`` by name; an
    unknown name gives an empty list). Plays counted by Sonara only: no outside service is asked."""
    ctx.require(VIEW)
    count = ctx.params.int("count", 50, min=0, max=MAX_SONGS) or 0
    if ctx.params.has("id"):
        artist_ids = [visibility.get_visible_artist(ctx, ctx.params.str("id")).id]
    elif ctx.params.has("artist"):
        artist_ids = catalog.artists_named(ctx, ctx.params.required("artist"))
    else:
        raise missing("artist")
    return {"topSongs": {"song": mappers.songs(ctx, catalog.top_songs(ctx, artist_ids, count))}}
