"""Resolve a track to something playable, and answer stream requests.

Files in local libraries are sent with Starlette's ``FileResponse`` (ranges, ETag, If-Range), exactly as before
Sonara Storage. Files on remote locations (Phase 31) go through :mod:`sonara.services.storage.media`: a cached copy
is sent as a file, a remote copy streams direct (a redirect to a short-lived link) or proxied, and copies fail over
in order. Transcoding a remote file works from the cache or a staged copy.

Every stream request is metered (Phase 34, :mod:`sonara.services.storage.metering`): who it was for, its ``purpose`` as
the traffic class, and how it was delivered. Since Phase 43 that includes servers with only local folders, unless
``insights.meter_local_streams`` is off; being counted changes nothing about the answer.

Phase 34: copies are ordered for where the client is (``core.network.client_network`` and each location's routing
preference; unchanged while every location is at "allow"), a stored streaming variant is sent instead of an
on-demand transcode when one is current, and every response carries the stable media key as its strong ``ETag``
(``If-None-Match`` with it answers ``304`` before any bytes are sent).

Phase 36 (Sonara Quality): the asset to play comes from one selection function, ``quality.playback.pick``, used by
:func:`respond` and :func:`delivery` alike: the preferred asset's copies (never a backup-only or protected backup
copy), then another present asset of the recording when every copy of the preferred one is unreachable and the
listener's mode allows it. The playback mode maps onto the transcode qualities (``transcode.preferred_quality``).
While a promoted asset's streaming variants are being made, the previous asset's current variant may still be sent
(``quality.variants.previous_source``). What a stream request actually sent is remembered for the listening report
(``listening_events.delivered``).
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, PathNotAllowed, ServiceUnavailable
from sonara.core.paths import safe_join
from sonara.models import (
    AudioFile,
    AudioVariant,
    MediaAssetLocation,
    StorageLocation,
    Track,
    User,
    VirtualTrack,
)
from sonara.services.library import media_key as keys
from sonara.services.storage import media

logger = logging.getLogger(__name__)

_CONTENT_TYPES = {
    ("mp3", "mp3"): "audio/mpeg",
    ("flac", "flac"): "audio/flac",
    ("flac", "ogg"): "audio/ogg",
    ("aac", "mp4"): "audio/mp4",
    ("alac", "mp4"): "audio/mp4",
    ("aac", "adts"): "audio/aac",
    ("opus", "ogg"): "audio/ogg",
    ("vorbis", "ogg"): "audio/ogg",
    ("pcm", "wav"): "audio/wav",
    ("pcm", "aiff"): "audio/aiff",
    ("wma", "asf"): "audio/x-ms-wma",
    ("wma_lossless", "asf"): "audio/x-ms-wma",
}

# Codecs every mainstream browser decodes natively. ALAC plays in Safari only; others need
# transcoding, which arrives in Phase 8.
BROWSER_PLAYABLE = frozenset({"mp3", "aac", "flac", "opus", "vorbis", "pcm"})
PARTIALLY_PLAYABLE = frozenset({"alac"})


def playability(codec: str) -> str:
    if codec in BROWSER_PLAYABLE:
        return "native"
    if codec in PARTIALLY_PLAYABLE:
        return "some_browsers"
    return "requires_transcoding"


def media_type(audio: AudioFile) -> str:
    return _CONTENT_TYPES.get((audio.codec, audio.container), "application/octet-stream")


@dataclass(frozen=True, slots=True)
class StreamTarget:
    path: Path
    media_type: str
    audio_file: AudioFile


def primary_file(db: Session, track: Track) -> AudioFile:
    audio = db.get(AudioFile, track.primary_audio_file_id) if track.primary_audio_file_id else None
    if audio is None:
        raise NotFound("The audio file for this track is not available.")
    return audio


def resolve(db: Session, track: Track) -> StreamTarget:
    """The track's file in a local library. A file on a remote location has no path: it raises
    :class:`~sonara.services.storage.media.MediaUnavailable` (use :func:`local_target` to read it)."""
    return resolve_file(db, primary_file(db, track))


def resolve_file(db: Session, audio: AudioFile, *, retired: bool = False) -> StreamTarget:
    """One audio file in a local library (:func:`resolve` for any asset of a track, Phase 36). ``retired``: a retired
    asset may be read too (a Quality manager streaming it on purpose)."""
    if audio.status != "present" and not (retired and audio.status == "retired"):
        raise NotFound("The audio file for this track is not available.")
    if media.is_remote_root(audio.library_root):
        raise media.MediaUnavailable("unavailable", "This file is stored remotely and has no local path.")
    try:
        path = safe_join(Path(audio.library_root.path), audio.relative_path)
    except PathNotAllowed as exc:
        raise NotFound("The audio file for this track is not available.") from exc
    if not path.is_file():
        raise NotFound("The audio file for this track is missing on disk. A rescan will update the library.")
    return StreamTarget(path, media_type(audio), audio)


def _has_copies(db: Session, audio: AudioFile) -> bool:
    return bool(db.scalar(select(exists().where(
        MediaAssetLocation.asset_type == "audio", MediaAssetLocation.asset_id == audio.id,
        MediaAssetLocation.state.in_(("present", "archived", "restoring"))))))  # fmt: skip


def source_file(db: Session, track: Track) -> AudioFile:
    """The track's file, checked like before for local libraries (present and on disk, else ``404``) unless another
    copy of it exists. Remote files are checked when they're read."""
    audio = primary_file(db, track)
    if media.is_remote_root(audio.library_root):
        return audio
    try:
        return resolve(db, track).audio_file
    except NotFound:
        if _has_copies(db, audio):
            return audio
        raise


