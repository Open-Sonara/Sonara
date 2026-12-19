"""``trigger.schedule``: when a schedule fires next, and firing due schedules.

Times are computed in the trigger's time zone (``zoneinfo``) and stored in UTC on the trigger index
(``flow_triggers.next_run_at``). Due rows are claimed with ``FOR UPDATE SKIP LOCKED`` (as ``scheduling.py`` does),
so two ticks never fire one twice; and the execution's dedup key includes the scheduled time. After downtime a
schedule runs **once** for everything it missed, then continues from now.
"""

from __future__ import annotations

import calendar
import re
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from croniter import croniter
from sqlalchemy import select

from sonara.core.timeutil import utcnow
from sonara.services.flow import expr

MODES = ("interval", "hourly", "daily", "weekly", "monthly", "quarterly", "yearly", "once", "cron")
CLOCK_MODES = ("daily", "weekly", "monthly", "quarterly", "yearly")  # those with a time of day
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
_CRON_DOW = {"mon": 1, "tue": 2, "wed": 3, "thu": 4, "fri": 5, "sat": 6, "sun": 0}
_TIME = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")


def _zone(name: Any) -> ZoneInfo | None:
    try:
        return ZoneInfo(str(name or "UTC"))
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def _time(config: dict[str, Any]) -> tuple[int, int]:
    match = _TIME.fullmatch(str(config.get("time") or "08:00").strip())
    return (int(match.group(1)), int(match.group(2))) if match else (8, 0)


def _int(value: Any, default: int) -> int:
    number = expr.to_number(value)
    return int(number) if number is not None else default


def problems(config: dict[str, Any]) -> list[tuple[str | None, str]]:
    out: list[tuple[str | None, str]] = []
    mode = config.get("mode") or "daily"
    if mode not in MODES:
        return [("mode", "Choose how often it repeats.")]
    if _zone(config.get("timezone")) is None:
        out.append(("timezone", "Unknown time zone; use a name like Europe/Berlin."))
    if mode in CLOCK_MODES and not _TIME.fullmatch(str(config.get("time") or "08:00").strip()):
        out.append(("time", "Enter a time like 08:00."))
    if mode == "quarterly" and not 1 <= _int(config.get("month_of_quarter"), 1) <= 3:
        out.append(("month_of_quarter", "Choose the first, second or third month of the quarter."))
    if mode == "yearly":
        month, day = _int(config.get("month"), 1), _int(config.get("day_of_month"), 1)
        if not 1 <= month <= 12:
            out.append(("month", "Choose a month."))
        elif day > calendar.monthrange(2024, month)[1]:  # a leap year: 29 February is fine
            out.append(("day_of_month", f"{calendar.month_name[month]} has no day {day}."))
    if mode == "weekly":
        days = config.get("days", ["mon"])
        if not isinstance(days, list) or not days or any(d not in DAYS for d in days):
            out.append(("days", "Choose at least one day."))
    if mode == "once" and expr.parse_date(config.get("at")) is None:
        out.append(("at", "Choose the date and time."))
    if mode == "cron":
        text = str(config.get("cron") or "").strip()
        if not text or len(text.split()) != 5 or not croniter.is_valid(text):
            out.append(("cron", "Enter a cron expression with five fields, like 0 8 * * 1-5."))
    return out


def describe(config: dict[str, Any]) -> str:
    mode = config.get("mode") or "daily"
    tz = str(config.get("timezone") or "UTC")
    suffix = "" if tz == "UTC" else f" ({tz})"
    hour, minute = _time(config)
    at = f"{hour:02d}:{minute:02d}"
    if mode == "interval":
        every = _int(config.get("every_minutes"), 60)
        return f"Every {every} minute{'s' if every != 1 else ''}"
    if mode == "hourly":
        return f"Hourly at :{_int(config.get('minute'), 0):02d}"
    if mode == "daily":
        return f"Daily at {at}{suffix}"
    if mode == "weekly":
        days = [d.capitalize() for d in DAYS if d in (config.get("days") or ["mon"])]
        return f"Weekly on {', '.join(days)} at {at}{suffix}"
    if mode == "monthly":
        return f"Monthly on day {_int(config.get('day_of_month'), 1)} at {at}{suffix}"
    if mode == "quarterly":
        which = ("first", "second", "third")[max(1, min(3, _int(config.get("month_of_quarter"), 1))) - 1]
        day = _int(config.get("day_of_month"), 1)
        return f"Quarterly on day {day} of the {which} month at {at}{suffix}"
    if mode == "yearly":
        month = calendar.month_name[max(1, min(12, _int(config.get("month"), 1)))]
        return f"Yearly on {_int(config.get('day_of_month'), 1)} {month} at {at}{suffix}"
    if mode == "once":
        return f"Once at {config.get('at')}{suffix}"
    return f"Cron {config.get('cron')}{suffix}"


def _cron_next(expression: str, after: datetime, tz: ZoneInfo) -> datetime:
    local = after.astimezone(tz)
    result: datetime = croniter(expression, local).get_next(datetime)
    if result.tzinfo is None:
        result = result.replace(tzinfo=tz)
    return result.astimezone(after.tzinfo or tz)


