"""What the taste pages read: the recordings of some days once, with what the catalog says about them, and everything else
worked out from that. Call it inside ``scope.as_person`` (``_pages.answer`` does)."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sonara.services.analytics.breakdown import Breakdown, Weight, breakdowns
from sonara.services.analytics.catalog import FullCatalog, FullFacts
from sonara.services.insights import registry
from sonara.services.insights.discovery._pages import Page
from sonara.services.insights.query import periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.periods import Span
from sonara.services.timemachine import history
from sonara.services.timemachine.history import RecordingRow

__all__ = ["Listening", "Reader", "Step", "compared", "percentile", "spread", "steps_out"]

MAX_STEPS = 24
GRAPH_MONTHS = 12  # a graph goes back at least this far


@dataclass
class Listening:
    """One period: ``rows`` are the library recordings the person may see. ``plays`` and ``listened_ms`` are all they may
    see, ``unmatched_plays`` the part of it the library doesn't have (nothing is known about that music)."""

    first: date
    last: date
    rows: dict[uuid.UUID, RecordingRow] = field(default_factory=dict)
    facts: Mapping[uuid.UUID, FullFacts] = field(default_factory=dict)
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
        wanted = list(dimensions)
        fresh = breakdowns(self.rows, self.facts, [d for d in wanted if d not in self._parts])
        for part in fresh.values():
            part.plays += self.unmatched_plays
            part.listened_ms += self.unmatched_ms
        self._parts |= fresh
        return {d: self._parts[d] for d in wanted}

    def narrowed(self, keep: Iterable[uuid.UUID]) -> Listening:
        rows = {t: self.rows[t] for t in keep}
        return Listening(self.first, self.last, rows, self.facts, sum(r.plays for r in rows.values()),
                         sum(r.listened_ms for r in rows.values()), sum(1 for r in rows.values() if r.plays))  # fmt: skip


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
        self.catalog = FullCatalog(ctx.db)
        self._read: dict[tuple[date, date], Listening] = {}

    def between(self, first: date, last: date) -> Listening:
        if (found := self._read.get((first, last))) is not None:
            return found
        db, sc = self.ctx.db, self.ctx.history
        self.ctx.limit_statements()  # a page reads many stretches, and has the time of one question for all of them
        rows = history.recordings(db, sc, first, last, played_only=False, brief=True)
        split = history.visible_rows(db, sc, rows)
        facts = self.catalog.facts(split.tracks)
        outside = [r for r in rows if r.track_id is None]
        out = Listening(
            first, last, split.tracks, facts, recordings=sum(1 for r in (*split.tracks.values(), *outside) if r.plays),
            unmatched_plays=split.unmatched_plays, unmatched_ms=sum(r.listened_ms for r in outside), hidden=split.hidden,
        )  # fmt: skip
        out.plays = sum(r.plays for r in split.tracks.values()) + out.unmatched_plays
        out.listened_ms = sum(r.listened_ms for r in split.tracks.values()) + out.unmatched_ms
        self._read[(first, last)] = out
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

    def last_months(self, span: Span) -> list[Step]:
        """The last three months of a period, the parts of it that are in the period."""
        found = []
        for bucket in list(periods.buckets("month", span.first, span.last))[-3:]:
            first, last = periods.bucket_span("month", bucket)
            found.append(
                Step(
                    bucket,
                    periods.bucket_label("month", bucket),
                    max(first, span.first),
                    min(last, span.last),
                )
            )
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
