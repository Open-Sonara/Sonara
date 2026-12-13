"""The daily Time Machine run (job kind ``daily``, decisions §11.2 and §11.3), one per person and local day.

The hourly ``timemachine.tick`` queues it (:func:`due` decides when): once the person's local date changed since
their last run, at or after their ``notify_hour``, outside their Time Machine quiet hours (a ``notify_hour`` inside the
quiet hours runs when they end). People with Time Machine automation on and some history get the whole run; people
with only notifications on (automation off, or no history yet) get their memory reminders.

Steps, each on its own (one failing or not available yet doesn't stop the others; a step done is not repeated when
the job resumes):

1. ``reminders``: memories whose ``remind_on`` is today (or in the last 7 days, when runs were missed), one
   notification each (at most 10 a day), when notifications are on, even with automation off.
2. ``on_this_day``: ``timemachine.memory_available`` once per local day, only when an earlier year has verified
   exact-date plays on this date (``on_this_day.collect``); one "memories today" notification.
3. ``anniversaries``: stored milestones whose local day is this date in an earlier year: the first known listen
   every year, the others every 5 years (5, 10, 15…). February 29 is celebrated on February 28 in other years.
   Excluded subjects and days, and subjects the person's restrictions hide, are skipped. At most 3
   ``timemachine.anniversary_reached`` a day (the step runs once a day), each once a year (the ledger), and one
   anniversary notification.
4. ``rediscovered``: forgotten favorites played again (``forgotten.detect_rediscovered``).
5. ``refresh``: dynamic mixes due today by their cadence (daily; weekly: 7 days after the last snapshot; monthly: a
   new month), at most 20 a run (``mixes.refresh_dynamic``).

Nothing runs while the person has a migration import or sync applying (the job moves the person's last run back, so
the next tick queues it again). Notifications carry dates and counts only (no titles or names): they can reach the
person's webhooks.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Sequence
from datetime import date, datetime, time, timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import (
    Album,
    Artist,
    MigrationJob,
    TimeMachineMemory,
    TimeMachineMilestone,
    TimeMachineMix,
    TimeMachineMixSnapshot,
    TimeMachineState,
    Track,
    User,
)
from sonara.services.timemachine import events, history, jobs, notify, preferences
from sonara.services.timemachine.exclusions import ExclusionSet

logger = logging.getLogger(__name__)

STEPS = ("reminders", "on_this_day", "anniversaries", "rediscovered", "refresh")
REMINDER_CATCH_UP_DAYS = 7
REMINDERS_PER_DAY = 10
ANNIVERSARIES_PER_DAY = 3
ANNIVERSARY_EVERY = 5  # years, except the first known listen (every year)
REFRESH_PER_RUN = 20
YEARLY_KINDS = frozenset({"first_event"})
# a migration that writes history: the daily run waits while one of these is applying
_IMPORT_KINDS = ("import", "sync", "rollback")
_IMPORT_STATES = ("running", "pausing", "cancelling", "rolling_back")

__all__ = ["STEPS", "due", "run"]


# --- when ---------------------------------------------------------------------------------------------------------


def due(prefs: preferences.TimeMachinePreferences, local: datetime, last_run: date | None) -> bool:
    """Whether the daily run is due at the person's local time ``local``: a new local date since ``last_run``,
    outside the quiet hours, and at or after ``notify_hour`` (or, when ``notify_hour`` falls inside the quiet hours,
    once they ended that day)."""
    if last_run is not None and last_run >= local.date():
        return False
    quiet = prefs.quiet_hours
    if notify.quiet_at(quiet, local.time()):
        return False
    if local.hour >= prefs.notify_hour:
        return True
    if notify.quiet_at(quiet, time(prefs.notify_hour)):
        end = time.fromisoformat(quiet.end)
        return local.time() >= end
    return False


def wants_run(prefs: preferences.TimeMachinePreferences, *, has_history: bool) -> bool:
    """Whether the person gets a daily run at all: Time Machine on, and automation on with some history, or
    notifications on (memory reminders)."""
    return prefs.enabled and ((prefs.automated and has_history) or prefs.notifications)


# --- the job --------------------------------------------------------------------------------------------------------


def _importing(db: Session, user_id: uuid.UUID) -> bool:
    return db.scalar(select(MigrationJob.id).where(
        MigrationJob.owner_id == user_id, MigrationJob.kind.in_(_IMPORT_KINDS),
        MigrationJob.state.in_(_IMPORT_STATES)).limit(1)) is not None  # fmt: skip


def _run_step(ctx: jobs.JobContext, name: str, fn: Callable[[], dict[str, Any]], done: list[str],
              results: dict[str, Any]) -> None:  # fmt: skip
    db = ctx.db
    try:
        with db.begin_nested():
            results[name] = fn()
    except NotImplementedError:
        results[name] = {"status": "not_available"}
    except Exception:
        logger.exception("time machine daily step failed", extra={"step": name, "job_id": str(ctx.job.id)})
        results[name] = {"status": "failed"}
    done.append(name)
    ctx.checkpoint(step=name, steps_done=list(done), results=dict(results))


def run(ctx: jobs.JobContext) -> dict[str, Any]:
    """The ``daily`` handler (``params``: ``date``, the person's local date; ``previous``, their run before)."""
    db, user = ctx.db, ctx.user
    params = ctx.params
    day = date.fromisoformat(str(params.get("date")))
    if _importing(db, user.id):
        state = db.get(TimeMachineState, user.id)
        if state is not None and state.last_daily_on == day:
            previous = params.get("previous")
            state.last_daily_on = date.fromisoformat(str(previous)) if previous else None
        return {"deferred": "import"}
    prefs = preferences.get(db, user)
    progress = ctx.progress
    done: list[str] = list(progress.get("steps_done") or [])
    results: dict[str, Any] = dict(progress.get("results") or {})
    sc = history.with_today(history.scope(db, user, ensure=False), day)
    tz = preferences.zone(db, user)
    steps: list[tuple[str, Callable[[], dict[str, Any]]]] = [
        ("reminders", lambda: _reminders(db, user, day, tz)),
    ]
    if prefs.automated:
        steps += [
            ("on_this_day", lambda: _on_this_day(db, user, sc, day)),
            ("anniversaries", lambda: _anniversaries(db, user, sc, day, tz)),
            ("rediscovered", lambda: _rediscovered(db, user)),
            ("refresh", lambda: _refresh(ctx, day, tz)),
        ]
    for name, fn in steps:
        if name not in done:
            _run_step(ctx, name, fn, done, results)
    return {"date": day.isoformat(), **results}


jobs.register("daily", run)


# --- 1. memory reminders ------------------------------------------------------------------------------------------


def _reminders(db: Session, user: User, day: date, tz: Any) -> dict[str, Any]:
    if not notify.wanted(db, user.id, None):
        return {"status": "off"}
    rows = list(db.scalars(
        select(TimeMachineMemory)
        .where(TimeMachineMemory.user_id == user.id, TimeMachineMemory.remind_on.is_not(None),
               TimeMachineMemory.remind_on <= day,
               TimeMachineMemory.remind_on >= day - timedelta(days=REMINDER_CATCH_UP_DAYS))
        .order_by(TimeMachineMemory.remind_on, TimeMachineMemory.id)
    ))  # fmt: skip
    sent = 0
    for memory in rows:
        if sent >= REMINDERS_PER_DAY:
            break
        assert memory.remind_on is not None
        when = "today" if memory.remind_on == day else f"on {memory.remind_on.isoformat()}"
        outcome = notify.deliver(
            db,
            user.id,
            "reminder",
            "Memory reminder",
            f"You asked to be reminded of a memory {when}.",
            subject_key=str(memory.id),
            period_key=memory.remind_on.isoformat(),
            data={"memory_id": memory.id, "date": memory.remind_on},
        )
        sent += outcome.delivered
    return {"sent": sent}


# --- 2. On This Day -----------------------------------------------------------------------------------------------


def _recording_keys(year: int, items: Sequence[Any]) -> set[str]:
    """The recordings of a year's exact-date plays (an item without a key counts on its own)."""
    out: set[str] = set()
    for n, item in enumerate(items):
        key = item.get("key") if isinstance(item, dict) else getattr(item, "key", None)
        out.add(str(key) if key else f"{year}#{n}")
    return out


def _on_this_day(db: Session, user: User, sc: history.HistoryScope, day: date) -> dict[str, Any]:
    from sonara.services.timemachine import on_this_day

    if notify.claimed(db, user.id, "memory_available", "day", day.isoformat()):
        return {"status": "done"}
    found = on_this_day.collect(db, user, sc, day)
    years: list[int] = []
    recordings: set[str] = set()
    for entry in found.get("years") or []:
        exact = list(entry.get("exact") or [])
        if not exact:
            continue
        years.append(int(entry["year"]))
        recordings |= _recording_keys(int(entry["year"]), exact)
    if not years:
        return {"years": 0}
    years.sort(reverse=True)
    if not notify.claim(db, user.id, "memory_available", "day", day.isoformat()):
        return {"status": "done"}
    count = len(recordings)
    events.emit(
        db, user.id, "timemachine.memory_available", {"date": day, "years": years, "recordings": count}
    )
    word = "year" if len(years) == 1 else "years"
    notify.deliver(
        db, user.id, "memories_today", "Memories from earlier years today",
        f"You played music on this date in {len(years)} earlier {word}.",
        subject_key="day", period_key=day.isoformat(),
        data={"date": day, "years": years, "recordings": count},
    )  # fmt: skip
    return {"years": len(years), "recordings": count}


# --- 3. anniversaries ---------------------------------------------------------------------------------------------


def _same_day(year: int, day: date) -> tuple[date, date] | None:
    """The local days of ``year`` celebrated on ``day``: the same date; on February 28 of a year without February 29
    also February 29 of a leap year. None when the date doesn't exist in ``year`` (February 29)."""
    try:
        first = date(year, day.month, day.day)
    except ValueError:
        return None
    last = first
    if (day.month, day.day) == (2, 28) and not _leap(day.year) and _leap(year):
        last = date(year, 2, 29)
    return first, last


def _leap(year: int) -> bool:
    return year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)


