"""Which presets a person uses. Two different things:

* **Last used** (``visualizer_marks.uses``, ``last_used_at``): what "Recent" lists, for everybody, about the preset only.
* **Numbers by day** (``visualizer_usage``): starts and seconds per preset and day, only for those who switched
  ``privacy.usage`` on, while the server allows it (``usage_statistics``). No song, no device, no time of day. Switching it off
  deletes them (``preferences.update``); so does :func:`forget`.

Neither is noted during a private session. A day is one in the person's own time zone. Days older than :data:`MAX_DAYS`
go (``usage.prune``). While the server counts nothing, what was counted stays the person's to look at and delete.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import User, VisualizerMark, VisualizerUsage
from sonara.services import private_sessions, statistics
from sonara.services.visualizer import capabilities, config, preferences, presets, tick

__all__ = ["MAX_DAYS", "MAX_SECONDS", "forget", "numbers", "used"]

MAX_DAYS = 366
MAX_SECONDS = 86_400  # of one report: nobody looks longer than a day at a time


@capabilities.provides("usage")
def _available(db: Session, user: User) -> bool:
    del user
    return config.settings(db).usage_statistics


def _today(db: Session, user: User) -> date:
    return utcnow().astimezone(statistics.zone_for(db, user)).date()


def used(
    db: Session, user: User, ref: str, *, starts: int = 1, seconds: int = 0
) -> tuple[VisualizerMark | None, bool]:
    """A preset was started or shown for a while. Returns the person's mark and whether the day was counted."""
    found = presets.get(db, user, ref)
    now = utcnow()
    if private_sessions.covers(db, user.id, now):
        return found.mark, False
    mark = VisualizerMark
    stmt = insert(mark).values(user_id=user.id, preset_ref=found.ref, uses=starts, last_used_at=now)
    db.execute(stmt.on_conflict_do_update(index_elements=["user_id", "preset_ref"], set_={
        "uses": mark.uses + stmt.excluded.uses, "last_used_at": now}))  # fmt: skip
    counted = config.settings(db).usage_statistics and preferences.get(db, user).privacy.usage
    if counted:
        rows = VisualizerUsage
        day = insert(rows).values(user_id=user.id, day=_today(db, user), preset_ref=found.ref, starts=starts,
                                  seconds=seconds)  # fmt: skip
        db.execute(day.on_conflict_do_update(index_elements=["user_id", "day", "preset_ref"], set_={
            "starts": rows.starts + day.excluded.starts,
            "seconds": func.least(rows.seconds + day.excluded.seconds, MAX_SECONDS * 2)}))  # fmt: skip
    return presets.marks_of(db, user, [found.ref]).get(found.ref), counted


def numbers(db: Session, user: User, days: int = 30) -> dict[str, Any]:
    """The person's own numbers of the last ``days`` days: by preset, most seen first, and by day."""
    today = _today(db, user)
    first = today - timedelta(days=days - 1)
    model = VisualizerUsage
    mine = (model.user_id == user.id, model.day >= first)
    starts, seconds = func.sum(model.starts), func.sum(model.seconds)
    by_preset = db.execute(
        select(model.preset_ref, starts, seconds).where(*mine).group_by(model.preset_ref)
        .order_by(seconds.desc(), starts.desc(), model.preset_ref).limit(100)
    ).tuples().all()  # fmt: skip
    by_day = db.execute(
        select(model.day, starts, seconds).where(*mine).group_by(model.day).order_by(model.day)
    )
    names = presets.brief(db, user, [ref for ref, _, _ in by_preset])
    listed = []
    for ref, n, s in by_preset:
        brief = names.get(ref)
        listed.append({"ref": ref, "name": brief.name if brief else None, "starts": int(n), "seconds": int(s),
                       "preview_url": brief.preview_url if brief else None})  # fmt: skip
    return {
        "available": config.settings(db).usage_statistics,
        "enabled": preferences.get(db, user).privacy.usage,
        "since": first,
        "until": today,
        "first_day": db.scalar(select(func.min(model.day)).where(model.user_id == user.id)),
        "presets": listed,
        "days": [{"day": d, "starts": int(n), "seconds": int(s)} for d, n, s in by_day],
    }


def forget(db: Session, user: User, *, recent: bool = False) -> int:
    """Delete the numbers by day (how many rows), with ``recent`` also when each preset was used last."""
    gone = db.execute(
        delete(VisualizerUsage).where(VisualizerUsage.user_id == user.id).returning(VisualizerUsage.day)
    )
    count = len(gone.all())
    if recent:
        db.execute(
            update(VisualizerMark).where(VisualizerMark.user_id == user.id).values(uses=0, last_used_at=None)
        )
        presets.told(db, user.id, "marks")
    return count


@tick.step("usage.prune", order=920, always=True)
def _prune(db: Session, now: datetime) -> int:
    """Days older than a year, by the calendar of the server (a day more or less doesn't matter here)."""
    oldest = (now - timedelta(days=MAX_DAYS)).date()
    gone = delete(VisualizerUsage).where(VisualizerUsage.day < oldest).returning(VisualizerUsage.day)
    return len(db.execute(gone.execution_options(synchronize_session=False)).all())
