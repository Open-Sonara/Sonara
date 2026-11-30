"""Choosing between direct streaming and on-demand transcoding, and the transcoding cache.

The original file is streamed whenever possible. Sonara transcodes only when the browser can't play the
file's codec, or when the listener (or one of their devices) asked for a lower quality than the file has.
Lossy files are never "upgraded" to a higher bitrate, and a transcoded stream is never described as lossless.

Transcodes are written to ``<cache>/transcode`` (keyed by file version, codec and bitrate) and reused; the
cache is trimmed to its size limit, least recently used first.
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
from sonara.services.library.streaming import BROWSER_PLAYABLE

logger = logging.getLogger(__name__)
QUALITIES = ("original", "high", "standard", "data_saver", "custom")
CODECS = ("opus", "aac", "mp3")
_CONTAINER = {"opus": ("opus", "audio/ogg"), "aac": ("m4a", "audio/mp4"), "mp3": ("mp3", "audio/mpeg")}
_ENCODER = {"opus": ["-c:a", "libopus", "-vbr", "on"], "aac": ["-c:a", "aac"], "mp3": ["-c:a", "libmp3lame"]}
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


def preferred_quality(db: Session, user: User, device_id: uuid.UUID | None) -> tuple[str, int | None]:
    """The quality to use when the request doesn't name one: the device's, else the user's, else the default."""
    if device_id is not None:
        device = db.get(Device, device_id)
        if device is not None and device.user_id == user.id and device.quality_override:
            return device.quality_override, None
    prefs = db.get(UserPreferences, user.id)
    if prefs is not None and prefs.streaming_quality:
        return prefs.streaming_quality, prefs.custom_bitrate_kbps
    return str(_settings(db).default_streaming_quality), None


def plan(db: Session, user: User, audio: AudioFile, *, quality: str | None = None, bitrate: int | None = None,
         accept: set[str] | None = None, device_id: uuid.UUID | None = None) -> Plan:  # fmt: skip
    settings = _settings(db)
    tx = settings.transcoding
    custom: int | None = bitrate
    if quality is None:
        quality, custom = preferred_quality(db, user, device_id)
        custom = bitrate or custom
    if quality not in QUALITIES:
        quality = "original"
    playable = audio.codec in (accept if accept is not None else BROWSER_PLAYABLE)
    codec = tx.codec
    if accept is not None and codec not in accept:
        codec = next((c for c in CODECS if c in accept), codec)
    direct = Plan(False, quality, audio.codec, audio.bitrate_kbps, audio.lossless, "original file")
    if quality == "original":
        if playable:
            return direct
        target = tx.high_kbps
        reason = f"{audio.codec.upper()} can't be played here"
    else:
        target = {"high": tx.high_kbps, "standard": tx.standard_kbps, "data_saver": tx.data_saver_kbps}.get(
            quality, snap_bitrate(custom or tx.standard_kbps)
        )
        if playable and not audio.lossless and audio.bitrate_kbps and audio.bitrate_kbps <= target * 1.1:
            return Plan(
                False,
                quality,
                audio.codec,
                audio.bitrate_kbps,
                False,
                "the file is already at or below this quality",
            )
        reason = f"{quality.replace('_', ' ')} quality"
    if not tx.enabled:
        return Plan(False, quality, audio.codec, audio.bitrate_kbps, audio.lossless,
                    "transcoding is turned off" if playable else "transcoding is turned off; this browser may not play the file")  # fmt: skip
    extension, media_type = _CONTAINER[codec]
    return Plan(True, quality, codec, target, False, reason, media_type, extension)


def _cache_file(audio: AudioFile, p: Plan) -> Path:
    stamp = str(int(audio.mtime.timestamp()))
    if audio.object_etag:  # a remote object: a new version (new ETag) never reuses an old transcode
        stamp += "-" + hashlib.sha256(audio.object_etag.encode("utf-8")).hexdigest()[:10]
    return cache_dir() / audio.id.hex[:2] / f"{audio.id.hex}-{stamp}-{p.codec}-{p.bitrate_kbps}.{p.extension}"


def cached(audio: AudioFile, p: Plan) -> Path | None:
    """The transcode for this plan when it's already cached (marked as just used), else None. Lets remote files be
    served from the transcode cache without fetching the original."""
    target = _cache_file(audio, p)
    if not target.exists():
        return None
    os.utime(target)  # most recently used
    return target


def ffmpeg_binary() -> str | None:
    return shutil.which("ffmpeg")


def command(binary: str, source: Path, target: Path, p: Plan) -> list[str]:
    args = [binary, "-nostdin", "-hide_banner", "-loglevel", "error", "-y", "-i", str(source),
            "-map", "0:a:0", "-vn", "-sn", "-dn", "-map_metadata", "-1", "-ac", "2",
            *_ENCODER[p.codec], "-b:a", f"{p.bitrate_kbps}k"]  # fmt: skip
    if p.codec == "aac":
        args += ["-movflags", "+faststart"]
    if p.codec == "opus":
        args += ["-ar", "48000"]
    return [*args, "-f", {"opus": "ogg", "aac": "mp4", "mp3": "mp3"}[p.codec], str(target)]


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
        return target
    binary = ffmpeg_binary()
    if binary is None:
        raise ServiceUnavailable("Transcoding needs FFmpeg, which isn't installed on the server.")
    target.parent.mkdir(parents=True, exist_ok=True)
    lock = target.with_suffix(target.suffix + ".lock")
    if not _wait_for_lock(lock):
        raise ServiceUnavailable("The server is busy preparing this track; try again shortly.")
    slots = _transcode_slots()
    if not slots.acquire(timeout=SLOT_WAIT_S):
        lock.unlink(missing_ok=True)
        raise ServiceUnavailable("The server is busy transcoding other tracks; try again shortly.")
    try:
        if target.exists():
            return target
        partial = target.with_suffix(target.suffix + ".part")
        flags = int(getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)) if sys.platform == "win32" else 0
        try:
            done = subprocess.run(  # noqa: S603 - fixed argument list, no shell
                command(binary, source, partial, p), capture_output=True, timeout=TIMEOUT_S, check=False,
                creationflags=flags,
            )  # fmt: skip
        except subprocess.TimeoutExpired as exc:
            partial.unlink(missing_ok=True)
            raise ServiceUnavailable("Transcoding took too long.") from exc
        if done.returncode != 0 or not partial.exists() or partial.stat().st_size == 0:
            partial.unlink(missing_ok=True)
            message = done.stderr.decode("utf-8", "replace").strip().splitlines()
            logger.warning("transcode failed", extra={"audio_file_id": str(audio.id),
                                                      "reason": message[-1] if message else done.returncode})  # fmt: skip
            raise ServiceUnavailable("This track couldn't be transcoded.")
        os.replace(partial, target)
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
