"""Local video files with FFmpeg: technical details, thumbnails, browser compatibility, captions and transcoding.

FFmpeg and ffprobe run with fixed argument lists (never a shell) at low priority. Without them, files are still
catalogued and played when the browser can play them as they are.

Transcoding uses the H.264 encoder chosen in the video settings: software (libx264), or hardware through NVIDIA
NVENC, Intel Quick Sync, VA-API (``SONARA_VIDEO_VAAPI_DEVICE``) or Apple VideoToolbox. When the hardware encoder
fails, the conversion is done again in software and the problem is reported.
"""

from __future__ import annotations

import contextlib
import functools
import json
import logging
import os
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sonara.core.config import get_settings

VIDEO_EXTENSIONS = {".mp4", ".m4v", ".webm", ".mkv", ".mov"}
BROWSER_CONTAINERS = {"mp4", "webm", "mov"}
BROWSER_VIDEO = {"h264", "vp8", "vp9", "av1"}  # H.265/HEVC only plays in some browsers: transcoded
BROWSER_AUDIO = {None, "aac", "mp3", "opus", "vorbis"}
QUALITIES = {"1080p": 1080, "720p": 720, "480p": 480}
PROBE_TIMEOUT_S = 60
TRANSCODE_TIMEOUT_S = 3 * 3600
TEXT_SUBTITLES = {"subrip", "srt", "mov_text", "webvtt", "ass", "ssa", "text"}
ENCODERS = {
    "nvenc": "h264_nvenc",
    "qsv": "h264_qsv",
    "vaapi": "h264_vaapi",
    "videotoolbox": "h264_videotoolbox",
}
_BITRATES = {"1080p": "6M", "720p": "3500k", "480p": "1500k", "original": "8M"}
logger = logging.getLogger(__name__)


@dataclass(slots=True)
class Subtitle:
    position: int  # among the file's subtitle streams
    codec: str
    language: str | None
    title: str | None


@dataclass(slots=True)
class Probe:
    container: str | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    width: int | None = None
    height: int | None = None
    duration_ms: int | None = None
    bitrate_kbps: int | None = None
    subtitles: list[Subtitle] = field(default_factory=list)


def ffprobe() -> str | None:
    return shutil.which("ffprobe")


def ffmpeg() -> str | None:
    return shutil.which("ffmpeg")


def _flags() -> int:
    return int(getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)) if sys.platform == "win32" else 0


def container_of(path: Path) -> str:
    return {".m4v": "mp4", ".mov": "mov", ".mkv": "matroska"}.get(
        path.suffix.lower(), path.suffix.lower().lstrip(".")
    )


