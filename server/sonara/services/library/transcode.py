"""Choosing between direct streaming and on-demand transcoding, and the transcoding cache.

The original file is streamed whenever possible. Sonara transcodes only when the browser can't play the
file's codec, or when the listener (or one of their devices) asked for a lower quality than the file has.
Lossy files are never "upgraded" to a higher bitrate (not even when the browser can't play their codec: the
transcode is capped at the file's own bitrate), and a lossy transcode is never described as lossless.

Phase 34: "lossless only" sends lossless files losslessly (as FLAC when the browser can't play their codec) and
lossy files as they are (never re-encoded to FLAC, which would only look like an upgrade). Custom quality can name
its codec. Remote connections can have their own quality (device, then user, then the server default). While
stored variants are on, a variant profile's codec and bitrate replace the transcoding settings for the quality it
serves, so a stored variant and an on-demand transcode of the same profile are the same encoding.

Transcodes are written to ``<cache>/transcode`` (keyed by file version and encoding: codec, bitrate, sample
rate, channels and a hash of the encoder version and arguments) and reused; the cache is trimmed to its size limit,
least recently used first.
"""

from __future__ import annotations

import hashlib
import logging
import os
import shutil
import subprocess
import sys
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import ServiceUnavailable
from sonara.models import AudioFile, Device, User, UserPreferences
from sonara.services import metrics
from sonara.services.library.streaming import BROWSER_PLAYABLE

logger = logging.getLogger(__name__)
QUALITIES = ("original", "lossless", "high", "standard", "data_saver", "custom")
CODECS = ("opus", "aac", "mp3")
_CONTAINER = {"opus": ("opus", "audio/ogg"), "aac": ("m4a", "audio/mp4"), "mp3": ("mp3", "audio/mpeg"),
              "flac": ("flac", "audio/flac")}  # fmt: skip
_ENCODER = {"opus": ["-c:a", "libopus", "-vbr", "on"], "aac": ["-c:a", "aac"], "mp3": ["-c:a", "libmp3lame"],
            "flac": ["-c:a", "flac"]}  # fmt: skip
_FORMAT = {"opus": "ogg", "aac": "mp4", "mp3": "mp3", "flac": "flac"}
TIMEOUT_S = 600
LOCK_WAIT_S = 60
# Custom bitrates snap to these steps, so requests can't create endless distinct transcodes.
CUSTOM_STEPS = (64, 96, 128, 160, 192, 256, 320)
SLOT_WAIT_S = 15

_slots: threading.BoundedSemaphore | None = None
_slots_lock = threading.Lock()


def _transcode_slots() -> threading.BoundedSemaphore:
    """At most ``SONARA_MAX_TRANSCODES`` FFmpeg runs at once per process; the rest get the original file."""
    global _slots
    with _slots_lock:
        if _slots is None:
            _slots = threading.BoundedSemaphore(get_settings().max_transcodes)
        return _slots


# Phase 39: live transcodes from an offset (Subsonic's ``timeOffset``) have a pool of their own, so a pipe held open
# by an app that stopped reading (a paused player) never holds up the website's transcodes. FFmpeg blocked on a full
# pipe costs no CPU; this bounds how many run at once per process.
LIVE_SLOT_WAIT_S = 2.0
_live_slots: threading.BoundedSemaphore | None = None


def live_slot_count() -> int:
    """Twice ``SONARA_MAX_TRANSCODES``, at least 4."""
    return max(4, 2 * get_settings().max_transcodes)


def _live_transcode_slots() -> threading.BoundedSemaphore:
    global _live_slots
    with _slots_lock:
        if _live_slots is None:
            _live_slots = threading.BoundedSemaphore(live_slot_count())
        return _live_slots


def acquire_slot(timeout: float = LIVE_SLOT_WAIT_S) -> bool:
    """Take a slot of the live transcodes' own pool (:func:`live_slot_count`) for a run that outlives the call (a
    live transcode from an offset holds it while it streams). False when none came free within ``timeout`` seconds
    (short, so a request never holds a worker thread for long); give it back with :func:`release_slot`."""
    return _live_transcode_slots().acquire(timeout=timeout)


def release_slot() -> None:
    _live_transcode_slots().release()


