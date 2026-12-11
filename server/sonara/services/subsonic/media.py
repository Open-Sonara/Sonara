"""Subsonic media (Phase 39, B2): ``stream``, ``download``, ``getCoverArt``.

Streams and downloads go through Sonara's own stream path (``library.streaming``): the asset the playback selection
picks, metering, Phase 34's allowances, leases and protective actions, transcoding with its cache and stored
variants, ETags and ranges, and copies on storage locations (a redirect when the location streams direct). This
module only translates Subsonic's parameters into that path's arguments:

- ``format=raw``: the original, whatever its codec.
- ``maxBitRate`` (kbps, 0 = no limit): a limit the original already meets (its bitrate known and at most that, in
  the asked ``format`` if one is) sends the original; otherwise custom quality at that bitrate (32-512, snapped to
  Sonara's steps; a lossy original at or below it stays as it is).
- ``format`` ``mp3``, ``opus``, ``aac`` (``m4a`` = ``aac``): that codec, transcoded unless the original already is.
- Otherwise the person's own default quality. The codecs native apps play (:data:`NATIVE_CODECS`) are accepted, so
  FLAC and ALAC originals aren't transcoded for browser reasons.

Subsonic URLs carry no ``purpose`` and no Sonara session: the request is marked for the storage guard
(``request.state.stream_purpose``: ``stream``, or ``offline`` for downloads; ``request.state.stream_session``: the
app's credential and name, its "device" for stream leases).

``timeOffset`` (OpenSubsonic ``transcodeOffset``) is a live FFmpeg pipe from the resolved local source (the file, a
cached or staged copy of a remote one, or a virtual track's cut), started with ``-ss`` before ``-i`` and holding one of
the transcode slots while it runs; it is metered and guarded as an on-demand transcode. Nothing here counts a play.
"""

from __future__ import annotations

import io
import logging
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import uuid
import weakref
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any, cast
from urllib.parse import quote

import anyio
from sqlalchemy import select
from starlette.responses import FileResponse, Response
from starlette.types import Message, Receive, Scope, Send

from sonara.core.errors import ServiceUnavailable
from sonara.models import Artwork, AudioFile, Track, VirtualTrack
from sonara.services import demo
from sonara.services import playlists as playlist_service
from sonara.services.library import artwork as artwork_service
from sonara.services.library import browse, streaming, transcode
from sonara.services.subsonic import envelope, ids, visibility
from sonara.services.subsonic.context import Ctx
from sonara.services.subsonic.errors import (
    GENERIC,
    NOT_FOUND,
    SubsonicError,
    invalid,
    not_authorized,
    not_found,
)

logger = logging.getLogger("sonara.subsonic.media")

# What native Subsonic apps play as they are (``audio_files.codec`` names; ``pcm`` is WAV and AIFF).
NATIVE_CODECS = ("mp3", "aac", "alac", "flac", "opus", "vorbis", "pcm")
# Subsonic's ``format`` values Sonara transcodes to.
FORMAT_CODECS = {"mp3": "mp3", "opus": "opus", "aac": "aac", "m4a": "aac"}
MIN_KBPS, MAX_KBPS = 32, 512
LIVE_KBPS = 320  # a live pipe's bitrate when neither the plan nor maxBitRate gives one
CHUNK = 64 * 1024
STREAM_HEADERS = {"Cache-Control": "private, max-age=3600", "Accept-Ranges": "bytes"}
# getCoverArt's ids name albums, artists, tracks and playlists, whose art can change: cached for a day, not forever
# like the website's content-addressed /artwork/{id}.
COVER_CACHE = "private, max-age=86400"
_EXTENSIONS = {"opus": ".opus", "aac": ".m4a", "mp3": ".mp3", "flac": ".flac"}
_UNSAFE_NAME = re.compile(r"[\x00-\x1f\x7f]")


