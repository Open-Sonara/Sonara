"""Library browsing, search, streaming and artwork."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, Response
from pydantic import Field

from sonara.api.deps import DB, require
from sonara.api.v1._tracks import track_outs
from sonara.core.errors import NotFound
from sonara.core.pagination import DEFAULT_LIMIT, MAX_LIMIT
from sonara.models import Artwork, User
from sonara.schemas.common import Page, Schema
from sonara.schemas.library import (
    AlbumAppearanceOut,
    AlbumDetail,
    AlbumOut,
    ArtistDetail,
    ArtistOut,
    ArtworkColors,
    SearchOut,
    SearchTopOut,
    TrackOut,
)
from sonara.schemas.storage import TrackStorageOut
from sonara.services.library import artwork as artwork_service
from sonara.services.library import browse, streaming, transcode
from sonara.services.storage import media as storage_media

router = APIRouter(tags=["library"])
Quality = Annotated[
    Literal["original", "lossless", "high", "standard", "data_saver", "custom"] | None, Query()
]
Codec = Annotated[Literal["opus", "aac", "mp3"] | None, Query(description="Custom quality's codec")]
Formats = Annotated[str | None, Query(max_length=100, pattern=r"^[a-z0-9_,]+$")]
# Why the client wants the bytes (Phase 34): recorded as the traffic class of metered transfers.
Purpose = Annotated[
    Literal["stream", "prefetch", "offline", "sync"],
    Query(description="stream (playing now), prefetch (the next track, preloaded), offline (an offline download) "
                      "or sync (a library sync)"),
]  # fmt: skip
# Phase 36: the client says its connection is metered or saves data (the "automatic" playback mode then streams at
# data saver; other modes ignore it).
Metered = Annotated[bool, Query(description="The client's connection is metered or saves data (the automatic "
                                            "playback mode then uses data saver)")]  # fmt: skip
Viewer = Annotated[User, Depends(require("library.view"))]
Streamer = Annotated[User, Depends(require("library.stream"))]
StorageManager = Annotated[User, Depends(require("storage.manage"))]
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


@router.head("/tracks/{track_id}/stream", include_in_schema=False)
@router.get(
    "/tracks/{track_id}/stream",
    response_class=FileResponse,
    responses={200: {"content": {"audio/*": {}}}, 206: {"description": "Partial content"},
               307: {"description": "Direct streaming (a short-lived link to the file on its storage location) or the "
                                    "location's cloud gateway (a playback token)"}},
)  # fmt: skip
def stream_track(
    track_id: uuid.UUID,
    request: Request,
    db: DB,
    user: Streamer,
    quality: Quality = None,
    bitrate: Annotated[int | None, Query(ge=32, le=512)] = None,
    formats: Formats = None,
    device_id: uuid.UUID | None = None,
    proxy: Annotated[
        bool, Query(description="Never redirect to the storage location (direct streaming)")
    ] = False,
    purpose: Purpose = "stream",
    codec: Codec = None,
    metered: Metered = False,
) -> Response:
    """The original file, or a cached transcode when the browser can't play it or a lower quality was asked for.

    ``formats`` lists the codecs the client can play (``flac,opus,aac,mp3``); without it the common browser set
    is assumed. ``X-Sonara-Transcoded`` names the codec and bitrate of a transcode. Files on remote storage stream
    through Sonara with range support, or answer ``307`` to a short-lived link when their location streams direct,
    or to the location's cloud gateway with a playback token (``proxy=1`` prevents both); ``503 media_unavailable`` /
    ``409 media_archived`` when no copy can be read.

    Phase 34: every response but a redirect carries the media key as a strong ``ETag`` and in
    ``X-Sonara-Media-Key``; ``If-None-Match`` listing it answers ``304`` (nothing is sent). Copies are chosen for
    where the client is (each location's routing preference), and a stored variant is sent instead of an on-demand
    transcode when one is current (``X-Sonara-Variant``). ``codec`` applies to ``quality=custom``.

    Phase 36: the asset comes from the playback selection (the preferred asset; another present asset of the recording
    when every copy of it is unreachable and the listener's mode allows it; never a retired asset or a backup-only
    copy), and the listener's playback mode picks the quality when none is asked for (``metered``: the client's
    hint for the automatic mode). ``/stream-info`` says which asset and why.
    """
    track = browse.get_track(db, track_id)
    from sonara.services.compilations import service as compilations

    virtual = compilations.segment(db, track)
    if virtual is not None:
        # A part of a compilation: its span of the original, cut once and cached.
        path, media_type = compilations.segment_file(db, virtual)
        return FileResponse(path, media_type=media_type, content_disposition_type="inline",
                            headers={"Cache-Control": "private, max-age=3600", "Accept-Ranges": "bytes"})  # fmt: skip
    response: Response = streaming.respond(db, track, request, user=user, quality=quality, bitrate=bitrate,
                                           formats=formats, device_id=device_id, proxy=proxy, purpose=purpose,
                                           codec=codec if quality == "custom" else None, metered=metered)  # fmt: skip
    return response


def _absent(value: object) -> bool:
    return value is None


class StreamLocationOut(Schema):
    id: uuid.UUID
    name: str
    tier: str


class StreamInfoOut(Schema):
    url: str
    transcoded: bool
    quality: str
    codec: str
    bitrate_kbps: int | None
    lossless: bool
    sample_rate_hz: int | None
    reason: str
    # Phase 31, only on servers with an enabled remote storage location (left out otherwise, as before):
    delivery: Literal["local", "cached", "proxied", "direct", "gateway"] | None = Field(
        default=None, exclude_if=_absent
    )
    availability: Literal["available", "cached", "unavailable", "archived", "missing"] | None = Field(
        default=None, exclude_if=_absent
    )
    location: StreamLocationOut | None = Field(default=None, exclude_if=_absent)  # storage.manage only
    # Phase 34, only while stream authorization has something to enforce (allowances, protective actions, rate
    # limits, detection): whether the player may preload the next track, a lower quality an allowance asks for,
    # how the limit is counted (strict or estimated), and the bytes left of the tightest allowance.
    prefetch_allowed: bool | None = Field(default=None, exclude_if=_absent)
    quality_hint: Literal["high", "standard", "data_saver"] | None = Field(default=None, exclude_if=_absent)
    enforcement: Literal["strict", "estimated"] | None = Field(default=None, exclude_if=_absent)
    remaining_bytes: int | None = Field(default=None, exclude_if=_absent)
    # Phase 34: the key of what's sent (also the stream's strong ETag), the stored variant's profile when one is
    # sent, and where the server thinks the client is (only with remote storage, like the fields above).
    media_key: str
    variant: str | None = Field(default=None, exclude_if=_absent)
    network: Literal["local", "remote"] | None = Field(default=None, exclude_if=_absent)
    # Phase 36 (Sonara Quality): the asset whose bytes are sent (another asset of the recording on a fallback, or the
    # previous asset's stored variant while a promoted asset's are being made), the bit depth of a lossless delivery
    # (None for a lossy one), whether that lossless source is verified lossless (decisions 5) and, when analysed,
    # its authenticity verdict; whether it's a fallback and why; the listener's playback mode.
    audio_file_id: uuid.UUID
    bit_depth: int | None = None
    verified_lossless: bool = False
    authenticity: (
        Literal["no_indicators", "possible_lossy_origin", "likely_lossy_origin", "confirmed_by_source",
                "not_assessable"] | None
    ) = Field(default=None, exclude_if=_absent)  # fmt: skip
    fallback: bool = False
    fallback_reason: Literal["preferred_unreachable", "previous_variant"] | None = Field(
        default=None, exclude_if=_absent
    )
    mode: Literal["original", "highest_compatible", "balanced", "data_saver", "automatic", "custom"] = (
        "custom"
    )


def _storage_fields(
    db: DB, user: User, info: streaming.DeliveryInfo, network: str | None = None
) -> dict[str, Any]:
    """``delivery``, ``availability``, ``network`` and (for ``storage.manage``) ``location``, when remote storage is
    in use; ``variant`` whenever a stored variant would be sent."""
    out: dict[str, Any] = {"variant": info.variant}
    if not storage_media.remote_enabled(db):
        return out
    loc = info.location
    where = (
        StreamLocationOut(id=loc.id, name=loc.name, tier=loc.tier)
        if loc is not None and user.has_permission("storage.manage")
        else None
    )
    return {**out, "delivery": info.delivery, "availability": info.availability, "location": where,
            "network": network}  # fmt: skip


def _enforcement_fields(db: DB, request: Request, user: User, track_id: uuid.UUID, audio: Any, accept: set[str] | None,
                        *, transcoding: bool, device_id: uuid.UUID | None,
                        found: list[storage_media.Copy] | None = None) -> dict[str, Any]:  # fmt: skip
    """Phase 34: the stream authorization step as a dry run (raises the refusal a stream would get). ``found``: the
    selected asset's stream copies (Phase 36's selection), else the asset's."""
    from sonara.services.storage import enforce

    guard = enforce.guard_for(db, request, user=user, device_id=device_id, asset=audio, track_id=track_id,
                              preview=True)  # fmt: skip
    if guard is None or not guard.enforcing:
        return {}
    found = list(found) if found is not None else storage_media.copies(db, audio, purpose="stream")

    def delivery_of(c: storage_media.Copy) -> str:
        if c.local_path is not None:
            return "cached" if c.role == "cache" else "local"
        if not transcoding and storage_media.direct_allowed(db, c, audio, formats=accept):
            return "direct"
        return "proxied"

    guard.plan(found, delivery_of)
    return guard.info()