def snap_bitrate(value: int) -> int:
    return min(CUSTOM_STEPS, key=lambda step: (abs(step - value), step))


@dataclass(frozen=True, slots=True)
class Plan:
    transcode: bool
    quality: str
    codec: str  # codec of what is sent
    bitrate_kbps: int | None
    lossless: bool
    reason: str
    media_type: str | None = None
    extension: str | None = None
    # Phase 34: the output's sample rate (None: the source's; Opus is always 48 kHz) and channels (None: the
    # source's, for FLAC), and the stored variant profile this transcode matches.
    sample_rate_hz: int | None = None
    channels: int | None = 2
    profile_key: str | None = None

    @property
    def encoding(self) -> str:
        """What a media key calls this encoding: ``orig`` for the original file, else :func:`encoding_key`."""
        return encoding_key(self) if self.transcode else "orig"

    @property
    def label(self) -> str:
        """``X-Sonara-Transcoded``: ``opus; 160 kbps``, or ``flac; lossless``."""
        return f"{self.codec}; lossless" if self.lossless else f"{self.codec}; {self.bitrate_kbps} kbps"


def cache_dir() -> Path:
    """``cache/transcode``, or a folder on the local location a storage routing rule places ``transcode_cache`` on
    (looked up at most every five minutes per process)."""
    from sonara.services.storage import routing

    return routing.local_dir_cached(
        "transcode_cache", default=get_settings().resolved_cache_dir / "transcode"
    )


def _settings(db: Session):  # type: ignore[no-untyped-def]
    from sonara.services.settings import AudioSettings, get_group

    return get_group(db, "audio", AudioSettings)


def preferred_quality(
    db: Session, user: User, device_id: uuid.UUID | None, network: str | None = None, *, metered: bool = False
) -> tuple[str, int | None, str | None]:
    """``(quality, custom bitrate, custom codec)`` when the request doesn't name a quality: the device's, else the
    user's, else the server default. On a remote connection (Phase 34) the remote preferences come first: the device's
    remote quality, the user's remote quality, the device's quality, the server's remote default, then as above.

    Phase 36: a playback mode other than "custom" (``preferences.playback.quality_mode``) stands in for the user's
    own qualities (local and remote) in that order; ``metered`` (the client's hint) matters in "automatic" only."""
    from sonara.services.quality import playback

    device = db.get(Device, device_id) if device_id is not None else None
    if device is not None and device.user_id != user.id:
        device = None
    prefs = db.get(UserPreferences, user.id)
    audio = _settings(db)
    mapped = playback.mode_quality(playback.mode_of(prefs), network, metered=metered)
    if network == "remote":
        if device is not None and device.remote_quality_override:
            return device.remote_quality_override, None, None
        if mapped is not None:
            return mapped, None, None
        if prefs is not None and prefs.remote_streaming_quality:
            return prefs.remote_streaming_quality, prefs.remote_custom_bitrate_kbps, prefs.remote_custom_codec
        if device is not None and device.quality_override:
            return device.quality_override, None, None
        if audio.default_remote_streaming_quality:
            return str(audio.default_remote_streaming_quality), None, None
    if device is not None and device.quality_override:
        return device.quality_override, None, None
    if mapped is not None:
        return mapped, None, None
    if prefs is not None and prefs.streaming_quality:
        return prefs.streaming_quality, prefs.custom_bitrate_kbps, prefs.custom_codec
    return str(audio.default_streaming_quality), None, None


def _negotiate(codec: str, accept: set[str] | None) -> str:
    if accept is not None and codec not in accept:
        return next((c for c in CODECS if c in accept), codec)
    return codec


def _transcode(quality: str, codec: str, kbps: int | None, reason: str, *, sample_rate_hz: int | None = None,
               channels: int | None = 2, profile_key: str | None = None) -> Plan:  # fmt: skip
    extension, media_type = _CONTAINER[codec]
    return Plan(True, quality, codec, kbps, codec == "flac", reason, media_type, extension,
                sample_rate_hz=sample_rate_hz, channels=channels, profile_key=profile_key)  # fmt: skip


