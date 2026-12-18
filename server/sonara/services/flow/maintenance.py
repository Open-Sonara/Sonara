"""Flow's periodic work: ``flow.tick`` (every minute) and ``flow.cleanup`` (daily history retention)."""

from __future__ import annotations

from datetime import datetime, timedelta

from sqlalchemy import delete, select

from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import FlowEvent, FlowExecution
from sonara.services.flow import engine, intake, rollup, schedule

FAILED_STATES = ("failed", "timed_out")


def tick(now: datetime | None = None) -> dict[str, int]:
    """Wake due waits, approvals and retries; fire due schedules; take up interrupted steps; re-send lost
    tasks; start queued executions."""
    now = now or utcnow()
    counts = {"woken": engine.wake_due(now), "scheduled": schedule.fire_due(now)}
    counts.update(engine.recover(now))
    counts["unmatched"] = intake.requeue_unmatched()
    with session_scope() as db:
        counts["started"] = engine.dispatch_pending(db, now)
    return counts


def cleanup(now: datetime | None = None) -> dict[str, int]:
    """Delete finished executions older than ``history_days`` (failures are kept twice as long) and matched
    intake events older than a day. The days are added up first (``rollup``, Phase 43), so statistics over a longer
    time don't see only the failures that are left; without that nothing is deleted."""
    now = now or utcnow()
    with session_scope() as db:
        rollup.roll_up(db, now)
    with session_scope() as db:
        days = engine.flow_settings(db).history_days
        keep_parents = select(FlowExecution.parent_execution_id).where(
            FlowExecution.parent_execution_id.isnot(None), FlowExecution.state.notin_(engine.TERMINAL))  # fmt: skip
        finished = db.execute(delete(FlowExecution).where(
            FlowExecution.state.in_(tuple(engine.TERMINAL - set(FAILED_STATES))),
            FlowExecution.finished_at < now - timedelta(days=days), FlowExecution.id.notin_(keep_parents)))  # fmt: skip
        failed = db.execute(delete(FlowExecution).where(
            FlowExecution.state.in_(FAILED_STATES), FlowExecution.finished_at < now - timedelta(days=days * 2),
            FlowExecution.id.notin_(keep_parents)))  # fmt: skip
        events = db.execute(delete(FlowEvent).where(FlowEvent.processed_at.isnot(None),
                                                    FlowEvent.processed_at < now - timedelta(days=1)))  # fmt: skip
        return {"executions": _rows(finished) + _rows(failed), "events": _rows(events)}


def _rows(result: object) -> int:
    return int(getattr(result, "rowcount", 0) or 0)