@router.get("/tracks/{track_id}/stream-info", response_model=StreamInfoOut)
def stream_info(
    track_id: uuid.UUID,
    request: Request,
    db: DB,
    user: Streamer,
    quality: Quality = None,
    bitrate: Annotated[int | None, Query(ge=32, le=512)] = None,
    formats: Formats = None,
    device_id: uuid.UUID | None = None,
    purpose: Purpose = "stream",
    codec: Codec = None,
    metered: Metered = False,
) -> StreamInfoOut:
    """What a stream request would send, without sending it (for quality badges in the player, and for the player
    to decide what to do when a stream fails). Never contacts a storage provider. ``purpose`` is carried into
    ``url`` when it isn't ``stream``.

    Phase 36: the asset the same selection as ``/stream`` chose (``audio_file_id``, ``fallback``,
    ``fallback_reason``), the truth about what's sent (``lossless`` only for a lossless delivery, ``bit_depth`` only
    then, ``verified_lossless`` and ``authenticity`` from Sonara Quality's analysis) and the listener's ``mode``."""
    from sonara.services.library import media_key as keys
    from sonara.services.quality import playback

    network = streaming.request_network(request)
    track = browse.get_track(db, track_id)
    from sonara.services.compilations import service as compilations

    accept = {f.strip().lower() for f in formats.split(",") if f.strip()} if formats else None
    virtual = compilations.segment(db, track)
    if virtual is not None:
        source = browse.get_track(db, virtual.source_track_id)
        audio = streaming.source_file(db, source)
        info = streaming.delivery(db, source, transcoding=True, formats=accept, network=network)
        mode = playback.policy(db, user).mode
        return StreamInfoOut(url=f"/api/v1/tracks/{track_id}/stream", transcoded=False, quality="original",
                             codec=audio.codec, bitrate_kbps=audio.bitrate_kbps, lossless=audio.lossless,
                             sample_rate_hz=audio.sample_rate_hz, reason="segment",
                             media_key=keys.media_key(audio, f"seg{virtual.start_ms}-{virtual.end_ms}"),
                             audio_file_id=audio.id, mode=mode,
                             **playback.stream_facts(db, audio, lossless=bool(audio.lossless)),
                             **_storage_fields(db, user, info, network))  # fmt: skip
    chosen = playback.pick(db, user, track, network=network, metered=metered)
    audio = chosen.audio
    limits = _enforcement_fields(
        db, request, user, track.id, audio, accept, transcoding=False, device_id=device_id, found=chosen.found
    )
    wanted = streaming.lower_quality(quality, limits.get("quality_hint"))
    choice = transcode.plan(db, user, audio, quality=wanted, bitrate=bitrate, accept=accept, device_id=device_id,
                            network=network, codec=codec if quality == "custom" else None, metered=metered)  # fmt: skip
    info = streaming.delivery(db, track, transcoding=choice.transcode, formats=accept, network=network,
                              profile_key=choice.profile_key, pick=chosen)  # fmt: skip
    sent = info.source or audio  # the previous asset when its stored variant is what's sent
    lossless = choice.lossless if choice.transcode else bool(sent.lossless)
    reason = "previous_variant" if info.source is not None else chosen.choice.fallback_reason
    params = {k: v for k, v in {"quality": quality, "bitrate": bitrate, "formats": formats, "device_id": device_id,
                                 "codec": codec, "purpose": purpose if purpose != "stream" else None,
                                 "metered": "true" if metered else None}.items()
              if v is not None}  # fmt: skip
    query = ("?" + "&".join(f"{k}={v}" for k, v in params.items())) if params else ""
    return StreamInfoOut(
        url=f"/api/v1/tracks/{track_id}/stream{query}", transcoded=choice.transcode, quality=choice.quality,
        codec=choice.codec, bitrate_kbps=choice.bitrate_kbps, lossless=lossless,
        sample_rate_hz=48000 if choice.transcode and choice.codec == "opus" else (
            choice.sample_rate_hz if choice.transcode and choice.sample_rate_hz else sent.sample_rate_hz),
        reason=choice.reason, media_key=keys.media_key(sent, choice.encoding),
        audio_file_id=sent.id, fallback=reason is not None, fallback_reason=reason, mode=chosen.policy.mode,
        **playback.stream_facts(db, sent, lossless=lossless),
        **_storage_fields(db, user, info, network), **limits,
    )  # fmt: skip


