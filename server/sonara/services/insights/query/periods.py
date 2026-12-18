"""Which days a question is about (decisions §3, §8).

:func:`resolve` turns a :class:`~.schema.Period` into a :class:`Span` of the person's local days, in their time zone and
with their first day of the week. :func:`earlier` finds what it is compared with. A period that isn't over is compared
with the **same part** of the earlier one: the first 18 days of this month with the first 18 days of the last, never
with all of it.

Days are dates, so a day with 23 or 25 hours is one day like any other; :meth:`Span.instants` gives the moments between
which its plays started.

**Buckets** are the values of time dimensions (``day``, ``week``, ``month``, ``quarter``, ``year``). Their ids sort as
text: ``2026-03-02`` (a day, or the first day of a week), ``2026-03``, ``2026-Q1``, ``2026``.
"""

from __future__ import annotations

import calendar
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any, Literal, cast
from zoneinfo import ZoneInfo

from sqlalchemy import ColumnElement, Integer, func, literal
from sqlalchemy import cast as sql_cast

from sonara.core.errors import ValidationFailed
from sonara.services.insights.query.schema import Compare, Period

__all__ = [
    "GRAINS",
    "PRESET_LABELS",
    "Grain",
    "Span",
    "align",
    "bucket",
    "bucket_label",
    "bucket_span",
    "bucket_sql",
    "buckets",
    "earlier",
    "resolve",
    "shift_years",
]

Grain = Literal["day", "week", "month", "quarter", "year"]
GRAINS: tuple[Grain, ...] = ("day", "week", "month", "quarter", "year")
MIN_DAY, MAX_DAY = date(1970, 1, 1), date(2100, 12, 31)
MAX_DAYS = 366 * 150

PRESET_LABELS: dict[str, str] = {
    "today": "Today",
    "yesterday": "Yesterday",
    "last_7": "Last 7 days",
    "last_30": "Last 30 days",
    "last_90": "Last 90 days",
    "last_365": "Last 365 days",
    "week": "This week",
    "month": "This month",
    "quarter": "This quarter",
    "year": "This year",
    "last_week": "Last week",
    "last_month": "Last month",
    "last_quarter": "Last quarter",
    "last_year": "Last year",
    "lifetime": "All time",
}
_ROLLING = {"last_7": 7, "last_30": 30, "last_90": 90, "last_365": 365}
_MONTHS = {"month": 1, "quarter": 3, "season": 3, "year": 12, "decade": 120}  # calendar units, in months


@dataclass(frozen=True)
class Span:
    """Local days ``first`` to ``last`` (both included): the part of the period that has passed. ``end`` is the day the
    period ends, later than ``last`` while it is running. ``kind``: ``day``, ``week``, ``month``, ``quarter``, ``season``,
    ``year``, ``decade`` (calendar units), ``rolling``, ``range`` or ``lifetime``."""

    first: date
    last: date
    end: date
    kind: str
    label: str
    running: bool = False

    @property
    def days(self) -> int:
        return (self.last - self.first).days + 1

    def instants(self, tz: str) -> tuple[datetime, datetime]:
        """The moments ``[start, end)`` of these local days in ``tz``."""
        zone = ZoneInfo(tz)
        start = datetime.combine(self.first, time.min, tzinfo=zone).astimezone(UTC)
        end = datetime.combine(self.last + timedelta(days=1), time.min, tzinfo=zone).astimezone(UTC)
        return start, end

    def out(self) -> dict[str, Any]:
        return {"from": self.first.isoformat(), "to": self.last.isoformat(), "end": self.end.isoformat(),
                "days": self.days, "kind": self.kind, "label": self.label, "running": self.running}  # fmt: skip


# --- calendar arithmetic ----------------------------------------------------------------------------------------------


def _month_end(day: date) -> date:
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])


def _shift_months(day: date, months: int) -> date:
    """The same day of another month; the last one where that month is shorter."""
    index = day.year * 12 + day.month - 1 + months
    year, month = divmod(index, 12)
    return date(year, month + 1, min(day.day, calendar.monthrange(year, month + 1)[1]))


def shift_years(day: date, years: int) -> date:
    """The same date in another year (29 February becomes 28 February)."""
    return _shift_months(day, 12 * years)


def _week_start(day: date, week_starts: str) -> date:
    back = day.weekday() if week_starts == "monday" else (day.weekday() + 1) % 7
    return day - timedelta(days=back)


