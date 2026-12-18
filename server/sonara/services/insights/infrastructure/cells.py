"""A dataset over something that is recorded per day: the part all of them have in common.

A subclass gives what was recorded per day and group (:meth:`Cells.cells`), as named inputs, and says how a metric follows from the
added-up inputs (:attr:`Cells.measures`). Days, weeks and months, filters, "only these" and rates over any
grouping follow from that: a rate is always the rate of the sums, never an average of rates.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, date, timedelta
from typing import Any, ClassVar

from sqlalchemy import text
from sqlalchemy.orm import Session

from sonara.services.insights.query import filters, periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import (
    Coverage,
    Dataset,
    Dimension,
    Label,
    Plan,
    Row,
    Table,
    Value,
)
from sonara.services.insights.query.periods import Grain, Span

__all__ = ["DAYS", "DAY_WEEK_MONTH", "UTC_DAYS", "Cell", "Cells", "Found", "Sums", "rate", "ratio",
           "rows_in", "text_id", "total"]  # fmt: skip

Sums = Mapping[str, float]
Measure = Callable[[Sums], Value]
UTC_DAYS = "Days are UTC days."
DAY_WEEK_MONTH = (
    Dimension("day", "Day", "time", grain="day"),
    Dimension("week", "Week", "time", grain="week"),
    Dimension("month", "Month", "time", grain="month"),
)
DAYS: dict[str, Grain] = {d.key: d.grain for d in DAY_WEEK_MONTH if d.grain is not None}


def total(*names: str) -> Measure:
    """What these inputs add up to (not known when none of them is)."""

    def measure(sums: Sums) -> Value:
        found = [sums[n] for n in names if n in sums]
        return round(sum(found)) if found else None

    return measure


def ratio(part: str, whole: str, *, digits: int = 1) -> Measure:
    """One input per unit of another (not known when there is none of it)."""

    def measure(sums: Sums) -> Value:
        of = sums.get(whole) or 0
        return round(sums.get(part, 0) / of, digits) if of > 0 else None

    return measure


def rate(part: str, *rest: str) -> Measure:
    """``part`` as percent of itself and the rest (not known when there was nothing at all)."""

    def measure(sums: Sums) -> Value:
        of = sum(sums.get(n, 0) for n in (part, *rest))
        return round(100 * sums.get(part, 0) / of, 1) if of > 0 else None

    return measure


@dataclass(slots=True)
class Cell:
    """What was recorded on one day for one combination of the other dimensions. An input that isn't known is left out."""

    day: date
    keys: Mapping[str, str | None]
    sums: Sums


@dataclass
class Found:
    """What a subclass read: the cells, and what is to be said about them."""

    cells: Iterable[Cell]
    coverage: list[Coverage] = field(default_factory=list)
    labels: dict[tuple[str, str], Label] = field(default_factory=dict)
    currency: str | None = None


