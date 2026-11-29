"""Boundaries from the sound itself: transitions between songs and changes in their acoustic character.

The recording is decoded with FFmpeg to low-rate mono PCM and cut into half-second frames. Each frame gives a
loudness (dB) and a coarse spectral shape (log energy in a few bands, loudness removed). Two curves come from that:

* **novelty** — how different the sound is just before and just after a moment (the spectral shape and loudness
  of the 10 seconds on each side), which rises where one song becomes another;
* **dips** — how much quieter a moment is than its surroundings, which rises at gaps and fades.

Their combination is searched for peaks at least ``min_gap_s`` apart. Every boundary found this way is a guess
and is marked uncertain. A continuous DJ mix blends songs into each other, so even a good guess doesn't give clean,
separable recordings: when few boundaries sit at a pause, the result says so.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

import numpy as np

RATE = 8000  # Hz; enough for the spectral shape of music, small enough for two-hour recordings
HOP_S = 0.5
BANDS = 16
WINDOW_S = 10.0  # each side of a moment when comparing before and after
DIP_DB = 10.0  # a moment this much quieter than its surroundings counts as a pause
_EPS = 1e-10


@dataclass(slots=True)
class Result:
    boundaries_ms: list[int]
    at_pause: int  # how many boundaries sit at a pause (a gap or a fade)
    frames: int

    @property
    def continuous(self) -> bool:
        """Few boundaries at a pause: the songs run into each other (a continuous mix)."""
        return bool(self.boundaries_ms) and self.at_pause * 2 < len(self.boundaries_ms)


def _flags() -> int:
    return int(getattr(subprocess, "BELOW_NORMAL_PRIORITY_CLASS", 0)) if sys.platform == "win32" else 0


def decode(path: Path, *, rate: int = RATE, chunk_s: float = 60.0) -> Iterator[np.ndarray]:
    """The recording as mono float samples in [-1, 1], ``chunk_s`` seconds at a time (FFmpeg)."""
    binary = shutil.which("ffmpeg")
    if binary is None:
        raise FileNotFoundError("ffmpeg")
    command = [binary, "-nostdin", "-hide_banner", "-loglevel", "error", "-i", str(path), "-map", "0:a:0", "-vn",
               "-ac", "1", "-ar", str(rate), "-f", "s16le", "-acodec", "pcm_s16le", "-"]  # fmt: skip
    process = subprocess.Popen(  # noqa: S603
        command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, creationflags=_flags()
    )
    assert process.stdout is not None
    size = int(rate * chunk_s) * 2
    try:
        while True:
            data = process.stdout.read(size)
            if not data:
                break
            usable = len(data) - (len(data) % 2)
            yield np.frombuffer(data[:usable], dtype="<i2").astype(np.float32) / 32768.0
    finally:
        process.stdout.close()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()


def _band_edges(rate: int, hop: int) -> np.ndarray:
    freqs = np.fft.rfftfreq(hop, d=1.0 / rate)
    edges_hz = np.geomspace(50.0, rate / 2 * 0.95, BANDS + 1)
    return np.searchsorted(freqs, edges_hz)


def features(
    chunks: Iterator[np.ndarray] | list[np.ndarray], *, rate: int = RATE, hop_s: float = HOP_S
) -> np.ndarray:
    """Per frame: loudness in dB, then the spectral shape (``BANDS`` log band energies minus their mean)."""
    hop = int(rate * hop_s)
    edges = _band_edges(rate, hop)
    window = np.hanning(hop).astype(np.float32)
    rows: list[np.ndarray] = []
    carry = np.zeros(0, dtype=np.float32)
    for chunk in chunks:
        samples = np.concatenate([carry, np.asarray(chunk, dtype=np.float32)])
        count = len(samples) // hop
        carry = samples[count * hop :]
        if count == 0:
            continue
        frames = samples[: count * hop].reshape(count, hop)
        loud = 10 * np.log10(np.mean(frames**2, axis=1) + _EPS)
        power = np.abs(np.fft.rfft(frames * window, axis=1)) ** 2
        cumulative = np.concatenate([np.zeros((count, 1)), np.cumsum(power, axis=1)], axis=1)
        bands = cumulative[:, edges[1:]] - cumulative[:, edges[:-1]]
        shape = np.log10(bands + _EPS)
        shape -= shape.mean(axis=1, keepdims=True)
        rows.append(np.column_stack([loud, shape]))
    if not rows:
        return np.zeros((0, BANDS + 1))
    return np.vstack(rows)


def _window_means(values: np.ndarray, width: int) -> tuple[np.ndarray, np.ndarray]:
    """Means of the ``width`` frames before and after each frame boundary (shorter near the edges)."""
    n = len(values)
    cumulative = np.concatenate([np.zeros((1, values.shape[1])), np.cumsum(values, axis=0)])
    index = np.arange(n)
    lo, hi = np.maximum(index - width, 0), np.minimum(index + width, n)
    before = (cumulative[index] - cumulative[lo]) / np.maximum(index - lo, 1)[:, None]
    after = (cumulative[hi] - cumulative[index]) / np.maximum(hi - index, 1)[:, None]
    return before, after


def curves(feats: np.ndarray, *, hop_s: float = HOP_S) -> tuple[np.ndarray, np.ndarray]:
    """(novelty, dip in dB) per frame boundary."""
    n = len(feats)
    if n == 0:
        return np.zeros(0), np.zeros(0)
    width = max(2, int(WINDOW_S / hop_s))
    before, after = _window_means(feats, width)
    shape = np.linalg.norm(before[:, 1:] - after[:, 1:], axis=1) / np.sqrt(BANDS)
    loudness = np.abs(before[:, 0] - after[:, 0]) / 10.0
    novelty = shape + 0.5 * loudness
    novelty[0] = 0.0
    loud = feats[:, 0]
    # the surroundings: the median loudness of the window around; the moment: the quietest of three frames
    padded = np.pad(loud, width, mode="edge")
    windows = np.lib.stride_tricks.sliding_window_view(padded, 2 * width + 1)
    surroundings = np.median(windows, axis=1)
    quiet = np.minimum.reduce([np.roll(loud, 1), loud, np.roll(loud, -1)])
    quiet[0], quiet[-1] = loud[0], loud[-1]
    dip = np.clip(surroundings - quiet, 0.0, None)
    return novelty, dip


def _z(values: np.ndarray) -> np.ndarray:
    spread = float(values.std())
    return (values - float(values.mean())) / spread if spread > 1e-9 else np.zeros_like(values)


def pick(score: np.ndarray, *, hop_s: float, min_gap_s: float, limit: int) -> list[int]:
    """Frame indexes of the strongest peaks of ``score``, at least ``min_gap_s`` apart and from either end."""
    n = len(score)
    gap = max(1, int(min_gap_s / hop_s))
    if n < 2 * gap + 1:
        return []
    smooth = np.convolve(score, np.ones(3) / 3, mode="same")
    threshold = float(smooth.mean() + 0.5 * smooth.std())
    peaks = [
        i
        for i in range(gap, n - gap)
        if smooth[i] >= threshold and smooth[i] == smooth[max(0, i - 2) : i + 3].max()
    ]
    chosen: list[int] = []
    for i in sorted(peaks, key=lambda p: -smooth[p]):
        if all(abs(i - c) >= gap for c in chosen):
            chosen.append(i)
            if len(chosen) >= limit:
                break
    return sorted(chosen)


def boundaries(feats: np.ndarray, *, hop_s: float = HOP_S, min_gap_s: float = 60.0) -> Result:
    """Where songs most likely change, as milliseconds from the start (never 0)."""
    novelty, dip = curves(feats, hop_s=hop_s)
    if len(novelty) == 0:
        return Result([], 0, 0)
    score = _z(novelty) + 0.75 * _z(dip)
    duration_s = len(feats) * hop_s
    found = pick(score, hop_s=hop_s, min_gap_s=min_gap_s, limit=max(0, int(duration_s // min_gap_s)))
    at_pause = sum(1 for i in found if dip[max(0, i - 2) : i + 3].max() >= DIP_DB)
    return Result([round(i * hop_s * 1000) for i in found], at_pause, len(feats))


def analyze(path: Path, *, min_gap_s: float = 60.0) -> Result:
    """Decode ``path`` and find its likely song boundaries (needs FFmpeg)."""
    return boundaries(features(decode(path)), min_gap_s=min_gap_s)