def _monthly_next(
    day: int, hour: int, minute: int, after: datetime, tz: ZoneInfo, months: tuple[int, ...] = ()
) -> datetime:
    """The next ``day`` of a month (its last one where it is shorter), in any month or only in ``months``."""
    local = after.astimezone(tz)
    year, month = local.year, local.month
    for _ in range(14):
        if not months or month in months:
            last = calendar.monthrange(year, month)[1]
            candidate = datetime(year, month, min(day, last), hour, minute, tzinfo=tz)
            if candidate > local:
                return candidate.astimezone(after.tzinfo or tz)
        month += 1
        if month > 12:
            month, year = 1, year + 1
    raise ValueError("no monthly run found")  # pragma: no cover


def next_run(config: dict[str, Any], after: datetime, *, anchor: datetime | None = None) -> datetime | None:
    """The first time strictly after ``after`` this schedule fires (UTC), or None when it won't again."""
    mode = config.get("mode") or "daily"
    tz = _zone(config.get("timezone")) or ZoneInfo("UTC")
    hour, minute = _time(config)
    if mode == "interval":
        every = timedelta(minutes=max(1, min(10080, _int(config.get("every_minutes"), 60))))
        if anchor is None or anchor > after:
            return after + every if anchor is None else anchor
        steps = (after - anchor) // every + 1
        return anchor + every * steps
    if mode == "hourly":
        return _cron_next(f"{max(0, min(59, _int(config.get('minute'), 0)))} * * * *", after, tz)
    if mode == "daily":
        return _cron_next(f"{minute} {hour} * * *", after, tz)
    if mode == "weekly":
        days = [d for d in DAYS if d in (config.get("days") or ["mon"])] or ["mon"]
        return _cron_next(f"{minute} {hour} * * {','.join(str(_CRON_DOW[d]) for d in days)}", after, tz)
    if mode in ("monthly", "quarterly", "yearly"):
        months: tuple[int, ...] = ()
        if mode == "quarterly":
            first = max(1, min(3, _int(config.get("month_of_quarter"), 1)))
            months = (first, first + 3, first + 6, first + 9)
        elif mode == "yearly":
            months = (max(1, min(12, _int(config.get("month"), 1))),)
        day = max(1, min(31, _int(config.get("day_of_month"), 1)))
        return _monthly_next(day, hour, minute, after, tz, months)
    if mode == "once":
        at = expr.parse_date(config.get("at"))
        if at is None:
            return None
        if isinstance(config.get("at"), str) and not re.search(r"(Z|[+-]\d\d:?\d\d)$", config["at"].strip()):
            at = at.replace(tzinfo=tz)  # a wall-clock time in the trigger's zone
        return at if at > after else None
    text = str(config.get("cron") or "").strip()
    if not croniter.is_valid(text):
        return None
    return _cron_next(text, after, tz)


def fire_due(now: datetime | None = None, *, limit: int = 100) -> int:
    """Start a run for every due schedule (missed periods run once), and schedule each one's next run."""
    from sonara.db.session import session_scope
    from sonara.models import FlowTrigger, FlowWorkflow
    from sonara.services.flow import engine
    from sonara.services.flow.nodes import StepError

    now = now or utcnow()
    fired = 0
    with session_scope() as db:
        settings = engine.flow_settings(db)
        if not settings.enabled or settings.suspended:
            return 0
        rows = db.execute(
            select(FlowTrigger, FlowWorkflow).join(FlowWorkflow, FlowWorkflow.id == FlowTrigger.workflow_id)
            .where(FlowTrigger.kind == "schedule", FlowTrigger.next_run_at.isnot(None), FlowTrigger.next_run_at <= now,
                   FlowWorkflow.enabled.is_(True), FlowWorkflow.suspended.is_(False),
                   FlowWorkflow.current_version.isnot(None))
            .order_by(FlowTrigger.next_run_at).limit(limit).with_for_update(of=FlowTrigger, skip_locked=True)
        ).all()  # fmt: skip
        for trigger, workflow in rows:
            scheduled = trigger.next_run_at
            assert scheduled is not None
            anchor = expr.parse_date((trigger.config or {}).get("anchor"))
            trigger.last_run_at = now
            trigger.next_run_at = next_run(trigger.config or {}, now, anchor=anchor)
            tz = _zone((trigger.config or {}).get("timezone")) or ZoneInfo("UTC")
            data = {"scheduled_for": scheduled.astimezone(tz).isoformat(), "fired_at": now.astimezone(tz).isoformat(),
                    "late_s": int((now - scheduled).total_seconds())}  # fmt: skip
            key = f"schedule:{trigger.node_id}:{scheduled.isoformat()}"
            try:
                execution = engine.create_execution(
                    db, workflow, trigger_node_id=trigger.node_id, trigger_kind="schedule",
                    trigger_label=describe(trigger.config or {}), trigger_data=data, settings=settings, now=now,
                    event_id=key[:64], dedup_key=f"{workflow.id}:{key}"[:240],
                )  # fmt: skip
            except StepError:
                continue
            if execution is not None and execution.state == "pending":
                fired += 1
        if fired:
            engine.dispatch_pending(db, now)
    return fired