def local_day(milestone: TimeMachineMilestone, tz: Any) -> date:
    """A milestone's local day: a day-precision one keeps its stored (UTC) date."""
    if milestone.precision == "day":
        return milestone.occurred_at.date()
    return milestone.occurred_at.astimezone(tz).date()


def _visible(db: Session, milestone: TimeMachineMilestone, ex: ExclusionSet, day: date) -> bool:
    if ex.excludes_day(day) or ex.excludes_key(milestone.subject_key):
        return False
    sid = milestone.subject_id
    if sid is None:
        return True
    model: Any = {"track": Track, "artist": Artist, "album": Album}.get(milestone.subject_kind)
    if model is None:
        return True
    if (
        (model is Track and sid in ex.track_ids)
        or (model is Artist and sid in ex.artist_ids)
        or (model is Album and sid in ex.album_ids)
    ):
        return False
    # the person's library restrictions apply to this select (the job runs in restrictions.scoped)
    return db.scalar(select(model.id).where(model.id == sid)) is not None


def _anniversaries(db: Session, user: User, sc: history.HistoryScope, day: date, tz: Any) -> dict[str, Any]:
    from sonara.services.timemachine import milestones as milestone_service

    # once per local day (at most three a day, however often the step runs)
    if not notify.claim(db, user.id, "anniversaries", "day", day.isoformat()):
        return {"status": "done"}
    bounds = history.first_last(db, sc)
    first_year = bounds[0].year if bounds is not None else None
    if first_year is None or first_year >= day.year:
        return {"reached": 0}
    found: list[tuple[TimeMachineMilestone, date, int]] = []
    for year in range(day.year - 1, first_year - 1, -1):
        years = day.year - year
        days = _same_day(year, day)
        if days is None:
            continue
        kinds = None if years % ANNIVERSARY_EVERY == 0 else sorted(YEARLY_KINDS)
        for milestone in milestone_service.list_milestones(
            db, user, first=days[0], last=days[1], kinds=kinds
        ):
            when = local_day(milestone, tz)
            if not days[0] <= when <= days[1]:
                continue
            if milestone.kind not in YEARLY_KINDS and years % ANNIVERSARY_EVERY:
                continue
            found.append((milestone, when, years))
    found.sort(key=lambda f: (f[0].kind not in YEARLY_KINDS, -f[2], f[0].occurred_at, str(f[0].id)))
    reached: list[tuple[TimeMachineMilestone, date, int]] = []
    for milestone, when, years in found:
        if len(reached) >= ANNIVERSARIES_PER_DAY:
            break
        if not _visible(db, milestone, sc.exclusions, when):
            continue
        if not notify.claim(db, user.id, "anniversary_reached", str(milestone.id), str(day.year)):
            continue  # already this year
        events.emit(db, user.id, "timemachine.anniversary_reached", {
            "kind": milestone.kind, "subject_id": milestone.subject_id, "milestone_id": milestone.id,
            "date": when, "years": years})  # fmt: skip
        reached.append((milestone, when, years))
    if reached:
        title, body = _anniversary_text(reached)
        notify.deliver(
            db,
            user.id,
            "anniversary",
            title,
            body,
            subject_key="digest",
            period_key=day.isoformat(),
            data={"date": day, "milestone_ids": [m.id for m, _, _ in reached], "count": len(reached)},
        )
    return {"reached": len(reached)}


