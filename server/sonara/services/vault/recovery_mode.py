"""Recovery mode (owner: recovery builder, decisions §11): after a full restore the server starts with schedules,
outgoing integrations and deletions paused until an admin works through the checklist
(``config.VaultRecoveryState``).

The command-line restore (``sonara vault restore``) turns it on right after the database is back
(:func:`activate`) and writes what it did into the checklist. While it's on:

- the scheduler claims only :data:`ESSENTIAL_TASKS` (health probes and counters; Vault jobs are reconciled by the
  scheduler itself) and doesn't requeue other durable jobs (``scheduler/loop.py``);
- Sonara Flow starts no executions (``flow.engine.dispatch_pending``);
- downloads don't start (``acquisition``), so nothing missing is re-acquired;
- event webhooks and module hook deliveries wait (``hooks.deliver`` keeps them ``retrying`` with
  :data:`HELD_DELIVERY`, attempts not counted), notification webhooks and module notifications are deferred
  (``notifications._deferred``);
- Vault maintenance (retention, recycle-bin expiry, garbage collection) and scheduled backups don't run.

:func:`approve` (``vault.manage``) turns it off and releases what waited.
"""

from __future__ import annotations

import logging
import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict
from sonara.core.timeutil import utcnow
from sonara.services.settings import VaultRecoveryState
from sonara.services.vault import config

logger = logging.getLogger("sonara.vault.recovery_mode")

__all__ = [
    "ESSENTIAL_TASKS",
    "HELD_DELIVERY",
    "allows_task",
    "approve",
    "checklist",
    "is_active",
    "run_checks",
]

# Scheduled tasks claimed while recovery mode is on: health and counters only. Everything else stays due and runs
# at its next tick after approval (missed intervals are skipped, never replayed).
ESSENTIAL_TASKS = frozenset({
    "maintenance.disk_check",
    "maintenance.purge_sessions",
    "storage.health",
    "storage.usage_flush",
    "storage.enforcement",
    "modules.health",
    "metrics.flush",
})  # fmt: skip
HELD_DELIVERY = "Held: the server is in recovery mode until an administrator approves production activation."
HELD_RETRY = timedelta(minutes=5)
PLAYBACK_SAMPLE = 3
PLAYBACK_SECONDS = 10

# The order the checklist is shown in (§55.28; decisions §11).
STEPS = (
    ("database", "Database restored"),
    ("secret_key", "Secret key"),
    ("storage", "Storage remapped"),
    ("media", "Media restored"),
    ("deletions", "Permanent deletions re-applied"),
    ("credentials", "Sessions and credentials"),
    ("caches", "Caches"),
    ("checks", "Relationships and permissions validated"),
    ("playback", "Sample playback"),
    ("integrations", "Integrations to review"),
    ("automation", "Pending jobs and automation to review"),
)


def is_active(db: Session) -> bool:
    """Whether recovery mode is on (``vault_recovery`` state ``active``). Cheap: read through ``config.recovery``."""
    return bool(config.recovery(db).active)


def allows_task(task_name: str) -> bool:
    """Whether the scheduler may claim this scheduled task while recovery mode is on."""
    return task_name in ESSENTIAL_TASKS


def state(db: Session) -> VaultRecoveryState:
    return config.recovery(db)


def activate(
    db: Session, *, point_id: uuid.UUID | str | None, checklist: dict[str, Any] | None = None
) -> None:
    """Turn recovery mode on (the command-line restore, right after the database is back)."""
    config.put_recovery(db, VaultRecoveryState(
        active=True, point_id=str(point_id) if point_id else None, restored_at=utcnow().isoformat(),
        checklist=dict(checklist or {}),
    ))  # fmt: skip


def update_checklist(db: Session, step: str, value: dict[str, Any]) -> None:
    """Record one checklist step (``{status, message, …}``) in the stored state."""
    current = get_fresh(db)
    current.checklist = {**current.checklist, step: value}
    config.put_recovery(db, current)


def get_fresh(db: Session) -> VaultRecoveryState:
    config.invalidate()
    return config.recovery(db).model_copy(deep=True)


def approve(db: Session, *, actor: Any) -> VaultRecoveryState:
    """Approve production activation: recovery mode off, waiting deliveries and notifications released, schedules
    and Flow run again from their next tick. Audited."""
    from sonara.services import audit, notifications
    from sonara.worker import dispatch

    current = get_fresh(db)
    if not current.active:
        raise Conflict("The server isn't in recovery mode.", details={"reason": "not_in_recovery"})
    now = utcnow()
    current.active = False
    current.approved_by_id = str(actor.id) if actor is not None else None
    current.approved_at = now.isoformat()
    config.put_recovery(db, current)
    released = _release_deliveries(db)
    deferred = notifications.deliver_deferred(db)
    restore = _emit_restore(db, current)
    audit.record(db, "vault.recovery_mode.approve", actor=actor, target_type="vault_recovery",
                 target_id=current.point_id, details={"released_deliveries": released,
                                                     "released_notifications": deferred,
                                                     "restore_id": restore})  # fmt: skip
    # the next scheduler tick claims what waited; these two go now so deliveries and queued runs don't wait a minute
    dispatch.enqueue_after_commit(db, "hooks.retry", queue="default", entity_id=None)
    dispatch.enqueue_after_commit(db, "flow.tick", queue="flow", entity_id=None)
    logger.info("recovery mode approved", extra={"released": released, "deferred": deferred})
    return current


