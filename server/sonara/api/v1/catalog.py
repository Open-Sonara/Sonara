"""Library browsing, search, streaming and artwork."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse

from sonara.api.deps import DB, require
from sonara.api.v1._tracks import track_outs
from sonara.core.errors import NotFound, ServiceUnavailable
from sonara.core.pagination import DEFAULT_LIMIT, MAX_LIMIT
from sonara.models import Artwork, User
from sonara.schemas.common import Page, Schema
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
from sonara.services.library import browse, streaming, transcode

router = APIRouter(tags=["library"])
Quality = Annotated[Literal["original", "high", "standard", "data_saver", "custom"] | None, Query()]
Formats = Annotated[str | None, Query(max_length=100, pattern=r"^[a-z0-9_,]+$")]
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
    ids: Annotated[
        list[uuid.UUID] | None, Query(max_length=200, description="These tracks, in this order.")
    ] = None,
) -> Page[TrackOut]:
    if ids:
        from sqlalchemy import select

        from sonara.models import Track

        found = {t.id: t for t in db.scalars(select(Track).where(Track.id.in_(ids)))}
        return Page(
            items=track_outs(db, user, [found[i] for i in dict.fromkeys(ids) if i in found]), next_cursor=None
        )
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
def stream_track(
    track_id: uuid.UUID,
    db: DB,
    user: Streamer,
    quality: Quality = None,
    bitrate: Annotated[int | None, Query(ge=32, le=512)] = None,
    formats: Formats = None,
    device_id: uuid.UUID | None = None,
) -> FileResponse:
    """The original file, or a cached transcode when the browser can't play it or a lower quality was asked for.

    ``formats`` lists the codecs the client can play (``flac,opus,aac,mp3``); without it the common browser set
    is assumed. ``X-Sonara-Transcoded`` names the codec and bitrate of a transcode.
    """
    track = browse.get_track(db, track_id)
    from sonara.services.compilations import service as compilations

    virtual = compilations.segment(db, track)
    if virtual is not None:
        # A part of a compilation: its span of the original, cut once and cached.
        path, media_type = compilations.segment_file(db, virtual)
        return FileResponse(path, media_type=media_type, content_disposition_type="inline",
                            headers={"Cache-Control": "private, max-age=3600", "Accept-Ranges": "bytes"})  # fmt: skip
    target = streaming.resolve(db, track)
    accept = {f.strip().lower() for f in formats.split(",") if f.strip()} if formats else None
    choice = transcode.plan(db, user, target.audio_file, quality=quality, bitrate=bitrate, accept=accept,
                            device_id=device_id)  # fmt: skip
    headers = {"Cache-Control": "private, max-age=3600", "Accept-Ranges": "bytes"}
    if choice.transcode:
        try:
            path = transcode.ensure(target.path, target.audio_file, choice)
        except ServiceUnavailable:
            if target.audio_file.codec not in (accept or streaming.BROWSER_PLAYABLE):
                raise
            headers["X-Sonara-Transcode-Unavailable"] = "true"  # fall back to the original
        else:
            headers["X-Sonara-Transcoded"] = f"{choice.codec}; {choice.bitrate_kbps} kbps"
            return FileResponse(
                path, media_type=choice.media_type, headers=headers, content_disposition_type="inline"
            )
    # FileResponse implements single and multi-range requests (206) and If-Range/ETag handling.
    return FileResponse(
        target.path, media_type=target.media_type, headers=headers, content_disposition_type="inline"
    )


class StreamInfoOut(Schema):
    url: str
    transcoded: bool
    quality: str
    codec: str
    bitrate_kbps: int | None
    lossless: bool
    sample_rate_hz: int | None
    reason: str


@router.get("/tracks/{track_id}/stream-info", response_model=StreamInfoOut)
def stream_info(
    track_id: uuid.UUID,
    db: DB,
    user: Streamer,
    quality: Quality = None,
    bitrate: Annotated[int | None, Query(ge=32, le=512)] = None,
    formats: Formats = None,
    device_id: uuid.UUID | None = None,
) -> StreamInfoOut:
    """What a stream request would send, without sending it (for quality badges in the player)."""
    track = browse.get_track(db, track_id)
    from sonara.services.compilations import service as compilations

    virtual = compilations.segment(db, track)
    if virtual is not None:
        source = browse.get_track(db, virtual.source_track_id)
        audio = streaming.resolve(db, source).audio_file
        return StreamInfoOut(url=f"/api/v1/tracks/{track_id}/stream", transcoded=False, quality="original",
                             codec=audio.codec, bitrate_kbps=audio.bitrate_kbps, lossless=audio.lossless,
                             sample_rate_hz=audio.sample_rate_hz, reason="segment")  # fmt: skip
    target = streaming.resolve(db, track)
    accept = {f.strip().lower() for f in formats.split(",") if f.strip()} if formats else None
    choice = transcode.plan(db, user, target.audio_file, quality=quality, bitrate=bitrate, accept=accept,
                            device_id=device_id)  # fmt: skip
    params = {k: v for k, v in {"quality": quality, "bitrate": bitrate, "formats": formats,
                                 "device_id": device_id}.items() if v is not None}  # fmt: skip
    query = ("?" + "&".join(f"{k}={v}" for k, v in params.items())) if params else ""
    return StreamInfoOut(
        url=f"/api/v1/tracks/{track_id}/stream{query}", transcoded=choice.transcode, quality=choice.quality,
        codec=choice.codec, bitrate_kbps=choice.bitrate_kbps, lossless=choice.lossless,
        sample_rate_hz=48000 if choice.transcode and choice.codec == "opus" else target.audio_file.sample_rate_hz,
        reason=choice.reason,
    )  # fmt: skip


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
    ids: Annotated[list[uuid.UUID] | None, Query(max_length=50)] = None,
) -> Page[AlbumOut]:
    """Albums, or with ``ids`` (up to 50) exactly those albums in the order given."""
    if ids:
        found, _rest = browse.list_albums(db, sort=sort, limit=len(ids), cursor=None, ids=ids)
        by_id = {s.album.id: s for s in found}
        return Page(
            items=[AlbumOut.from_summary(by_id[i]) for i in dict.fromkeys(ids) if i in by_id],
            next_cursor=None,
        )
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
def list_artists(
    db: DB, _: Viewer, limit: Limit = DEFAULT_LIMIT, cursor: Cursor = None,
    ids: Annotated[list[uuid.UUID] | None, Query(max_length=50)] = None,
) -> Page[ArtistOut]:  # fmt: skip
    """Artists, or with ``ids`` (up to 50) exactly those artists in the order given."""
    if ids:
        found, _rest = browse.list_artists(db, limit=len(ids), cursor=None, ids=ids)
        by_id = {s.artist.id: s for s in found}
        return Page(
            items=[ArtistOut.from_summary(by_id[i]) for i in dict.fromkeys(ids) if i in by_id],
            next_cursor=None,
        )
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
    from sonara.services.versions import prefs as version_prefs

    results = browse.search(db, q, limit=limit, prefs=version_prefs.load(db, user))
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
