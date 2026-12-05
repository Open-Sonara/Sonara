"""WN: the release calendar (§53.10). One windowed query, :func:`releases`, behind ``GET /watch/calendar``,
``GET /watch/upcoming`` and the old ``GET /releases/upcoming`` (no second upcoming query, WX33). Restrictions applied
explicitly (WX22); imprecise dates are grouped in bands ("Sometime in May 2026", "Sometime in 2026") instead of a
day; with no catalog data, owned albums' ``release_date`` is the local-only fallback.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.watch.base import not_built
from sonara.services.watch.types import ReleaseSummary


@dataclass(slots=True)
class CalendarFilters:
    followed: bool | None = None
    monitored: bool | None = None
    genres: list[str] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    primary_types: list[str] = field(default_factory=list)
    confirmed: bool | None = None  # True: day precision only; False: provisional only
    acquired: bool | None = None
    missing: bool | None = None
    include_videos: bool = False  # music videos by discovery date
    artist_id: uuid.UUID | None = None


@dataclass(slots=True)
class CalendarDay:
    day: date
    releases: list[ReleaseSummary] = field(default_factory=list)
    videos: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class CalendarBand:
    """Releases known only to a month or a year ("Sometime in May 2026")."""

    precision: str  # month, year
    label: str  # 2026-05 or 2026
    releases: list[ReleaseSummary] = field(default_factory=list)


@dataclass(slots=True)
class CalendarView:
    start: date
    end: date
    timezone: str  # the person's
    days: list[CalendarDay] = field(default_factory=list)
    bands: list[CalendarBand] = field(default_factory=list)
    local_only: bool = False  # built from owned albums only (no catalog data)


def releases(
    db: Session, user: User, start: date, end: date, filters: CalendarFilters | None = None
) -> CalendarView:
    """Releases (and optionally videos) between ``start`` and ``end`` inclusive in the person's time zone; at most
    a year."""
    not_built("The release calendar")


def upcoming(db: Session, user: User, *, days: int = 90, filters: CalendarFilters | None = None,
             limit: int = 100) -> list[ReleaseSummary]:  # fmt: skip
    """``GET /watch/upcoming``: upcoming releases soonest first (provisional ones after dated ones in their
    period)."""
    not_built("Upcoming releases")


def metrics(db: Session, user: User) -> dict[str, Any]:
    """Overview metrics owned by WN: ``upcoming_releases`` (next 90 days) and ``releases_this_week`` (the person's
    week)."""
    not_built("Calendar metrics")


__all__ = [
    "CalendarBand",
    "CalendarDay",
    "CalendarFilters",
    "CalendarView",
    "metrics",
    "releases",
    "upcoming",
]
