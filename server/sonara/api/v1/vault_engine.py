"""Sonara Vault (Phase 40) backups and recovery points — owner: the engine builder (decisions §7).

``vault.manage``: ``POST /vault/backups`` (run a policy now or a one-off point: 202 with the job),
``GET /vault/backups`` (jobs of kind ``backup``, paged), ``GET /vault/backups/{id}`` (the job and its point),
``POST /vault/backups/preview``, ``POST /vault/recovery-points/{id}/pin`` and ``/unpin``,
``PATCH /vault/recovery-points/{id}`` (the note).

``vault.restore`` (managers see more): ``GET /vault/recovery-points`` (paged; filters policy, destination (managers),
kind, status, verification, created between ``since`` and ``until``), ``GET /vault/recovery-points/{id}`` and
``GET /vault/recovery-points/{id}/manifest`` (sanitised: no object names, stored-object hashes, key ids or paths).
Without ``vault.manage`` a point shows its coverage and status but nothing about its destinations.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import Query
from sqlalchemy import select, tuple_

from sonara.api.deps import DB
from sonara.api.vault_common import (
    DEFAULT,
    Cursor,
    Limit,
    VaultManager,
    VaultRestorer,
    accepted,
    is_manager,
    job_out,
    next_time_cursor,
    obj,
    time_cursor,
    vault_router,
)
from sonara.core.errors import BadRequest, NotFound
from sonara.models import VaultJob, VaultPolicy
from sonara.schemas.vault import VaultJobAccepted, VaultJobPage
from sonara.schemas.vault_engine import (
    VaultBackupCreate,
    VaultBackupOut,
    VaultBackupPreviewIn,
    VaultPointNote,
    VaultPointOut,
    VaultPointPage,
)
from sonara.services import audit
from sonara.services.vault import engine, engine_points, registry

router = vault_router()


# --- backups --------------------------------------------------------------------------------------------------------


@router.post("/backups", status_code=202)
def vault_backup_create(body: VaultBackupCreate, db: DB, admin: VaultManager) -> VaultJobAccepted:
    """Back up now. With ``policy_id`` the policy's run (its active run when one is going); else a one-off point."""
    if body.policy_id is not None:
        policy = db.get(VaultPolicy, body.policy_id)
        if policy is None:
            raise NotFound("Backup policy not found.")
        kind = body.kind or policy.backup_type
        categories = body.categories or list(policy.categories or [])
        destinations = body.destination_ids or list(policy.destination_ids or [])
    else:
        kind = body.kind or "metadata"
        categories = body.categories or list(registry.CATEGORIES)
        destinations = body.destination_ids or []
    job = engine.create_point(db, policy_id=body.policy_id, kind=kind, categories=categories,
                              destination_ids=destinations, origin="manual", actor_id=admin.id,
                              note=body.note)  # fmt: skip
    audit.record(db, "vault.backup.create", actor=admin, target_type="vault_job", target_id=job.id,
                 details={"policy_id": str(body.policy_id) if body.policy_id else None, "kind": kind,
                          "categories": job.params.get("categories")})  # fmt: skip
    return accepted(job)


@router.get("/backups")
def vault_backups(db: DB, _: VaultManager, status: str | None = Query(default=None, max_length=16),
                  policy_id: uuid.UUID | None = None, limit: Limit = DEFAULT, cursor: Cursor = None) -> VaultJobPage:  # fmt: skip
    """Backup jobs, newest first."""
    if status is not None and status not in registry.JOB_STATUSES:
        raise BadRequest("Unknown job status.", details={"statuses": list(registry.JOB_STATUSES)})
    query = select(VaultJob).where(VaultJob.kind == "backup")
    if status is not None:
        query = query.where(VaultJob.status == status)
    if policy_id is not None:
        query = query.where(VaultJob.policy_id == policy_id)
    after = time_cursor(cursor)
    if after is not None:
        query = query.where(tuple_(VaultJob.created_at, VaultJob.id) < tuple_(*after))
    rows = list(db.scalars(query.order_by(VaultJob.created_at.desc(), VaultJob.id.desc()).limit(limit)))
    return VaultJobPage(items=[job_out(r) for r in rows], next_cursor=next_time_cursor(rows, limit))


