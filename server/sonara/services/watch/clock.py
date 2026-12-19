"""Sonara Watch's one clock (decisions 7). Every "now" and "today" in Watch comes from here, so tests patch one seam
(``monkeypatch.setattr(clock, "now", lambda: fixed)``) instead of freezing time.

* Shared catalog transitions (a release becoming released, the date passing) use the release's own
  ``release_timezone`` when a source stated one, else UTC: :func:`release_today`.
* Per-person views (calendar, reminders, "this week", Radar windows, notification group keys) use the person's
  ``user_preferences.timezone`` (None = UTC): :func:`today_for`, :func:`zone_for`.

Call these through the module (``clock.now()``), never ``from ... import now``: a patched ``now`` must reach every
caller.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy.orm import Session

from sonara.models import ReleaseGroup, User, UserPreferences


def now() -> datetime:
    """The current time, timezone-aware (UTC)."""
    return datetime.now(UTC)


def today_utc() -> date:
    """Today in UTC: the day of shared transitions without a stated time zone and of shared group keys."""
    return now().astimezone(UTC).date()


def zone(name: str | None) -> tzinfo:
    """The IANA zone ``name``; UTC for None, an empty name or a zone this system doesn't know."""
    if not name:
        return UTC
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return UTC


def zone_for(db: Session, user: User | uuid.UUID | None) -> tzinfo:
    """A person's time zone (``user_preferences.timezone``; UTC when unset or unknown, and for no person)."""
    if user is None:
        return UTC
    user_id = user.id if isinstance(user, User) else user
    prefs = db.get(UserPreferences, user_id)
    return zone(prefs.timezone if prefs is not None else None)


def in_zone(moment: datetime, where: tzinfo | str | None) -> datetime:
    """``moment`` (naive values are taken as UTC) in a zone given as a tzinfo, an IANA name or None (UTC)."""
    target = where if isinstance(where, tzinfo) else zone(where)
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return moment.astimezone(target)


def today_for(db: Session, user: User | uuid.UUID | None) -> date:
    """Today where the person is."""
    return in_zone(now(), zone_for(db, user)).date()


def release_today(group: ReleaseGroup) -> date:
    """Today where a release comes out: its stated ``release_timezone``, else UTC."""
    return in_zone(now(), zone(group.release_timezone)).date()


__all__ = ["in_zone", "now", "release_today", "today_for", "today_utc", "zone", "zone_for"]
