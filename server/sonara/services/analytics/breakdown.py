"""Listening spread over the values of a dimension (genres, labels, languages, tempo…), by plays and by time, with how much
of it is known.

Feed it the visible library recordings of a range (``timemachine.history.visible_rows(...).tracks``, read with
``played_only=False``) and :class:`~sonara.services.analytics.catalog.FullCatalog` facts::

    split = history.visible_rows(db, sc, history.recordings(db, sc, first, last, played_only=False))
    catalog = FullCatalog(db)
    parts = breakdowns(split.tracks, catalog.facts(split.tracks), ("genres", "languages"))
    parts["genres"].top(10, "time", names=catalog.labels("genres", parts["genres"].values))

**What 100 % is.** A recording counts for each of its values (a duet for both performers, a track with two genres for
both), so shares are parts of the sum over the values, not of the plays: :attr:`Breakdown.total`. ``coverage`` is the part
of the listening whose recordings have a known value. Plays of recordings that aren't in the library have no facts:
they're ``VisibleRows.unmatched_plays``, to be shown beside it.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field
from statistics import fmean
from typing import TYPE_CHECKING, Literal

from sonara.services import statistics
from sonara.services.analytics.buckets import HISTOGRAMS, Bucket, bucket_of, buckets_between
from sonara.services.analytics.catalog import FULL_FEATURES, FullFacts
from sonara.services.analytics.distributions import ESTIMATED_DIMENSIONS, Basis
from sonara.services.library.text import search_key

if TYPE_CHECKING:
    from sonara.services.timemachine.history import RecordingRow

__all__ = [
    "Amounts",
    "Breakdown",
    "Mean",
    "Value",
    "Weight",
    "average",
    "breakdown_of",
    "breakdowns",
    "histogram",
    "means",
]

Weight = Literal["plays", "time"]
_NO_FACTS = FullFacts(uuid.UUID(int=0))


@dataclass(slots=True)
class Value:
    """What one value adds up to: ``recordings`` counts those played; ``suggested_*``: the part that only rests on a
    suggestion (a version type nobody confirmed, a language Sonara inferred)."""

    plays: int = 0
    listened_ms: int = 0
    recordings: int = 0
    events: int = 0
    skipped: int = 0
    completed: int = 0
    known_outcome: int = 0
    known_plays: int = 0
    suggested_plays: int = 0
    suggested_ms: int = 0

    def add(self, row: RecordingRow, *, suggested: bool) -> None:
        self.plays += row.plays
        self.listened_ms += row.listened_ms
        self.recordings += row.plays > 0
        self.events += row.events
        self.skipped += row.skipped
        self.completed += row.completed
        self.known_outcome += row.known_outcome
        self.known_plays += row.known_plays
        if suggested:
            self.suggested_plays += row.plays
            self.suggested_ms += row.listened_ms

    def amount(self, weight: Weight) -> int:
        return self.plays if weight == "plays" else self.listened_ms


@dataclass
class Breakdown:
    """Listening over one dimension. ``plays`` and ``listened_ms``: the listening it is about (a play counts once);
    ``known_*``: the part whose recordings have a value."""

    dimension: str
    values: dict[str, Value] = field(default_factory=dict)
    plays: int = 0
    listened_ms: int = 0
    known_plays: int = 0
    known_ms: int = 0

    @property
    def basis(self) -> Basis:
        """Counted, or resting on the analysis of the sound."""
        estimated = self.dimension in ESTIMATED_DIMENSIONS or self.dimension in FULL_FEATURES
        return "estimated" if estimated else "measured"

    def add(self, row: RecordingRow, found: Iterable[str], suggested: Iterable[str] = ()) -> None:
        keys = list(dict.fromkeys(found))
        self.plays += row.plays
        self.listened_ms += row.listened_ms
        if keys:
            self.known_plays += row.plays
            self.known_ms += row.listened_ms
        for key in keys:
            self.values.setdefault(key, Value()).add(row, suggested=key in suggested)

    def amounts(self, weight: Weight = "plays") -> dict[str, int]:
        """Every value with its plays or listening time (for ``jensen_shannon`` and charts)."""
        return {k: n for k, v in self.values.items() if (n := v.amount(weight)) > 0}

    def total(self, weight: Weight = "plays") -> int:
        """What shares are parts of: the sum over the values."""
        return sum(self.amounts(weight).values())

    def coverage(self, weight: Weight = "plays") -> float | None:
        """The part of the listening with a known value (None without listening)."""
        known, whole = (
            (self.known_plays, self.plays) if weight == "plays" else (self.known_ms, self.listened_ms)
        )
        return round(known / whole, 4) if whole else None

    def diversity(self, weight: Weight = "plays") -> float | None:
        """How evenly it is spread: 0 one value only, 1 all the same (normalized Shannon entropy)."""
        return statistics.diversity(list(self.amounts(weight).values()))

    def top(
        self, n: int | None = None, weight: Weight = "plays", *, names: Mapping[str, str | None] | None = None
    ) -> list[tuple[str, Value, float]]:
        """``(value, what it adds up to, share)``, most first; ties by the other weight, by name (``names``: those of
        ``FullCatalog.labels``), by key."""
        other: Weight = "time" if weight == "plays" else "plays"
        total = self.total(weight)

        def order(item: tuple[str, Value]) -> tuple[int, int, str, str]:
            key, value = item
            name = search_key(names.get(key)) if names is not None else ""
            return -value.amount(weight), -value.amount(other), name, key

        ranked = sorted(((k, v) for k, v in self.values.items() if v.amount(weight) > 0), key=order)
        return [(k, v, v.amount(weight) / total) for k, v in ranked[:n]]


def breakdowns(rows: Mapping[uuid.UUID, RecordingRow], facts: Mapping[uuid.UUID, FullFacts],
               dimensions: Iterable[str]) -> dict[str, Breakdown]:  # fmt: skip
    """One :class:`Breakdown` per dimension (``catalog.FULL_DIMENSIONS``) of the recordings ``rows``."""
    out = {d: Breakdown(d) for d in dimensions}
    for track_id, row in rows.items():
        known = facts.get(track_id, _NO_FACTS)
        for dimension, part in out.items():
            part.add(row, known.values(dimension), known.suggested(dimension))
    return out


type Amounts[K] = Mapping[K, tuple[int, int]]  # plays and listening time of each recording


def breakdown_of[K](
    dimension: str, amounts: Amounts[K], values: Mapping[K, Collection[str]],
    suggested: Mapping[K, Collection[str]] | None = None,
) -> Breakdown:  # fmt: skip
    """The same for one dimension and nothing but plays and time: what graphs of many steps need of thousands of
    recordings. ``values``: what is known of each (``columns.Columns``), without repeats."""
    out = Breakdown(dimension)
    found = out.values
    plays = listened = known_plays = known_ms = 0
    for key, (count, ms) in amounts.items():
        plays += count
        listened += ms
        if not (known := values.get(key)):
            continue
        known_plays += count
        known_ms += ms
        for name in known:
            if (value := found.get(name)) is None:
                value = found[name] = Value()
            value.plays += count
            value.listened_ms += ms
            value.recordings += count > 0
    out.plays, out.listened_ms, out.known_plays, out.known_ms = plays, listened, known_plays, known_ms
    for key, unsure in (suggested or {}).items():
        if key in amounts:
            for name in unsure:
                found[name].suggested_plays += amounts[key][0]
                found[name].suggested_ms += amounts[key][1]
    return out


def histogram(rows: Mapping[uuid.UUID, RecordingRow], facts: Mapping[uuid.UUID, FullFacts],
              feature: str) -> tuple[Breakdown, list[Bucket]]:  # fmt: skip
    """Listening over the steps of one number (``buckets.HISTOGRAMS``), and the steps to draw, empty ones included."""
    if feature not in HISTOGRAMS:
        raise ValueError(f"unknown feature {feature!r}")
    out = Breakdown(feature)
    for track_id, row in rows.items():
        bucket = bucket_of(feature, facts.get(track_id, _NO_FACTS).sound.get(feature))
        out.add(row, [bucket.key] if bucket is not None else [])
    return out, buckets_between(feature, out.values)


@dataclass(frozen=True)
class Mean:
    """The average of one number over the listening whose recordings were analyzed (None: none was), and its part."""

    value: float | None
    coverage: float | None


def means(rows: Mapping[uuid.UUID, RecordingRow], facts: Mapping[uuid.UUID, FullFacts],
          weight: Weight = "plays") -> dict[str, Mean]:  # fmt: skip
    """The averages of ``catalog.FULL_FEATURES`` over the listening (estimates)."""
    amounts = {t: r.plays if weight == "plays" else r.listened_ms for t, r in rows.items()}
    return {
        feature: average(amounts, {t: f.sound[feature] for t, f in facts.items() if feature in f.sound})
        for feature in FULL_FEATURES
    }


def average[K](weights: Mapping[K, int], numbers: Mapping[K, float]) -> Mean:
    """The average of one number (``numbers``: where it is known) over the listening."""
    known = [(numbers[k], n) for k, n in weights.items() if n > 0 and k in numbers]
    whole = sum(weights.values())
    return Mean(round(fmean((v for v, _ in known), weights=[n for _, n in known]), 4) if known else None,
                round(sum(n for _, n in known) / whole, 4) if whole else None)  # fmt: skip