def _release_deliveries(db: Session) -> int:
    from sonara.models import WebhookDelivery

    result = db.execute(update(WebhookDelivery).where(WebhookDelivery.status == "retrying",
                                                      WebhookDelivery.error == HELD_DELIVERY)
                        .values(next_attempt_at=utcnow(), error=None))  # fmt: skip
    return int(getattr(result, "rowcount", 0) or 0)


def _emit_restore(db: Session, current: VaultRecoveryState) -> str | None:
    """``vault.restore_completed`` for the instance restore, now that deliveries go out."""
    from sonara.models import VaultRestore
    from sonara.services.vault import events

    query = select(VaultRestore).where(VaultRestore.kind == "instance")
    if current.point_id:
        try:
            query = query.where(VaultRestore.point_id == uuid.UUID(current.point_id))
        except ValueError:
            return None
    restore = db.scalars(query.order_by(VaultRestore.created_at.desc()).limit(1)).first()
    if restore is None or restore.state not in ("completed", "partial"):
        return None
    counts = restore.results.get("counts") if isinstance(restore.results, dict) else None
    counts = counts if isinstance(counts, dict) else {}
    events.emit(db, "vault.restore_completed", {
        "restore_id": str(restore.id), "job_id": None, "point_id": str(restore.point_id) if restore.point_id else None,
        "kind": "instance", "source": restore.source, "status": restore.state,
        "restored": int(counts.get("restored") or 0), "skipped": int(counts.get("skipped") or 0),
        "failed": int(counts.get("failed") or 0), "duration_s": restore.duration_s,
        "requested_by_id": str(restore.requested_by_id) if restore.requested_by_id else None,
    })  # fmt: skip
    return str(restore.id)


# --- the checklist ------------------------------------------------------------------------------------------------


def _step(status: str, message: str, **extra: Any) -> dict[str, Any]:
    return {"status": status, "message": message, **extra}


def checklist(db: Session) -> dict[str, Any]:
    """The Restore Center's view: the stored steps of the last instance restore plus live counts of what waits for
    review. Never holds secrets or absolute paths."""
    current = config.recovery(db)
    stored = current.checklist or {}
    live = {"caches": _caches(), "integrations": _integrations(db), "automation": _automation(db)}
    steps = []
    for key, label in STEPS:
        value = live.get(key) or stored.get(key)
        if value is None:
            value = _step("pending", _PENDING.get(key, "Not recorded."))
        steps.append({"key": key, "label": label, **value})
    return {
        "active": current.active,
        "point_id": current.point_id,
        "restored_at": current.restored_at,
        "approved_by_id": current.approved_by_id,
        "approved_at": current.approved_at,
        "steps": steps,
    }


_PENDING = {
    "database": "No instance restore was recorded.",
    "secret_key": "Not recorded.",
    "storage": "Not recorded.",
    "media": "Not recorded.",
    "deletions": "Not recorded.",
    "credentials": "Not recorded.",
    "checks": "Not run yet: run the checks.",
    "playback": "Not run yet: run the checks.",
}


def _caches() -> dict[str, Any]:
    from sonara.services.vault import registry

    labels = list(registry.REGENERABLE.values())
    return _step("info", "Never part of a backup; rebuilt as they're needed.", items=labels)


def _count(db: Session, query: Any) -> int:
    return int(db.scalar(query) or 0)


def _integrations(db: Session) -> dict[str, Any]:
    from sonara.models import Module, Notification, Webhook, WebhookDelivery, WebhookSubscription
    from sonara.models.storage import StorageLocation, StorageProvider

    counts = {
        "event_webhooks": _count(db, select(func.count()).select_from(WebhookSubscription)
                                 .where(WebhookSubscription.enabled.is_(True))),
        "notification_webhooks": _count(db, select(func.count()).select_from(Webhook).where(Webhook.enabled.is_(True))),
        "modules": _count(db, select(func.count()).select_from(Module).where(Module.status == "enabled")),
        "storage_providers": _count(db, select(func.count()).select_from(StorageProvider)),
        "storage_locations_unhealthy": _count(db, select(func.count()).select_from(StorageLocation)
                                              .where(StorageLocation.enabled.is_(True),
                                                     StorageLocation.health_status != "healthy")),
        "held_deliveries": _count(db, select(func.count()).select_from(WebhookDelivery)
                                  .where(WebhookDelivery.status.in_(("pending", "retrying")))),
        "deferred_notifications": _count(db, select(func.count()).select_from(Notification)
                                         .where(Notification.data["outbound"].astext == "deferred")),
    }  # fmt: skip
    attention = counts["storage_locations_unhealthy"] > 0
    message = (
        "Review webhooks, modules and storage connections before approving: they reach outside this server "
        "once recovery mode ends."
    )
    return _step("attention" if attention else "info", message, counts=counts)


