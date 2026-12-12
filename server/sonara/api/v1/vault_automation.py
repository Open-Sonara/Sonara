"""Sonara Vault (Phase 40) protected operations, protection rules, reports and notifications — owner: the automation
builder (decisions §10, §14).

* ``GET /vault/operations`` and ``GET /vault/operations/{id}``: protected operations, newest first. Everyone's with
  ``vault.restore`` or ``vault.manage``; else one's own (others answer 404).
* ``GET /vault/operations/{id}/rollback`` (preview) and ``POST`` (``vault.restore``, ``confirm``): put the rows and
  files back. ``POST /vault/operations/{id}/override`` (``vault.manage``, a reason): a blocked operation sent again
  within 30 minutes proceeds without its protection. Both audited.
* ``GET/PUT /vault/protection`` (``vault.manage``): the requirement per operation kind.
* ``POST /vault/reports``, ``GET /vault/reports``, ``GET /vault/reports/{id}`` (``vault.manage``).
* ``GET/PUT /vault/notifications`` (``vault.use``): one's digest frequency and severity threshold.
* ``GET /vault/choices/{type}`` (``vault.manage``): the lists Flow's policy, destination and recovery point pickers
  show.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from fastapi import Query
from sqlalchemy import select, tuple_

from sonara.api.deps import DB
from sonara.api.vault_common import (
    DEFAULT,
    Cursor,
    Limit,
    VaultManager,
    VaultRestorer,
    VaultUser,
    is_manager,
    job_out,
    next_time_cursor,
    time_cursor,
    vault_router,
)
from sonara.core.errors import BadRequest, NotFound
from sonara.models import (
    User,
    VaultDestination,
    VaultJob,
    VaultOperation,
    VaultPolicy,
    VaultRecoveryPoint,
    VaultReport,
)
from sonara.schemas.vault_automation import (
    VaultChoice,
    VaultChoices,
    VaultNotificationsIn,
    VaultNotificationsOut,
    VaultOperationOut,
    VaultOperationPage,
    VaultOverrideIn,
    VaultProtectionIn,
    VaultProtectionOut,
    VaultReportBrief,
    VaultReportIn,
    VaultReportOut,
    VaultReportPage,
    VaultRequirementOut,
    VaultRollbackIn,
    VaultRollbackOut,
    VaultRollbackPreview,
)
from sonara.services.vault import config, notify, protection, registry, reports

router = vault_router()

_HIDDEN = ("fingerprint", "stamps")  # internal: how a repeated request is recognized


def _sees_all(user: User) -> bool:
    return is_manager(user) or "vault.restore" in user.permission_codes


def _job_of(db: DB, op: VaultOperation) -> VaultJob | None:
    return db.scalar(select(VaultJob).where(VaultJob.operation_id == op.id)
                     .order_by(VaultJob.created_at.desc()).limit(1))  # fmt: skip


def _operation(db: DB, op: VaultOperation) -> VaultOperationOut:
    job = _job_of(db, op)
    pending = op.status == "protecting" and job is not None and job.status in registry.JOB_ACTIVE
    label = registry.OPERATIONS[op.kind].label if op.kind in registry.OPERATIONS else op.kind
    return VaultOperationOut(
        id=op.id, kind=op.kind, label=label, status=op.status, requirement=op.requirement,
        origin=op.origin, actor_id=op.actor_id, summary=op.summary,
        affected={k: v for k, v in (op.affected or {}).items() if k not in _HIDDEN}, point_id=op.point_id,
        snapshot_ids=list(op.snapshot_ids or []), protected_files=len(op.protected_objects or {}),
        override=op.override, error=op.error, pending=pending, job_id=job.id if job is not None else None,
        created_at=op.created_at, finished_at=op.finished_at,
    )  # fmt: skip


def _visible(db: DB, user: User, operation_id: uuid.UUID) -> VaultOperation:
    op = db.get(VaultOperation, operation_id)
    if op is None or (not _sees_all(user) and op.actor_id != user.id):
        raise NotFound("Operation not found.")
    return op


@router.get("/operations")
def vault_operations(db: DB, user: VaultUser, kind: str | None = Query(default=None, max_length=48),
                     status: str | None = Query(default=None, max_length=16),
                     origin: str | None = Query(default=None, max_length=16), actor_id: uuid.UUID | None = None,
                     since: datetime | None = None, limit: Limit = DEFAULT,
                     cursor: Cursor = None) -> VaultOperationPage:  # fmt: skip
    """Protected operations, newest first: everyone's with ``vault.restore`` or ``vault.manage``, else one's own."""
    if kind is not None and kind not in registry.OPERATIONS:
        raise BadRequest("Unknown operation kind.", details={"kinds": list(registry.OPERATIONS)})
    if status is not None and status not in registry.OPERATION_STATUSES:
        raise BadRequest("Unknown operation status.", details={"statuses": list(registry.OPERATION_STATUSES)})
    if origin is not None and origin not in registry.OPERATION_ORIGINS:
        raise BadRequest("Unknown origin.", details={"origins": list(registry.OPERATION_ORIGINS)})
    query = select(VaultOperation)
    if not _sees_all(user):
        query = query.where(VaultOperation.actor_id == user.id)
    elif actor_id is not None:
        query = query.where(VaultOperation.actor_id == actor_id)
    if kind is not None:
        query = query.where(VaultOperation.kind == kind)
    if status is not None:
        query = query.where(VaultOperation.status == status)
    if origin is not None:
        query = query.where(VaultOperation.origin == origin)
    if since is not None:
        query = query.where(VaultOperation.created_at >= since)
    after = time_cursor(cursor)
    if after is not None:
        query = query.where(tuple_(VaultOperation.created_at, VaultOperation.id) < tuple_(*after))
    rows = list(
        db.scalars(query.order_by(VaultOperation.created_at.desc(), VaultOperation.id.desc()).limit(limit))
    )
    return VaultOperationPage(
        items=[_operation(db, r) for r in rows], next_cursor=next_time_cursor(rows, limit)
    )


@router.get("/operations/{operation_id}")
def vault_operation(operation_id: uuid.UUID, db: DB, user: VaultUser) -> VaultOperationOut:
    return _operation(db, _visible(db, user, operation_id))


@router.post("/operations/{operation_id}/override")
def vault_operation_override(operation_id: uuid.UUID, body: VaultOverrideIn, db: DB,
                             user: VaultManager) -> VaultOperationOut:  # fmt: skip
    """Let a blocked operation proceed without its required protection when it is sent again within 30 minutes
    (audited; rows are still captured)."""
    op = _visible(db, user, operation_id)
    return _operation(db, protection.grant_override(db, op, actor=user, reason=body.reason))


@router.get("/operations/{operation_id}/rollback")
def vault_operation_rollback_preview(
    operation_id: uuid.UUID, db: DB, user: VaultRestorer
) -> VaultRollbackPreview:
    """What a rollback would put back (nothing is changed)."""
    op = _visible(db, user, operation_id)
    return VaultRollbackPreview.model_validate(protection.rollback_preview(db, op))


@router.post("/operations/{operation_id}/rollback")
def vault_operation_rollback(operation_id: uuid.UUID, body: VaultRollbackIn, db: DB,
                             user: VaultRestorer) -> VaultRollbackOut:  # fmt: skip
    """Put the operation's rows back (rows that exist again are kept) and its files (a file now in their place keeps
    it; the copy gets a numbered name). Large file sets run as a ``rollback`` job."""
    if not body.confirm:
        raise BadRequest("Review the rollback preview, then confirm.", details={"confirm": ["must be true"]})
    op = _visible(db, user, operation_id)
    result = protection.rollback(db, op, actor=user)
    job = result.get("job")
    return VaultRollbackOut(rows=result["rows"], files=result.get("files"),
                            job=job_out(job) if job is not None else None, operation=_operation(db, op))  # fmt: skip


# --- protection rules ---------------------------------------------------------------------------------------------


def _protection(db: DB, items: list[dict[str, Any]]) -> VaultProtectionOut:
    settings = config.settings(db)
    destination = settings.operation_destination_id
    return VaultProtectionOut(
        items=[VaultRequirementOut.model_validate(i) for i in items],
        operation_destination_id=uuid.UUID(destination) if destination else None,
        operation_points_days=settings.operation_points_days,
        operation_point_max_age_min=settings.operation_point_max_age_min,
    )


@router.get("/protection")
def vault_protection(db: DB, user: VaultManager) -> VaultProtectionOut:
    """Every protected operation kind: its default, the setting, policies that require it, and what is in force."""
    return _protection(db, protection.requirements(db))


@router.put("/protection")
def vault_protection_update(body: VaultProtectionIn, db: DB, user: VaultManager) -> VaultProtectionOut:
    """Change requirements (null: back to the default). Audited."""
    return _protection(db, protection.set_requirements(db, dict(body.requirements), actor=user))


# --- reports ------------------------------------------------------------------------------------------------------


def _report(row: VaultReport) -> VaultReportOut:
    return VaultReportOut(id=row.id, kind=row.kind, label=reports.LABELS.get(row.kind, row.kind),
                          period_start=row.period_start, period_end=row.period_end, data=row.data or {},
                          created_by_id=row.created_by_id, origin=row.origin, created_at=row.created_at)  # fmt: skip


@router.post("/reports", status_code=201)
def vault_report_create(body: VaultReportIn, db: DB, user: VaultManager) -> VaultReportOut:
    """Make a report from what the tables say now (default period: the last 7 days; at most a year)."""
    return _report(reports.generate(db, body.kind, period_start=body.period_start, period_end=body.period_end,
                                    actor_id=user.id, origin="manual"))  # fmt: skip


@router.get("/reports")
def vault_reports(db: DB, user: VaultManager, kind: str | None = Query(default=None, max_length=24),
                  limit: Limit = DEFAULT, cursor: Cursor = None) -> VaultReportPage:  # fmt: skip
    if kind is not None and kind not in reports.KINDS:
        raise BadRequest("Unknown report kind.", details={"kinds": list(reports.KINDS)})
    query = select(VaultReport)
    if kind is not None:
        query = query.where(VaultReport.kind == kind)
    after = time_cursor(cursor)
    if after is not None:
        query = query.where(tuple_(VaultReport.created_at, VaultReport.id) < tuple_(*after))
    rows = list(db.scalars(query.order_by(VaultReport.created_at.desc(), VaultReport.id.desc()).limit(limit)))
    items = [VaultReportBrief(id=r.id, kind=r.kind, label=reports.LABELS.get(r.kind, r.kind),
                              period_start=r.period_start, period_end=r.period_end, origin=r.origin,
                              created_at=r.created_at) for r in rows]  # fmt: skip
    return VaultReportPage(items=items, next_cursor=next_time_cursor(rows, limit))


@router.get("/reports/{report_id}")
def vault_report(report_id: uuid.UUID, db: DB, user: VaultManager) -> VaultReportOut:
    row = db.get(VaultReport, report_id)
    if row is None:
        raise NotFound("Report not found.")
    return _report(row)


# --- notifications ------------------------------------------------------------------------------------------------


@router.get("/notifications")
def vault_notifications(db: DB, user: VaultUser) -> VaultNotificationsOut:
    return VaultNotificationsOut.model_validate(notify.settings_for(db, user))


@router.put("/notifications")
def vault_notifications_update(body: VaultNotificationsIn, db: DB, user: VaultUser) -> VaultNotificationsOut:
    """``frequency`` (instant, daily, weekly) and ``min_severity`` (info, warning, critical); null: the server's
    default. Only keys given change."""
    return VaultNotificationsOut.model_validate(
        notify.update_settings(db, user, body.model_dump(exclude_unset=True))
    )


# --- Flow picker lists --------------------------------------------------------------------------------------------

CHOICES_MAX = 200


@router.get("/choices/{choice_type}")
def vault_choices(choice_type: Literal["policy", "destination", "recovery_point"], db: DB,
                  user: VaultManager) -> VaultChoices:  # fmt: skip
    """What Flow's Vault pickers list: policies, destinations, or the newest complete recovery points."""
    items: list[VaultChoice] = []
    if choice_type == "policy":
        for p in db.scalars(select(VaultPolicy).order_by(VaultPolicy.name).limit(CHOICES_MAX)):
            items.append(VaultChoice(id=p.id, name=p.name, hint=None if p.enabled else "off"))
    elif choice_type == "destination":
        for d in db.scalars(select(VaultDestination).order_by(VaultDestination.name).limit(CHOICES_MAX)):
            items.append(VaultChoice(id=d.id, name=d.name, hint=d.kind if d.enabled else f"{d.kind} · off"))
    else:
        names: dict[uuid.UUID, str] = {
            row[0]: row[1] for row in db.execute(select(VaultPolicy.id, VaultPolicy.name))
        }
        points = db.scalars(select(VaultRecoveryPoint).where(VaultRecoveryPoint.status == "complete")
                            .order_by(VaultRecoveryPoint.created_at.desc()).limit(CHOICES_MAX))  # fmt: skip
        for pt in points:
            when = pt.created_at.strftime("%Y-%m-%d %H:%M UTC")
            source = names.get(pt.policy_id) if pt.policy_id else None
            hint = ", ".join(x for x in (pt.kind, "pinned" if pt.pinned else "") if x)
            items.append(VaultChoice(id=pt.id, name=f"{source or 'Recovery point'} of {when}", hint=hint))
    return VaultChoices(items=items)