# --- parameters ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class StreamOptions:
    """``streaming.respond``'s arguments for one Subsonic request, plus the live pipe's."""

    quality: str | None
    bitrate: int | None
    codec: str | None  # the asked format's codec (mp3, opus, aac)
    formats: str
    offset_s: float
    estimate_length: bool
    cap_kbps: int | None  # maxBitRate, clamped


def _offset(ctx: Ctx) -> float:
    raw = ctx.params.str("timeOffset")
    if raw is None:
        return 0.0
    try:
        value = float(raw)
    except ValueError:
        raise invalid("timeOffset", "must be a number of seconds") from None
    if not math.isfinite(value) or value < 0:
        raise invalid("timeOffset", "must be a number of seconds")
    return value


def _codecs(ctx: Ctx, track: Track) -> set[str]:
    """Every codec the track's assets have (``format=raw`` accepts them all, so nothing is transcoded)."""
    return {
        str(c)
        for c in ctx.db.scalars(select(AudioFile.codec).where(AudioFile.track_id == track.id).distinct())
    }


def stream_options(ctx: Ctx, track: Track) -> StreamOptions:
    """Subsonic's ``format``, ``maxBitRate``, ``timeOffset`` and ``estimateContentLength`` (see the module)."""
    fmt = (ctx.params.str("format") or "").strip().lower()
    cap = ctx.params.int("maxBitRate", 0, min=0) or 0
    cap_kbps = max(MIN_KBPS, min(MAX_KBPS, cap)) if cap > 0 else None
    offset = _offset(ctx)
    estimate = ctx.params.bool("estimateContentLength")
    if fmt == "raw":
        everything = ",".join(sorted(set(NATIVE_CODECS) | _codecs(ctx, track)))
        return StreamOptions("original", None, None, everything, offset, estimate, cap_kbps)
    codec = FORMAT_CODECS.get(fmt)
    formats = codec or ",".join(NATIVE_CODECS)
    quality: str | None = None
    bitrate: int | None = None
    if cap > 0:
        source = track.primary_audio_file
        meets = (
            source is not None
            and source.bitrate_kbps is not None
            and 0 < source.bitrate_kbps <= cap
            and (codec is None or source.codec == codec)
        )
        quality, bitrate = ("original", None) if meets else ("custom", cap_kbps)
    return StreamOptions(quality, bitrate, codec, formats, offset, estimate, cap_kbps)


def mark(ctx: Ctx, purpose: str) -> None:
    """Tell the storage guard what this request is (``/rest`` URLs carry no ``purpose`` and no Sonara session): its
    traffic class, and the app's credential and name as the "device" whose stream lease it refreshes."""
    ctx.request.state.stream_purpose = purpose
    ctx.request.state.stream_session = f"subsonic:{ctx.credential.id}:{ctx.client}"


# --- stream and download ------------------------------------------------------------------------------------------


def stream(ctx: Ctx) -> Response:
    """``stream`` (``library.stream``, like ``/tracks/{id}/stream``). Never counts a play."""
    ctx.require("library.stream")
    track = visibility.get_visible_track(ctx, ctx.params.required("id"))
    options = stream_options(ctx, track)
    mark(ctx, "stream")
    from sonara.services.compilations import service as compilations

    virtual = compilations.segment(ctx.db, track)
    if options.offset_s > 0:
        return _live(ctx, track, virtual, options)
    if virtual is not None:
        # A part of a compilation: its span of the original, cut once and cached (like the website's stream).
        path, media_type = compilations.segment_file(ctx.db, virtual)
        return FileResponse(
            path, media_type=media_type, content_disposition_type="inline", headers=STREAM_HEADERS
        )
    response: Response = streaming.respond(ctx.db, track, ctx.request, user=ctx.user, quality=options.quality,
                                           bitrate=options.bitrate, formats=options.formats, purpose="stream",
                                           codec=options.codec)  # fmt: skip
    return response


def downloads_allowed(ctx: Ctx) -> bool:
    """``download`` works: ``library.stream``, the server's offline downloads switch on, not a demo guest."""
    from sonara.services.settings import AudioSettings, get_group

    return (
        ctx.can("library.stream")
        and not demo.is_guest(ctx.user)
        and get_group(ctx.db, "audio", AudioSettings).offline_downloads
    )


