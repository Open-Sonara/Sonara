"""Task entry points. Keep these thin: load state, call a service, record the outcome."""

from __future__ import annotations

import logging
import uuid

from sonara.db.session import session_scope
from sonara.services import auth as auth_service
from sonara.services import scheduling
from sonara.worker.app import celery_app

logger = logging.getLogger("sonara.tasks")


def _record(task_name: str, entity_id: str | None, error: str | None) -> None:
    with session_scope() as db:
        scheduling.record_result(db, task_name, uuid.UUID(entity_id) if entity_id else None, error=error)


@celery_app.task(name="maintenance.purge_sessions", queue="default")
def purge_sessions(entity_id: str | None = None) -> int:
    try:
        with session_scope() as db:
            removed = auth_service.purge_expired_sessions(db)
    except Exception as exc:
        _record("maintenance.purge_sessions", entity_id, f"{type(exc).__name__}: {exc}")
        raise
    _record("maintenance.purge_sessions", entity_id, None)
    logger.info("purged expired sessions", extra={"removed": removed})
    return removed
