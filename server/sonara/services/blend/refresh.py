"""When a Blend's playlist is made again by itself (decisions §7.7). Pure functions over ``config.Refresh``: the
regular time in the Blend's own time zone, and which reasons start a refresh at all."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sonara.services.blend.config import Refresh

__all__ = ["automatic", "next_regular", "trigger_of"]

# The switch of ``Refresh`` a reason needs to start a refresh by itself. Reasons that aren't here only count with the
# next refresh, whatever starts it.
_SWITCH = {"join": "on_join", "leave": "on_leave", "taste": "on_taste_change", "new_music": "on_new_music"}
# Which reason a refresh that answers several is stored with.
_ORDER = ("created", "leave", "rules", "join", "manual", "flow", "retry", "taste", "new_music", "feedback",
          "schedule")  # fmt: skip


def _zone(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(name or "UTC")
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return ZoneInfo("UTC")


def _at(day: date, hour: int, zone: ZoneInfo) -> datetime:
    """``hour`` o'clock on ``day`` as an instant. An hour the clocks skip becomes the time they jump to; one that
    happens twice is the first."""
    return datetime.combine(day, time(hour), tzinfo=zone).astimezone(UTC)


def _month_day(year: int, month: int, day: int) -> date:
    following = date(year + month // 12, month % 12 + 1, 1)
    return date(year, month, min(day, (following - timedelta(days=1)).day))


def next_regular(refresh: Refresh, timezone: str, after: datetime) -> datetime | None:
    """The first regular refresh after ``after`` (None for ``manual``)."""
    if refresh.cadence == "manual":
        return None
    zone = _zone(timezone)
    today = after.astimezone(zone).date()
    if refresh.cadence == "monthly":
        year, month = today.year, today.month
        for _ in range(3):
            due = _at(_month_day(year, month, refresh.day), refresh.hour, zone)
            if due > after:
                return due
            year, month = year + month // 12, month % 12 + 1
        return None
    step = 1
    day = today
    if refresh.cadence == "weekly":
        step = 7
        day = today + timedelta(days=(refresh.weekday - today.weekday()) % 7)
    for _ in range(3):
        due = _at(day, refresh.hour, zone)
        if due > after:
            return due
        day += timedelta(days=step)
    return None


def automatic(refresh: Refresh, reason: str) -> bool:
    """Whether ``reason`` starts a refresh by itself (soon, not only at the next regular time)."""
    if reason in ("created", "retry"):
        return True
    if reason == "rules":
        return refresh.cadence != "manual"
    switch = _SWITCH.get(reason)
    return bool(switch and getattr(refresh, switch))


def trigger_of(reasons: list[str] | tuple[str, ...]) -> str:
    """The trigger a refresh answering these reasons is stored with."""
    for reason in _ORDER:
        if reason in reasons:
            return reason
    return "schedule"