_ONE: dict[str, str] = {
    "first_event": "Your first known listen was {years} ago today.",
    "plays_100": "You reached 100 plays {years} ago today.",
    "plays_1000": "You reached 1,000 plays {years} ago today.",
    "plays_10000": "You reached 10,000 plays {years} ago today.",
    "plays_100000": "You reached 100,000 plays {years} ago today.",
    "first_favorite": "You added your first known favorite {years} ago today.",
    "first_playlist": "You made your first known playlist {years} ago today.",
    "first_artist": "Your first known listen of an artist was {years} ago today.",
    "first_genre": "Your first known listen of a genre was {years} ago today.",
    "top_day": "Your biggest listening day was {years} ago today.",
    "longest_session": "Your longest listening session was {years} ago today.",
}


def _anniversary_text(reached: Sequence[tuple[TimeMachineMilestone, date, int]]) -> tuple[str, str]:
    """Plain text without names or titles (notifications can reach the person's webhooks)."""
    if len(reached) == 1:
        milestone, _, years = reached[0]
        span = f"{years} year" if years == 1 else f"{years} years"
        return "A musical anniversary today", _ONE.get(milestone.kind, "A milestone of yours was {years} ago today.") \
            .format(years=span)  # fmt: skip
    return (
        "Musical anniversaries today",
        f"{len(reached)} of your milestones happened on this date in earlier years.",
    )


