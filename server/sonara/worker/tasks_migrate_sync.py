"""Scheduled one-way sync of migration plans (Phase 38, builder MP): ``migrate.sync`` on the ``migrate`` queue, sent
by the scheduler for each ``scheduled_tasks`` row a plan with scheduled sync keeps (``services/migrate/sync.py``).
Ids only; the database is the source of truth.
"""

from __future__ import annotations

import uuid

from sonara.db.session import session_scope
from sonara.services import scheduling
from sonara.worker.app import celery_app


@celery_app.task(name="migrate.sync", queue="migrate")
def scheduled_sync(entity_id: str | None = None) -> str:
    """Preview a sync of the plan and start it when nothing in it is destructive (``sync.run_scheduled``)."""
    from sonara.services.migrate import sync
    from sonara.services.migrate.base import safe_message

    if not entity_id:
        return "skipped"
    plan_id = uuid.UUID(entity_id)
    try:
        with session_scope() as db:
            outcome = sync.run_scheduled(db, plan_id)
    except Exception as exc:
        with session_scope() as db:
            scheduling.record_result(
                db, sync.TASK, plan_id, error=safe_message(f"{type(exc).__name__}: {exc}")
            )
        raise
    with session_scope() as db:
        scheduling.record_result(
            db, sync.TASK, plan_id, error="the sync couldn't start" if outcome == "failed" else None
        )
    return outcome
