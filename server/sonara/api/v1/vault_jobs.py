"""Sonara Vault (Phase 40) jobs, foundation-owned: list, read, cancel, pause and resume durable Vault jobs (backups,
verification, restores, restore tests, retention, garbage collection, protection…). ``vault.use``; without
``vault.manage`` a person only sees and controls the jobs they started (others answer 404). Every control is audited.
"""

from __future__ import annotations

import uuid

from fastapi import Query
from sqlalchemy import select, tuple_

from sonara.api.deps import DB
from sonara.api.vault_common import (
    DEFAULT,
    Cursor,
    Limit,
    VaultUser,
    is_manager,
    job_out,
    next_time_cursor,
    time_cursor,
    vault_router,
    visible_job,
)
from sonara.core.errors import BadRequest
from sonara.models import VaultJob
from sonara.schemas.vault import VaultJobOut, VaultJobPage
from sonara.services import audit
from sonara.services.vault import jobs, registry

router = vault_router()


@router.get("/jobs")
def vault_jobs(db: DB, user: VaultUser, kind: str | None = Query(default=None, max_length=16),
               status: str | None = Query(default=None, max_length=16), active: bool = False,
               policy_id: uuid.UUID | None = None, point_id: uuid.UUID | None = None, limit: Limit = DEFAULT,
               cursor: Cursor = None) -> VaultJobPage:  # fmt: skip
    """Jobs, newest first: everyone's with ``vault.manage``, else one's own."""
    if kind is not None and kind not in registry.JOB_KINDS:
        raise BadRequest("Unknown job kind.", details={"kinds": list(registry.JOB_KINDS)})
    if status is not None and status not in registry.JOB_STATUSES:
        raise BadRequest("Unknown job status.", details={"statuses": list(registry.JOB_STATUSES)})
    query = select(VaultJob)
    if not is_manager(user):
        query = query.where(VaultJob.created_by_id == user.id)
    if kind is not None:
        query = query.where(VaultJob.kind == kind)
    if status is not None:
        query = query.where(VaultJob.status == status)
    if active:
        query = query.where(VaultJob.status.in_(registry.JOB_ACTIVE))
    if policy_id is not None:
        query = query.where(VaultJob.policy_id == policy_id)
    if point_id is not None:
        query = query.where(VaultJob.point_id == point_id)
    after = time_cursor(cursor)
    if after is not None:
        query = query.where(tuple_(VaultJob.created_at, VaultJob.id) < tuple_(*after))
    rows = list(db.scalars(query.order_by(VaultJob.created_at.desc(), VaultJob.id.desc()).limit(limit)))
    return VaultJobPage(items=[job_out(r) for r in rows], next_cursor=next_time_cursor(rows, limit))


@router.get("/jobs/{job_id}")
def vault_job(job_id: uuid.UUID, db: DB, user: VaultUser) -> VaultJobOut:
    return job_out(visible_job(db, user, job_id))


def _control(db: DB, user: VaultUser, job_id: uuid.UUID, action: str) -> VaultJobOut:
    job = visible_job(db, user, job_id)
    job = {"cancel": jobs.cancel, "pause": jobs.pause, "resume": jobs.resume}[action](db, job)
    audit.record(db, f"vault.job.{action}", actor=user, target_type="vault_job", target_id=job.id,
                 details={"kind": job.kind, "status": job.status})  # fmt: skip
    return job_out(job)


@router.post("/jobs/{job_id}/cancel")
def vault_job_cancel(job_id: uuid.UUID, db: DB, user: VaultUser) -> VaultJobOut:
    """Cancel at once when the job isn't running, else at its next checkpoint (``cancel_requested``)."""
    return _control(db, user, job_id, "cancel")


@router.post("/jobs/{job_id}/pause")
def vault_job_pause(job_id: uuid.UUID, db: DB, user: VaultUser) -> VaultJobOut:
    """Pause at once when queued or waiting, else at its next checkpoint; its progress is kept."""
    return _control(db, user, job_id, "pause")


@router.post("/jobs/{job_id}/resume")
def vault_job_resume(job_id: uuid.UUID, db: DB, user: VaultUser) -> VaultJobOut:
    """Queue a paused job again (it continues from its progress)."""
    return _control(db, user, job_id, "resume")
