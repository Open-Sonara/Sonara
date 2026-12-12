"""Sonara Vault reports (Phase 40, spec §55.36): ``backup_summary``, ``protection``, ``restore_test`` and ``usage``,
built only from what Sonara recorded (jobs, recovery points, verifications, operations, alerts, restore tests, usage
records) for a period, stored in ``vault_reports``. Costs are the estimates Sonara recorded and say so. A weekly backup
summary is made by maintenance (setting ``vault.weekly_report``); Flow's "Generate a report" step calls
:func:`generate` too. Reports name no paths, keys, credentials or object names.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import BigInteger, case, func, select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    VaultAlert,
    VaultDestination,
    VaultJob,
    VaultOperation,
    VaultPointCopy,
    VaultProtectedAsset,
    VaultRecoveryPoint,
    VaultRecycleBin,
    VaultReport,
    VaultRestore,
    VaultRestoreTest,
    VaultUsageRecord,
    VaultVerification,
)
from sonara.models.vault import REPORT_KINDS
from sonara.services.vault import registry

KINDS = REPORT_KINDS
LABELS = {
    "backup_summary": "Backup summary",
    "protection": "Protection",
    "restore_test": "Restore tests",
    "usage": "Storage usage",
}
DEFAULT_DAYS = 7
MAX_DAYS = 366
WEEKLY_EVERY = timedelta(days=7)

__all__ = ["KINDS", "LABELS", "generate", "weekly"]


def _counts(db: Session, query: Any) -> dict[str, int]:
    return {str(k): int(n) for k, n in db.execute(query).all() if k is not None}


def _iso(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _period(start: datetime | None, end: datetime | None) -> tuple[datetime, datetime]:
    end = end or utcnow()
    start = start or end - timedelta(days=DEFAULT_DAYS)
    if start >= end:
        raise ValidationFailed({"period_start": ["the period must start before it ends"]})
    if end - start > timedelta(days=MAX_DAYS):
        raise ValidationFailed({"period_start": [f"a report covers at most {MAX_DAYS} days"]})
    return start, end


def _backup_summary(db: Session, start: datetime, end: datetime) -> dict[str, Any]:
    in_period = (VaultJob.created_at >= start) & (VaultJob.created_at < end)
    backups = _counts(db, select(VaultJob.status, func.count()).where(VaultJob.kind == "backup", in_period)
                      .group_by(VaultJob.status))  # fmt: skip
    points_in = (VaultRecoveryPoint.created_at >= start) & (VaultRecoveryPoint.created_at < end)
    points = _counts(db, select(VaultRecoveryPoint.status, func.count()).where(points_in)
                     .group_by(VaultRecoveryPoint.status))  # fmt: skip
    by_kind = _counts(db, select(VaultRecoveryPoint.kind, func.count()).where(points_in,
                                                                             VaultRecoveryPoint.status == "complete")
                      .group_by(VaultRecoveryPoint.kind))  # fmt: skip
    new_bytes, new_objects = db.execute(
        select(func.coalesce(func.sum(VaultPointCopy.bytes_new), 0), func.coalesce(func.sum(VaultPointCopy.objects_new), 0))
        .join(VaultRecoveryPoint, VaultRecoveryPoint.id == VaultPointCopy.point_id).where(points_in)
    ).one()  # fmt: skip
    verifications = _counts(db, select(VaultVerification.status, func.count())
                            .where(VaultVerification.started_at >= start, VaultVerification.started_at < end)
                            .group_by(VaultVerification.status))  # fmt: skip
    last_ok = db.scalar(select(func.max(VaultRecoveryPoint.completed_at)).where(VaultRecoveryPoint.status == "complete",
                                                                               VaultRecoveryPoint.kind != "operation"))  # fmt: skip
    last_verified = db.scalar(select(func.max(VaultRecoveryPoint.verified_at)))
    alerts = _counts(db, select(VaultAlert.severity, func.count()).where(VaultAlert.resolved_at.is_(None))
                     .group_by(VaultAlert.severity))  # fmt: skip
    opened = _counts(db, select(VaultAlert.kind, func.count()).where(VaultAlert.opened_at >= start,
                                                                     VaultAlert.opened_at < end)
                     .group_by(VaultAlert.kind))  # fmt: skip
    destinations = [{"id": str(d.id), "name": d.name, "health": d.health, "enabled": d.enabled}
                    for d in db.scalars(select(VaultDestination).order_by(VaultDestination.name))]  # fmt: skip
    return {
        "backups": {"by_status": backups, "completed": backups.get("completed", 0),
                    "failed": backups.get("failed", 0)},
        "points": {"by_status": points, "complete_by_kind": by_kind, "bytes_new": int(new_bytes),
                   "objects_new": int(new_objects)},
        "verifications": {"by_status": verifications},
        "last_successful_backup_at": _iso(last_ok),
        "last_verified_at": _iso(last_verified),
        "open_alerts": alerts,
        "alerts_opened": opened,
        "destinations": destinations,
    }  # fmt: skip


def _protection(db: Session, start: datetime, end: datetime) -> dict[str, Any]:
    in_period = (VaultOperation.created_at >= start) & (VaultOperation.created_at < end)
    statuses = _counts(db, select(VaultOperation.status, func.count()).where(in_period)
                       .group_by(VaultOperation.status))  # fmt: skip
    kinds = [
        {"kind": kind, "label": registry.OPERATIONS[kind].label if kind in registry.OPERATIONS else kind,
         "total": int(total), "blocked": int(blocked), "overridden": int(overridden)}
        for kind, total, blocked, overridden in db.execute(
            select(VaultOperation.kind, func.count(),
                   func.sum(case((VaultOperation.status == "blocked", 1), else_=0)),
                   func.sum(case((VaultOperation.override.is_not(None), 1), else_=0)))
            .where(in_period).group_by(VaultOperation.kind).order_by(func.count().desc())
        ).all()
    ]  # fmt: skip
    how = VaultOperation.affected["protection"].astext.label("how")
    protection = _counts(db, select(how, func.count()).where(in_period).group_by(how))
    present = int(
        db.scalar(select(func.count()).select_from(AudioFile).where(AudioFile.status == "present")) or 0
    )
    protected = int(db.scalar(select(func.count(func.distinct(VaultProtectedAsset.asset_id)))
                              .where(VaultProtectedAsset.asset_type == "audio")) or 0)  # fmt: skip
    bin_entries = int(db.scalar(select(func.count()).select_from(VaultRecycleBin)
                                .where(VaultRecycleBin.state == "trashed")) or 0)  # fmt: skip
    return {
        "operations": {"by_status": statuses, "by_kind": kinds, "protection": protection,
                       "blocked": statuses.get("blocked", 0), "overridden": sum(k["overridden"] for k in kinds)},
        "audio": {"present": present, "protected": min(protected, present),
                  "unprotected": max(present - protected, 0)},
        "recoverable_deleted_items": bin_entries,
        "operation_points": int(db.scalar(select(func.count()).select_from(VaultRecoveryPoint).where(
            VaultRecoveryPoint.kind == "operation", VaultRecoveryPoint.status == "complete")) or 0),
    }  # fmt: skip


def _restore_test(db: Session, start: datetime, end: datetime) -> dict[str, Any]:
    in_period = (VaultRestoreTest.created_at >= start) & (VaultRestoreTest.created_at < end)
    statuses = _counts(db, select(VaultRestoreTest.status, func.count()).where(in_period)
                       .group_by(VaultRestoreTest.status))  # fmt: skip
    scopes = _counts(db, select(VaultRestoreTest.scope, func.count()).where(in_period)
                     .group_by(VaultRestoreTest.scope))  # fmt: skip
    duration, sampled, ok = db.execute(
        select(func.avg(VaultRestoreTest.duration_s), func.coalesce(func.sum(VaultRestoreTest.media_sampled), 0),
               func.coalesce(func.sum(VaultRestoreTest.media_ok), 0)).where(in_period)
    ).one()  # fmt: skip
    last_passed = db.scalar(
        select(func.max(VaultRestoreTest.finished_at)).where(VaultRestoreTest.status == "passed")
    )
    restores = _counts(db, select(VaultRestore.state, func.count()).where(VaultRestore.created_at >= start,
                                                                          VaultRestore.created_at < end)
                       .group_by(VaultRestore.state))  # fmt: skip
    return {
        "tests": {"by_status": statuses, "by_scope": scopes, "passed": statuses.get("passed", 0),
                  "failed": statuses.get("failed", 0),
                  "average_duration_s": round(float(duration), 1) if duration is not None else None,
                  "media_sampled": int(sampled), "media_ok": int(ok)},
        "last_passed_at": _iso(last_passed),
        "restores": {"by_state": restores},
    }  # fmt: skip


def _usage(db: Session, start: datetime, end: datetime) -> dict[str, Any]:
    months = (VaultUsageRecord.month >= start.date().replace(day=1)) & (VaultUsageRecord.month <= end.date())
    rows = db.execute(
        select(VaultDestination.id, VaultDestination.name, VaultDestination.stored_bytes, VaultDestination.object_count,
               func.coalesce(func.sum(VaultUsageRecord.bytes_uploaded), 0),
               func.coalesce(func.sum(VaultUsageRecord.bytes_downloaded), 0),
               func.coalesce(func.sum(VaultUsageRecord.requests), 0))
        .outerjoin(VaultUsageRecord, (VaultUsageRecord.destination_id == VaultDestination.id) & months)
        .group_by(VaultDestination.id).order_by(VaultDestination.name)
    ).all()  # fmt: skip
    costs: dict[str, dict[str, float]] = {}
    for destination_id, currency, cost in db.execute(
        select(VaultUsageRecord.destination_id, VaultUsageRecord.currency, func.sum(VaultUsageRecord.estimated_cost))
        .where(months, VaultUsageRecord.estimated_cost.is_not(None))
        .group_by(VaultUsageRecord.destination_id, VaultUsageRecord.currency)
    ).all():  # fmt: skip
        costs.setdefault(str(destination_id), {})[currency or "?"] = float(cost or 0)
    logical = int(db.scalar(select(func.coalesce(func.sum(VaultPointCopy.bytes_new), 0))) or 0)
    referenced = int(db.scalar(select(func.coalesce(func.sum(VaultRecoveryPoint.counts["bytes_total"].astext
                                                              .cast(BigInteger)), 0))
                               .where(VaultRecoveryPoint.status == "complete")) or 0)  # fmt: skip
    return {
        "destinations": [{"id": str(d), "name": n, "stored_bytes": int(s or 0), "objects": int(o or 0),
                          "bytes_uploaded": int(u), "bytes_downloaded": int(dl), "requests": int(r),
                          "estimated_cost": costs.get(str(d), {})} for d, n, s, o, u, dl, r in rows],
        "stored_bytes": sum(int(r[2] or 0) for r in rows),
        "deduplication": {"bytes_referenced": referenced, "bytes_written": logical,
                          "bytes_saved": max(referenced - logical, 0)},
        "costs_are_estimates": True,
    }  # fmt: skip


_BUILDERS = {"backup_summary": _backup_summary, "protection": _protection, "restore_test": _restore_test,
             "usage": _usage}  # fmt: skip


def generate(db: Session, kind: str, *, period_start: datetime | None = None, period_end: datetime | None = None,
             actor_id: uuid.UUID | None = None, origin: str = "manual") -> VaultReport:  # fmt: skip
    """Build a report of ``kind`` for the period (default: the last 7 days) and store it."""
    if kind not in _BUILDERS:
        raise ValidationFailed({"kind": [f"one of {', '.join(_BUILDERS)}"]})
    if origin not in ("manual", "schedule", "flow", "system"):
        raise ValueError(f"unknown report origin {origin!r}")
    start, end = _period(period_start, period_end)
    data = {"title": LABELS[kind], "generated_at": utcnow().isoformat(), **_BUILDERS[kind](db, start, end)}
    report = VaultReport(kind=kind, period_start=start, period_end=end, data=data, created_by_id=actor_id,
                         origin=origin)  # fmt: skip
    db.add(report)
    db.flush()
    return report


def weekly(db: Session) -> dict[str, Any]:
    """Maintenance: a backup summary once a week (``vault.weekly_report``), sent to the people who manage Vault."""
    from sonara.services.vault import config, events

    if not config.settings(db).weekly_report:
        return {"skipped": "turned off"}
    last = db.scalar(select(func.max(VaultReport.created_at)).where(VaultReport.kind == "backup_summary",
                                                                     VaultReport.origin == "schedule"))  # fmt: skip
    now = utcnow()
    if last is not None and now - last < WEEKLY_EVERY - timedelta(hours=1):
        return {"skipped": "made this week"}
    report = generate(
        db, "backup_summary", period_start=now - WEEKLY_EVERY, period_end=now, origin="schedule"
    )
    backups = report.data["backups"]
    events.notify_admins(db, "Weekly backup summary",
                         f"{backups['completed']} backups completed, {backups['failed']} failed in the last 7 days.",
                         severity="info", data={"event": "vault.report", "report_id": report.id,
                                                "kind": "backup_summary"},
                         group_key="vault-weekly-report")  # fmt: skip
    return {"report_id": str(report.id)}


def _register() -> None:
    from sonara.services.vault import maintenance

    maintenance.register("reports.weekly", weekly, order=90)


_register()