def download(ctx: Ctx) -> Response:
    """``download``: the original file as an attachment, metered as an offline download (``purpose`` ``offline``,
    which allowances may refuse). Ranges work. Never counts a play."""
    ctx.require("library.stream")
    if not downloads_allowed(ctx):
        raise not_authorized("Downloads aren't available on this server.")
    track = visibility.get_visible_track(ctx, ctx.params.required("id"))
    mark(ctx, "offline")
    from sonara.services.compilations import service as compilations

    virtual = compilations.segment(ctx.db, track)
    if virtual is not None:
        path, media_type = compilations.segment_file(ctx.db, virtual)
        name = f"{track.track_number or 1:02d} - {track.title}{path.suffix}"
        return FileResponse(path, media_type=media_type,
                            headers={**STREAM_HEADERS, "Content-Disposition": attachment(name)})  # fmt: skip
    everything = ",".join(sorted(set(NATIVE_CODECS) | _codecs(ctx, track)))
    response: Response = streaming.respond(ctx.db, track, ctx.request, user=ctx.user, quality="original",
                                           formats=everything, purpose="offline")  # fmt: skip
    if response.status_code < 300:
        response.headers["content-disposition"] = attachment(_file_name(track, response))
    return response


def _file_name(track: Track, response: Response) -> str:
    """The original file's name; another extension when an allowance had it transcoded (``X-Sonara-Transcoded``)."""
    audio = track.primary_audio_file
    relative = audio.relative_path if audio is not None else ""
    name = PurePosixPath(relative.replace("\\", "/")).name or f"{track.title}.audio"
    transcoded = response.headers.get("x-sonara-transcoded")
    if transcoded:
        extension = _EXTENSIONS.get(transcoded.split(";")[0].strip())
        if extension:
            name = str(PurePosixPath(name).with_suffix(extension))
    return name


def attachment(name: str) -> str:
    """``Content-Disposition: attachment`` with the name as ASCII and as UTF-8 (RFC 6266 / RFC 5987)."""
    clean = _UNSAFE_NAME.sub("", name).strip() or "audio"
    fallback = "".join(c if 32 <= ord(c) < 127 and c not in '"\\' else "_" for c in clean)
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(clean, safe='')}"


# --- live transcodes from an offset (transcodeOffset) ---------------------------------------------------------------


def _live_plan(choice: Any, options: StreamOptions, source: AudioFile | None) -> transcode.Plan:
    """The live pipe's encoding: the asked format, else the stream path's planned transcode, else MP3 at 320 kbps (or
    maxBitRate); never above a lossy original's own bitrate."""
    if choice is not None and choice.transcode and (options.codec is None or choice.codec == options.codec):
        return choice  # type: ignore[no-any-return]
    codec = options.codec or "mp3"
    kbps = options.cap_kbps or LIVE_KBPS
    if source is not None and not source.lossless and source.bitrate_kbps:
        kbps = min(kbps, max(MIN_KBPS, source.bitrate_kbps))
    kbps = transcode.snap_bitrate(kbps)
    return transcode.Plan(True, options.quality or "custom", codec, kbps, False, "a stream from a point in the song",
                          transcode.LIVE_MEDIA_TYPES[codec], _EXTENSIONS[codec].lstrip("."))  # fmt: skip


def _kept(path: Path) -> tuple[Path, Path | None]:
    """A staged download of a remote file is removed when its ``with`` block ends, before the live pipe has read it:
    keep a hard link (or a copy) of it under the transcode cache for the pipe, removed when the pipe ends (and trimmed
    with the cache if a crash leaves it behind). Other sources (the library file, a cached copy) are read in place."""
    from sonara.services.storage import config as storage_config

    try:
        path.resolve().relative_to(storage_config.staging_dir().resolve())
    except ValueError:
        return path, None
    live = transcode.cache_dir() / "live"
    live.mkdir(parents=True, exist_ok=True)
    target = live / f"{uuid.uuid4().hex}{path.suffix}"
    try:
        os.link(path, target)
    except OSError:
        shutil.copyfile(path, target)
    return target, target


