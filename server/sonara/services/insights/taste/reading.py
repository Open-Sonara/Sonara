"""What the taste pages read: the recordings of some days once, with what the catalog says about them, and everything else
worked out from that. Call it inside ``scope.as_person`` (``_pages.answer`` does).

A page asks about thousands of recordings in up to two dozen steps of a graph, so all steps come from one read
(:meth:`Reader.over`), and of the catalog only the dimensions a page shows (:class:`Known`)."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from sonara.services.analytics.breakdown import Amounts, Breakdown, Mean, Weight, average, breakdown_of
from sonara.services.analytics.catalog import FULL_FEATURES
from sonara.services.analytics.columns import Columns
from sonara.services.insights import registry
from sonara.services.insights.discovery._pages import Page
from sonara.services.insights.query import periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.periods import Span
from sonara.services.timemachine import history, keys
from sonara.services.timemachine import spread as reads
from sonara.services.timemachine.history import RecordingRow

__all__ = ["Known", "Listening", "Reader", "Step", "compared", "percentile", "spread", "steps_out"]

MAX_STEPS = 24
GRAPH_MONTHS = 12  # a graph goes back at least this far


class Known:
    """What the catalog says about the recordings a page has read, one dimension at a time, by recording key."""

    def __init__(self, db: Session) -> None:
        self.columns = Columns(db)
        self.tracks: dict[str, uuid.UUID] = {}
        self._values: dict[str, dict[str, tuple[str, ...]]] = {}
        self._numbers: dict[str, dict[str, float]] = {}

    def add(self, tracks: Mapping[str, uuid.UUID]) -> None:
        if tracks.keys() - self.tracks.keys():
            self.tracks |= tracks
            self._values, self._numbers = {}, {}  # (the columns still have what was read)

    def values(self, dimension: str) -> Mapping[str, tuple[str, ...]]:
        if dimension not in self._values:
            found = self.columns.read(dimension, self.tracks.values())
            self._values[dimension] = {key: found[t] for key, t in self.tracks.items()}
        return self._values[dimension]

    def numbers(self, feature: str) -> Mapping[str, float]:
        """What was measured (``catalog.FULL_FEATURES``), where it is known. A tempo of 0 is no tempo."""
        if feature not in self._numbers:
            found, n = self.columns.sound(self.tracks.values()), FULL_FEATURES.index(feature)
            self._numbers[feature] = {
                key: value
                for key, t in self.tracks.items()
                if t in found and (value := found[t][n]) is not None and not (feature == "bpm" and value <= 0)
            }
        return self._numbers[feature]

    def suggested_types(self) -> Mapping[str, frozenset[str]]:
        found = self.columns.suggested_types(self.tracks.values())
        return {key: found[t] for key, t in self.tracks.items() if t in found}


@dataclass
class Listening:
    """One period: ``rows`` are the library recordings the person may see (a step of a graph has only their ``amounts``).
    ``plays`` and ``listened_ms`` are all they may see, ``unmatched_plays`` the part of it the library doesn't have (nothing
    is known about that music). ``played``: the recordings with a play that may be told of."""

    first: date
    last: date
    rows: dict[uuid.UUID, RecordingRow] = field(default_factory=dict)
    amounts: Amounts[str] = field(default_factory=dict)
    known: Known | None = None
    played: Sequence[str] = ()
    different: int = 0  # recordings with a play, also those the person may not see (not counted for steps)
    plays: int = 0
    listened_ms: int = 0
    recordings: int = 0
    unmatched_plays: int = 0
    unmatched_ms: int = 0
    hidden: int = 0
    _parts: dict[str, Breakdown] = field(default_factory=dict, repr=False)

    @property
    def enough(self) -> bool:
        return self.plays >= registry.MIN_PLAYS

    def parts(self, dimensions: Iterable[str]) -> dict[str, Breakdown]:
        """The listening spread over each dimension. Recordings outside the library count as not known."""
        out = {}
        for dimension in dimensions:
            if (part := self._parts.get(dimension)) is None:
                part = breakdown_of(dimension, self.amounts, self.values(dimension),
                                    self.known.suggested_types() if self.known and self.rows and dimension == "version_types"
                                    else None)  # fmt: skip
                part.plays += self.unmatched_plays
                part.listened_ms += self.unmatched_ms
                self._parts[dimension] = part
            out[dimension] = part
        return out

    def values(self, dimension: str) -> Mapping[str, tuple[str, ...]]:
        """By recording key, of these recordings and others."""
        return self.known.values(dimension) if self.known is not None else {}

    def numbers(self, feature: str) -> Mapping[str, float]:
        return self.known.numbers(feature) if self.known is not None else {}

    def mean(self, feature: str, weight: Weight = "plays") -> Mean:
        """The average of a number of the sound over the listening of the library's recordings."""
        at = 0 if weight == "plays" else 1
        return average({key: amount[at] for key, amount in self.amounts.items()}, self.numbers(feature))

    def narrowed(self, keep: Iterable[uuid.UUID]) -> Listening:
        rows = {t: self.rows[t] for t in keep}
        return Listening(
            self.first, self.last, rows, _amounts(rows.values()), self.known, plays=sum(r.plays for r in rows.values()),
            listened_ms=sum(r.listened_ms for r in rows.values()), recordings=sum(1 for r in rows.values() if r.plays),
        )  # fmt: skip