@contextmanager
def local_target(
    db: Session, track: Track, *, purpose: str = "stream", audio: AudioFile | None = None
) -> Iterator[StreamTarget]:
    """A local file of the track for the ``with`` block (FFmpeg cuts, clips and transcodes): the local file itself,
    or a cached or staged copy of a remote one (``media.local_file``), removed afterwards. ``audio``: another asset of
    the track than its primary file (Phase 36: the asset the selection chose, a retired one only for a manager)."""
    chosen = audio is not None
    audio = audio if audio is not None else primary_file(db, track)
    target: StreamTarget | None = None
    if not media.is_remote_root(audio.library_root):
        try:
            target = resolve_file(db, audio, retired=chosen)
        except NotFound:
            if not _has_copies(db, audio):
                raise
    if target is not None:
        yield target
        return
    with media.local_file(db, audio, purpose=purpose) as path:
        yield StreamTarget(path, media_type(audio), audio)


def _local_only(audio: AudioFile, found: list[media.Copy]) -> bool:
    """The file has just its primary copy, in a local library: everything works exactly as before Phase 31."""
    return len(found) == 1 and found[0].role == "primary" and not media.is_remote_root(audio.library_root)


def _accept(formats: str | None) -> set[str] | None:
    return {f.strip().lower() for f in formats.split(",") if f.strip()} if formats else None


# --- stream requests ----------------------------------------------------------------------------------------------


def request_network(request: Any) -> media.Network | None:
    """``local`` or ``remote`` for a request's client (None without a request)."""
    if request is None or not hasattr(request, "headers"):
        return None
    from sonara.core.network import client_network

    return client_network(request)


def _keyed(response: Any, key: str) -> Any:
    """Every non-redirect stream response carries the media key (strong ETag and ``X-Sonara-Media-Key``)."""
    if getattr(response, "status_code", 200) not in (301, 302, 303, 307, 308):
        response.headers["etag"] = keys.etag(key)
        response.headers["x-sonara-media-key"] = key
    return response


def _not_modified(key: str, headers: dict[str, str]) -> Any:
    from starlette.responses import Response

    return Response(status_code=304, headers={"ETag": keys.etag(key), "X-Sonara-Media-Key": key,
                                              "Cache-Control": headers["Cache-Control"]})  # fmt: skip


