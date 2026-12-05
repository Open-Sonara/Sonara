"""QA: running FFmpeg and FFprobe for Sonara Quality (analysis, integrity verification, spectrograms).

Fixed argument lists (no shell, nothing a person typed), a low CPU priority so playback always comes first, a stderr
reader thread and a time limit, like the feature decode in ``services/analysis/decode.py``. The difference is the
output: the decoder's **native** sample rate and channels as 32-bit floats (QM9), so peaks, clipping, effective bit
depth and content above 22 kHz survive. FFmpeg exiting 0 doesn't mean the file decoded cleanly: every error line it
prints counts (:func:`count_errors`). Messages are cleaned of the file's path before anyone sees them.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from sonara.core.errors import ServiceUnavailable

CHUNK_FRAMES = 1 << 15
DEFAULT_TIMEOUT_S = 1800
PROBE_TIMEOUT_S = 30
MAX_STDERR = 1 << 20
MAX_MESSAGES = 5
_REPEATED = re.compile(r"Last message repeated (\d+) times?", re.IGNORECASE)
_CONTEXT = re.compile(r"\[[^\]]*(?: @ |#)[^\]]*\]\s*")  # "[flac @ 0x55…]", "[aist#0:0/flac @ …]"
_LEVEL = re.compile(r"^\[(?:error|fatal|panic)\]\s*", re.IGNORECASE)


class FFmpegMissing(ServiceUnavailable):
    """FFmpeg (or FFprobe) isn't installed on this server, so audio can't be decoded: nothing is recorded about the
    file (its analysis or verification simply can't run here)."""

    code = "ffmpeg_missing"

    def __init__(
        self, message: str = "FFmpeg isn't installed on this server, so audio can't be analysed."
    ) -> None:
        super().__init__(message)


def ffmpeg_binary() -> str | None:
    return shutil.which("ffmpeg")


def ffprobe_binary() -> str | None:
    return shutil.which("ffprobe")


def available() -> bool:
    """Whether FFmpeg and FFprobe can run here (the analysis and decode levels need both)."""
    return ffmpeg_binary() is not None and ffprobe_binary() is not None


def _creationflags(low_priority: bool) -> int:
    if low_priority and sys.platform == "win32":
        return int(getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0))
    return 0


def _lower_priority(pid: int, low_priority: bool) -> None:
    if low_priority and sys.platform != "win32":
        with contextlib.suppress(OSError, AttributeError):
            os.setpriority(os.PRIO_PROCESS, pid, 10)  # type: ignore[attr-defined,unused-ignore]


def clean_message(line: str, path: Path | str | None = None) -> str:
    """A decoder message fit to show people: without FFmpeg's ``[codec @ 0x…]`` prefixes, level tags or the file's
    path (or name)."""
    text = _LEVEL.sub("", line.strip())
    text = _CONTEXT.sub("", text).strip()
    if path is not None:
        for value in sorted({str(path), Path(path).as_posix(), Path(path).name}, key=len, reverse=True):
            if value:  # the whole path first, then the name alone
                text = text.replace(value, "the file")
    return text[:300]


def count_errors(stderr: str, *, path: Path | str | None = None) -> tuple[int, list[str]]:
    """(number of decoder error messages, the first distinct ones cleaned) from FFmpeg's stderr at log level
    ``error``. "Last message repeated N times" adds N; blank lines don't count. Works whether or not the lines carry
    FFmpeg's ``[error]`` level prefix."""
    count, messages = 0, list[str]()
    for raw in stderr.splitlines():
        line = raw.strip()
        if not line:
            continue
        repeated = _REPEATED.search(line)
        if repeated:
            count += int(repeated.group(1))
            continue
        count += 1
        message = clean_message(line, path)
        if message and message not in messages and len(messages) < MAX_MESSAGES:
            messages.append(message)
    return count, messages


@dataclass(slots=True)
class DecodeResult:
    """What one decode run did. ``frames`` per channel; ``errors`` counts FFmpeg's error lines (even with exit 0)."""

    frames: int = 0
    channels: int = 0
    rate: int = 0
    returncode: int | None = None
    errors: int = 0
    messages: list[str] = field(default_factory=list)
    timed_out: bool = False
    stopped: bool = False  # the consumer asked to stop (a budget), not a failure

    @property
    def opened(self) -> bool:
        """Whether FFmpeg could open and start decoding the file at all."""
        return self.frames > 0 or self.returncode == 0