@router.get("/tracks/{track_id}/storage", response_model=TrackStorageOut)
def track_storage(track_id: uuid.UUID, db: DB, user: StorageManager) -> TrackStorageOut:
    """Where the track's file is stored: its primary copy, other copies and cache entry (``storage.manage``)."""
    track = browse.get_track(db, track_id)
    audio = streaming.primary_file(db, track)
    return TrackStorageOut.model_validate(storage_media.storage_detail(db, audio, actor=user))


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
    summary, tracks, appearances = browse.get_album_with_appearances(db, album_id)
    album = summary.album
    base = AlbumOut.from_summary(summary)
    artwork = db.get(Artwork, album.artwork_id) if album.artwork_id else None
    others = {o.id: o for o in track_outs(db, user, [t for t, _ in appearances])} if appearances else {}
    discs = [t.disc_number or 1 for t in tracks] + [r.disc_number or 1 for _, r in appearances]
    also = [
        AlbumAppearanceOut(
            track=others[t.id], disc_number=r.disc_number, track_number=r.track_number, source=r.source
        )
        for t, r in appearances
        if t.id in others
    ]
    return AlbumDetail(
        **base.model_dump(),
        release_date=album.release_date,
        label=album.label,
        total_discs=album.total_discs or max(discs, default=1),
        artwork_colors=ArtworkColors.from_artwork(artwork),
        tracks=track_outs(db, user, tracks),
        appearances=also,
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

    results = browse.search(db, q, limit=limit, prefs=version_prefs.load(db, user), user_id=user.id)
    return SearchOut(
        query=q,
        tracks=track_outs(db, user, results.tracks),
        albums=[AlbumOut.from_summary(a) for a in results.albums],
        artists=[ArtistOut.from_summary(a) for a in results.artists],
        top=SearchTopOut(kind=results.top[0], id=results.top[1]) if results.top else None,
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


class PublicArtworkLinkOut(Schema):
    url: str
    absolute: bool


@router.get("/artwork/{artwork_id}/public-link", response_model=PublicArtworkLinkOut)
def artwork_public_link(artwork_id: uuid.UUID, db: DB, _: Viewer) -> PublicArtworkLinkOut:
    """A link to this cover that works without signing in (signed, covers only), for places that load pictures
    themselves, such as a Discord status. Absolute when the server knows its public address (``SONARA_PUBLIC_URL``)."""
    from sonara.services import now_playing

    if db.get(Artwork, artwork_id) is None:
        raise NotFound("Artwork not found.")
    url = now_playing.artwork_link(artwork_id, public=True) or ""
    return PublicArtworkLinkOut(url=url, absolute=url.startswith(("https://", "http://")))