def plan(db: Session, user: User, audio: AudioFile, *, quality: str | None = None, bitrate: int | None = None,
         accept: set[str] | None = None, device_id: uuid.UUID | None = None, network: str | None = None,
         codec: str | None = None, metered: bool = False) -> Plan:  # fmt: skip
    """What a stream request sends: the original, or a transcode (see the module docstring). ``network`` (``local`` /
    ``remote``) picks the matching preferences when the request names no quality; ``codec`` is custom quality's;
    ``metered`` is the client's hint for the "automatic" playback mode (Phase 36)."""
    settings = _settings(db)
    tx = settings.transcoding
    custom: int | None = bitrate
    custom_codec = codec
    if quality is None:
        quality, custom, preferred_codec = preferred_quality(db, user, device_id, network, metered=metered)
        custom = bitrate or custom
        custom_codec = codec or preferred_codec
    if quality not in QUALITIES:
        quality = "original"
    playable = audio.codec in (accept if accept is not None else BROWSER_PLAYABLE)
    target_codec = _negotiate(tx.codec, accept)
    direct = Plan(False, quality, audio.codec, audio.bitrate_kbps, audio.lossless, "original file")
    lossy_kbps = audio.bitrate_kbps if not audio.lossless and audio.bitrate_kbps else None
    profile = None
    if quality in ("original", "lossless"):
        if playable:
            return direct
        reason = f"{audio.codec.upper()} can't be played here"
        if quality == "lossless" and audio.lossless and (accept is None or "flac" in accept):
            if not tx.enabled:
                return Plan(False, quality, audio.codec, audio.bitrate_kbps, True,
                            "transcoding is turned off; this browser may not play the file")  # fmt: skip
            return _transcode(quality, "flac", None, f"{reason}; sent as FLAC (lossless)", channels=None)
        target = tx.high_kbps
    else:
        if quality != "custom":
            from sonara.services.storage import variants

            profile = variants.profile_for_quality(db, quality)
            if profile is not None and accept is not None and profile.codec not in accept:
                profile = None
        if profile is not None:
            target, target_codec = profile.bitrate_kbps, profile.codec
        else:
            target = {
                "high": tx.high_kbps,
                "standard": tx.standard_kbps,
                "data_saver": tx.data_saver_kbps,
            }.get(quality, snap_bitrate(custom or tx.standard_kbps))
            if quality == "custom" and custom_codec in CODECS:
                target_codec = _negotiate(str(custom_codec), accept)
        if playable and lossy_kbps and lossy_kbps <= target * 1.1:
            return Plan(
                False,
                quality,
                audio.codec,
                audio.bitrate_kbps,
                False,
                "the file is already at or below this quality",
            )
        reason = f"{quality.replace('_', ' ')} quality"
    if lossy_kbps and lossy_kbps < target:
        # A lossy file in a codec this client can't play: re-encoded at no more than its own bitrate.
        target, profile = max(32, lossy_kbps), None
    if not tx.enabled:
        return Plan(False, quality, audio.codec, audio.bitrate_kbps, audio.lossless,
                    "transcoding is turned off" if playable else "transcoding is turned off; this browser may not play the file")  # fmt: skip
    if profile is not None:
        return _transcode(quality, target_codec, target, reason, sample_rate_hz=profile.sample_rate_hz,
                          channels=profile.channels, profile_key=profile.key)  # fmt: skip
    return _transcode(quality, target_codec, target, reason)


def _cache_file(audio: AudioFile, p: Plan) -> Path:
    stamp = str(int(audio.mtime.timestamp()))
    if audio.object_etag:  # a remote object: a new version (new ETag) never reuses an old transcode
        stamp += "-" + hashlib.sha256(audio.object_etag.encode("utf-8")).hexdigest()[:10]
    return cache_dir() / audio.id.hex[:2] / f"{audio.id.hex}-{stamp}-{p.encoding}.{p.extension}"


def cached(audio: AudioFile, p: Plan) -> Path | None:
    """The transcode for this plan when it's already cached (marked as just used), else None. Lets remote files be
    served from the transcode cache without fetching the original."""
    target = _cache_file(audio, p)
    if not target.exists():
        return None
    os.utime(target)  # most recently used
    _count(audio, p, "hit")
    return target