def probe(path: Path) -> Probe:
    """Technical details (only the container, from the name, when ffprobe isn't installed)."""
    result = Probe(container=container_of(path))
    binary = ffprobe()
    if binary is None:
        return result
    try:
        done = subprocess.run(  # noqa: S603 - fixed argument list
            [binary, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", "--", str(path)],
            capture_output=True, timeout=PROBE_TIMEOUT_S, check=False, creationflags=_flags(),
        )  # fmt: skip
        data: dict[str, Any] = json.loads(done.stdout or b"{}")
    except (subprocess.TimeoutExpired, ValueError, OSError):
        return result
    subtitle_position = 0
    for stream in data.get("streams") or []:
        if stream.get("codec_type") == "subtitle":
            tags = stream.get("tags") or {}
            codec = str(stream.get("codec_name") or "")
            if codec in TEXT_SUBTITLES:
                result.subtitles.append(Subtitle(subtitle_position, codec, str(tags.get("language") or "")[:16] or None,
                                                 str(tags.get("title") or "")[:100] or None))  # fmt: skip
            subtitle_position += 1
            continue
        if (
            stream.get("codec_type") == "video"
            and result.video_codec is None
            and stream.get("disposition", {}).get("attached_pic") != 1
        ):
            result.video_codec = str(stream.get("codec_name") or "")[:24] or None
            result.width, result.height = stream.get("width"), stream.get("height")
        elif stream.get("codec_type") == "audio" and result.audio_codec is None:
            result.audio_codec = str(stream.get("codec_name") or "")[:24] or None
    fmt = data.get("format") or {}
    with contextlib.suppress(TypeError, ValueError):
        result.duration_ms = int(float(str(fmt.get("duration"))) * 1000)
    with contextlib.suppress(TypeError, ValueError):
        result.bitrate_kbps = int(int(str(fmt.get("bit_rate"))) / 1000)
    return result


def thumbnail(path: Path, at_s: float) -> bytes | None:
    binary = ffmpeg()
    if binary is None:
        return None
    try:
        done = subprocess.run(  # noqa: S603 - fixed argument list
            [binary, "-v", "error", "-ss", f"{max(0.0, at_s):.2f}", "-i", str(path), "-frames:v", "1",
             "-vf", "scale=640:-2", "-f", "image2", "-c:v", "mjpeg", "pipe:1"],
            capture_output=True, timeout=PROBE_TIMEOUT_S, check=False, creationflags=_flags(),
        )  # fmt: skip
    except (subprocess.TimeoutExpired, OSError):
        return None
    return done.stdout if done.returncode == 0 and done.stdout else None


def subtitle_vtt(path: Path, position: int) -> str | None:
    """One embedded text subtitle stream as WebVTT (None when FFmpeg is missing or can't convert it)."""
    binary = ffmpeg()
    if binary is None:
        return None
    try:
        done = subprocess.run(  # noqa: S603 - fixed argument list
            [binary, "-v", "error", "-i", str(path), "-map", f"0:s:{int(position)}", "-f", "webvtt", "pipe:1"],
            capture_output=True, timeout=PROBE_TIMEOUT_S, check=False, creationflags=_flags(),
        )  # fmt: skip
    except (subprocess.TimeoutExpired, OSError):
        return None
    if done.returncode != 0 or not done.stdout:
        return None
    return done.stdout.decode("utf-8", errors="replace")


@functools.lru_cache(maxsize=4)
def _encoder_list(binary: str) -> frozenset[str]:
    try:
        done = subprocess.run(  # noqa: S603 - fixed argument list
            [binary, "-hide_banner", "-encoders"], capture_output=True, timeout=30, check=False
        )
    except (subprocess.TimeoutExpired, OSError):
        return frozenset()
    names = set()
    for line in done.stdout.decode("utf-8", errors="replace").splitlines():
        parts = line.split()
        if len(parts) >= 2 and len(parts[0]) == 6 and parts[0].startswith("V"):
            names.add(parts[1])
    return frozenset(names)


def hardware_encoders() -> dict[str, bool]:
    """Which hardware H.264 encoders this FFmpeg build has (the hardware itself is only known by trying)."""
    binary = ffmpeg()
    found = _encoder_list(binary) if binary else frozenset()
    return {name: encoder in found for name, encoder in ENCODERS.items()}


def vaapi_device() -> str:
    return get_settings().video_vaapi_device


def codec_args(quality: str, accel: str) -> tuple[list[str], list[str]]:
    """(arguments before the input, arguments after it) for an H.264/AAC conversion with ``accel``."""
    height = QUALITIES.get(quality)
    scale = f"scale=-2:'min({height},ih)'" if height else None
    audio = ["-c:a", "aac", "-b:a", "160k"]
    sized = ["-vf", scale] if scale else []
    if accel == "nvenc":
        return [], [*sized, "-c:v", "h264_nvenc", "-preset", "p4", "-cq", "23", *audio]
    if accel == "qsv":
        filters = ",".join(f for f in (scale, "format=nv12") if f)
        return [], ["-vf", filters, "-c:v", "h264_qsv", "-global_quality", "23", *audio]
    if accel == "vaapi":
        filters = ",".join(f for f in (scale, "format=nv12", "hwupload") if f)
        return ["-vaapi_device", vaapi_device()], ["-vf", filters, "-c:v", "h264_vaapi", "-qp", "23", *audio]
    if accel == "videotoolbox":
        return [], [*sized, "-c:v", "h264_videotoolbox", "-b:v", _BITRATES.get(quality, "8M"), *audio]
    return [], [*sized, "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", *audio]


def playable(container: str | None, video_codec: str | None, audio_codec: str | None) -> bool:
    """Whether common browsers can play the file as it is."""
    return (container in BROWSER_CONTAINERS and (video_codec is None or video_codec in BROWSER_VIDEO)
            and audio_codec in BROWSER_AUDIO)  # fmt: skip


def cache_path(file_id: uuid.UUID, quality: str, size: int, mtime: float) -> Path:
    base = get_settings().resolved_cache_dir / "video"
    return base / f"{file_id.hex}-{quality}-{size}-{int(mtime)}.mp4"


def _run(args: list[str], temp: Path) -> bool:
    try:
        done = subprocess.run(  # noqa: S603 - fixed argument list, no shell
            args, capture_output=True, timeout=TRANSCODE_TIMEOUT_S, check=False, creationflags=_flags()
        )
    except subprocess.TimeoutExpired:
        return False
    return done.returncode == 0 and temp.exists()


def transcode(source: Path, target: Path, *, quality: str, remux: bool, accel: str = "none") -> str | None:
    """Write a browser-friendly MP4 (H.264/AAC; or only a new container when the codecs already fit).

    Returns None, or a description of the hardware problem when ``accel`` failed and software was used instead.
    """
    binary = ffmpeg()
    if binary is None:
        raise RuntimeError("FFmpeg is not installed")
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.partial.mp4")
    copy = remux and quality == "original"
    problem = None
    try:
        for mode in ["none"] if copy or accel == "none" else [accel, "none"]:
            before, after = ([], ["-c", "copy"]) if copy else codec_args(quality, mode)
            args = [binary, "-v", "error", "-y", *before, "-i", str(source), "-map", "0:v:0", "-map", "0:a:0?",
                    *after, "-movflags", "+faststart", str(temp)]  # fmt: skip
            if _run(args, temp):
                os.replace(temp, target)
                return problem
            if mode != "none":
                problem = f"The {ENCODERS.get(mode, mode)} hardware encoder failed; the video was converted in software."
                logger.warning(
                    "hardware transcoding failed, falling back to software", extra={"encoder": mode}
                )
                with contextlib.suppress(FileNotFoundError):
                    temp.unlink()
        raise RuntimeError("FFmpeg could not convert the video")
    finally:
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()