class Cells(Dataset):
    """See the module. ``peaks``: inputs of which the largest counts instead of the sum."""

    recorded = True
    cache_ttl_s = 120
    measures: ClassVar[Mapping[str, Measure]] = {}
    peaks: ClassVar[frozenset[str]] = frozenset()

    def cells(self, ctx: Context, plan: Plan, keys: tuple[str, ...], since: date, until: date) -> Found:
        """Per day and ``keys`` (the dimensions and fields the question needs, without days), from ``since`` to
        ``until``."""
        raise NotImplementedError

    def covered(self, plan: Plan, sums: Sums) -> list[Coverage]:
        """What isn't known about the inputs that matched (all of them added up)."""
        return []

    def recorded_until(self, ctx: Context) -> date:
        """The last day there can be anything for."""
        return ctx.now.astimezone(UTC).date()

    def first_day(self, ctx: Context) -> date | None:
        raise NotImplementedError

    def needed(self, plan: Plan) -> tuple[str, ...]:
        """What cells have to be grouped by, besides the day."""
        used = [*plan.dimensions, *sorted(filters.used_fields(plan.filters)), *plan.only]
        return tuple(dict.fromkeys(k for k in used if k not in DAYS))

    def known(self, ctx: Context, span: Span) -> tuple[date, date] | None:
        """The days of a period that were recorded (None: none of them)."""
        first = self.first_day(ctx)
        if first is None:
            return None
        since, until = max(first, span.first), min(self.recorded_until(ctx), span.last)
        return (since, until) if since <= until else None

    def run(self, ctx: Context, plan: Plan) -> Table:
        days = self.known(ctx, plan.span)
        if days is None:
            unknown: dict[str, Value] = dict.fromkeys(plan.metrics)
            coverage = [Coverage("day", 0, plan.span.days, "days", since=self.first_day(ctx))]
            rows = [] if plan.dimensions else [Row((), unknown)]
            return Table(rows, coverage=coverage, warnings=("before_recording",))
        found = self.cells(ctx, plan, self.needed(plan), *days)
        groups: dict[tuple[str | None, ...], dict[str, float]] = {} if plan.dimensions else {(): {}}
        everything: dict[str, float] = {}
        for cell in found.cells:

            def value_of(name: str, cell: Cell = cell) -> str | None:
                if name in DAYS:
                    return periods.bucket(DAYS[name], cell.day, ctx.week_starts)
                return cell.keys.get(name)

            if not filters.matches(plan.filters, value_of):
                continue
            ids = tuple(value_of(name) for name in plan.dimensions)
            if any(ids[plan.dimension(name)] not in only for name, only in plan.only.items()):
                continue
            for sums in (groups.setdefault(ids, {}), everything):
                for name, value in cell.sums.items():
                    highest = name in self.peaks
                    sums[name] = max(sums.get(name, value), value) if highest else sums.get(name, 0) + value
        rows = [Row(ids, {m: self._value(m, sums) for m in plan.metrics}) for ids, sums in groups.items()]
        # "Not known: 0" says nothing: the downloads that worked when failures are asked for by reason, for example
        named = [i for i, name in enumerate(plan.dimensions) if name not in DAYS]
        rows = [r for r in rows if all(r.ids[i] is not None for i in named) or any(r.values.values())]
        rows += self._later(ctx, plan, days[1])
        coverage = [*found.coverage, *self.covered(plan, everything)]
        late = days[0] > plan.span.first
        if late:
            missing = (days[0] - plan.span.first).days
            coverage.append(Coverage("day", plan.span.days - missing, plan.span.days, "days", since=days[0]))
        return Table(rows, coverage=coverage, labels=found.labels, currency=found.currency,
                     warnings=("before_recording",) if late else ())  # fmt: skip

    def _value(self, key: str, sums: Sums) -> Value:
        """Nothing found on days that were recorded: 0 for what is counted, not known for rates."""
        value = self.measures[key](sums)
        metric = self.metric(key)
        return metric.empty if value is None and metric is not None else value

    def _later(self, ctx: Context, plan: Plan, until: date) -> list[Row]:
        """Today, for somebody whose day has begun before UTC's: nothing is known about it yet, so it isn't 0."""
        if len(plan.dimensions) != 1 or plan.dimensions[0] not in DAYS or until >= plan.span.last:
            return []
        grain, empty = DAYS[plan.dimensions[0]], dict.fromkeys(plan.metrics)
        day, out = until + timedelta(days=1), []
        last = periods.bucket(grain, until, ctx.week_starts)
        while day <= plan.span.last:
            bucket = periods.bucket(grain, day, ctx.week_starts)
            if bucket != last:
                out.append(Row((bucket,), empty))
                last = bucket
            day += timedelta(days=1)
        return out

    def estimate(self, ctx: Context, plan: Plan) -> int:
        days = self.known(ctx, plan.span)
        return 0 if days is None else (days[1] - days[0]).days + 1


def rows_in(db: Session, table: str) -> int:
    """About how many rows a table has (PostgreSQL's own estimate, 0 when it has none yet)."""
    found = db.scalar(
        text("SELECT reltuples::bigint FROM pg_class WHERE oid = to_regclass(:name)"), {"name": table}
    )
    return max(0, int(found or 0))


def text_id(value: Any) -> str | None:
    return None if value is None else str(value)
