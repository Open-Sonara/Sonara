"""The Time Machine overview (decisions §5.6): ``GET /timemachine/overview`` composes blocks other builders register.

A block is ``fn(db, user, scope) -> dict | None`` registered with :func:`register` under a name and an order; None
leaves it out (nothing to show), and a block that raises is left out and logged: the overview never shows a
placeholder. The foundation registers ``coverage`` (the coverage summary in short), ``periods`` (years with activity
and the "years ago" presets) and ``jobs`` (the person's active Time Machine jobs). BM adds On This Day and suggested
soundtracks, BR recently rediscovered recordings and the featured memory (chosen deterministically per local day),
BE listening-era highlights, BP memories and the next reminder.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import TimeMachineJob, User, UserPinnedCollection
from sonara.services.timemachine import coverage, events, jobs, periods, registry
from sonara.services.timemachine.history import HistoryScope

logger = logging.getLogger("sonara.timemachine.overview")

Block = Callable[[Session, User, HistoryScope], dict[str, Any] | None]
_blocks: dict[str, tuple[int, Block]] = {}

__all__ = ["PIN_KEY", "Block", "build", "register"]

PIN_KEY = "page:time-machine"  # the sidebar shortcut (workspace destination ``time-machine``)


def register(name: str, fn: Block, *, order: int = 100) -> None:
    """Add (or replace) the overview block ``name``; blocks are shown by ``order``, then name."""
    _blocks[name] = (order, fn)


def build(db: Session, user: User, sc: HistoryScope, *, only: set[str] | None = None) -> dict[str, Any]:
    """``{today, tz, data_version, status, pinned, blocks: [{name, data}]}``: each registered block's answer
    (``only``: just these names; each runs in a savepoint); ``pinned``: Time Machine is pinned to the person's sidebar
    (``page:time-machine``)."""
    jobs.load_modules()
    out: list[dict[str, Any]] = []
    for name, (_, fn) in sorted(_blocks.items(), key=lambda item: (item[1][0], item[0])):
        if only is not None and name not in only:
            continue
        try:
            with db.begin_nested():
                data = fn(db, user, sc)
        except Exception:
            logger.exception("time machine overview block %s failed", name)
            continue
        if data is not None:
            out.append({"name": name, "data": data})
    pinned = db.get(UserPinnedCollection, (user.id, PIN_KEY)) is not None
    return {"today": sc.today.isoformat(), "tz": sc.tz, "data_version": sc.data_version, "status": sc.status,
            "pinned": pinned, "blocks": out}  # fmt: skip


def _coverage(db: Session, user: User, sc: HistoryScope) -> dict[str, Any] | None:
    summary = coverage.summary(db, sc)
    return {key: summary[key] for key in ("pending", "status", "first_day", "last_day", "counts", "gaps",
                                          "warnings", "aggregate_only", "sources")}  # fmt: skip


def _periods(db: Session, user: User, sc: HistoryScope) -> dict[str, Any] | None:
    found = periods.available(db, sc)
    return {"first_day": found["first_day"], "last_day": found["last_day"], "pending": found["pending"],
            "years": [{"year": y["year"], "spec": y["spec"], "plays": y["plays"]} for y in found["years"]],
            "presets": found["presets"]}  # fmt: skip


def _jobs(db: Session, user: User, sc: HistoryScope) -> dict[str, Any] | None:
    active = list(db.scalars(select(TimeMachineJob).where(
        TimeMachineJob.user_id == user.id, TimeMachineJob.status.in_(registry.ACTIVE_JOB_STATUSES),
    ).order_by(TimeMachineJob.created_at)))  # fmt: skip
    return {"active": [events.job_payload(j) for j in active]}


register("coverage", _coverage, order=10)
register("periods", _periods, order=20)
register("jobs", _jobs, order=30)
