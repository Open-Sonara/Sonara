"""When reports run by themselves (decisions §14.2): one ``scheduled_tasks`` row per report that is on and has a schedule
(``task_name="insights.report"``, ``entity_id`` = the report), like a Vault policy's.

A schedule is a Sonara Flow schedule (``services/flow/schedule.py``) of one of :data:`MODES`, with the time zone of its own or,
without one, its owner's. A day a month doesn't have is its last one; a time that is skipped or doubled when the clock changes
happens once. At most one run an hour.

**Missed runs.** After the server was off, a report runs once, for the latest time it missed (:func:`slot`): a weekly report
isn't made three times, and it is about the week it would have been about.

**The period.** A report that says none is about the time that had just ended: yesterday for a daily one, last week, last
month, last quarter, last year (:func:`finished_before`).
"""

from __future__ import annotations

import itertools
import uuid
from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import InsightsReport, InsightsReportRun, ScheduledTask, User
from sonara.services.flow import schedule as flow_schedule
from sonara.services.insights import config as settings
from sonara.services.insights import preferences
from sonara.services.insights.query.schema import Period
from sonara.services.timemachine import preferences as timemachine_preferences

__all__ = ["MODES", "TASK", "claim", "describe", "effective", "finished_before", "next_at", "remove", "slot", "sync",
           "sync_person", "validate"]  # fmt: skip

TASK = "insights.report"
MODES = ("daily", "weekly", "monthly", "quarterly", "yearly", "cron")
KEYS = ("mode", "time", "days", "day_of_month", "month_of_quarter", "month", "cron", "timezone")
_USED = {"daily": ("time",), "weekly": ("time", "days"), "monthly": ("time", "day_of_month"),
         "quarterly": ("time", "day_of_month", "month_of_quarter"), "yearly": ("time", "day_of_month", "month"),
         "cron": ("cron",)}  # fmt: skip
LEAST = timedelta(hours=1)
ACTIVE = ("queued", "running")
_FINISHED = {"daily": "yesterday", "weekly": "last_week", "monthly": "last_month", "quarterly": "last_quarter",
             "yearly": "last_year"}  # fmt: skip


def validate(value: Any) -> dict[str, Any] | None:
    """A report's schedule in its stored form (None: only on request). ValidationFailed names ``schedule.<field>``."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValidationFailed({"schedule": ["is an object, or null"]})
    problems = {f"schedule.{key}": ["is not something a schedule has"] for key in value if key not in KEYS}
    mode = value.get("mode")
    if mode not in MODES:
        raise ValidationFailed({**problems, "schedule.mode": [f"is one of {', '.join(MODES)}"]})
    found = {key: value[key] for key in ("mode", *_USED[mode], "timezone") if value.get(key) is not None}
    for name, low, high in (("day_of_month", 1, 31), ("month_of_quarter", 1, 3), ("month", 1, 12)):
        item = found.get(name)
        if item is not None and (
            isinstance(item, bool) or not isinstance(item, int) or not low <= item <= high
        ):
            problems[f"schedule.{name}"] = [f"is a whole number from {low} to {high}"]
    if not problems:
        for key, message in flow_schedule.problems({**found, "timezone": found.get("timezone") or "UTC"}):
            problems.setdefault(f"schedule.{key}" if key else "schedule", []).append(message)
    if not problems and mode == "cron":
        gaps = _gaps(
            {**found, "timezone": "UTC"}, utcnow(), 60
        )  # not about the hour a change of the clock takes away
        if not gaps:
            problems["schedule.cron"] = ["never happens"]
        elif min(gaps) < LEAST:
            problems["schedule.cron"] = ["may run once an hour at most"]
    if problems:
        raise ValidationFailed(problems)
    return found


def _next(config: dict[str, Any], after: datetime) -> datetime | None:
    """The next time after ``after`` (None: never). An hour that comes twice when the clock goes back counts once."""
    zone = ZoneInfo(str(config.get("timezone") or "UTC"))
    try:
        while (found := flow_schedule.next_run(config, after)) is not None and found.astimezone(zone).fold:
            after = found
    except ValueError:  # a cron expression for a day that doesn't exist, such as 30 February
        return None
    return found


def _gaps(config: dict[str, Any], after: datetime, count: int) -> list[timedelta]:
    """The times between the next runs."""
    times: list[datetime] = []
    cursor = after
    for _ in range(count):
        found = _next(config, cursor)
        if found is None:
            break
        times.append(found)
        cursor = found
    return [b - a for a, b in itertools.pairwise(times)]


def effective(db: Session, user_id: uuid.UUID, schedule: dict[str, Any] | None) -> dict[str, Any] | None:
    """A schedule with the time zone it runs in: its own, or the one the report's owner has now."""
    if schedule is None:
        return None
    return {
        **schedule,
        "timezone": schedule.get("timezone") or timemachine_preferences.zone_name(db, user_id),
    }


def describe(db: Session, report: InsightsReport) -> str | None:
    """The schedule in words ("Monthly on day 1 at 06:00 (Europe/Berlin)")."""
    config = effective(db, report.user_id, report.schedule)
    return flow_schedule.describe(config) if config is not None else None


