"""Approximate dates for life chapters and memories (decisions §10): a person names a day (``2017-06-12``), a month
(``2017-06``) or a year (``2017``); it is stored as its first and last day with the precision it was given, and shown
the way it was given ("12 June 2017", "June 2017", "2017"). Nothing here comes from listening data: these are the
person's own dates.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date

from sonara.services.timemachine.history import month_end
from sonara.services.timemachine.periods import _day_label, _month_label, _span_label

PRECISIONS = ("day", "month", "year")
MIN_YEAR, MAX_YEAR = 1900, 2100
_TEXT = re.compile(r"^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?$")

__all__ = ["MAX_YEAR", "MIN_YEAR", "PRECISIONS", "Approx", "label", "parse", "text"]


@dataclass(frozen=True)
class Approx:
    """An approximate date: the days it covers, how precisely it was named and its canonical text."""

    first: date
    last: date
    precision: str

    @property
    def text(self) -> str:
        return text(self.first, self.precision)


def parse(value: str | date) -> Approx:
    """``YYYY``, ``YYYY-MM`` or ``YYYY-MM-DD`` (or a date) → :class:`Approx`. ValueError when it isn't one, or lies
    outside 1900 to 2100."""
    if isinstance(value, date):
        if not MIN_YEAR <= value.year <= MAX_YEAR:
            raise ValueError(f"years {MIN_YEAR} to {MAX_YEAR}")
        return Approx(value, value, "day")
    match = _TEXT.fullmatch(str(value).strip())
    if match is None:
        raise ValueError("a year (2017), a month (2017-06) or a day (2017-06-12)")
    year = int(match.group(1))
    if not MIN_YEAR <= year <= MAX_YEAR:
        raise ValueError(f"years {MIN_YEAR} to {MAX_YEAR}")
    if match.group(2) is None:
        return Approx(date(year, 1, 1), date(year, 12, 31), "year")
    month = int(match.group(2))
    if not 1 <= month <= 12:
        raise ValueError("months 01 to 12")
    if match.group(3) is None:
        first = date(year, month, 1)
        return Approx(first, month_end(first), "month")
    try:
        day = date(year, month, int(match.group(3)))
    except ValueError:
        raise ValueError("not a day of the calendar") from None
    return Approx(day, day, "day")


def text(day: date, precision: str) -> str:
    """The canonical text of a stored day at ``precision`` (``2017``, ``2017-06``, ``2017-06-12``)."""
    if precision == "year":
        return f"{day.year:04d}"
    if precision == "month":
        return f"{day.year:04d}-{day.month:02d}"
    return day.isoformat()


def _one(day: date, precision: str) -> str:
    if precision == "year":
        return str(day.year)
    if precision == "month":
        return _month_label(day)
    return _day_label(day)


def label(first: date | None, last: date | None, precision: str | None, *,
          end_precision: str | None = None) -> str | None:  # fmt: skip
    """How a date or span reads: "12 June 2017", "June 2017", "2017", "1 June 2017 to 15 August 2017" (a range),
    "June 2015 to 2019" (a chapter's two ends, each as precise as it was named), "Since June 2015" (no end)."""
    if first is None:
        return None
    if precision == "range":
        return _span_label(first, last or first)
    precision = precision or "day"
    if end_precision is None:  # one approximate date (a memory)
        return _one(first, precision)
    if last is None:
        return f"Since {_one(first, precision)}"
    start_text, end_text = _one(first, precision), _one(last, end_precision)
    return start_text if start_text == end_text else f"{start_text} to {end_text}"
