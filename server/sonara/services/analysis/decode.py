"""Decode an audio file to PCM with FFmpeg and stream it through the analyzer.

FFmpeg runs as a subprocess with a fixed argument list (no shell, no user-supplied options), reads the file
by path, writes raw 16-bit little-endian PCM at 44.1 kHz to a pipe, and is lowered in CPU priority so
analysis never competes with playback. Only the first ``max_seconds`` are analyzed.
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

from sonara.services.analysis.features import RATE, Analyzer, Features

CHUNK = 1 << 16
TIMEOUT_S = 600


class DecodeError(Exception):
    pass


class FFmpegMissing(DecodeError):
    pass


def ffmpeg_binary() -> str | None:
    return shutil.which("ffmpeg")


def command(binary: str, path: Path, channels: int, max_seconds: int) -> list[str]:
    return [
        binary, "-nostdin", "-hide_banner", "-loglevel", "error",
        "-i", str(path),
        "-map", "0:a:0", "-vn", "-sn", "-dn",
        "-ac", str(channels), "-ar", str(RATE), "-t", str(max_seconds),
        "-f", "s16le", "-acodec", "pcm_s16le", "pipe:1",
    ]  # fmt: skip


def analyze_file(path: Path, *, channels: int, max_seconds: int = 900) -> Features:
    binary = ffmpeg_binary()
    if binary is None:
        raise FFmpegMissing("FFmpeg is not installed, so audio can't be analyzed")
    channels = 1 if channels == 1 else 2
    flags = int(getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)) if sys.platform == "win32" else 0
    proc = subprocess.Popen(  # noqa: S603 - fixed argument list, no shell
        command(binary, path, channels, max_seconds),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        creationflags=flags,
    )
    if sys.platform != "win32":
        with contextlib.suppress(OSError, AttributeError):
            os.setpriority(os.PRIO_PROCESS, proc.pid, 10)
    errors: list[bytes] = []
    reader = threading.Thread(
        target=lambda: errors.append(proc.stderr.read() if proc.stderr else b""), daemon=True
    )
    reader.start()
    analyzer = Analyzer(channels=channels)
    started = time.monotonic()
    try:
        assert proc.stdout is not None
        while chunk := proc.stdout.read(CHUNK):
            analyzer.feed(chunk)
            if time.monotonic() - started > TIMEOUT_S:
                proc.kill()
                raise DecodeError("analysis took too long")
        code = proc.wait(timeout=30)
    finally:
        if proc.poll() is None:
            proc.kill()
        reader.join(timeout=5)
    if code != 0:
        message = (errors[0] if errors else b"").decode("utf-8", "replace").strip().splitlines()
        raise DecodeError(
            f"FFmpeg could not decode the file: {message[-1] if message else f'exit code {code}'}"[:500]
        )
    if analyzer.samples == 0:
        raise DecodeError("the file contains no audio")
    return analyzer.finish()