def _check_offset(options: StreamOptions, duration_ms: int | None) -> None:
    if duration_ms is not None and options.offset_s * 1000 >= duration_ms:
        raise invalid("timeOffset", "is past the end of the song")


def _live(ctx: Ctx, track: Track, virtual: VirtualTrack | None, options: StreamOptions) -> Response:
    """``stream`` with ``timeOffset``: authorized, metered and guarded like an on-demand transcode, then FFmpeg."""
    head = ctx.request.method == "HEAD"
    binary = transcode.ffmpeg_binary()
    if binary is None:
        raise ServiceUnavailable(
            "Playing from a point in a song needs FFmpeg, which isn't installed on the server."
        )
    authorized: streaming.Authorized | None = None
    temp: Path | None = None
    source: Path | None = None
    if virtual is not None:
        from sonara.services.compilations import service as compilations

        duration_ms: int | None = virtual.end_ms - virtual.start_ms
        _check_offset(options, duration_ms)
        original = ctx.db.get(Track, virtual.source_track_id)
        plan = _live_plan(None, options, original.primary_audio_file if original is not None else None)
        if not head:
            source = compilations.segment_file(ctx.db, virtual)[0]
    else:
        duration_ms = track.duration_ms
        _check_offset(options, duration_ms)
        authorized = streaming.authorize(ctx.db, track, ctx.request, user=ctx.user, quality=options.quality,
                                         bitrate=options.bitrate, formats=options.formats, purpose="stream",
                                         codec=options.codec)  # fmt: skip
        if duration_ms is None:
            duration_ms = authorized.audio.duration_ms
            _check_offset(options, duration_ms)
        plan = _live_plan(authorized.choice, options, authorized.audio)
        if not head and authorized.local_only:
            source = streaming.resolve_file(
                ctx.db, authorized.audio, retired=authorized.chosen.authorized
            ).path
        elif not head:  # a remote file: a cached copy, or a staged download kept for the pipe
            with streaming.local_target(ctx.db, track, purpose="transcode", audio=authorized.audio) as target:
                source, temp = _kept(target.path)
    length = None
    if options.estimate_length and plan.bitrate_kbps and duration_ms:
        length = int(max(0.0, duration_ms / 1000 - options.offset_s) * plan.bitrate_kbps * 1000 / 8)
    label = f"{plan.codec}; lossless" if plan.lossless else f"{plan.codec}; {plan.bitrate_kbps} kbps"
    headers = {"Cache-Control": "no-store", "Accept-Ranges": "none", "X-Sonara-Transcoded": label}
    on_done = None
    if authorized is not None and authorized.meter is not None and not head:
        on_done = authorized.meter.served(authorized.transcode_source()[1], "transcoded")
    cleanup = _Cleanup(temp)
    try:
        command = transcode.live_command(binary, source, plan, offset_s=options.offset_s) if source else None
        response: Response = LiveTranscode(
            command, media_type=transcode.LIVE_MEDIA_TYPES[plan.codec], headers=headers, length=length,
            on_done=on_done, cleanup=cleanup, failed=_error_document(ctx),
        )  # fmt: skip
        if authorized is not None:
            response = authorized.guard_transcode(response)
        if command is not None:
            if not transcode.acquire_slot():
                raise ServiceUnavailable("The server is busy transcoding other tracks; try again shortly.")
            cleanup.slot = True
    except BaseException:
        cleanup()
        raise
    if authorized is not None and not head:
        _remember(ctx, track, authorized, plan)
    return response


