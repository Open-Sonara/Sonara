"""Chromaprint fingerprints (via the ``fpcalc`` tool) and their comparison.

``fpcalc -raw`` returns a sequence of 32-bit values (about eight per second). Two files of the same recording
produce nearly the same bits even across formats and bitrates, so similarity is one minus the bit error rate
over the best alignment (offsets cover differences in leading silence).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
from pathlib import Path

import numpy as np

LENGTH_S = 120
TIMEOUT_S = 120
ITEMS_PER_SECOND = 8.0  # roughly: 11025 Hz / 1365 samples per item


class FingerprintError(Exception):
    pass


def fpcalc_binary() -> str | None:
    return shutil.which("fpcalc")


def command(binary: str, path: Path) -> list[str]:
    return [binary, "-raw", "-json", "-length", str(LENGTH_S), str(path)]


def fingerprint_file(path: Path) -> tuple[float, np.ndarray]:
    """(duration in seconds, raw fingerprint) of an audio file."""
    binary = fpcalc_binary()
    if binary is None:
        raise FingerprintError("fpcalc (Chromaprint) is not installed")
    flags = int(getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)) if sys.platform == "win32" else 0
    try:
        done = subprocess.run(  # noqa: S603 - fixed argument list, no shell
            command(binary, path), capture_output=True, timeout=TIMEOUT_S, check=False, creationflags=flags
        )
    except subprocess.TimeoutExpired as exc:
        raise FingerprintError("fingerprinting took too long") from exc
    if done.returncode != 0:
        message = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise FingerprintError(f"fpcalc failed: {message[-1] if message else done.returncode}"[:500])
    return parse_output(done.stdout)


def compressed_fingerprint(path: Path) -> tuple[float, str]:
    """(duration, Chromaprint's compressed base64 fingerprint), the form AcoustID lookups take."""
    binary = fpcalc_binary()
    if binary is None:
        raise FingerprintError("fpcalc (Chromaprint) is not installed")
    flags = int(getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)) if sys.platform == "win32" else 0
    try:
        done = subprocess.run(  # noqa: S603 - fixed argument list, no shell
            [binary, "-json", "-length", str(LENGTH_S), str(path)], capture_output=True, timeout=TIMEOUT_S,
            check=False, creationflags=flags,
        )  # fmt: skip
    except subprocess.TimeoutExpired as exc:
        raise FingerprintError("fingerprinting took too long") from exc
    if done.returncode != 0:
        raise FingerprintError("fpcalc failed")
    try:
        data = json.loads(done.stdout)
        return float(data.get("duration") or 0.0), str(data["fingerprint"])
    except (ValueError, KeyError, TypeError) as exc:
        raise FingerprintError("fpcalc returned an unreadable fingerprint") from exc


def file_checksum(path: Path, chunk: int = 1 << 20) -> bytes:
    """SHA-256 of the file's bytes (identifies exact copies)."""
    import hashlib

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while block := handle.read(chunk):
            digest.update(block)
    return digest.digest()


def parse_output(stdout: bytes) -> tuple[float, np.ndarray]:
    try:
        data = json.loads(stdout)
        values = np.array(data["fingerprint"], dtype=np.int64) & 0xFFFFFFFF
        duration = float(data.get("duration") or 0.0)
    except (ValueError, KeyError, TypeError) as exc:
        raise FingerprintError("fpcalc returned an unreadable fingerprint") from exc
    if values.size == 0:
        raise FingerprintError("the file is too short to fingerprint")
    return duration, values.astype(np.uint32)


def pack(values: np.ndarray) -> bytes:
    return values.astype("<u4").tobytes()


def unpack(data: bytes) -> np.ndarray:
    return np.frombuffer(data, dtype="<u4").astype(np.uint32)


def similarity(
    a: np.ndarray, b: np.ndarray, *, max_offset: int = 80, min_overlap: int = 40
) -> tuple[float, int]:
    """(1 - bit error rate, offset) at the best alignment; 0.0 when they barely overlap.

    Unrelated audio scores about 0.5; the same recording usually scores above 0.85.
    """
    best, best_offset = 0.0, 0
    for offset in range(-max_offset, max_offset + 1):
        if offset >= 0:
            x, y = a[offset:], b
        else:
            x, y = a, b[-offset:]
        n = min(x.size, y.size)
        if n < min_overlap:
            continue
        errors = int(np.bitwise_count(np.bitwise_xor(x[:n], y[:n])).sum())
        score = 1.0 - errors / (32.0 * n)
        if score > best:
            best, best_offset = score, offset
    return round(best, 4), best_offset


def quick_similarity(a: np.ndarray, b: np.ndarray) -> float:
    """A cheap first pass on the first ~25 seconds (same offsets, so leading silence still lines up)."""
    return similarity(a[:200], b[:200])[0]