def variant_targets(
    db: Session, variant: AudioVariant, network: media.Network | None
) -> list[media.Copy | Path]:
    """Where a stored variant can be read, best first for ``network``: its file in this server's variant folder (a
    ``Path``, ranked like a cached copy: "allow") and its copies on storage locations (healthy ones), ordered by
    location priority and then by routing preference like the original's copies. Never a copy on a backup-only
    location (Phase 36, ``playback_allowed`` false)."""
    from sonara.services.storage import variants

    found: list[media.Copy] = []
    for row, location in variants.remote_copies(db, variant):
        if location.playback_allowed is False:
            continue
        local = media._is_local(db, location)
        local_path = None
        if local:
            if not location.base_path:
                continue
            try:
                local_path = safe_join(Path(location.base_path), row.object_key)
            except PathNotAllowed:
                continue
        found.append(media.Copy(location=location, key=row.object_key, role="secondary", local_path=local_path,
                                size=row.size_bytes, etag=row.etag, version=row.object_version, archived=False,
                                preferred=row.preferred_for_streaming,
                                healthy=local or media._healthy(db, location), copy_id=row.id))  # fmt: skip
    found = sorted((c for c in found if c.readable), key=lambda c: (c.location.priority, c.location.name))
    if network is not None:
        found = media.route_by_network(found, network)
    path = variants.local_file(variant)
    if path is None:
        return list(found)
    preferred = sum(1 for c in found if network is not None and media.route_rank(c.location, network) == 0)
    return [*found[:preferred], path, *found[preferred:]]


def _serve_variant(db: Session, audio: AudioFile, choice: Any, request: Any, *, user: User, key: str,
                   network: media.Network | None, allow_direct: bool, headers: dict[str, str], meter: Any = None,
                   guard: Any = None) -> Any:  # fmt: skip
    """The stored variant for this plan's profile as a response, or None (none current, or none readable now).
    ``meter`` and ``guard`` (Phase 34) count it like any other delivery: a file from this server (``transcoded``, as
    it isn't the original), a direct link or a proxied stream of a copy on a storage location."""
    from sonara.services.storage import metering, variants
    from sonara.services.storage.base import StorageError

    if choice.profile_key is None:
        return None
    variant = variants.best_for(db, audio.id, choice.profile_key)
    if variant is None:
        return None
    out = {**headers, "X-Sonara-Transcoded": choice.label, "X-Sonara-Variant": variant.profile_key}
    for c in variant_targets(db, variant, network):
        if isinstance(c, Path) or c.local_path is not None:
            local = c if isinstance(c, Path) else c.local_path
            if local is not None and local.is_file():
                location = None if isinstance(c, Path) else c.location
                response = metering.file_response(local, meter=meter, location_id=location.id if location else None,
                                                  delivery="transcoded", media_type=choice.media_type, headers=out,
                                                  content_disposition_type="inline")  # fmt: skip
                return (
                    guard.serve_file(response, location, "local", cloud=False)
                    if guard is not None
                    else response
                )
            continue
        try:
            return media.stream_object(db, c.location, c.key, request, user=user, media_type=str(choice.media_type),
                                       size=c.size, etag=c.etag, allow_direct=allow_direct, headers=out,
                                       meter=meter, guard=guard, entity_tag=key)  # fmt: skip
        except StorageError as exc:
            logger.info("variant copy not streamed; trying the next one",
                        extra={"variant_id": str(variant.id), "location_id": str(c.location.id), "error": exc.code})  # fmt: skip
    return None


@dataclass
class Authorized:
    """What a stream request may send, decided before anything is: the asset the playback selection chose and its
    copies (``chosen``: ``quality.playback.Pick``; ``found`` as the guard planned them), the meter (None on a server
    that meters nothing), the guard (None when nothing is enforced), the transcode plan (``choice``), the accepted
    codecs and where the client is. :func:`respond` answers from it; Phase 39's live transcodes from an offset
    (``services.subsonic.media``) use it so they choose, meter and guard exactly like a stream request."""

    chosen: Any
    audio: AudioFile
    found: list[media.Copy]
    meter: Any
    guard: Any
    choice: Any
    accept: set[str] | None
    network: media.Network | None

    @property
    def local_only(self) -> bool:
        return _local_only(self.audio, self.found)

    def transcode_source(self) -> tuple[media.Copy | None, uuid.UUID | None]:
        """The copy a transcode is made from, and the storage location its bytes are metered against (as
        :func:`respond` counts an on-demand transcode)."""
        if self.local_only:
            return self.found[0], self.found[0].location.id
        return next((c for c in self.found if c.readable), None), self.audio.library_root.storage_location_id

    def guard_transcode(self, response: Any) -> Any:
        """A transcode Sonara sends, counted by the guard when there is one (like :func:`respond`'s)."""
        return _guarded(self.guard, response, self.transcode_source()[0], "transcoded")