def _remember(ctx: Ctx, track: Track, authorized: streaming.Authorized, plan: transcode.Plan) -> None:
    """What was sent, for the listening report (as ``streaming.respond`` remembers a transcode)."""
    from sonara.services.quality import playback

    audio = authorized.audio
    rate = 48000 if plan.codec == "opus" else (plan.sample_rate_hz or audio.sample_rate_hz)
    playback.remember(ctx.user.id, track.id, playback.delivered(
        authorized.chosen.choice, codec=plan.codec, transcoded_quality=plan.quality, network=authorized.network,
        bit_depth=audio.bit_depth, lossless=plan.lossless, sample_rate_hz=rate))  # fmt: skip


def _error_document(ctx: Ctx) -> Callable[[str], Response]:
    fmt, callback = ctx.fmt, ctx.params.str("callback")

    def document(message: str) -> Response:
        return envelope.render(fmt, error=SubsonicError(GENERIC, message), callback=callback)

    return document


class _Cleanup:
    """What a live pipe gives back when it ends, exactly once: its transcode slot and its kept copy of the source.
    Also run if the response is dropped without being sent."""

    def __init__(self, temp: Path | None) -> None:
        self.temp = temp
        self.slot = False
        self._done = False
        self._lock = threading.Lock()

    def __call__(self) -> None:
        with self._lock:
            if self._done:
                return
            self._done = True
        if self.slot:
            transcode.release_slot()
        if self.temp is not None:
            try:
                self.temp.unlink(missing_ok=True)
            except OSError:
                logger.debug("live source copy not removed", exc_info=True)


class LiveTranscode(Response):
    """FFmpeg's output sent as it's made (no ranges). ``length`` (``estimateContentLength``): the body is exactly
    that long, cut or padded with zero bytes (players skip them), since a declared length must match. Ends FFmpeg when
    the client goes away; ``on_done(bytes sent)`` meters a GET. When FFmpeg produces nothing, the app gets an error
    document (``failed``) instead of an empty song."""

    def __init__(self, command: list[str] | None, *, media_type: str, headers: dict[str, str], length: int | None,
                 on_done: Callable[[int], None] | None, cleanup: _Cleanup,
                 failed: Callable[[str], Response]) -> None:  # fmt: skip
        self.command = command
        self.status_code = 200
        self.background = None
        self.media_type = media_type
        self.length = length
        self.on_done = on_done
        self.cleanup = cleanup
        self.failed = failed
        out = dict(headers)
        if length is not None:
            out["Content-Length"] = str(length)
        self.init_headers(out)
        weakref.finalize(self, cleanup)

    def _start(self) -> subprocess.Popen[bytes]:
        assert self.command is not None
        flags = int(getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)) if sys.platform == "win32" else 0
        # A fixed argument list (no shell): the binary, the source path and numbers Sonara formatted.
        return subprocess.Popen(  # noqa: S603
            self.command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            creationflags=flags,
        )  # fmt: skip

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        sent = 0
        proc: subprocess.Popen[bytes] | None = None
        start: Message = {
            "type": "http.response.start",
            "status": self.status_code,
            "headers": self.raw_headers,
        }
        try:
            if self.command is None or str(scope.get("method", "GET")).upper() == "HEAD":
                await send(start)
                await send({"type": "http.response.body", "body": b"", "more_body": False})
                return
            proc = await anyio.to_thread.run_sync(self._start)
            assert proc.stdout is not None
            read = cast(io.BufferedReader, proc.stdout).read1
            first = await anyio.to_thread.run_sync(read, CHUNK)
            if not first:
                await anyio.to_thread.run_sync(proc.wait)
                error = self.failed("This song couldn't be played from that point.")
                for name, value in self.raw_headers:
                    if name.startswith(b"access-control-"):
                        error.raw_headers.append((name, value))
                await error(scope, receive, send)
                return
            await send(start)

            async def pump(cancel: anyio.CancelScope) -> None:
                nonlocal sent
                chunk = first
                while chunk:
                    if self.length is not None:
                        chunk = chunk[: max(0, self.length - sent)]
                    if chunk:
                        await send({"type": "http.response.body", "body": chunk, "more_body": True})
                        sent += len(chunk)
                    if self.length is not None and sent >= self.length:
                        break
                    chunk = await anyio.to_thread.run_sync(read, CHUNK, abandon_on_cancel=True)
                while self.length is not None and sent < self.length:
                    pad = min(CHUNK, self.length - sent)
                    await send({"type": "http.response.body", "body": bytes(pad), "more_body": True})
                    sent += pad
                await send({"type": "http.response.body", "body": b"", "more_body": False})
                cancel.cancel()

            async def watch(cancel: anyio.CancelScope) -> None:
                while (await receive())["type"] != "http.disconnect":
                    pass
                cancel.cancel()

            try:
                async with anyio.create_task_group() as group:
                    group.start_soon(pump, group.cancel_scope)
                    group.start_soon(watch, group.cancel_scope)
            except (
                BaseExceptionGroup
            ) as grouped:  # one task's error, as itself (a guard's stop, a disconnect)
                if len(grouped.exceptions) == 1:
                    raise grouped.exceptions[0] from None
                raise
        except OSError:
            logger.debug("live stream ended: the client went away")
        finally:
            if proc is not None:
                if proc.poll() is None:
                    proc.kill()
                try:
                    proc.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    logger.warning("FFmpeg didn't stop after a live stream")
                if proc.stdout is not None:
                    proc.stdout.close()
            self.cleanup()
            if self.on_done is not None and sent:
                try:
                    self.on_done(sent)
                except Exception:
                    logger.debug("live stream bytes not recorded", exc_info=True)


