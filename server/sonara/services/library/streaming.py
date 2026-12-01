"""Resolve a track to something playable, and answer stream requests.

Files in local libraries are sent with Starlette's ``FileResponse`` (ranges, ETag, If-Range), exactly as before
Sonara Storage. Files on remote locations (Phase 31) go through :mod:`sonara.services.storage.media`: a cached copy
is sent as a file, a remote copy streams direct (a redirect to a short-lived link) or proxied, and copies fail over
in order. Transcoding a remote file works from the cache or a staged copy.

On servers with an enabled remote location, every stream request is metered (Phase 34,
:mod:`sonara.services.storage.metering`): who it was for, its ``purpose`` as the traffic class, and how it was delivered.
A local-only server meters nothing and answers exactly as before.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Collection, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, PathNotAllowed, ServiceUnavailable
from sonara.core.paths import safe_join
from sonara.models import AudioFile, MediaAssetLocation, StorageLocation, Track, User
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
    audio = primary_file(db, track)
    if audio.status != "present":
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
def local_target(db: Session, track: Track, *, purpose: str = "stream") -> Iterator[StreamTarget]:
    """A local file of the track for the ``with`` block (FFmpeg cuts, clips and transcodes): the local file itself,
    or a cached or staged copy of a remote one (``media.local_file``), removed afterwards."""
    audio = primary_file(db, track)
    target: StreamTarget | None = None
    if not media.is_remote_root(audio.library_root):
        try:
            target = resolve(db, track)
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
) -> Any:
    """Answer ``GET``/``HEAD /tracks/{id}/stream``: the original (local file, cached copy, direct link or proxied
    stream), or a cached transcode. ``proxy`` (``?proxy=1``) never redirects. ``purpose`` (``stream``, ``prefetch``,
    ``offline``, ``sync``) is recorded as the traffic class when the server meters transfers."""
    from sonara.services.library import transcode
    from sonara.services.storage import enforce, metering

    audio = primary_file(db, track)
    found = media.copies(db, audio, purpose="stream")
    accept = _accept(formats)
    headers = {"Cache-Control": "private, max-age=3600", "Accept-Ranges": "bytes"}
    meter = (
        metering.meter_for(request, user=user, purpose=purpose, device_id=device_id, media_type="audio",
                           duration_s=(audio.duration_ms or 0) / 1000 or None, bitrate_kbps=audio.bitrate_kbps)
        if media.remote_enabled(db)
        else None
    )  # fmt: skip
    # Phase 34: the stream authorization step (None on a local-only server without allowances, protective actions,
    # rate limits or detection: everything below is then exactly as before).
    guard = enforce.guard_for(db, request, user=user, device_id=device_id, asset=audio, track_id=track.id)
    if guard is not None:
        found = guard.plan(found, lambda c: _delivery_of(db, c, audio, accept, proxy=proxy, request=request))
        quality = lower_quality(quality, guard.quality)
    if _local_only(audio, found):
        location_id = found[0].location.id
        target = resolve(db, track)
        choice = transcode.plan(db, user, target.audio_file, quality=quality, bitrate=bitrate, accept=accept,
                                device_id=device_id)  # fmt: skip
        if choice.transcode:
            try:
                path = transcode.ensure(target.path, target.audio_file, choice)
            except ServiceUnavailable:
                if target.audio_file.codec not in (accept or BROWSER_PLAYABLE):
                    raise
                headers["X-Sonara-Transcode-Unavailable"] = "true"  # fall back to the original
            else:
                headers["X-Sonara-Transcoded"] = f"{choice.codec}; {choice.bitrate_kbps} kbps"
                return _guarded(guard, metering.file_response(
                    path, meter=meter, location_id=location_id, delivery="transcoded", media_type=choice.media_type,
                    headers=headers, content_disposition_type="inline"), found[0], "transcoded")  # fmt: skip
        # FileResponse implements single and multi-range requests (206) and If-Range/ETag handling.
        return _guarded(guard, metering.file_response(
            target.path, meter=meter, location_id=location_id, delivery="local", media_type=target.media_type,
            headers=headers, content_disposition_type="inline"), found[0], "local")  # fmt: skip

    choice = transcode.plan(
        db, user, audio, quality=quality, bitrate=bitrate, accept=accept, device_id=device_id
    )
    if choice.transcode:
        transcoded = transcode.cached(audio, choice)
        try:
            if transcoded is None:
                with local_target(db, track, purpose="transcode") as target:
                    transcoded = transcode.ensure(target.path, audio, choice)
        except ServiceUnavailable:
            if audio.codec not in (accept or BROWSER_PLAYABLE):
                raise
            headers["X-Sonara-Transcode-Unavailable"] = "true"
        else:
            headers["X-Sonara-Transcoded"] = f"{choice.codec}; {choice.bitrate_kbps} kbps"
            source = next((c for c in found if c.readable), None)
            return _guarded(guard, metering.file_response(
                transcoded, meter=meter, location_id=audio.library_root.storage_location_id, delivery="transcoded",
                media_type=choice.media_type, headers=headers, content_disposition_type="inline"), source,
                "transcoded")  # fmt: skip
    return media.stream_response(db, audio, request, user=user, formats=accept, allow_direct=not proxy,
                                 headers=headers, found=found, meter=meter, guard=guard)  # fmt: skip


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
    location: StorageLocation


def delivery(
    db: Session,
    track: Track,
    *,
    transcoding: bool,
    formats: Collection[str] | None,
) -> DeliveryInfo:
    """How a stream request would deliver the track, without contacting any provider (the database, the circuit
    state and the cache index only). Raises like a stream request would when nothing can be read: ``404`` for a
    local file that's gone, :class:`MediaUnavailable` (503, or 409 when archived) otherwise."""
    audio = primary_file(db, track)
    found = media.copies(db, audio, purpose="stream")
    if _local_only(audio, found):
        resolve(db, track)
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
    "DeliveryInfo",
    "StreamTarget",
    "delivery",
    "local_target",
    "media_type",
    "playability",
    "primary_file",
    "resolve",
    "respond",
    "source_file",
]
