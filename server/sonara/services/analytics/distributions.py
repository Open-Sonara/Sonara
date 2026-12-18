"""Plays over the values of one thing (genres, decades, …): how often each, for how much of the listening it is known,
how evenly it is spread and how far two of them are apart. Used by Time Machine, Blend and Insights.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, Literal

from sonara.services import statistics

Basis = Literal["measured", "estimated", "inferred"]
ESTIMATED_DIMENSIONS = frozenset(
    {"moods", "activities", "keys", "audio_features"}
)  # from analysis of the sound
FEATURE_NAMES = ("bpm", "energy", "danceability", "loudness_lufs")
MIN_KNOWN_SHARE = 0.2  # a distribution known for fewer of the plays than this isn't compared


@dataclass
class Distribution:
    """Plays over the values of one dimension. ``counts``: plays per value (a play counts for each value of its
    recording); ``plays``: the plays this distribution is about (the period's visible library plays; for
    ``quality`` its counted plays since 1.8.0); ``known``: those with at least one known value; ``labels``: display
    names filled for the values shown."""

    dimension: str
    counts: dict[str, int] = field(default_factory=dict)
    plays: int = 0
    known: int = 0
    labels: dict[str, str | None] = field(default_factory=dict)

    @property
    def basis(self) -> Basis:
        return "estimated" if self.dimension in ESTIMATED_DIMENSIONS else "measured"

    @property
    def total(self) -> int:
        return sum(self.counts.values())

    @property
    def coverage(self) -> float | None:
        """The share of :attr:`plays` with a known value (None without plays)."""
        return round(self.known / self.plays, 4) if self.plays else None

    @property
    def diversity(self) -> float | None:
        return statistics.diversity(list(self.counts.values()))

    def shares(self) -> dict[str, float]:
        total = self.total
        return {k: v / total for k, v in self.counts.items()} if total else {}

    def top(self, n: int | None = None) -> list[tuple[str, int, float]]:
        """``(value, plays, share)`` by plays (ties by value)."""
        total = self.total
        ranked = sorted(self.counts.items(), key=lambda kv: (-kv[1], kv[0]))
        chosen = ranked if n is None else ranked[:n]
        return [(k, v, v / total if total else 0.0) for k, v in chosen]

    def add(self, other: Distribution) -> None:
        for k, v in other.counts.items():
            self.counts[k] = self.counts.get(k, 0) + v
        self.plays += other.plays
        self.known += other.known
        self.labels.update(other.labels)

    def out(self, *, top: int | None = 10, days: int | None = None) -> dict[str, Any]:
        """``{dimension, basis, plays, known, coverage, diversity, values, items: [{key, label, plays, share,
        per_day}]}`` (``per_day`` over ``days`` when given)."""
        return {"dimension": self.dimension, "basis": self.basis, "plays": self.plays, "known": self.known,
                "coverage": self.coverage, "diversity": self.diversity, "values": len(self.counts),
                "items": [{"key": k, "label": self.labels.get(k), "plays": v, "share": round(s, 4),
                           "per_day": round(v / days, 4) if days else None} for k, v, s in self.top(top)]}  # fmt: skip


@dataclass
class Features:
    """Audio features averaged over plays (estimates from analysis): per feature the play-weighted sum and the plays
    behind it; ``known`` plays had an analyzed recording out of ``plays``."""

    sums: dict[str, float] = field(default_factory=dict)
    weights: dict[str, int] = field(default_factory=dict)
    plays: int = 0
    known: int = 0

    def add_track(self, values: tuple[float | None, ...] | None, plays: int) -> None:
        self.plays += plays
        if not values:
            return
        self.known += plays
        for name, value in zip(FEATURE_NAMES, values, strict=False):
            if value is not None:
                self.sums[name] = self.sums.get(name, 0.0) + float(value) * plays
                self.weights[name] = self.weights.get(name, 0) + plays

    def add(self, other: Features) -> None:
        for name, value in other.sums.items():
            self.sums[name] = self.sums.get(name, 0.0) + value
            self.weights[name] = self.weights.get(name, 0) + other.weights.get(name, 0)
        self.plays += other.plays
        self.known += other.known

    def value(self, name: str) -> float | None:
        weight = self.weights.get(name, 0)
        return self.sums[name] / weight if weight else None

    @property
    def coverage(self) -> float | None:
        return round(self.known / self.plays, 4) if self.plays else None

    def out(self) -> dict[str, Any]:
        return {"basis": "estimated", **{n: (round(v, 3) if (v := self.value(n)) is not None else None)
                                         for n in FEATURE_NAMES},
                "plays": self.plays, "known": self.known, "coverage": self.coverage}  # fmt: skip


def jensen_shannon(p: Mapping[str, float], q: Mapping[str, float]) -> float:
    """Jensen-Shannon divergence (base 2, 0 = the same, 1 = nothing in common) of two distributions given as
    weights per value (normalized here)."""
    sp, sq = sum(p.values()), sum(q.values())
    if sp <= 0 or sq <= 0:
        return 0.0 if sp <= 0 and sq <= 0 else 1.0
    total = 0.0
    for key in set(p) | set(q):
        a, b = p.get(key, 0.0) / sp, q.get(key, 0.0) / sq
        m = (a + b) / 2
        if a > 0:
            total += 0.5 * a * math.log2(a / m)
        if b > 0:
            total += 0.5 * b * math.log2(b / m)
    return max(0.0, min(1.0, total))