def authorize(
    db: Session,
    track: Track,
    request: Any,
    *,
    user: User,
    quality: str | None = None,
    bitrate: int | None = None,
    formats: str | None = None,
    device_id: uuid.UUID | None = None,
    proxy: bool = False,
    purpose: str = "stream",
    network: media.Network | None = None,
    codec: str | None = None,
    audio_file_id: uuid.UUID | None = None,
    metered: bool = False,
    playing: uuid.UUID | None = None,
) -> Authorized:
    """The first steps of a stream request (see :func:`respond`): pick the asset, meter it, authorize it (Phase 34's
    guard may refuse here, or lower the quality) and plan what is sent. ``playing``: the track that plays when it
    isn't ``track`` itself (a part of it, :func:`respond_part`); its playback reports keep the stream's lease."""
    from sonara.services.library import transcode
    from sonara.services.quality import playback
    from sonara.services.storage import enforce, metering, streams

    net = network if network is not None else request_network(request)
    accept = _accept(formats)
    chosen = playback.pick(db, user, track, network=net, audio_file_id=audio_file_id, metered=metered)
    audio, found = chosen.audio, chosen.found
    meter = (
        metering.meter_for(request, user=user, purpose=purpose, device_id=device_id, media_type="audio",
                           duration_s=(audio.duration_ms or 0) / 1000 or None, bitrate_kbps=audio.bitrate_kbps)
        if metering.wanted(db)
        else None
    )  # fmt: skip
    # Phase 34: the stream authorization step (None on a local-only server without allowances, protective actions,
    # rate limits or detection: everything below is then exactly as before).
    guard = enforce.guard_for(
        db, request, user=user, device_id=device_id, asset=audio, track_id=playing or track.id
    )
    if guard is not None:
        found = guard.plan(found, lambda c: _delivery_of(db, c, audio, accept, proxy=proxy, request=request))
        quality = lower_quality(quality, guard.quality)
    elif meter is not None and purpose == "stream" and getattr(request, "method", "GET") == "GET":
        streams.seen(
            user.id, track.id, remote=net == "remote"
        )  # no lease to count: for the number of streams
    choice = transcode.plan(db, user, audio, quality=quality, bitrate=bitrate, accept=accept, device_id=device_id,
                            network=net, codec=codec, metered=metered)  # fmt: skip
    return Authorized(chosen=chosen, audio=audio, found=found, meter=meter, guard=guard, choice=choice,
                      accept=accept, network=net)  # fmt: skip


