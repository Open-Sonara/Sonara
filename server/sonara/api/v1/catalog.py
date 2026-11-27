"""Library browsing, search, streaming and artwork."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse

from sonara.api.deps import DB, require
from sonara.api.v1._tracks import track_outs
from sonara.core.errors import NotFound
from sonara.core.pagination import DEFAULT_LIMIT, MAX_LIMIT
from sonara.models import Artwork, User
from sonara.schemas.common import Page
from sonara.schemas.library import (
    AlbumDetail,
    AlbumOut,
    ArtistDetail,
    ArtistOut,
    ArtworkColors,
    SearchOut,
    TrackOut,
)
from sonara.services.library import artwork as artwork_service
from sonara.services.library import browse, streaming

router = APIRouter(tags=["library"])
Viewer = Annotated[User, Depends(require("library.view"))]
Streamer = Annotated[User, Depends(require("library.stream"))]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]
Cursor = Annotated[str | None, Query(max_length=1024)]


@router.get("/tracks", response_model=Page[TrackOut])
def list_tracks(
    db: DB,
    user: Viewer,
    sort: Literal["title", "added"] = "title",
    album_id: uuid.UUID | None = None,
    artist_id: uuid.UUID | None = None,
    genre_id: uuid.UUID | None = None,
    uncategorized: bool = False,
    era: Annotated[str | None, Query(max_length=16)] = None,
    mood_id: uuid.UUID | None = None,
    tag_id: uuid.UUID | None = None,
    language: Annotated[
        str | None, Query(max_length=16, pattern=r"^[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8})*$")
    ] = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Page[TrackOut]:
    tracks, next_cursor = browse.list_tracks(
        db, sort=sort, limit=limit, cursor=cursor, album_id=album_id, artist_id=artist_id,
        genre_id=genre_id, uncategorized=uncategorized, era=era, mood_id=mood_id, tag_id=tag_id,
        language=language.lower() if language else None,
    )  # fmt: skip
    return Page(items=track_outs(db, user, tracks), next_cursor=next_cursor)


@router.get("/tracks/{track_id}", response_model=TrackOut)
def get_track(track_id: uuid.UUID, db: DB, user: Viewer) -> TrackOut:
    return track_outs(db, user, [browse.get_track(db, track_id)])[0]


@router.get(
    "/tracks/{track_id}/stream",
    response_class=FileResponse,
    responses={200: {"content": {"audio/*": {}}}, 206: {"description": "Partial content"}},
)
def stream_track(track_id: uuid.UUID, db: DB, _: Streamer) -> FileResponse:
    target = streaming.resolve(db, browse.get_track(db, track_id))
    # FileResponse implements single and multi-range requests (206) and If-Range/ETag handling.
    return FileResponse(
        target.path,
        media_type=target.media_type,
        headers={"Cache-Control": "private, max-age=3600", "Accept-Ranges": "bytes"},
        content_disposition_type="inline",
    )


@router.get("/albums", response_model=Page[AlbumOut])
def list_albums(
    db: DB,
    _: Viewer,
    sort: Literal["title", "added", "year", "artist"] = "title",
    artist_id: uuid.UUID | None = None,
    genre_id: uuid.UUID | None = None,
    era: Annotated[str | None, Query(max_length=16)] = None,
    limit: Limit = DEFAULT_LIMIT,
    cursor: Cursor = None,
) -> Page[AlbumOut]:
    items, next_cursor = browse.list_albums(
        db, sort=sort, limit=limit, cursor=cursor, artist_id=artist_id, genre_id=genre_id, era=era
    )
    return Page(items=[AlbumOut.from_summary(s) for s in items], next_cursor=next_cursor)


@router.get("/albums/{album_id}", response_model=AlbumDetail)
def get_album(album_id: uuid.UUID, db: DB, user: Viewer) -> AlbumDetail:
    summary, tracks = browse.get_album(db, album_id)
    album = summary.album
    base = AlbumOut.from_summary(summary)
    artwork = db.get(Artwork, album.artwork_id) if album.artwork_id else None
    return AlbumDetail(
        **base.model_dump(),
        release_date=album.release_date,
        label=album.label,
        total_discs=album.total_discs or max((t.disc_number or 1 for t in tracks), default=1),
        artwork_colors=ArtworkColors.from_artwork(artwork),
        tracks=track_outs(db, user, tracks),
    )


@router.get("/artists", response_model=Page[ArtistOut])
def list_artists(db: DB, _: Viewer, limit: Limit = DEFAULT_LIMIT, cursor: Cursor = None) -> Page[ArtistOut]:
    items, next_cursor = browse.list_artists(db, limit=limit, cursor=cursor)
    return Page(items=[ArtistOut.from_summary(s) for s in items], next_cursor=next_cursor)


@router.get("/artists/{artist_id}", response_model=ArtistDetail)
def get_artist(artist_id: uuid.UUID, db: DB, user: Viewer) -> ArtistDetail:
    summary = browse.get_artist(db, artist_id)
    albums, _more = browse.list_albums(db, sort="year", limit=MAX_LIMIT, cursor=None, artist_id=artist_id)
    own = [a for a in albums if a.album.album_artist_id == artist_id]
    appears = [a for a in albums if a.album.album_artist_id != artist_id]
    tracks, _rest = browse.list_tracks(db, sort="added", limit=20, cursor=None, artist_id=artist_id)
    return ArtistDetail(
        **ArtistOut.from_summary(summary).model_dump(),
        biography=summary.artist.biography,
        albums=[AlbumOut.from_summary(a) for a in own],
        appears_on=[AlbumOut.from_summary(a) for a in appears],
        tracks=track_outs(db, user, tracks),
    )


@router.get("/search", response_model=SearchOut)
def search(
    db: DB,
    user: Viewer,
    q: Annotated[str, Query(min_length=1, max_length=200)],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> SearchOut:
    results = browse.search(db, q, limit=limit)
    return SearchOut(
        query=q,
        tracks=track_outs(db, user, results.tracks),
        albums=[AlbumOut.from_summary(a) for a in results.albums],
        artists=[ArtistOut.from_summary(a) for a in results.artists],
    )


@router.get("/artwork/{artwork_id}", response_class=FileResponse)
def get_artwork(
    artwork_id: uuid.UUID,
    request: Request,
    db: DB,
    _: Viewer,
    size: Annotated[int | None, Query(ge=16, le=4096)] = None,
) -> FileResponse:
    del request
    artwork = db.get(Artwork, artwork_id)
    if artwork is None:
        raise NotFound("Artwork not found.")
    path, media_type = artwork_service.resolve_file(artwork, size)
    if not path.is_file():
        raise NotFound("Artwork file is missing.")
    # Content-addressed: the bytes behind an id never change.
    return FileResponse(
        path, media_type=media_type, headers={"Cache-Control": "private, max-age=31536000, immutable"}
    )
