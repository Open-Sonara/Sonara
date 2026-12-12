"""Sonara Vault's Celery tasks (Phase 40). Thin, like ``worker/tasks.py``: ids only, the database is the source of
truth. All run on the ``vault`` queue, apart from playback and everything else.

- ``vault.job``: run one durable Vault job (``vault_jobs``; ``services/vault/jobs.py``) for at most
  ``jobs.RUN_BUDGET_S`` seconds before it hands itself back to the queue.
- ``vault.policy``: a policy's schedule came due (``scheduled_tasks`` row with the policy as ``entity_id``); the
  policies module's registered runner starts its backup.
- ``vault.maintenance``: the daily housekeeping steps modules register (``services/vault/maintenance.py``).
- ``vault.deletions``: write new deletion records to every enabled destination (``services/vault/deletions.py``;
  sent after the commit that recorded them).
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sonara.db.session import session_scope
from sonara.services import scheduling
from sonara.worker.app import celery_app

logger = logging.getLogger("sonara.tasks.vault")


def _record(task_name: str, entity_id: str | None, error: str | None) -> None:
    with session_scope() as db:
        scheduling.record_result(db, task_name, uuid.UUID(entity_id) if entity_id else None, error=error)


@celery_app.task(name="vault.job", queue="vault")
def vault_job(job_id: str) -> str:
    """Run one durable Vault job."""
    from sonara.services.vault import jobs

    return jobs.run(uuid.UUID(job_id), worker_id=vault_job.request.hostname)


@celery_app.task(name="vault.policy", queue="vault")
def vault_policy(entity_id: str | None = None) -> dict[str, Any]:
    """A policy's scheduled backup."""
    from sonara.services.vault import jobs

    if not entity_id:
        return {"skipped": "no_policy"}
    try:
        result = jobs.run_policy(uuid.UUID(entity_id))
    except Exception as exc:
        _record("vault.policy", entity_id, f"{type(exc).__name__}: {exc}")
        raise
    _record("vault.policy", entity_id, None)
    return result


@celery_app.task(name="vault.maintenance", queue="vault")
def vault_maintenance(entity_id: str | None = None) -> dict[str, Any]:
    """The daily Vault housekeeping steps; a failing step doesn't stop the others."""
    from sonara.services.vault import maintenance

    result = maintenance.run_all()
    failed = [name for name, outcome in result.items() if isinstance(outcome, dict) and outcome.get("error")]
    _record("vault.maintenance", entity_id, f"failed steps: {', '.join(failed)}" if failed else None)
    return result


@celery_app.task(name="vault.deletions", queue="vault")
def vault_deletions() -> dict[str, Any]:
    """Mirror new deletion records to the destinations (maintenance retries what fails)."""
    from sonara.services.vault import deletions

    return deletions.mirror_pending()
