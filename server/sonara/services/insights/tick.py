"""The periodic work of Insights (``insights.tick``, every 15 minutes; decisions §9): named steps, each in a transaction
of its own, so one that fails neither stops nor undoes the others.

A builder adds a step at import time::

    @tick.step("reports.due", every=timedelta(minutes=15))
    def _due(db: Session, now: datetime) -> int:   # how many things it touched (logged)
        ...

``every``: how often it runs (default: with every tick). Steps run in the order of ``order``; they queue jobs rather
than work themselves. While Insights is off only steps marked ``always`` run: those that delete what was promised to be
gone by a date (files of exports, finished jobs).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.services.insights import config, jobs, ledger

logger = logging.getLogger(__name__)

TASK = "insights.tick"
INTERVAL_S = 900

Step = Callable[[Session, datetime], int]

__all__ = ["INTERVAL_S", "TASK", "register", "run", "step", "steps"]


@dataclass(frozen=True)
class _Step:
    name: str
    fn: Step
    every: timedelta | None
    order: int
    always: bool = False


_steps: dict[str, _Step] = {}


def register(
    name: str, fn: Step, every: timedelta | None = None, *, order: int = 100, always: bool = False
) -> None:
    """Add a step (a name again replaces it). ``always``: also while Insights is off."""
    if not name or len(name) > 64:
        raise ValueError("a step needs a name of at most 64 characters")
    _steps[name] = _Step(name, fn, every, order, always)


def step(
    name: str, *, every: timedelta | None = None, order: int = 100, always: bool = False
) -> Callable[[Step], Step]:
    """:func:`register` as a decorator."""

    def decorate(fn: Step) -> Step:
        register(name, fn, every, order=order, always=always)
        return fn

    return decorate


def steps() -> list[str]:
    """The registered steps in the order they run."""
    return [s.name for s in sorted(_steps.values(), key=lambda s: (s.order, s.name))]


def _due(item: _Step) -> bool:
    """Whether a step with an interval may run again (kept in Redis; without Redis it runs with every tick)."""
    if item.every is None:
        return True
    seconds = max(1, int(item.every.total_seconds()) - 60)  # the tick isn't exact to the second
    try:
        return bool(get_redis().set(f"insights:tick:{item.name}", "1", nx=True, ex=seconds))
    except Exception:
        return True


def _again(item: _Step) -> None:
    if item.every is not None:
        try:
            get_redis().delete(f"insights:tick:{item.name}")
        except Exception:
            logger.debug("could not reset an Insights step's interval", exc_info=True)


def run(*, now: datetime | None = None, only: str | None = None) -> dict[str, int]:
    """One tick: every step that is due (``only``: just that one, whatever its interval). Returns what each did; -1 for
    a step that failed (logged, tried again with the next tick)."""
    from sonara.db.session import session_scope

    jobs.load_modules()
    with session_scope() as db:
        enabled = config.enabled(db)
    now = now or utcnow()
    done: dict[str, int] = {}
    for item in sorted(_steps.values(), key=lambda s: (s.order, s.name)):
        if (only is not None and item.name != only) or not (enabled or item.always):
            continue
        if only is None and not _due(item):
            continue
        try:
            with session_scope() as db:
                done[item.name] = int(item.fn(db, now) or 0)
        except Exception:
            logger.exception("an Insights tick step failed", extra={"step": item.name})
            done[item.name] = -1
            _again(item)
    return done


# --- the foundation's steps -----------------------------------------------------------------------------------------


@step("jobs.prune", every=timedelta(hours=6), order=900, always=True)
def _prune_jobs(db: Session, now: datetime) -> int:
    return jobs.prune(db, now=now)


@step("ledger.prune", every=timedelta(days=1), order=910, always=True)
def _prune_ledger(db: Session, now: datetime) -> int:
    return ledger.prune(db, now=now)
