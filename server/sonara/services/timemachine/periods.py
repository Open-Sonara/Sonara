"""Period specs (decisions §5.1): the one way Time Machine names a stretch of local days.

Specs: ``day:2017-06-12``, ``week:2017-W24`` (ISO weeks; the ``week_starts`` preference only changes display),
``month:2017-06``, ``season:2017-summer`` (meteorological, flipped for the southern hemisphere; a season starts in its
year, so ``season:2017-winter`` is December 2017 to February 2018 in the north), ``year:2017``, ``decade:2010``
(2010 to 2019), ``range:2017-01-01..2017-03-31`` (at most 40 years), ``ago:5y`` (30 days centred on today's date that
many years ago; 29 February becomes 28 February), ``first-year`` (365 days from the first known listen),
``earliest`` (the month of the first known listen), ``random`` or ``random:<seed>`` (a month with sufficient
coverage, chosen by the seed: the same seed and data give the same month; without a seed the local date is the seed),
``era:<uuid>`` and ``chapter:<uuid>`` (resolved by the builders that own them through :func:`register_resolver`).
A list is comma-separated (at most :data:`MAX_PERIODS`).

A period is ``partial`` when it reaches past today (``future``) or starts before the first known listen
(``before_history``); readers say so. :func:`parse` is pure (calendar specs, plus the history facts it is given);
:func:`resolve` reads what the data-dependent specs need. Invalid specs raise ``ValidationFailed`` (field
``period``); :func:`check_syntax` raises ``ValueError`` for validators.

``GET /timemachine/periods`` is :func:`available`: years and months with activity, source spans and the ``extra``
lists other builders add with :func:`register_extra` (listening eras, life chapters).
"""

from __future__ import annotations

import calendar
import logging
import random
import re
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, time, timedelta
from functools import partial
from typing import TYPE_CHECKING, Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed

if TYPE_CHECKING:
    from sonara.services.timemachine.history import HistoryScope

logger = logging.getLogger("sonara.timemachine.periods")

KINDS = ("day", "week", "month", "season", "year", "decade", "range", "ago", "first-year", "earliest", "random",
         "era", "chapter")  # fmt: skip
MAX_PERIODS = 6
MAX_RANGE_YEARS = 40
MAX_AGO_YEARS = 100
AGO_DAYS = 30
MIN_YEAR, MAX_YEAR = 1970, 2100
SEASONS = ("spring", "summer", "autumn", "winter")
_SEASON_ALIASES = {"fall": "autumn"}
# First month of each season (a season is three months from there).
_NORTH = {"spring": 3, "summer": 6, "autumn": 9, "winter": 12}
_SOUTH = {"spring": 9, "summer": 12, "autumn": 3, "winter": 6}
_RESOLVED_KINDS = ("era", "chapter")

__all__ = [
    "KINDS",
    "MAX_PERIODS",
    "Period",
    "ResolvedSpan",
    "available",
    "check_syntax",
    "parse",
    "parse_many",
    "register_extra",
    "register_resolver",
    "resolve",
    "resolve_many",
    "split",
]


@dataclass(frozen=True)
class Period:
    """Local days ``start_day``…``end_day`` (inclusive). ``spec`` is canonical (``random`` becomes ``random:<seed>``);
    ``precision`` is how the period was named (``day``, ``week``, ``month``, ``season``, ``year``, ``decade``,
    ``range``); ``subject_id`` is the era or chapter of ``era:``/``chapter:`` specs."""

    spec: str
    kind: str
    start_day: date
    end_day: date
    label: str
    precision: str
    partial: bool = False
    partial_reasons: tuple[str, ...] = ()
    subject_id: uuid.UUID | None = None

    @property
    def days(self) -> int:
        return (self.end_day - self.start_day).days + 1

    def contains(self, day: date) -> bool:
        return self.start_day <= day <= self.end_day

    def bounds(self, tz: str | ZoneInfo) -> tuple[datetime, datetime]:
        """The instants ``[start, end)`` of the period's local days in ``tz`` (for :func:`history.events`)."""
        zone = ZoneInfo(tz) if isinstance(tz, str) else tz
        start = datetime.combine(self.start_day, time.min, tzinfo=zone).astimezone(UTC)
        end = datetime.combine(self.end_day + timedelta(days=1), time.min, tzinfo=zone).astimezone(UTC)
        return start, end

    def out(self) -> dict[str, Any]:
        return {"spec": self.spec, "kind": self.kind, "start_day": self.start_day.isoformat(),
                "end_day": self.end_day.isoformat(), "days": self.days, "label": self.label,
                "precision": self.precision, "partial": self.partial, "partial_reasons": list(self.partial_reasons),
                "subject_id": str(self.subject_id) if self.subject_id else None}  # fmt: skip