def _amounts(rows: Iterable[RecordingRow]) -> dict[str, tuple[int, int]]:
    return {r.key: (r.plays, r.listened_ms) for r in rows}


@dataclass(frozen=True)
class Step:
    """One step of a graph: the days of it that are read."""

    id: str
    label: str
    first: date
    last: date


class Reader:
    """Reads periods, each once: a page asks for the same days from several places."""

    def __init__(self, ctx: Context) -> None:
        self.ctx = ctx
        self.known = Known(ctx.db)
        self.catalog = self.known.columns.catalog
        self._read: dict[tuple[date, date], Listening] = {}
        self._steps: dict[tuple[date, date], Listening] = {}
        self._silent: set[str] = set()  # recordings of steps that mayn't be told of

    def between(self, first: date, last: date) -> Listening:
        if (found := self._read.get((first, last))) is not None:
            return found
        db, sc = self.ctx.db, self.ctx.history
        self.ctx.limit_statements()  # a page reads many stretches, and has the time of one question for all of them
        rows = history.recordings(db, sc, first, last, played_only=False, brief=True)
        split = history.visible_rows(db, sc, rows)
        self.known.add({r.key: t for t, r in split.tracks.items()})
        outside = [r for r in rows if r.track_id is None]
        out = Listening(
            first, last, split.tracks, _amounts(split.tracks.values()), self.known,
            played=[r.key for r in rows if r.plays and (r.track_id is None or r.track_id in split.tracks
                                                        or not sc.restrictions.active)],
            different=sum(1 for r in rows if r.plays),
            recordings=sum(1 for r in (*split.tracks.values(), *outside) if r.plays),
            unmatched_plays=split.unmatched_plays, unmatched_ms=sum(r.listened_ms for r in outside), hidden=split.hidden,
        )  # fmt: skip
        out.plays = sum(r.plays for r in split.tracks.values()) + out.unmatched_plays
        out.listened_ms = sum(r.listened_ms for r in split.tracks.values()) + out.unmatched_ms
        self._read[(first, last)] = out
        return out

    def over(self, grain: periods.Grain, steps: Sequence[Step]) -> list[tuple[Step, Listening]]:
        """Each step of a graph (one after the other, of one grain) with its listening."""
        missing = [s for s in steps if (s.first, s.last) not in self._steps]
        if missing:
            db, sc = self.ctx.db, self.ctx.history
            self.ctx.limit_statements()
            found = reads.by_recording(db, sc, missing[0].first, missing[-1].last, reads.time_axis(grain),
                                       ("plays", "listened_ms"))  # fmt: skip
            self._look_up({key for amounts in found.values() for key in amounts} - self.known.tracks.keys())
            for s in missing:
                began = periods.bucket_span(grain, s.id)[0]
                amounts = found.get(began.year if grain == "year" else (began - history.EPOCH).days, {})
                self._steps[(s.first, s.last)] = self._step(s, amounts)
        return [(s, self._steps[(s.first, s.last)]) for s in steps]

    def _look_up(self, wanted: Iterable[str]) -> None:
        """Which of these recordings the library has and the person may see."""
        there = {key: t for key in wanted if (t := keys.track_id(key)) is not None}
        seen = history.visible_tracks(self.ctx.db, self.ctx.history, list(there.values()))
        self.known.add({key: t for key, t in there.items() if t in seen})
        if self.ctx.history.restrictions.active:
            self._silent |= {key for key, t in there.items() if t not in seen}

    def _step(self, step: Step, found: Mapping[str, tuple[int, ...]]) -> Listening:
        tracks = self.known.tracks
        amounts = {key: (plays, ms) for key, (plays, ms) in found.items() if key in tracks}
        outside = [amount for key, amount in found.items() if not key.startswith("t:")]
        out = Listening(
            step.first, step.last, amounts=amounts, known=self.known,
            played=[key for key, (plays, _) in found.items() if plays and key not in self._silent],
            recordings=sum(1 for plays, _ in (*amounts.values(), *outside) if plays),
            unmatched_plays=sum(plays for plays, _ in outside), unmatched_ms=sum(ms for _, ms in outside),
        )  # fmt: skip
        out.plays = sum(plays for plays, _ in amounts.values()) + out.unmatched_plays
        out.listened_ms = sum(ms for _, ms in amounts.values()) + out.unmatched_ms
        return out

    def steps(self, span: Span, since: date | None = None) -> tuple[periods.Grain, list[Step]]:
        """The steps of a graph up to the end of ``span``, from ``since`` (default: its first day) and at least a year
        back, never from before anything was known: months, or quarters or years when there would be too many."""
        ctx = self.ctx
        if ctx.first_day is None or ctx.first_day > span.last:
            return "month", []
        back = (
            span.last.year * 12 + span.last.month - GRAPH_MONTHS
        )  # (the month of the last day is the twelfth)
        year_back = date(back // 12, back % 12 + 1, 1)
        start = max(ctx.first_day, min(since or span.first, year_back))
        months = (span.last.year - start.year) * 12 + span.last.month - start.month + 1
        grain: periods.Grain = (
            "month" if months <= MAX_STEPS else "quarter" if months <= 3 * MAX_STEPS else "year"
        )
        out = []
        for bucket in periods.buckets(grain, start, span.last, ctx.week_starts):
            first, last = periods.bucket_span(grain, bucket)
            out.append(
                Step(bucket, periods.bucket_label(grain, bucket), max(first, start), min(last, span.last))
            )
        return grain, out

    def last_months(self, first: date, last: date, count: int = 3) -> list[Step]:
        """The last months of these days, the parts of them that are in it."""
        found = []
        for bucket in list(periods.buckets("month", first, last))[-count:]:
            a, b = periods.bucket_span("month", bucket)
            found.append(Step(bucket, periods.bucket_label("month", bucket), max(a, first), min(b, last)))
        return found


def compared(page: Page, reader: Reader) -> tuple[Listening, Listening | None]:
    """The period and the one it is compared with (None: there is none, or it is from before anything was known), with the
    warnings every page gives about them."""
    ctx, span, earlier = page.ctx, page.span, page.earlier
    now = reader.between(span.first, span.last)
    then = None
    if earlier is not None:
        if ctx.first_day is None or earlier.first < ctx.first_day:
            page.warn("comparison_before_history")
        if ctx.first_day is not None and earlier.last >= ctx.first_day:
            then = reader.between(earlier.first, earlier.last)
    page.enough, page.enough_before = now.enough, then is not None and then.enough
    if not now.enough:
        page.warn("too_little_data")
    elif then is not None and not then.enough:
        page.warn("comparison_too_little_data")
    if now.hidden:
        page.warn("hidden", count=now.hidden)
    return now, then


def steps_out(over: Iterable[tuple[Step, Listening]]) -> list[dict[str, Any]]:
    """The steps of a graph. ``enough_data`` false: its values are None."""
    return [{"id": s.id, "label": s.label, "from": s.first.isoformat(), "to": s.last.isoformat(), "plays": listening.plays,
             "enough_data": listening.enough} for s, listening in over]  # fmt: skip


def spread(part: Breakdown, weight: Weight = "plays") -> dict[str, float]:
    """Each value's share of the listening it is known for, in percent."""
    total = part.total(weight)
    return {k: 100 * n / total for k, n in part.amounts(weight).items()} if total else {}


def percentile(values: Iterable[tuple[float, int]], at: float) -> float | None:
    """The value below which this part (0 to 1) of the weight lies."""
    ordered = sorted((v, n) for v, n in values if n > 0)
    whole = sum(n for _, n in ordered)
    seen = 0
    for value, n in ordered:
        seen += n
        if seen >= at * whole:
            return value
    return None