def respond(
    db: Session,
    track: Track,
    request: Any,
    *,
    user: User,
    quality: str | None = None,
    bitrate: int | None = None,
    formats: str | None = None,
    device_id: uuid.UUID | None = None,
    proxy: bool = False,
    purpose: str = "stream",
    network: media.Network | None = None,
    codec: str | None = None,
    audio_file_id: uuid.UUID | None = None,
    metered: bool = False,
) -> Any:
    """Answer ``GET``/``HEAD /tracks/{id}/stream``: the original (local file, cached copy, direct link, gateway or
    proxied stream), a stored variant, or a cached transcode. ``proxy`` (``?proxy=1``) never redirects. ``purpose``
    (``stream``, ``prefetch``, ``offline``, ``sync``) is recorded as the traffic class; ``network`` defaults to where the request comes from.

    Phase 36: the asset comes from ``quality.playback.pick`` (the preferred one, or another present asset of the
    recording when it can't be reached); ``audio_file_id`` streams one asset on purpose (``GET
    /audio-files/{id}/stream``); ``metered`` is the client's hint for the "automatic" playback mode."""
    from sonara.services.library import transcode
    from sonara.services.quality import playback
    from sonara.services.storage import metering, variants

    authorized = authorize(db, track, request, user=user, quality=quality, bitrate=bitrate, formats=formats,
                           device_id=device_id, proxy=proxy, purpose=purpose, network=network, codec=codec,
                           audio_file_id=audio_file_id, metered=metered)  # fmt: skip
    net, accept, chosen = authorized.network, authorized.accept, authorized.chosen
    audio, found, meter, guard = authorized.audio, authorized.found, authorized.meter, authorized.guard
    choice = authorized.choice
    key = keys.media_key(audio, choice.encoding)
    headers = {"Cache-Control": "private, max-age=3600", "Accept-Ranges": "bytes"}
    if request is not None and keys.not_modified(request.headers.get("if-none-match"), key):
        return _not_modified(key, headers)
    # Phase 36: what was sent, for the listening report (a listener's own plays; not an asset streamed on purpose)
    capture = audio_file_id is None and purpose != "sync" and getattr(request, "method", "GET") == "GET"

    def sent(response: Any, response_key: str, *, transcoded: bool, source: AudioFile = audio,
             reason: str | None = None) -> Any:  # fmt: skip
        if capture:
            pick_choice = chosen.choice
            if source.id != audio.id:
                pick_choice = playback.PlaybackChoice(source.id, None, fallback=True, fallback_reason=reason,
                                                      quality=pick_choice.quality)  # fmt: skip
            lossless = choice.lossless if transcoded else bool(source.lossless)
            playback.remember(user.id, track.id, playback.delivered(
                pick_choice, codec=choice.codec if transcoded else source.codec,
                transcoded_quality=choice.quality if transcoded else None, network=net,
                bit_depth=source.bit_depth, lossless=lossless,
                sample_rate_hz=_sent_rate(choice, source) if transcoded else source.sample_rate_hz),
                players=playback.request_keys(request, device_id))  # fmt: skip
        return _keyed(response, response_key)

    if choice.transcode:
        served = _serve_variant(db, audio, choice, request, user=user, key=key, network=net,
                                allow_direct=not proxy, headers=headers, meter=meter, guard=guard)  # fmt: skip
        if served is not None:
            return sent(served, key, transcoded=True)
        previous = _previous_source(db, audio, choice)
        if previous is not None:
            previous_key = keys.media_key(previous, choice.encoding)
            served = _serve_variant(db, previous, choice, request, user=user, key=previous_key, network=net,
                                    allow_direct=not proxy, headers=headers, meter=meter, guard=guard)  # fmt: skip
            if served is not None:
                return sent(served, previous_key, transcoded=True, source=previous, reason="previous_variant")
    if _local_only(audio, found):
        location_id = found[0].location.id
        target = resolve_file(db, audio, retired=chosen.authorized)
        if choice.transcode:
            try:
                path = transcode.ensure(target.path, target.audio_file, choice)
            except ServiceUnavailable:
                if target.audio_file.codec not in (accept or BROWSER_PLAYABLE):
                    raise
                headers["X-Sonara-Transcode-Unavailable"] = "true"  # fall back to the original
                key = keys.media_key(audio)
            else:
                if choice.profile_key:
                    variants.after_transcode(db, audio, choice.profile_key)
                headers["X-Sonara-Transcoded"] = choice.label
                return sent(_guarded(guard, metering.file_response(
                    path, meter=meter, location_id=location_id, delivery="transcoded", media_type=choice.media_type,
                    headers=headers, content_disposition_type="inline"), found[0], "transcoded"), key,
                    transcoded=True)  # fmt: skip
        # FileResponse implements single and multi-range requests (206) and If-Range/ETag handling.
        return sent(_guarded(guard, metering.file_response(
            target.path, meter=meter, location_id=location_id, delivery="local", media_type=target.media_type,
            headers=headers, content_disposition_type="inline"), found[0], "local"), key, transcoded=False)  # fmt: skip

    if choice.transcode:
        transcoded = transcode.cached(audio, choice)
        try:
            if transcoded is None:
                with local_target(db, track, purpose="transcode", audio=audio) as target:
                    transcoded = transcode.ensure(target.path, audio, choice)
        except ServiceUnavailable:
            if audio.codec not in (accept or BROWSER_PLAYABLE):
                raise
            headers["X-Sonara-Transcode-Unavailable"] = "true"
            key = keys.media_key(audio)
        else:
            if choice.profile_key:
                variants.after_transcode(db, audio, choice.profile_key)
            headers["X-Sonara-Transcoded"] = choice.label
            source = next((c for c in found if c.readable), None)
            return sent(_guarded(guard, metering.file_response(
                transcoded, meter=meter, location_id=audio.library_root.storage_location_id, delivery="transcoded",
                media_type=choice.media_type, headers=headers, content_disposition_type="inline"), source,
                "transcoded"), key, transcoded=True)  # fmt: skip
    return sent(media.stream_response(db, audio, request, user=user, formats=accept, allow_direct=not proxy,
                                      headers=headers, found=found, meter=meter, guard=guard, entity_tag=key),
                key, transcoded=False)  # fmt: skip