def _quarter_start(day: date) -> date:
    return date(day.year, 3 * ((day.month - 1) // 3) + 1, 1)


def _unit(kind: str, day: date, week_starts: str) -> tuple[date, date]:
    """The calendar unit ``day`` lies in, whole."""
    if kind == "week":
        first = _week_start(day, week_starts)
        return first, first + timedelta(days=6)
    if kind == "month":
        return day.replace(day=1), _month_end(day)
    if kind == "quarter":
        first = _quarter_start(day)
        return first, _month_end(_shift_months(first, 2))
    if kind == "year":
        return date(day.year, 1, 1), date(day.year, 12, 31)
    return day, day


# --- resolving --------------------------------------------------------------------------------------------------------


def _elapsed(first: date, end: date, kind: str, label: str, today: date, *, field: str) -> Span:
    if first > today:
        raise ValidationFailed({field: ["this period hasn't started yet"]})
    return Span(first, min(end, today), end, kind, label, running=end >= today and kind != "rolling")


def resolve(
    period: Period,
    *,
    today: date,
    week_starts: str = "monday",
    first_day: Callable[[], date | None] | None = None,
    spec: Callable[[str], Any] | None = None,
    field: str = "period",
) -> Span:
    """The days of ``period``. ``first_day`` gives the first day anything is known (for "all time"); ``spec`` resolves a
    Time Machine period (``timemachine.periods.resolve``). ValidationFailed for periods that make no sense here."""
    if period.preset is not None:
        name = period.preset
        label = PRESET_LABELS[name]
        if name in ("today", "yesterday"):
            day = today if name == "today" else today - timedelta(days=1)
            return Span(day, day, day, "day", label, running=name == "today")
        if name in _ROLLING:
            return Span(today - timedelta(days=_ROLLING[name] - 1), today, today, "rolling", label)
        if name == "lifetime":
            first = (first_day() if first_day is not None else None) or today
            return Span(min(first, today), today, today, "lifetime", label, running=True)
        kind = name.removeprefix("last_")
        first, end = _unit(kind, today, week_starts)
        if name.startswith("last_"):
            first, end = _unit(kind, first - timedelta(days=1), week_starts)
        return _elapsed(first, end, kind, label, today, field=field)
    if period.spec is not None:
        if spec is None:
            raise ValidationFailed({f"{field}.spec": ["this data has no periods of your listening"]})
        try:
            found = spec(period.spec)
        except ValidationFailed as exc:
            messages = [m for rows in ((exc.details or {}).get("fields") or {}).values() for m in rows]
            raise ValidationFailed({f"{field}.spec": messages or ["isn't a period"]}) from exc
        kind = (
            found.precision if found.kind in ("day", "week", "month", "season", "year", "decade") else "range"
        )
        return _elapsed(found.start_day, found.end_day, kind, found.label, today, field=f"{field}.spec")
    first, end = cast(date, period.from_), cast(date, period.to)
    if first < MIN_DAY or end > MAX_DAY or (end - first).days > MAX_DAYS:
        raise ValidationFailed({field: [f"days go from {MIN_DAY.isoformat()} to {MAX_DAY.isoformat()}"]})
    label = _day_label(first) if first == end else f"{_day_label(first)} to {_day_label(end)}"
    return _elapsed(first, end, "day" if first == end else "range", label, today, field=field)


def earlier(
    span: Span,
    compare: Compare | Span,
    *,
    field: str = "compare",
) -> Span:
    """What ``span`` is compared with: the period before it, the same one a year before, or one that was named. While
    ``span`` is running, only the same part of it."""
    if isinstance(compare, Span):
        if not span.running or compare.running:
            return compare
        last = min(compare.last, compare.first + timedelta(days=span.days - 1))
        return Span(compare.first, last, compare.end, compare.kind, compare.label)
    if span.kind == "lifetime":
        raise ValidationFailed({field: ["there is nothing before “All time”; choose a shorter period"]})
    if compare == "year_before":
        return _year_before(span)
    if span.kind in _MONTHS:
        months = _MONTHS[span.kind]
        first = _shift_months(span.first, -months)
        end = span.first - timedelta(days=1)
        last = min(_shift_months(span.last, -months), end) if span.running else end
    else:  # as many days, right before
        length = (span.end - span.first).days + 1
        first = span.first - timedelta(days=length)
        end = span.first - timedelta(days=1)
        last = min(first + timedelta(days=span.days - 1), end) if span.running else end
    if first < MIN_DAY:
        raise ValidationFailed({field: ["there is no earlier period"]})
    return Span(first, last, end, span.kind, _compared_label(span.kind, first, end))


def _year_before(span: Span) -> Span:
    if span.kind == "week":  # weekdays matter more than the date
        first, end = span.first - timedelta(days=364), span.end - timedelta(days=364)
        last = span.last - timedelta(days=364)
    else:
        first = shift_years(span.first, -1)
        end = shift_years(span.end, -1)
        if span.kind in _MONTHS:
            end = _month_end(end)
        if span.kind == "rolling":
            end = first + timedelta(days=span.days - 1)
        last = min(shift_years(span.last, -1), end) if span.running else end
    return Span(first, last, end, span.kind, _compared_label(span.kind, first, end))


def _compared_label(kind: str, first: date, end: date) -> str:
    if kind == "month":
        return bucket_label("month", bucket("month", first))
    if kind in ("quarter", "year", "week"):
        return bucket_label(cast(Grain, kind), bucket(cast(Grain, kind), first, "any"))
    return _day_label(first) if first == end else f"{_day_label(first)} to {_day_label(end)}"


# --- buckets ----------------------------------------------------------------------------------------------------------


def _day_label(day: date) -> str:
    return f"{day.day} {calendar.month_name[day.month]} {day.year}"


def bucket(grain: Grain, day: date, week_starts: str = "monday") -> str:
    """The id of the bucket ``day`` lies in (``week_starts`` ``any``: ``day`` starts its week)."""
    if grain == "day":
        return day.isoformat()
    if grain == "week":
        return (day if week_starts == "any" else _week_start(day, week_starts)).isoformat()
    if grain == "month":
        return f"{day.year:04d}-{day.month:02d}"
    if grain == "quarter":
        return f"{day.year:04d}-Q{(day.month - 1) // 3 + 1}"
    return f"{day.year:04d}"


def bucket_span(grain: Grain, bucket_id: str) -> tuple[date, date]:
    """First and last day of a bucket. ValueError for text that isn't one."""
    if grain in ("day", "week"):
        first = date.fromisoformat(bucket_id)
        if first.isoformat() != bucket_id:
            raise ValueError("a day like 2026-03-02")
        return first, first + timedelta(days=6 if grain == "week" else 0)
    if grain == "month":
        year, _, month = bucket_id.partition("-")
        if len(year) != 4 or len(month) != 2:
            raise ValueError("a month like 2026-03")
        first = date(int(year), int(month), 1)
        return first, _month_end(first)
    if grain == "quarter":
        year, _, quarter = bucket_id.partition("-Q")
        if len(year) != 4 or quarter not in ("1", "2", "3", "4"):
            raise ValueError("a quarter like 2026-Q1")
        first = date(int(year), 3 * int(quarter) - 2, 1)
        return first, _month_end(_shift_months(first, 2))
    if len(bucket_id) != 4:
        raise ValueError("a year like 2026")
    return date(int(bucket_id), 1, 1), date(int(bucket_id), 12, 31)


def bucket_label(grain: Grain, bucket_id: str) -> str:
    first, _ = bucket_span(grain, bucket_id)
    if grain == "day":
        return _day_label(first)
    if grain == "week":
        return f"Week of {_day_label(first)}"
    if grain == "month":
        return f"{calendar.month_name[first.month]} {first.year}"
    if grain == "quarter":
        return f"Quarter {(first.month - 1) // 3 + 1} of {first.year}"
    return str(first.year)


def buckets(grain: Grain, first: date, last: date, week_starts: str = "monday") -> Iterator[str]:
    """Every bucket that has a day between ``first`` and ``last``, in order."""
    day = first
    while day <= last:
        found = bucket(grain, day, week_starts)
        yield found
        day = bucket_span(grain, found)[1] + timedelta(days=1)


def align(grain: Grain, bucket_id: str, span: Span, other: Span, week_starts: str = "monday") -> str | None:
    """The bucket of ``other`` at the same place as ``bucket_id`` in ``span`` (the 5th day of this month and the 5th of
    the last). None: ``other`` is shorter."""
    day = max(bucket_span(grain, bucket_id)[0], span.first)
    if grain in ("day", "week"):
        there = other.first + timedelta(days=(day - span.first).days)
        if grain == "week":
            there = date.fromisoformat(bucket("week", other.first, week_starts)) + timedelta(
                days=(date.fromisoformat(bucket_id) - _week_start(span.first, week_starts)).days
            )
            return there.isoformat() if there <= other.last else None
        return bucket(grain, there, week_starts) if there <= other.last else None
    step = {"month": 1, "quarter": 3, "year": 12}[grain]
    start, begin = bucket_span(grain, bucket_id)[0], bucket_span(grain, bucket(grain, span.first))[0]
    index = ((start.year - begin.year) * 12 + start.month - begin.month) // step
    there = _shift_months(bucket_span(grain, bucket(grain, other.first))[0], index * step)
    return bucket(grain, there) if there <= other.last else None


def bucket_sql(grain: Grain, day: ColumnElement[date], week_starts: str = "monday") -> ColumnElement[str]:
    """:func:`bucket` in SQL, for a ``date`` expression."""
    if grain == "day":
        return func.to_char(day, literal("YYYY-MM-DD"))
    if grain == "week":
        back = func.extract("isodow", day) - 1 if week_starts == "monday" else func.extract("dow", day)
        return func.to_char(day - sql_cast(back, Integer), literal("YYYY-MM-DD"))
    if grain == "month":
        return func.to_char(day, literal("YYYY-MM"))
    if grain == "quarter":
        return func.to_char(day, literal('YYYY-"Q"Q'))
    return func.to_char(day, literal("YYYY"))