def _count(audio: AudioFile, p: Plan, outcome: str, *, ms: float = 0) -> None:
    """Phase 43: the ``transcode`` metric. A play asks for its transcode many times (one request per range), so a hit
    counts once per file and encoding in ten minutes, and not right after the transcode was made."""
    key = f"transcode:{audio.id.hex}:{p.encoding}"
    metrics.count("transcode", p.codec, outcome, "cache", ms=ms, once=key if outcome == "hit" else None,
                  seen=key if outcome == "made" else None)  # fmt: skip


def ffmpeg_binary() -> str | None:
    return shutil.which("ffmpeg")


_versions: dict[str, str] = {}
_versions_lock = threading.Lock()


def ffmpeg_version() -> str:
    """The first words of ``ffmpeg -version`` (e.g. ``ffmpeg version 7.1``), read once per process; ``none`` without
    FFmpeg. Part of every encoding key, so an FFmpeg upgrade makes stored variants outdated."""
    binary = ffmpeg_binary()
    if binary is None:
        return "none"
    with _versions_lock:
        if binary in _versions:
            return _versions[binary]
    try:
        # Popen with a fixed argument list (no shell); not subprocess.run, which tests replace with fakes.
        with subprocess.Popen(  # noqa: S603
            [binary, "-hide_banner", "-version"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL
        ) as proc:
            out, _ = proc.communicate(timeout=10)
        first = out.decode("utf-8", "replace").strip().splitlines()
        version = " ".join(first[0].split()[:3]) if first else "unknown"
    except (OSError, subprocess.SubprocessError):
        version = "unknown"
    with _versions_lock:
        _versions[binary] = version
    return version


def encoder_args(p: Plan) -> list[str]:
    """The FFmpeg arguments between the input and the output file of a transcode (with the FFmpeg version they make
    the encoding key)."""
    args = ["-map", "0:a:0", "-vn", "-sn", "-dn", "-map_metadata", "-1"]
    if p.channels:
        args += ["-ac", str(p.channels)]
    args += _ENCODER[p.codec]
    if p.codec != "flac":
        args += ["-b:a", f"{p.bitrate_kbps}k"]
    if p.codec == "aac":
        args += ["-movflags", "+faststart"]
    if p.codec == "opus":
        args += ["-ar", "48000"]
    elif p.sample_rate_hz:
        args += ["-ar", str(p.sample_rate_hz)]
    return [*args, "-f", _FORMAT[p.codec]]


def encoding_key(p: Plan) -> str:
    """``opus-128-48000-2-1a2b3c4d``: codec, bitrate, sample rate (``src``: the source's), channels and a hash of the
    encoder version and arguments; ``flac-src-src-…`` for lossless transcodes."""
    basis = "\x1f".join([ffmpeg_version(), *encoder_args(p)])
    digest = hashlib.sha256(basis.encode("utf-8")).hexdigest()[:8]
    rate = 48000 if p.codec == "opus" else (p.sample_rate_hz or "src")
    kbps = "" if p.codec == "flac" else f"-{p.bitrate_kbps}"
    return f"{p.codec}{kbps}-{rate}-{p.channels or 'src'}-{digest}"


def command(binary: str, source: Path, target: Path, p: Plan) -> list[str]:
    return [binary, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source), *encoder_args(p),
            str(target)]  # fmt: skip


# Phase 39: containers FFmpeg can write as it goes (to a pipe): AAC as ADTS, not MP4.
_LIVE_FORMAT = {"opus": "ogg", "aac": "adts", "mp3": "mp3", "flac": "flac"}
LIVE_MEDIA_TYPES = {"opus": "audio/ogg", "aac": "audio/aac", "mp3": "audio/mpeg", "flac": "audio/flac"}


def live_command(binary: str, source: Path, p: Plan, *, offset_s: float) -> list[str]:
    """FFmpeg reading ``source`` from ``offset_s`` seconds (input seeking: ``-ss`` before ``-i``) and writing the
    plan's encoding to its standard output in a container made for that (Phase 39, Subsonic's ``timeOffset``). A
    fixed argument list for ``subprocess`` (never a shell); ``offset_s`` is a non-negative number."""
    args = encoder_args(p)[:-2]  # without "-f <container>"
    if "-movflags" in args:  # MP4's faststart needs a seekable output
        at = args.index("-movflags")
        del args[at : at + 2]
    if p.codec == "mp3":  # no header that would have to be rewritten at the end (a pipe can't seek back)
        args += ["-write_xing", "0", "-id3v2_version", "0"]
    offset = f"{max(0.0, float(offset_s)):.3f}"
    return [binary, "-nostdin", "-hide_banner", "-loglevel", "error", "-ss", offset, "-i", str(source), *args,
            "-f", _LIVE_FORMAT[p.codec], "pipe:1"]  # fmt: skip


