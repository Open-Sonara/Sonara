"""Sonara Migration's Celery tasks (Phase 38). Thin, like ``worker/tasks.py``: ids only, the database is the source of
truth. Both run on the ``migrate`` queue, apart from playback and everything else.

- ``migrate.job``: run one durable migration job (``migration_jobs``; ``services/migrate/engine.py``): its preview, or
  a slice of its work of at most ``engine.RUN_BUDGET_S`` seconds before handing itself back to the queue.
- ``migrate.cleanup``: the hourly housekeeping (``services/migrate/cleanup.py``), one indexed lookup while nothing was
  ever migrated.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sonara.db.session import session_scope
from sonara.services import scheduling
from sonara.worker.app import celery_app

logger = logging.getLogger("sonara.tasks.migrate")


def _record(task_name: str, entity_id: str | None, error: str | None) -> None:
    with session_scope() as db:
        scheduling.record_result(db, task_name, uuid.UUID(entity_id) if entity_id else None, error=error)


@celery_app.task(name="migrate.job", queue="migrate")
def migrate_job(job_id: str) -> str:
    """Run one durable migration job."""
    from sonara.services.migrate import engine

    return engine.run(uuid.UUID(job_id), worker_id=migrate_job.request.hostname)


@celery_app.task(name="migrate.cleanup", queue="migrate")
def cleanup(entity_id: str | None = None) -> dict[str, Any]:
    """Expired uploads, credentials, temporary files, exports and old previews."""
    from sonara.services.migrate import cleanup as cleanup_service

    try:
        with session_scope() as db:
            if not cleanup_service.anything_to_clean(db):
                result: dict[str, Any] = {"skipped": "nothing_to_do"}
            else:
                result = cleanup_service.run(db)
    except Exception as exc:
        _record("migrate.cleanup", entity_id, f"{type(exc).__name__}: {exc}")
        raise
    _record("migrate.cleanup", entity_id, None)
    return result
