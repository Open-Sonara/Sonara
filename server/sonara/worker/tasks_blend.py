"""Sonara Blend's Celery tasks (Phase 42). Thin, like ``worker/tasks.py``: ids only, the database is the source of
truth. They run on the ``blend`` queue, apart from playback and everything else.

- ``blend.job``: run one durable Blend job (``blend_jobs``; ``services/blend/jobs.py``) for at most
  ``jobs.RUN_BUDGET_S`` seconds before it hands itself back to the queue.
- ``blend.tick``: the system schedule (every 15 minutes): the refreshes that are due, what expires, and the steps the
  Blend modules register (``services/blend/tick.py``).
- ``blend.arrivals``: music was imported: is it something a Blend was waiting for (``services/blend/acquire.py``)?
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sonara.db.session import session_scope
from sonara.services import scheduling
from sonara.worker.app import celery_app

logger = logging.getLogger("sonara.tasks.blend")


@celery_app.task(name="blend.job", queue="blend")
def blend_job(job_id: str) -> str:
    """Run one durable Blend job."""
    from sonara.services.blend import jobs

    return jobs.run(uuid.UUID(job_id), worker_id=blend_job.request.hostname)


@celery_app.task(name="blend.tick", queue="blend")
def blend_tick(entity_id: str | None = None) -> dict[str, Any]:
    """Run the Blend steps that are due (each in its own transaction)."""
    from sonara.services.blend import tick

    try:
        done = tick.run()
    except Exception as exc:
        with session_scope() as db:
            scheduling.record_result(db, "blend.tick", None, error=f"{type(exc).__name__}: {exc}")
        raise
    failed = [name for name, count in done.items() if count < 0]
    with session_scope() as db:
        scheduling.record_result(
            db, "blend.tick", None, error=f"These steps failed: {', '.join(failed)}" if failed else None
        )
    return done


@celery_app.task(name="blend.arrivals", queue="blend")
def blend_arrivals() -> int:
    """Look for music the Blends were waiting for, after an import. ``blend.tick`` looks again, so a lost one is only
    late."""
    from sonara.services.blend import acquire, config, jobs

    jobs.load_modules()
    with session_scope() as db:
        if not config.enabled(db):
            return 0
        return acquire.resolve_arrivals(db, imported=True)