@router.post("/backups/preview")
def vault_backup_preview(body: VaultBackupPreviewIn, db: DB, _: VaultManager) -> dict[str, Any]:
    """What a backup would hold and move (estimates): categories, sizes, new bytes per destination after dedupe,
    transfer time, monthly cost, warnings."""
    return obj(engine_points.preview(db, policy_id=body.policy_id, kind=body.kind, categories=body.categories,
                                     destination_ids=body.destination_ids))  # fmt: skip


@router.get("/backups/{job_id}")
def vault_backup(job_id: uuid.UUID, db: DB, _: VaultManager) -> VaultBackupOut:
    job = db.get(VaultJob, job_id)
    if job is None or job.kind != "backup":
        raise NotFound("Backup not found.")
    detail = engine_points.backup_detail(db, job)
    point = detail["point"]
    return VaultBackupOut(job=job_out(job), point=VaultPointOut.model_validate(point) if point else None)


# --- recovery points ------------------------------------------------------------------------------------------------


@router.get("/recovery-points")
def vault_points(
    db: DB,
    user: VaultRestorer,
    policy_id: uuid.UUID | None = None,
    destination_id: uuid.UUID | None = None,
    kind: str | None = Query(default=None, max_length=16),
    status: str | None = Query(default=None, max_length=16),
    verification: str | None = Query(default=None, max_length=24),
    since: datetime | None = None,
    until: datetime | None = None,
    limit: Limit = DEFAULT,
    cursor: Cursor = None,
) -> VaultPointPage:
    """Recovery points, newest first (deleted ones only with ``status=deleted``)."""
    rows = engine_points.list_points(db, manager=is_manager(user), policy_id=policy_id,
                                     destination_id=destination_id, kind=kind, status=status,
                                     verification=verification, since=since, until=until, limit=limit,
                                     after=time_cursor(cursor))  # fmt: skip
    items = [VaultPointOut.model_validate(r) for r in rows]
    return VaultPointPage(items=items, next_cursor=next_time_cursor(items, limit))


@router.get("/recovery-points/{point_id}")
def vault_point(point_id: uuid.UUID, db: DB, user: VaultRestorer) -> VaultPointOut:
    point = engine_points.get_point(db, point_id)
    return VaultPointOut.model_validate(engine_points.point_out(db, point, manager=is_manager(user)))


@router.get("/recovery-points/{point_id}/manifest")
def vault_point_manifest(point_id: uuid.UUID, db: DB, user: VaultRestorer,
                         destination_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    point = engine_points.get_point(db, point_id)
    return obj(engine_points.manifest(db, point, manager=is_manager(user), destination_id=destination_id))


def _pin(db: DB, admin: VaultManager, point_id: uuid.UUID, pinned: bool) -> VaultPointOut:
    point = engine_points.set_pinned(db, engine_points.get_point(db, point_id), pinned)
    audit.record(db, "vault.point.pin" if pinned else "vault.point.unpin", actor=admin,
                 target_type="vault_point", target_id=point.id)  # fmt: skip
    return VaultPointOut.model_validate(engine_points.point_out(db, point, manager=True))


@router.post("/recovery-points/{point_id}/pin")
def vault_point_pin(point_id: uuid.UUID, db: DB, admin: VaultManager) -> VaultPointOut:
    """Keep the point whatever its policy's retention says."""
    return _pin(db, admin, point_id, True)


@router.post("/recovery-points/{point_id}/unpin")
def vault_point_unpin(point_id: uuid.UUID, db: DB, admin: VaultManager) -> VaultPointOut:
    return _pin(db, admin, point_id, False)


@router.patch("/recovery-points/{point_id}")
def vault_point_note(point_id: uuid.UUID, body: VaultPointNote, db: DB, admin: VaultManager) -> VaultPointOut:
    """Change the point's note (shown in lists; the stored manifest keeps the note it was created with)."""
    point = engine_points.set_note(db, engine_points.get_point(db, point_id), body.note)
    audit.record(db, "vault.point.note", actor=admin, target_type="vault_point", target_id=point.id)
    return VaultPointOut.model_validate(engine_points.point_out(db, point, manager=True))
