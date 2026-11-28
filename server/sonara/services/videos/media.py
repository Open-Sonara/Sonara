"""Local video files with FFmpeg: technical details, thumbnails, browser compatibility and transcoding.

FFmpeg and ffprobe run with fixed argument lists (never a shell) at low priority. Without them, files are still
catalogued and played when the browser can play them as they are.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import sys
import uuid
from dataclasses import dataclass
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


@dataclass(slots=True)
class Probe:
    container: str | None = None
    video_codec: str | None = None
    audio_codec: str | None = None
    width: int | None = None
    height: int | None = None
    duration_ms: int | None = None
    bitrate_kbps: int | None = None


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
    for stream in data.get("streams") or []:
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


def playable(container: str | None, video_codec: str | None, audio_codec: str | None) -> bool:
    """Whether common browsers can play the file as it is."""
    return (container in BROWSER_CONTAINERS and (video_codec is None or video_codec in BROWSER_VIDEO)
            and audio_codec in BROWSER_AUDIO)  # fmt: skip


def cache_path(file_id: uuid.UUID, quality: str, size: int, mtime: float) -> Path:
    base = get_settings().resolved_cache_dir / "video"
    return base / f"{file_id.hex}-{quality}-{size}-{int(mtime)}.mp4"


def transcode(source: Path, target: Path, *, quality: str, remux: bool) -> None:
    """Write a browser-friendly MP4 (H.264/AAC; or only a new container when the codecs already fit)."""
    binary = ffmpeg()
    if binary is None:
        raise RuntimeError("FFmpeg is not installed")
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.name}.{uuid.uuid4().hex[:8]}.partial.mp4")
    if remux and quality == "original":
        codec_args = ["-c", "copy"]
    else:
        height = QUALITIES.get(quality)
        scale = ["-vf", f"scale=-2:'min({height},ih)'"] if height else []
        codec_args = [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            *scale,
            "-c:a",
            "aac",
            "-b:a",
            "160k",
        ]
    args = [binary, "-v", "error", "-y", "-i", str(source), "-map", "0:v:0", "-map", "0:a:0?", *codec_args,
            "-movflags", "+faststart", str(temp)]  # fmt: skip
    try:
        done = subprocess.run(  # noqa: S603 - fixed argument list, no shell
            args, capture_output=True, timeout=TRANSCODE_TIMEOUT_S, check=False, creationflags=_flags()
        )
        if done.returncode != 0 or not temp.exists():
            raise RuntimeError("FFmpeg could not convert the video")
        os.replace(temp, target)
    finally:
        with contextlib.suppress(FileNotFoundError):
            temp.unlink()
