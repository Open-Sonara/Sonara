"""Asking for a taste job so that nothing gets lost: a job that is already running has read its data and would miss what
changed since, so it's told to look again before it ends.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import BlendJob
from sonara.services.blend import jobs, registry

AGAIN = "again"  # params key: something changed while the job was running


def _locked(db: Session, job_id: uuid.UUID) -> BlendJob | None:
    db.flush()
    return db.scalar(
        select(BlendJob)
        .where(BlendJob.id == job_id)
        .with_for_update()
        .execution_options(populate_existing=True)
    )


def fresh(db: Session) -> None:
    """Forget what the session remembers (it keeps rows over commits), so that the next read of who takes part and what they
    share is what the database says now."""
    db.flush()
    db.expire_all()


def ask(
    db: Session, kind: str, job_key: str, *, params: dict[str, Any] | None = None, **owner: Any
) -> BlendJob:
    """A queued job for ``job_key``: a new one, the one that is queued or waiting (woken), or the running one, which
    goes round once more. ``params`` are added to what it has; ``owner`` as in ``jobs.create_or_get``."""
    for _ in range(3):
        job, created = jobs.create_or_get(db, kind, job_key=job_key, params=params, **owner)
        if created or (job.status == "queued" and not params):
            return job
        found = _locked(db, job.id)
        if found is None or found.status not in registry.ACTIVE_JOB_STATUSES:
            continue  # it ended a moment ago
        wanted = {**(found.params or {}), **(params or {})}
        if found.status == "running":
            wanted[AGAIN] = True
        if wanted != found.params:
            found.params = wanted
            db.flush()
        if found.status == "waiting" and found.waiting_for != "retry":  # (a failed one keeps its pause)
            jobs.wake(db, found)
        return found
    return job


def asked_again(ctx: jobs.JobContext) -> bool:
    """Whether something changed since this round began. If not, the job's row stays locked until the job is done, so
    whoever asks now waits and then gets a new job. Don't call ``checkpoint`` after a False."""
    job = _locked(ctx.db, ctx.job.id)
    if job is None or not (job.params or {}).get(AGAIN):
        return False
    job.params = {k: v for k, v in job.params.items() if k != AGAIN}
    ctx.db.flush()
    return True
