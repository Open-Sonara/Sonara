"""Sonara Time Machine's Celery tasks (Phase 41). Thin, like ``worker/tasks.py``: ids only, the database is the
source of truth. Both run on the ``timemachine`` queue, apart from playback and everything else.

- ``timemachine.job``: run one durable Time Machine job (``timemachine_jobs``; ``services/timemachine/jobs.py``) for
  at most ``jobs.RUN_BUDGET_S`` seconds before it hands itself back to the queue.
- ``timemachine.tick``: the hourly system schedule: queue rollup builds for people whose rollups need work and
  daily runs for people whose local day changed (``jobs.tick``).
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sonara.db.session import session_scope
from sonara.services import scheduling
from sonara.worker.app import celery_app

logger = logging.getLogger("sonara.tasks.timemachine")


@celery_app.task(name="timemachine.job", queue="timemachine")
def timemachine_job(job_id: str) -> str:
    """Run one durable Time Machine job."""
    from sonara.services.timemachine import jobs

    return jobs.run(uuid.UUID(job_id), worker_id=timemachine_job.request.hostname)


@celery_app.task(name="timemachine.tick", queue="timemachine")
def timemachine_tick(entity_id: str | None = None) -> dict[str, Any]:
    """Queue the rollup builds and daily runs that are due."""
    from sonara.services.timemachine import jobs

    try:
        with session_scope() as db:
            result = jobs.tick(db)
    except Exception as exc:
        with session_scope() as db:
            scheduling.record_result(db, "timemachine.tick", None, error=f"{type(exc).__name__}: {exc}")
        raise
    with session_scope() as db:
        scheduling.record_result(db, "timemachine.tick", None, error=None)
    return result