def _wait_for_lock(lock: Path) -> bool:
    deadline = time.monotonic() + LOCK_WAIT_S
    while time.monotonic() < deadline:
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            if time.time() - lock.stat().st_mtime > TIMEOUT_S:  # a crashed transcode left it behind
                lock.unlink(missing_ok=True)
            time.sleep(0.25)
            continue
        os.close(fd)
        return True
    return False


def ensure(source: Path, audio: AudioFile, p: Plan) -> Path:
    """The cached transcode for this plan, creating it if needed (concurrent requests share one run)."""
    target = _cache_file(audio, p)
    if target.exists():
        os.utime(target)  # most recently used
        _count(audio, p, "hit")
        return target
    binary = ffmpeg_binary()
    if binary is None:
        raise ServiceUnavailable("Transcoding needs FFmpeg, which isn't installed on the server.")
    target.parent.mkdir(parents=True, exist_ok=True)
    lock = target.with_suffix(target.suffix + ".lock")
    if not _wait_for_lock(lock):
        _count(audio, p, "busy")
        raise ServiceUnavailable("The server is busy preparing this track; try again shortly.")
    slots = _transcode_slots()
    if not slots.acquire(timeout=SLOT_WAIT_S):
        lock.unlink(missing_ok=True)
        _count(audio, p, "busy")
        raise ServiceUnavailable("The server is busy transcoding other tracks; try again shortly.")
    try:
        if target.exists():  # another request made it while this one waited
            _count(audio, p, "hit")
            return target
        partial = target.with_suffix(target.suffix + ".part")
        flags = int(getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)) if sys.platform == "win32" else 0
        started = time.perf_counter()
        try:
            done = subprocess.run(  # noqa: S603 - fixed argument list, no shell
                command(binary, source, partial, p), capture_output=True, timeout=TIMEOUT_S, check=False,
                creationflags=flags,
            )  # fmt: skip
        except subprocess.TimeoutExpired as exc:
            partial.unlink(missing_ok=True)
            _count(audio, p, "timeout")
            raise ServiceUnavailable("Transcoding took too long.") from exc
        if done.returncode != 0 or not partial.exists() or partial.stat().st_size == 0:
            partial.unlink(missing_ok=True)
            message = done.stderr.decode("utf-8", "replace").strip().splitlines()
            logger.warning("transcode failed", extra={"audio_file_id": str(audio.id),
                                                      "reason": message[-1] if message else done.returncode})  # fmt: skip
            _count(audio, p, "failed")
            raise ServiceUnavailable("This track couldn't be transcoded.")
        os.replace(partial, target)
        _count(audio, p, "made", ms=(time.perf_counter() - started) * 1000)
        return target
    finally:
        slots.release()
        lock.unlink(missing_ok=True)


def cache_usage() -> tuple[int, int]:
    """(files, bytes) in the transcoding cache."""
    files = total = 0
    root = cache_dir()
    if root.exists():
        for path in root.rglob("*"):
            if path.is_file() and path.suffix not in (".lock", ".part"):
                files += 1
                total += path.stat().st_size
    return files, total


def trim(limit_bytes: int) -> int:
    """Delete least recently used transcodes until the cache fits. Returns how many files were removed."""
    root = cache_dir()
    if not root.exists():
        return 0
    entries = [(p.stat().st_mtime, p.stat().st_size, p) for p in root.rglob("*")
               if p.is_file() and p.suffix not in (".lock", ".part")]  # fmt: skip
    total = sum(size for _, size, _ in entries)
    removed = 0
    for _, size, path in sorted(entries):
        if total <= limit_bytes:
            break
        path.unlink(missing_ok=True)
        total -= size
        removed += 1
    return removed


def clear() -> int:
    files, _ = cache_usage()
    shutil.rmtree(cache_dir(), ignore_errors=True)
    return files