def respond_part(
    db: Session,
    track: Track,
    virtual: VirtualTrack,
    request: Any,
    *,
    user: User,
    device_id: uuid.UUID | None = None,
    purpose: str = "stream",
    attachment: Callable[[Path], str] | None = None,
) -> Any:
    """A part of a compilation (``track``, a span of another recording's file) as a stream: cut once, cached and sent
    like a transcode of its original, so it's authorized, metered and remembered as one. ``attachment`` makes the
    ``Content-Disposition`` of a download from the file (else it plays inline)."""
    from sonara.services.compilations import service as compilations
    from sonara.services.quality import playback
    from sonara.services.storage import metering

    original = db.get(Track, virtual.source_track_id)
    if original is None:
        raise NotFound("The recording this part comes from is gone.")
    authorized = authorize(
        db, original, request, user=user, device_id=device_id, purpose=purpose, playing=track.id
    )
    path, kind = compilations.segment_file(db, virtual)
    headers = {"Cache-Control": "private, max-age=3600", "Accept-Ranges": "bytes"}
    if attachment is not None:
        headers["Content-Disposition"] = attachment(path)
    response = authorized.guard_transcode(metering.file_response(
        path, meter=authorized.meter, location_id=authorized.transcode_source()[1], delivery="transcoded",
        media_type=kind, headers=headers, content_disposition_type="inline"))  # fmt: skip
    if purpose != "sync" and getattr(request, "method", "GET") == "GET":
        audio = primary_file(db, original)  # what it was cut from
        codec = compilations.segment_codec(audio)
        own = codec == (audio.codec or "").lower() or codec == "flac"
        playback.remember(user.id, track.id, playback.delivered(
            playback.PlaybackChoice(audio.id, None), codec=codec, transcoded_quality=None if own else "high",
            network=authorized.network, bit_depth=audio.bit_depth, lossless=codec == "flac",
            sample_rate_hz=48000 if codec == "opus" and not own else audio.sample_rate_hz),
            players=playback.request_keys(request, device_id))  # fmt: skip
    return response


def _sent_rate(plan: Any, audio: AudioFile) -> int | None:
    """The sample rate of a transcode: Opus is always 48 kHz; otherwise the plan's, else the source's."""
    if plan.codec == "opus":
        return 48000
    return plan.sample_rate_hz or audio.sample_rate_hz


def _previous_source(db: Session, audio: AudioFile, plan: Any) -> AudioFile | None:
    """Phase 36: the asset whose current variant of the plan's profile is still sent while ``audio`` (just promoted)
    has none yet (``quality.variants.previous_source``); None otherwise. One indexed lookup, only when the plan has a
    variant profile and the asset has no current variant of it."""
    if not plan.transcode or not plan.profile_key:
        return None
    from sonara.services.quality import variants as quality_variants

    return quality_variants.previous_source(db, audio.id, plan.profile_key)


# --- Phase 34: stream authorization helpers -----------------------------------------------------------------------

_QUALITY_RANK = {"data_saver": 0, "standard": 1, "high": 2}


def lower_quality(requested: str | None, hint: str | None) -> str | None:
    """The requested quality, or an allowance's reduced quality when that's lower (never raises the quality)."""
    if hint is None:
        return requested
    if requested in _QUALITY_RANK and _QUALITY_RANK[requested] <= _QUALITY_RANK.get(hint, 0):
        return requested
    return hint


def _delivery_of(db: Session, copy: media.Copy, audio: AudioFile, accept: set[str] | None, *, proxy: bool,
                 request: Any) -> str:  # fmt: skip
    """How a copy would be delivered (the database only): a file, a direct link, or proxied."""
    if copy.local_path is not None:
        return "cached" if copy.role == "cache" else "local"
    if not proxy and getattr(request, "method", "GET") == "GET" and media.gateway_allowed(copy):
        return "gateway"
    if not proxy and getattr(request, "method", "GET") == "GET" and media.direct_allowed(db, copy, audio,
                                                                                          formats=accept):  # fmt: skip
        return "direct"
    return "proxied"


