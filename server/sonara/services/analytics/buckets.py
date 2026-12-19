"""Numbers from the analysis of the sound in steps, for charts: tempo by 10 BPM, energy and danceability by 0.1,
loudness and loudness range by 2 LU. Steps start at round numbers, so charts of different periods have the same ones.
"""

from __future__ import annotations

import math
from collections.abc import Iterable
from dataclasses import dataclass
from functools import cache

__all__ = ["HISTOGRAMS", "Bucket", "Histogram", "bucket_of", "buckets_between"]


@dataclass(frozen=True)
class Histogram:
    """How one number is cut into steps. ``low``/``high``: where the scale ends (values outside count in its first or last
    step)."""

    feature: str
    step: float
    unit: str
    low: float
    high: float
    digits: int = 0


HISTOGRAMS: dict[str, Histogram] = {
    "bpm": Histogram("bpm", 10, "BPM", 0, 300),
    "energy": Histogram("energy", 0.1, "", 0, 1, digits=1),
    "danceability": Histogram("danceability", 0.1, "", 0, 1, digits=1),
    "loudness": Histogram("loudness", 2, "LUFS", -70, 0),
    "loudness_range": Histogram("loudness_range", 2, "LU", 0, 40),
}


@dataclass(frozen=True)
class Bucket:
    """One step: values from ``low`` up to, but not including, ``high`` (the last one of a scale includes it)."""

    key: str
    low: float
    high: float
    label: str


@cache  # a few dozen steps a feature, named for every recording of a library
def _bucket(h: Histogram, index: int) -> Bucket:
    low = round(h.low + index * h.step, 6)
    high = round(low + h.step, 6)
    text = f"{low:.{h.digits}f} to {high:.{h.digits}f}"
    return Bucket(f"{low:.{h.digits}f}", low, high, f"{text} {h.unit}".strip())


def _index(h: Histogram, value: float) -> int:
    last = round((h.high - h.low) / h.step) - 1
    return min(max(math.floor(round((value - h.low) / h.step, 6)), 0), last)


def bucket_of(feature: str, value: float | None) -> Bucket | None:
    """The step ``value`` lies in (None: it isn't known; a tempo of 0 is no tempo)."""
    h = HISTOGRAMS[feature]
    if value is None or not math.isfinite(value) or (feature == "bpm" and value <= 0):
        return None
    return _bucket(h, _index(h, value))


def buckets_between(feature: str, keys: Iterable[str]) -> list[Bucket]:
    """Every step from the lowest to the highest of ``keys``, empty ones in between included."""
    h = HISTOGRAMS[feature]
    found = sorted(_index(h, float(k)) for k in keys)
    return [_bucket(h, i) for i in range(found[0], found[-1] + 1)] if found else []