def decode(path: Path, *, channels: int, consumer: Callable[[np.ndarray], bool | None],
           rate: int | None = None, start_ms: int | None = None, end_ms: int | None = None,
           timeout_s: float | None = None, low_priority: bool = True) -> DecodeResult:  # fmt: skip
    """Decode the first audio stream of a local file at its native sample rate to 32-bit float frames and hand them
    to ``consumer`` in chunks of shape ``(frames, channels)``; ``consumer`` returns False to stop early. ``channels``
    is the stream's channel count (FFprobe's; the output is pinned to it so chunks can be shaped). ``start_ms`` /
    ``end_ms`` decode a segment. A local ``OSError`` (the file vanished, a NAS hiccup) propagates."""
    binary = ffmpeg_binary()
    if binary is None:
        raise FFmpegMissing()
    path.stat()  # a local OSError surfaces here, before FFmpeg reports it as an "error" of the file
    channels = max(1, int(channels))
    cmd = [binary, "-nostdin", "-hide_banner", "-nostats", "-loglevel", "error"]
    if start_ms:
        cmd += ["-ss", f"{start_ms / 1000:.3f}"]
    cmd += ["-i", str(path)]
    if end_ms is not None:
        cmd += ["-t", f"{max(0, end_ms - (start_ms or 0)) / 1000:.3f}"]
    cmd += ["-map", "0:a:0", "-vn", "-sn", "-dn", "-ac", str(channels)]
    if rate:
        cmd += ["-ar", str(int(rate))]
    cmd += ["-f", "f32le", "-acodec", "pcm_f32le", "pipe:1"]
    proc = subprocess.Popen(  # noqa: S603 - fixed argument list, no shell
        cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
        creationflags=_creationflags(low_priority),
    )  # fmt: skip
    _lower_priority(proc.pid, low_priority)
    errors: list[bytes] = []

    def read_errors() -> None:
        assert proc.stderr is not None
        data = proc.stderr.read(MAX_STDERR)
        errors.append(data)
        while proc.stderr.read(1 << 16):  # drain the rest so FFmpeg never blocks on a full pipe
            pass

    reader = threading.Thread(target=read_errors, daemon=True)
    reader.start()
    result = DecodeResult(channels=channels, rate=int(rate or 0))
    frame_bytes = 4 * channels
    pending = b""
    started = time.monotonic()
    limit = timeout_s if timeout_s is not None else DEFAULT_TIMEOUT_S
    try:
        assert proc.stdout is not None
        while data := proc.stdout.read(CHUNK_FRAMES * frame_bytes):
            data = pending + data
            usable = len(data) - len(data) % frame_bytes
            pending = data[usable:]
            if usable:
                chunk = np.frombuffer(data[:usable], dtype="<f4").reshape(-1, channels)
                result.frames += chunk.shape[0]
                if consumer(chunk) is False:
                    result.stopped = True
                    break
            if time.monotonic() - started > limit:
                result.timed_out = True
                break
        if result.stopped or result.timed_out:
            proc.kill()
        result.returncode = proc.wait(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
            with contextlib.suppress(subprocess.TimeoutExpired):
                proc.wait(timeout=5)
        reader.join(timeout=5)
    if not (result.stopped or result.timed_out):
        text = (errors[0] if errors else b"").decode("utf-8", "replace")
        result.errors, result.messages = count_errors(text, path=path)
    return result


def ffprobe_json(path: Path) -> dict[str, Any] | None:
    """FFprobe's view of a local file: ``{"stream": first audio stream, "format": container, "streams": count}``, or
    None when FFprobe isn't installed. A file FFprobe can't parse gives ``{"error": message}``. Header reads only:
    nothing is decoded beyond what FFprobe needs to identify the stream. A local ``OSError`` propagates."""
    binary = ffprobe_binary()
    if binary is None:
        return None
    path.stat()
    try:
        done = subprocess.run(  # noqa: S603 - fixed argument list, no shell
            [binary, "-v", "error", "-print_format", "json", "-show_format", "-show_streams", "--", str(path)],
            capture_output=True, timeout=PROBE_TIMEOUT_S, check=False, stdin=subprocess.DEVNULL,
        )  # fmt: skip
    except subprocess.TimeoutExpired:
        return {"error": "FFprobe took too long to read the file's headers."}
    try:
        data = json.loads(done.stdout or b"{}")
    except ValueError:
        data = {}
    streams = [s for s in (data.get("streams") or []) if isinstance(s, dict)]
    audio = [s for s in streams if s.get("codec_type") == "audio"]
    if not streams and not data.get("format"):
        _, messages = count_errors(done.stderr.decode("utf-8", "replace"), path=path)
        return {"error": messages[0] if messages else "FFprobe couldn't read the file."}
    return {"stream": audio[0] if audio else None, "format": data.get("format") or {}, "streams": len(streams),
            "audio_streams": len(audio)}  # fmt: skip


__all__ = [
    "DEFAULT_TIMEOUT_S",
    "DecodeResult",
    "FFmpegMissing",
    "available",
    "clean_message",
    "count_errors",
    "decode",
    "ffmpeg_binary",
    "ffprobe_binary",
    "ffprobe_json",
]