def _guarded(guard: Any, response: Any, copy: media.Copy | None, delivery: str) -> Any:
    """A file Sonara sends (a local file, a transcode), counted by the guard when there is one."""
    if guard is None:
        return response
    cloud = copy is not None and copy.remote
    return guard.serve_file(response, copy.location if copy is not None else None, delivery, cloud=cloud,
                            copy=copy if delivery != "transcoded" else None)  # fmt: skip


@dataclass(frozen=True)
class DeliveryInfo:
    delivery: media.Delivery
    availability: media.Availability
    location: StorageLocation | None
    variant: str | None = None
    # Phase 36: the asset whose bytes are sent when it isn't the selected one (the previous asset's variant while a
    # promoted asset's variants are being made); None: the selected asset.
    source: AudioFile | None = None


def _variant_delivery(db: Session, audio: AudioFile, profile_key: str | None,
                      network: media.Network | None) -> DeliveryInfo | None:  # fmt: skip
    from sonara.services.storage import variants

    variant = variants.best_for(db, audio.id, profile_key) if profile_key else None
    if variant is None:
        return None
    from sonara.services.storage import registry

    for c in variant_targets(db, variant, network):
        if isinstance(c, Path):
            return DeliveryInfo("local", "available", None, variant.profile_key)
        if c.local_path is not None:
            if c.local_path.is_file():
                return DeliveryInfo("local", "available", c.location, variant.profile_key)
            continue
        caps = {str(x) for x in registry.capabilities_for(db, c.location)}
        direct = media.direct_mode(c.location, playable=True) and "presigned_urls" in caps
        return DeliveryInfo("direct" if direct else "proxied", "available", c.location, variant.profile_key)
    return None


def delivery(
    db: Session,
    track: Track,
    *,
    transcoding: bool,
    formats: Collection[str] | None,
    network: media.Network | None = None,
    profile_key: str | None = None,
    pick: Any = None,
) -> DeliveryInfo:
    """How a stream request would deliver the track, without contacting any provider (the database, the circuit
    state and the cache index only). Raises like a stream request would when nothing can be read: ``404`` for a
    local file that's gone, :class:`MediaUnavailable` (503, or 409 when archived) otherwise. ``profile_key``: the
    plan's variant profile (a current stored variant is what would be sent). ``pick`` (Phase 36,
    ``quality.playback.Pick``): the selected asset and its copies (without it, the track's primary file)."""
    audio = pick.audio if pick is not None else primary_file(db, track)
    if transcoding:
        sent = _variant_delivery(db, audio, profile_key, network)
        if sent is not None:
            return sent
        if profile_key:
            from sonara.services.quality import variants as quality_variants

            previous = quality_variants.previous_source(db, audio.id, profile_key)
            sent = _variant_delivery(db, previous, profile_key, network) if previous is not None else None
            if sent is not None:
                return DeliveryInfo(
                    sent.delivery, sent.availability, sent.location, sent.variant, source=previous
                )
    found = pick.found if pick is not None else media.copies(db, audio, purpose="stream", network=network)
    if _local_only(audio, found):
        resolve_file(db, audio)
        return DeliveryInfo("local", "available", found[0].location)
    readable = [c for c in found if c.readable]
    state: media.Availability = (
        "cached" if readable and all(c.role == "cache" for c in readable) else "available"
    )
    for c in readable:
        if c.local_path is not None:
            if c.local_path.is_file():
                return DeliveryInfo("cached" if c.role == "cache" else "local", state, c.location)
            continue
        if not transcoding and media.gateway_allowed(c):
            return DeliveryInfo("gateway", state, c.location)
        if not transcoding and media.direct_allowed(db, c, audio, formats=formats):
            return DeliveryInfo("direct", state, c.location)
        return DeliveryInfo("proxied", state, c.location)
    raise media.nothing_readable(db, audio, found)


__all__ = [
    "BROWSER_PLAYABLE",
    "PARTIALLY_PLAYABLE",
    "Authorized",
    "DeliveryInfo",
    "StreamTarget",
    "authorize",
    "delivery",
    "local_target",
    "media_type",
    "playability",
    "primary_file",
    "request_network",
    "resolve",
    "resolve_file",
    "respond",
    "source_file",
    "variant_targets",
]
