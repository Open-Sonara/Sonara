"""The stretches of a Blend's life that statistics and recaps are about: a month (``2027-01``), a year (``2027``), all of it
(``all``) or the last days (``30d``), in the Blend's time zone. Never before the Blend was created, never after now."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import Blend

__all__ = ["Period", "day_of", "ended", "known", "month_key", "parse", "recap", "zone"]

_MONTH = re.compile(r"([0-9]{4})-(0[1-9]|1[0-2])")  # (``\d`` also matches other scripts' digits)
_YEAR = re.compile(r"[0-9]{4}")
_DAYS = re.compile(r"([0-9]{1,4})d")
MAX_DAYS = 3660


@dataclass(frozen=True)
class Period:
    """Local days ``first_day``…``last_day`` and the instants ``[start, end)`` they cover. ``finished``: it's over, so
    nothing in it changes anymore."""

    kind: str  # month | year | lifetime | days
    key: str
    label: str
    first_day: date
    last_day: date
    start: datetime
    end: datetime
    finished: bool
    tz: str

    def out(self) -> dict[str, Any]:
        return {
            "kind": self.kind, "key": self.key, "label": self.label, "first_day": self.first_day.isoformat(),
            "last_day": self.last_day.isoformat(), "finished": self.finished, "tz": self.tz,
        }  # fmt: skip


def zone(blend: Blend) -> ZoneInfo:
    return ZoneInfo(blend.timezone)


def day_of(blend: Blend, moment: datetime) -> date:
    """The day it was then in the Blend's time zone."""
    return moment.astimezone(zone(blend)).date()


def month_key(day: date) -> str:
    return f"{day.year:04d}-{day.month:02d}"


def _instant(blend: Blend, day: date) -> datetime:
    return datetime.combine(day, time.min, tzinfo=zone(blend)).astimezone(UTC)


def _month_end(first: date) -> date:
    return date(first.year + first.month // 12, first.month % 12 + 1, 1) - timedelta(days=1)


def _period(blend: Blend, kind: str, key: str, label: str, first: date, last: date, now: datetime) -> Period:
    end = _instant(blend, last + timedelta(days=1))
    return Period(kind, key, label, first, last, _instant(blend, first), min(end, now),
                  kind != "lifetime" and end <= now, blend.timezone)  # fmt: skip


def parse(blend: Blend, value: str, *, now: datetime | None = None) -> Period:
    """``all``, ``2027``, ``2027-01`` or ``30d`` (ValidationFailed for anything else, NotFound for a month or year the
    Blend didn't exist in)."""
    now = now or utcnow()
    today, created = day_of(blend, now), day_of(blend, blend.created_at)
    if value == "all":
        return _period(blend, "lifetime", "all", "All time", min(created, today), today, now)
    if found := _DAYS.fullmatch(value):
        days = int(found[1])
        if 1 <= days <= MAX_DAYS:
            first = max(today - timedelta(days=days - 1), min(created, today))
            return _period(
                blend, "days", value, "Today" if days == 1 else f"The last {days} days", first, today, now
            )
    elif found := _MONTH.fullmatch(value):
        year, month = int(found[1]), int(found[2])
        if year >= 1:
            first = date(year, month, 1)
            return _inside(
                _period(blend, "month", value, f"{first:%B} {year}", first, _month_end(first), now),
                created, today,
            )  # fmt: skip
    elif _YEAR.fullmatch(value) and int(value) >= 1:
        year = int(value)
        return _inside(
            _period(blend, "year", value, value, date(year, 1, 1), date(year, 12, 31), now), created, today
        )
    raise ValidationFailed(
        {"period": ["use all, a year like 2027, a month like 2027-01, or the last days like 30d"]}
    )


def _inside(period: Period, created: date, today: date) -> Period:
    if period.last_day < created:
        raise NotFound("This Blend didn't exist yet.")
    if period.first_day > today:
        raise NotFound("That hasn't happened yet.")
    return period


def recap(blend: Blend, kind: str, key: str, *, now: datetime | None = None) -> Period:
    """The period of a Blend Rewind: ``month``, ``year`` or ``lifetime`` with its key (NotFound when they don't belong
    together)."""
    try:
        found = parse(blend, key, now=now)
    except ValidationFailed:
        raise NotFound("There is no Blend Rewind for that.") from None
    if found.kind != kind or kind == "days":
        raise NotFound("There is no Blend Rewind for that.")
    return found


def known(blend: Blend, kind: str, key: str, *, now: datetime | None = None) -> Period | None:
    """:func:`recap` for a stored one (None: the Blend moved to a time zone in which it didn't exist then)."""
    try:
        return recap(blend, kind, key, now=now)
    except NotFound:
        return None


def ended(blend: Blend, *, now: datetime | None = None) -> list[Period]:
    """The last month and the last year that are over, if the Blend existed in them."""
    now = now or utcnow()
    today = day_of(blend, now)
    last_month = today.replace(day=1) - timedelta(days=1)
    out = []
    for key in (month_key(last_month), f"{today.year - 1:04d}"):
        try:
            out.append(parse(blend, key, now=now))
        except NotFound:
            continue
    return out