# --- cover art ----------------------------------------------------------------------------------------------------


def _artwork_id(ctx: Ctx, kind: str, value: str) -> uuid.UUID | None:
    """The artwork of a visible item of this kind (code 70 when it isn't visible)."""
    if kind == "track":
        track = visibility.get_visible_track(ctx, value)
        audio = track.primary_audio_file
        if audio is not None and audio.artwork_id is not None:
            return audio.artwork_id
        return track.album.artwork_id if track.album is not None else None
    if kind == "album":
        return visibility.get_visible_album(ctx, value).artwork_id
    if kind == "artist":
        artist = visibility.get_visible_artist(ctx, value)
        return browse.artist_artwork_ids(ctx.db, [artist.id]).get(artist.id)
    playlist = visibility.get_visible_playlist(ctx, value)
    if playlist.artwork_id is not None:
        return playlist.artwork_id
    covers = playlist_service.cover_artwork_ids(ctx.db, [playlist.id]).get(playlist.id) or []
    return covers[0] if covers else None


def cover_art(ctx: Ctx) -> Response:
    """``getCoverArt`` (``library.view``): ``al-``, ``ar-``, ``tr-``, ``pl-`` ids or a bare UUID (a track, album,
    artist, then playlist), at ``size`` pixels (16-4096: the smallest stored size at least that big, else the
    largest). Code 70 when the item isn't visible or has no art."""
    ctx.require("library.view")
    value = ctx.params.required("id")
    size = ctx.params.int("size", min=16, max=4096)
    kind, item_id = ids.parse_cover_art(value)
    artwork_id: uuid.UUID | None = None
    for candidate in (kind,) if kind is not None else ("track", "album", "artist", "playlist"):
        try:
            artwork_id = _artwork_id(ctx, candidate, str(item_id))
        except SubsonicError as exc:
            if exc.code != NOT_FOUND or kind is not None:
                raise
            continue
        break
    artwork = ctx.db.get(Artwork, artwork_id) if artwork_id is not None else None
    if artwork is None:
        raise not_found("Cover art")
    path, media_type = artwork_service.resolve_file(artwork, size, db=ctx.db)
    if not path.is_file():
        raise not_found("Cover art")
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": COVER_CACHE})


__all__ = [
    "NATIVE_CODECS",
    "LiveTranscode",
    "StreamOptions",
    "attachment",
    "cover_art",
    "download",
    "downloads_allowed",
    "mark",
    "stream",
    "stream_options",
]