def _automation(db: Session) -> dict[str, Any]:
    from sonara.models import FlowExecution, FlowWorkflow, ScheduledTask, VaultPolicy
    from sonara.models.acquisition import DownloadJob

    counts = {
        "flow_workflows": _count(db, select(func.count()).select_from(FlowWorkflow)
                                 .where(FlowWorkflow.enabled.is_(True), FlowWorkflow.suspended.is_(False))),
        "flow_executions_pending": _count(db, select(func.count()).select_from(FlowExecution)
                                          .where(FlowExecution.state == "pending")),
        "downloads_queued": _count(db, select(func.count()).select_from(DownloadJob)
                                   .where(DownloadJob.state == "queued")),
        "backup_policies": _count(db, select(func.count()).select_from(VaultPolicy)
                                  .where(VaultPolicy.enabled.is_(True))),
        "scheduled_tasks_waiting": _count(db, select(func.count()).select_from(ScheduledTask)
                                          .where(ScheduledTask.enabled.is_(True),
                                                 ScheduledTask.next_run_at <= utcnow(),
                                                 ScheduledTask.task_name.not_in(ESSENTIAL_TASKS))),
    }  # fmt: skip
    message = (
        "These start when recovery mode ends: Flow workflows and their queued runs, queued downloads, scheduled "
        "tasks and backups. Turn off what shouldn't run yet before approving."
    )
    return _step("info", message, counts=counts)


def run_checks(db: Session) -> dict[str, Any]:
    """Validate the restored database (relationships, permissions, schema, configuration) and decode a few local
    audio files; the results are stored in the checklist (``checks``, ``playback``)."""
    from sonara.services.vault import recovery_checks

    with db.begin_nested():
        results = recovery_checks.database_checks(db.connection(), amcheck_allowed=False)
    failed = [name for name, value in results.items() if value.get("status") == "failed"]
    checks = _step(
        "failed" if failed else "done",
        f"{len(failed)} checks failed." if failed else "The restored database passed its checks.",
        results=results,
        checked_at=utcnow().isoformat(),
    )
    playback = _playback(db)
    current = get_fresh(db)
    current.checklist = {**current.checklist, "checks": checks, "playback": playback}
    config.put_recovery(db, current)
    return {"checks": checks, "playback": playback}


def _playback(db: Session) -> dict[str, Any]:
    """Decode the first seconds of a few present files in folder libraries (§55.28 step 12)."""
    from pathlib import Path

    from sonara.core.errors import PathNotAllowed
    from sonara.core.paths import safe_join
    from sonara.models import AudioFile, LibraryRoot
    from sonara.services.vault import recovery_checks

    rows = db.execute(
        select(AudioFile.id, AudioFile.relative_path, LibraryRoot.path)
        .join(LibraryRoot, LibraryRoot.id == AudioFile.library_root_id)
        .where(AudioFile.status == "present", LibraryRoot.enabled.is_(True),
               LibraryRoot.path.not_like("storage://%"))
        .order_by(func.random()).limit(PLAYBACK_SAMPLE * 3)
    ).all()  # fmt: skip
    results: list[dict[str, Any]] = []
    for file_id, relative, root in rows:
        if len(results) >= PLAYBACK_SAMPLE:
            break
        try:
            target = safe_join(Path(root), relative)
        except PathNotAllowed:
            continue
        if not target.is_file():
            results.append(
                {"audio_file_id": str(file_id), "status": "missing", "message": "The file isn't there."}
            )
            continue
        outcome = recovery_checks.decode(target, seconds=PLAYBACK_SECONDS)
        results.append({"audio_file_id": str(file_id), **outcome})
    if not results:
        return _step("skipped", "No audio file in a folder library to play.", files=[],
                     checked_at=utcnow().isoformat())  # fmt: skip
    statuses = {item["status"] for item in results}
    if statuses == {"not_available"}:
        status, message = "not_available", "Not checked: FFmpeg isn't installed."
    elif statuses & {"failed", "missing"}:
        status, message = "attention", "Some sample files didn't play."
    else:
        status, message = "done", f"{len(results)} sample files decoded."
    return _step(status, message, files=results, checked_at=utcnow().isoformat())