class _Invalid(Exception):
    pass


@dataclass(frozen=True)
class _Spec:
    kind: str
    value: str | None


def _date(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError:
        raise _Invalid(f"{text!r} is not a date (YYYY-MM-DD)") from None


def _year(text: str) -> int:
    if not re.fullmatch(r"\d{4}", text):
        raise _Invalid(f"{text!r} is not a year")
    year = int(text)
    if not MIN_YEAR <= year <= MAX_YEAR:
        raise _Invalid(f"years go from {MIN_YEAR} to {MAX_YEAR}")
    return year


def _check_day(day: date) -> date:
    if not MIN_YEAR <= day.year <= MAX_YEAR:
        raise _Invalid(f"years go from {MIN_YEAR} to {MAX_YEAR}")
    return day


def _syntax(spec: str) -> _Spec:
    text = (spec or "").strip()
    if not text:
        raise _Invalid("a period is required")
    kind, sep, value = text.partition(":")
    kind = kind.strip().lower()
    value = value.strip()
    if kind not in KINDS:
        raise _Invalid(f"unknown period {kind!r}")
    if kind in ("first-year", "earliest"):
        if sep:
            raise _Invalid(f"{kind} takes no value")
        return _Spec(kind, None)
    if kind == "random":
        if sep and not re.fullmatch(r"\d{1,9}", value):
            raise _Invalid("the random seed is a whole number")
        return _Spec(kind, value if sep else None)
    if not sep or not value:
        raise _Invalid(f"{kind} needs a value, like {_EXAMPLES[kind]}")
    if kind == "day":
        _check_day(_date(value))
    elif kind == "week":
        m = re.fullmatch(r"(\d{4})-W(\d{2})", value, re.IGNORECASE)
        if not m:
            raise _Invalid("weeks look like 2017-W24")
        year, week = _year(m.group(1)), int(m.group(2))
        weeks = date(year, 12, 28).isocalendar()[1]
        if not 1 <= week <= weeks:
            raise _Invalid(f"{year} has weeks 1 to {weeks}")
        value = f"{year}-W{week:02d}"
    elif kind == "month":
        m = re.fullmatch(r"(\d{4})-(\d{2})", value)
        if not m or not 1 <= int(m.group(2)) <= 12:
            raise _Invalid("months look like 2017-06")
        _year(m.group(1))
    elif kind == "season":
        m = re.fullmatch(r"(\d{4})-([a-z]+)", value.lower())
        name = _SEASON_ALIASES.get(m.group(2), m.group(2)) if m else None
        if not m or name not in SEASONS:
            raise _Invalid("seasons look like 2017-summer (spring, summer, autumn, winter)")
        value = f"{_year(m.group(1))}-{name}"
    elif kind == "year":
        _year(value)
    elif kind == "decade":
        year = _year(value.removesuffix("s"))
        if year % 10:
            raise _Invalid("decades start with a year ending in 0, like 2010")
        value = str(year)
    elif kind == "range":
        first, dots, last = value.partition("..")
        if not dots:
            raise _Invalid("ranges look like 2017-01-01..2017-03-31")
        a, b = _check_day(_date(first.strip())), _check_day(_date(last.strip()))
        if b < a:
            raise _Invalid("a range ends on or after its start")
        if b >= _add_years(a, MAX_RANGE_YEARS):
            raise _Invalid(f"a range is at most {MAX_RANGE_YEARS} years")
        value = f"{a.isoformat()}..{b.isoformat()}"
    elif kind == "ago":
        m = re.fullmatch(r"(\d{1,3})y", value.lower())
        if not m or not 1 <= int(m.group(1)) <= MAX_AGO_YEARS:
            raise _Invalid(f"ago takes years, like 5y (1 to {MAX_AGO_YEARS})")
        value = f"{int(m.group(1))}y"
    elif kind in _RESOLVED_KINDS:
        try:
            value = str(uuid.UUID(value))
        except ValueError:
            raise _Invalid(f"{kind} takes an id") from None
    return _Spec(kind, value)


_EXAMPLES = {"day": "day:2017-06-12", "week": "week:2017-W24", "month": "month:2017-06",
             "season": "season:2017-summer", "year": "year:2017", "decade": "decade:2010",
             "range": "range:2017-01-01..2017-03-31", "ago": "ago:5y", "era": "era:<id>",
             "chapter": "chapter:<id>"}  # fmt: skip


def _add_years(day: date, years: int) -> date:
    """``day`` moved by ``years``; 29 February becomes 28 February in other years."""
    year = day.year + years
    if day.month == 2 and day.day == 29 and not calendar.isleap(year):
        return date(year, 2, 28)
    return day.replace(year=year)


def check_syntax(spec: str) -> None:
    """Raise ``ValueError`` with a plain message when ``spec`` isn't a valid period spec (data isn't consulted)."""
    try:
        _syntax(spec)
    except _Invalid as exc:
        raise ValueError(str(exc)) from None


def split(specs: str | Sequence[str]) -> list[str]:
    """A comma-separated list (or a sequence) of specs, stripped, at most :data:`MAX_PERIODS`."""
    items = specs.split(",") if isinstance(specs, str) else list(specs)
    out = [s.strip() for s in items if s and s.strip()]
    if not out:
        raise ValidationFailed({"period": ["a period is required"]})
    if len(out) > MAX_PERIODS:
        raise ValidationFailed({"period": [f"at most {MAX_PERIODS} periods"]})
    return out


# --- labels ---------------------------------------------------------------------------------------------------------


def _day_label(day: date) -> str:
    return f"{day.day} {calendar.month_name[day.month]} {day.year}"


def _month_label(day: date) -> str:
    return f"{calendar.month_name[day.month]} {day.year}"


def _span_label(first: date, last: date) -> str:
    return f"{_day_label(first)} to {_day_label(last)}"


# --- parsing --------------------------------------------------------------------------------------------------------


def _month_end(day: date) -> date:
    return day.replace(day=calendar.monthrange(day.year, day.month)[1])


def _finish(spec: str, kind: str, start: date, end: date, label: str, precision: str, *, today: date,
            first_day: date | None, subject_id: uuid.UUID | None = None) -> Period:  # fmt: skip
    reasons = []
    if first_day is not None and start < first_day:
        reasons.append("before_history")
    if end > today:
        reasons.append("future")
    return Period(spec, kind, start, end, label, precision, bool(reasons), tuple(reasons), subject_id)


def parse(
    spec: str,
    *,
    today: date,
    hemisphere: str = "north",
    first_day: date | None = None,
    months: Sequence[date] | None = None,
    span: ResolvedSpan | None = None,
) -> Period:
    """Parse one spec into a :class:`Period` without reading the database. ``first_day`` (the first known listen)
    is needed by ``first-year`` and ``earliest`` and sets ``before_history``; ``months`` (1sts of months with
    sufficient coverage) by ``random``; ``span`` (a resolver's answer) by ``era:``/``chapter:``. Raises
    ValidationFailed (field ``period``) when the spec is invalid or what it needs is missing."""
    try:
        parsed = _syntax(spec)
    except _Invalid as exc:
        raise ValidationFailed({"period": [str(exc)]}) from None
    kind, value = parsed.kind, parsed.value
    fin = partial(_finish, today=today, first_day=first_day)
    if kind == "day":
        assert value is not None
        day = date.fromisoformat(value)
        return fin(f"day:{value}", kind, day, day, _day_label(day), "day")
    if kind == "week":
        assert value is not None
        year, week = int(value[:4]), int(value[6:])
        start = date.fromisocalendar(year, week, 1)
        return fin(f"week:{value}", kind, start, start + timedelta(days=6), f"Week {week} of {year}", "week")  # fmt: skip
    if kind == "month":
        assert value is not None
        start = date(int(value[:4]), int(value[5:]), 1)
        return fin(f"month:{value}", kind, start, _month_end(start), _month_label(start), "month")
    if kind == "season":
        assert value is not None
        year, name = int(value[:4]), value[5:]
        first_month = (_SOUTH if hemisphere == "south" else _NORTH)[name]
        start = date(year, first_month, 1)
        last_month = date(year + (first_month + 2 > 12), (first_month + 1) % 12 + 1, 1)
        return fin(f"season:{value}", kind, start, _month_end(last_month), f"{name.capitalize()} {year}",
                       "season")  # fmt: skip
    if kind == "year":
        assert value is not None
        year = int(value)
        return fin(f"year:{year}", kind, date(year, 1, 1), date(year, 12, 31), str(year), "year")
    if kind == "decade":
        assert value is not None
        year = int(value)
        last = min(year + 9, MAX_YEAR)
        return fin(f"decade:{year}", kind, date(year, 1, 1), date(last, 12, 31), f"The {year}s", "decade")  # fmt: skip
    if kind == "range":
        assert value is not None
        a, b = (date.fromisoformat(x) for x in value.split(".."))
        return fin(f"range:{value}", kind, a, b, _span_label(a, b), "range")
    if kind == "ago":
        assert value is not None
        years = int(value[:-1])
        center = _add_years(today, -years)
        start = center - timedelta(days=AGO_DAYS // 2)
        label = "A year ago" if years == 1 else f"{years} years ago"
        return fin(f"ago:{value}", kind, start, start + timedelta(days=AGO_DAYS - 1),
                       f"{label}: around {_day_label(center)}", "range")  # fmt: skip
    if kind == "first-year":
        if first_day is None:
            raise ValidationFailed({"period": ["there is no listening history yet"]})
        return fin(kind, kind, first_day, first_day + timedelta(days=364), "Your first year of listening",
                       "range")  # fmt: skip
    if kind == "earliest":
        if first_day is None:
            raise ValidationFailed({"period": ["there is no listening history yet"]})
        start = first_day.replace(day=1)
        return fin(kind, kind, start, _month_end(start), f"Your earliest month: {_month_label(start)}", "month")  # fmt: skip
    if kind == "random":
        seed = int(value) if value is not None else int(today.strftime("%Y%m%d"))
        candidates = sorted(set(months or ()))
        if not candidates:
            raise ValidationFailed({"period": ["no month has enough listening history yet"]})
        start = random.Random(seed).choice(candidates)  # noqa: S311 - a choice, not a secret
        return fin(f"random:{seed}", kind, start, _month_end(start), f"A random month: {_month_label(start)}",
                       "month")  # fmt: skip
    assert value is not None
    assert kind in _RESOLVED_KINDS
    if span is None:
        raise ValidationFailed({"period": [f"{kind} periods need their {kind}"]})
    end = span.end_day or max(today, span.start_day)
    return fin(f"{kind}:{value}", kind, span.start_day, end, span.label, span.precision,
                   subject_id=uuid.UUID(value))  # fmt: skip


def parse_many(specs: str | Sequence[str], **kwargs: Any) -> list[Period]:
    """:func:`parse` for a list (comma-separated or a sequence, at most :data:`MAX_PERIODS`)."""
    return [parse(s, **kwargs) for s in split(specs)]


# --- resolving with data --------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class ResolvedSpan:
    """What a resolver gives for ``era:<id>``/``chapter:<id>``: local days (``end_day`` None = ongoing, up to today),
    a label (the era or chapter title) and the precision it was named with."""

    start_day: date
    end_day: date | None
    label: str
    precision: str = "range"


Resolver = Callable[[Session, uuid.UUID, uuid.UUID], ResolvedSpan | None]
_resolvers: dict[str, Resolver] = {}


def register_resolver(kind: str, fn: Resolver) -> None:
    """Resolve ``<kind>:<uuid>`` specs (``era``: BE, ``chapter``: BP) with ``fn(db, user_id, subject_id)``, which
    returns the person's own subject as a :class:`ResolvedSpan` or None (the spec then answers 404)."""
    if kind not in _RESOLVED_KINDS:
        raise ValueError(f"only {', '.join(_RESOLVED_KINDS)} periods have resolvers")
    _resolvers[kind] = fn


def resolve(db: Session, sc: HistoryScope, spec: str, *, hemisphere: str | None = None) -> Period:
    """Resolve ``spec`` for the person of ``sc`` (their local today, first known listen, coverage and resolvers).
    Raises ValidationFailed for invalid specs and NotFound for an era or chapter that isn't theirs."""
    from sonara.services.timemachine import coverage, history, preferences

    try:
        parsed = _syntax(spec)
    except _Invalid as exc:
        raise ValidationFailed({"period": [str(exc)]}) from None
    if hemisphere is None:
        hemisphere = preferences.get(db, sc.user_id).hemisphere
    bounds = history.first_last(db, sc)
    first_day = bounds[0] if bounds is not None else None
    months: list[date] | None = None
    span: ResolvedSpan | None = None
    if parsed.kind == "random":
        months = coverage.sufficient_months(db, sc)
    elif parsed.kind in _RESOLVED_KINDS:
        from sonara.services.timemachine import jobs

        jobs.load_modules()
        resolver = _resolvers.get(parsed.kind)
        if resolver is None:
            raise ValidationFailed({"period": [f"{parsed.kind} periods aren't available"]})
        assert parsed.value is not None
        span = resolver(db, sc.user_id, uuid.UUID(parsed.value))
        if span is None:
            raise NotFound("That period was not found.")
    return parse(spec, today=sc.today, hemisphere=hemisphere, first_day=first_day, months=months, span=span)


def resolve_many(db: Session, sc: HistoryScope, specs: str | Sequence[str], *, hemisphere: str | None = None
                 ) -> list[Period]:  # fmt: skip
    """:func:`resolve` for a list (comma-separated or a sequence, at most :data:`MAX_PERIODS`)."""
    return [resolve(db, sc, s, hemisphere=hemisphere) for s in split(specs)]


# --- what's available (GET /timemachine/periods) --------------------------------------------------------------------

Extra = Callable[[Session, "HistoryScope"], list[dict[str, Any]]]


@dataclass
class _Extras:
    entries: dict[str, tuple[int, Extra]] = field(default_factory=dict)


_extras = _Extras()


def register_extra(name: str, fn: Extra, *, order: int = 100) -> None:
    """Add a list to ``GET /timemachine/periods`` under ``extra[name]``: ``fn(db, scope)`` returns entries like
    ``{"spec": "era:<id>", "label": ..., "start_day": ..., "end_day": ...}`` (BE ``eras``, BP ``chapters``). An extra
    that fails is left out (logged)."""
    _extras.entries[name] = (order, fn)


def available(db: Session, sc: HistoryScope) -> dict[str, Any]:
    """Years and months with activity (from the coverage summary, sources applied), the first and last known
    listen, the source spans and the registered extras."""
    from sonara.services.timemachine import coverage, jobs

    jobs.load_modules()
    summary = coverage.summary(db, sc)
    per_month = coverage.month_plays(db, sc)
    years: dict[int, dict[str, Any]] = {}
    for month, plays in sorted(per_month.items()):
        entry = years.setdefault(month.year, {"year": month.year, "spec": f"year:{month.year}", "plays": 0,
                                              "months": []})  # fmt: skip
        entry["plays"] += plays
        entry["months"].append({"month": month.strftime("%Y-%m"), "spec": f"month:{month.strftime('%Y-%m')}",
                                "label": _month_label(month), "plays": plays})  # fmt: skip
    extra: dict[str, list[dict[str, Any]]] = {}
    for name, (_, fn) in sorted(_extras.entries.items(), key=lambda item: (item[1][0], item[0])):
        try:
            with db.begin_nested():
                extra[name] = fn(db, sc)
        except Exception:
            logger.exception("time machine periods extra %s failed", name)
    return {"first_day": summary["first_day"], "last_day": summary["last_day"], "today": sc.today.isoformat(),
            "years": [years[y] for y in sorted(years, reverse=True)], "sources": summary["sources"],
            "pending": summary["pending"], "extra": extra,
            "presets": [{"spec": f"ago:{n}y", "label": "A year ago" if n == 1 else f"{n} years ago"}
                        for n in (1, 2, 5, 10)]}  # fmt: skip
