"""Sonara Insights' Celery tasks (Phase 43). Thin, like ``worker/tasks.py``: ids only, the database is the source of
truth. They run on the ``insights`` queue, apart from playback and everything else.

- ``insights.job``: run one durable Insights job (``insights_jobs``; ``services/insights/jobs.py``) for at most
  ``jobs.RUN_BUDGET_S`` seconds before it hands itself back to the queue.
- ``insights.tick``: the system schedule (every 15 minutes): the steps the Insights modules register
  (``services/insights/tick.py``).
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sonara.db.session import session_scope
from sonara.services import scheduling
from sonara.worker.app import celery_app

logger = logging.getLogger("sonara.tasks.insights")


@celery_app.task(name="insights.job", queue="insights")
def insights_job(job_id: str) -> str:
    """Run one durable Insights job."""
    from sonara.services.insights import jobs

    return jobs.run(uuid.UUID(job_id), worker_id=insights_job.request.hostname)


@celery_app.task(name="insights.tick", queue="insights")
def insights_tick(entity_id: str | None = None) -> dict[str, Any]:
    """Run the Insights steps that are due (each in its own transaction)."""
    from sonara.services.insights import tick

    try:
        done = tick.run()
    except Exception as exc:
        with session_scope() as db:
            scheduling.record_result(db, "insights.tick", None, error=f"{type(exc).__name__}: {exc}")
        raise
    failed = [name for name, count in done.items() if count < 0]
    with session_scope() as db:
        scheduling.record_result(
            db, "insights.tick", None, error=f"These steps failed: {', '.join(failed)}" if failed else None
        )
    return done