# --- 4. rediscovered favorites ------------------------------------------------------------------------------------


def _rediscovered(db: Session, user: User) -> dict[str, Any]:
    from sonara.services.timemachine import forgotten

    return {"rediscovered": int(forgotten.detect_rediscovered(db, user))}


# --- 5. dynamic mixes ---------------------------------------------------------------------------------------------


def refresh_due(refresh: str | None, last: date | None, day: date) -> bool:
    """Whether a dynamic mix with cadence ``refresh`` whose last snapshot is from the local day ``last`` is due."""
    if refresh not in ("daily", "weekly", "monthly"):
        return False
    if last is None:
        return True
    if refresh == "daily":
        return last < day
    if refresh == "weekly":
        return last <= day - timedelta(days=7)
    return (last.year, last.month) < (day.year, day.month)


def _refresh(ctx: jobs.JobContext, day: date, tz: Any) -> dict[str, Any]:
    from sonara.services.timemachine import mixes as mix_service

    db, user = ctx.db, ctx.user
    latest = (select(TimeMachineMixSnapshot.mix_id, func.max(TimeMachineMixSnapshot.generated_at).label("at"))
              .where(TimeMachineMixSnapshot.user_id == user.id)
              .group_by(TimeMachineMixSnapshot.mix_id).subquery())  # fmt: skip
    rows = db.execute(
        select(TimeMachineMix.id, TimeMachineMix.refresh, latest.c.at)
        .outerjoin(latest, latest.c.mix_id == TimeMachineMix.id)
        .where(TimeMachineMix.user_id == user.id, TimeMachineMix.dynamic.is_(True),
               TimeMachineMix.refresh.is_not(None))
        .order_by(latest.c.at.asc().nulls_first(), TimeMachineMix.id)
    ).all()  # fmt: skip
    refreshed = failed = 0
    for mix_id, refresh, at in rows:
        if refreshed + failed >= REFRESH_PER_RUN:
            break
        last = at.astimezone(tz).date() if at is not None else None
        if not refresh_due(refresh, last, day):
            continue
        try:
            with db.begin_nested():
                mix_service.refresh_dynamic(db, user, mix_id)
        except NotImplementedError:
            raise
        except Exception:
            logger.exception("time machine dynamic mix refresh failed", extra={"mix_id": str(mix_id)})
            failed += 1
            continue
        refreshed += 1
    return {"refreshed": refreshed, "failed": failed}