_OFTEN = {"daily": "Every day", "weekly": "Every week", "monthly": "Every month", "quarterly": "Every quarter",
          "yearly": "Every year"}  # fmt: skip


def how_often(report: InsightsReport) -> str | None:
    """What others read of the schedule: never the hour and the time zone, which say where the owner lives."""
    if report.schedule is None:
        return None
    mode = str(report.schedule.get("mode"))
    if mode == "weekly" and len(report.schedule.get("days") or ()) > 1:
        return "Several times a week"
    return _OFTEN.get(mode, "On a schedule")


def next_at(db: Session, report: InsightsReport, after: datetime) -> datetime | None:
    """When it runs next (None: not by itself)."""
    config = effective(db, report.user_id, report.schedule)
    return _next(config, after) if config is not None and report.enabled else None


def slot(db: Session, report: InsightsReport, now: datetime) -> datetime | None:
    """The latest time up to ``now`` this report was due (None: none within two years)."""
    config = effective(db, report.user_id, report.schedule)
    if config is None:
        return None
    for back in (timedelta(days=2), timedelta(days=9), timedelta(days=95), timedelta(days=800)):
        latest, cursor = None, now - back
        while (found := _next(config, cursor)) is not None and found <= now:
            latest = cursor = found
        if latest is not None:
            return latest
    return None


def finished_before(db: Session, user_id: uuid.UUID, schedule: dict[str, Any] | None) -> Period:
    """What a report without a period of its own is about: what had just ended when it runs; without a schedule, the
    period its owner's pages open with."""
    mode = (schedule or {}).get("mode")
    if mode in _FINISHED:
        return Period.model_validate({"preset": _FINISHED[mode]})
    config = effective(db, user_id, schedule)
    if config is None:
        return Period(preset=preferences.get(db, user_id).default_period)
    longest = max(_gaps(config, utcnow(), 9), default=timedelta(days=366))
    for limit, preset in ((2, "yesterday"), (8, "last_7"), (35, "last_30"), (100, "last_90")):
        if longest <= timedelta(days=limit):
            return Period.model_validate({"preset": preset})
    return Period(preset="last_365")


# --- the rows -------------------------------------------------------------------------------------------------------------


def _row(db: Session, report_id: uuid.UUID) -> ScheduledTask | None:
    return db.scalar(
        select(ScheduledTask).where(ScheduledTask.task_name == TASK, ScheduledTask.entity_id == report_id)
    )


def sync(db: Session, report: InsightsReport, *, now: datetime | None = None) -> ScheduledTask | None:
    """Keep the report's row in step with it: there while it is on and has a schedule. Nothing is committed."""
    now = now or utcnow()
    row = _row(db, report.id)
    upcoming = next_at(db, report, now)
    if upcoming is None:
        if row is not None:
            db.delete(row)
            db.flush()
        return None
    if row is None:
        # interval_seconds only says that it isn't cron: :func:`claim` finds the next time
        row = ScheduledTask(
            task_name=TASK, entity_id=report.id, interval_seconds=86400, enabled=True, next_run_at=upcoming
        )
        db.add(row)
    else:
        row.enabled, row.next_run_at = True, upcoming
    db.flush()
    return row


def sync_person(db: Session, user_id: uuid.UUID, *, now: datetime | None = None) -> int:
    """Their time zone changed: reports without one of their own run by the new one. One that is due stays due."""
    now, count = now or utcnow(), 0
    for report in db.scalars(select(InsightsReport).where(InsightsReport.user_id == user_id)):
        row = _row(db, report.id)
        if row is not None and row.next_run_at > now and not (report.schedule or {}).get("timezone"):
            sync(db, report, now=now)
            count += 1
    return count


def remove(db: Session, report_id: uuid.UUID) -> None:
    db.execute(
        delete(ScheduledTask).where(ScheduledTask.task_name == TASK, ScheduledTask.entity_id == report_id)
    )


def claim(db: Session, row: ScheduledTask, now: datetime) -> tuple[datetime, bool]:
    """``scheduling.claim_due``'s rule for these rows: the next time, and whether to run now. Not while Insights is off for the
    server or for the owner, their account can't be used, or the last run is still going."""
    report = db.get(InsightsReport, row.entity_id) if row.entity_id is not None else None
    upcoming = next_at(db, report, now) if report is not None else None
    if report is None or upcoming is None:
        row.enabled = False
        return now + timedelta(days=1), False
    owner = db.get(User, report.user_id)
    if (
        owner is None
        or not owner.is_active
        or not settings.enabled(db)
        or not preferences.get(db, owner).enabled
    ):
        return upcoming, False
    due = slot(db, report, now)
    if due is None or (row.last_run_at is not None and due <= row.last_run_at):
        return upcoming, False  # the time zone changed: this time has had its run
    going = db.scalar(select(InsightsReportRun.id).where(InsightsReportRun.report_id == report.id,
                                                         InsightsReportRun.status.in_(ACTIVE)).limit(1))  # fmt: skip
    return upcoming, going is None
