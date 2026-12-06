"""Incremental runs and one-way sync (builder MP; decisions §15, spec §54.33, 54.35): ``kind='sync'`` jobs from a plan
with its checkpoints and mappings, manual or scheduled through ``scheduled_tasks`` (task ``migrate.sync``, entity the
plan; no new scheduler).

**What a sync reads.** The engine asks the adapter for what changed since the stored checkpoint
(``changes_since``); an adapter without change detection gets a full, idempotent reconciliation (writers recognize
what they imported through mappings, so nothing is imported twice). Items the source no longer lists are marked
removed at the source when a full reconciliation finishes cleanly (``reports``), never deleted in Sonara.

**Scheduled sync** is a standing approval the plan's owner gives: at each interval :func:`run_scheduled` queues a
``sync`` job marked ``params.sync.scheduled`` and makes its preview; whenever that preview becomes ready (inline, or
later on a worker after a restart), the engine calls :func:`auto_approve`, which approves it as the plan's owner when
it holds nothing destructive and the plan is still scheduled (the plan's automation policy applies, never
``allow_all``: that needs a person at approval time). A preview with destructive steps, or one an approval check
refuses (storage, reachability…), waits for a person, who gets the usual "preview ready" notification; until then later
ticks answer ``busy``, and an unapproved preview is cancelled after a week (``engine.reconcile``). Sources made from
uploaded files have nothing new until someone uploads again, so they sync by hand only.

**A workflow's sync** (Flow's "Request a migration sync") is the same standing approval when the workflow's owner owns
the plan and the step acts as them: :func:`request` marks it ``params.sync.workflow_id`` and :func:`auto_approve`
treats it like a scheduled one (approved as the owner only when its preview holds nothing destructive). A system
workflow, or one acting for someone else's plan, gets a sync that waits for a person, as one started by hand does.
While a migration of the source is waiting or running (:func:`active_job`), neither a scheduled tick nor a workflow
starts another.

Echo prevention (MX49): Sonara bundles carry their origin installation in every source id, and the bundle adapter
skips what originally came from this server. Sonara → external destinations and two-way sync are **not built**: no
adapter has reliable loop prevention, so nothing is ever written back to a source.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, SonaraError, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    MigrationCheckpoint,
    MigrationJob,
    MigrationPlan,
    MigrationSource,
    ScheduledTask,
    User,
)
from sonara.models.migrate import JOB_ACTIVE
from sonara.services import audit
from sonara.services.migrate import plans, sources

TASK = "migrate.sync"
FIRST_RUN_DELAY = timedelta(minutes=5)


def _source(db: Session, plan: MigrationPlan) -> MigrationSource:
    source = db.get(MigrationSource, plan.source_id) if plan.source_id else None
    if source is None:
        raise Conflict("This plan's source was removed.", details={"reason": "no_source"})
    return source


def upload_only(db: Session, source: MigrationSource) -> bool:
    """A source made of uploaded files (nothing changes until someone uploads again)."""
    adapter = sources.adapter_of(db, source)
    return tuple(adapter.auth_methods) == ("upload",) or (not source.base_url and bool(source.upload_ids)
                                                          and "upload" in adapter.auth_methods)  # fmt: skip


def _checkpointed(db: Session, source: MigrationSource) -> list[str]:
    return sorted(
        set(
            db.scalars(select(MigrationCheckpoint.category).where(MigrationCheckpoint.source_id == source.id))
        )
    )


def request(db: Session, plan: MigrationPlan, by: User, *, scheduled: bool = False, preview: bool = True,
            workflow_id: uuid.UUID | None = None) -> MigrationJob:  # fmt: skip
    """Synchronize now: a ``sync`` job queued for its preview (``engine.create_job``). 409 ``job_active`` when the
    source already has a sync in progress. ``scheduled`` (the plan's schedule) and ``workflow_id`` (a workflow its
    owner set up, asking as the plan's owner) make it a standing approval (:func:`auto_approve`)."""
    from sonara.services.migrate import engine

    source = _source(db, plan)
    sources.require_credential(db, source)
    params: dict[str, Any] = {"sync": {"checkpointed": _checkpointed(db, source), "scheduled": scheduled,
                                       "requested_by": str(by.id)}}  # fmt: skip
    if workflow_id is not None:
        params["sync"]["workflow_id"] = str(workflow_id)
    return engine.create_job(db, plan, by, kind="sync", params=params, preview=preview)


def active_job(db: Session, source_id: uuid.UUID) -> MigrationJob | None:
    """The source's migration that is waiting or running (any kind), if any."""
    return db.scalar(select(MigrationJob).where(MigrationJob.source_id == source_id,
                                                MigrationJob.state.in_(JOB_ACTIVE))
                     .order_by(MigrationJob.created_at.desc()).limit(1))  # fmt: skip


def _task(db: Session, plan_id: uuid.UUID) -> ScheduledTask | None:
    return db.scalar(
        select(ScheduledTask).where(ScheduledTask.task_name == TASK, ScheduledTask.entity_id == plan_id)
    )


def schedule(db: Session, plan: MigrationPlan, by: User, sync: dict[str, Any]) -> MigrationPlan:
    """Manual or scheduled one-way sync (owner or ``migration.manage``). Scheduled sync keeps a ``scheduled_tasks``
    row; manual removes it."""
    if plan.owner_id != by.id and not by.has_permission("migration.manage"):
        raise Forbidden("Only the plan's owner or an administrator can change its synchronization.")
    wanted = plans.validate_sync(sync)
    source = _source(db, plan)
    if wanted["mode"] == "scheduled":
        if source.state == "disconnected":
            raise Conflict(
                "This source is disconnected. Connect it again first.", details={"reason": "disconnected"}
            )
        if upload_only(db, source):
            raise ValidationFailed({"mode": ["a source made from uploaded files has nothing new until you upload "
                                             "again: synchronize it by hand"]})  # fmt: skip
        sources.require_credential(db, source)
    plans.update(db, by, plan, sync=wanted)
    row = _task(db, plan.id)
    now = utcnow()
    if wanted["mode"] == "scheduled":
        interval = int(wanted["interval_hours"]) * 3600
        if row is None:
            db.add(ScheduledTask(task_name=TASK, entity_id=plan.id, interval_seconds=interval, enabled=True,
                                 next_run_at=now + min(FIRST_RUN_DELAY, timedelta(seconds=interval))))  # fmt: skip
        else:
            row.interval_seconds, row.enabled = interval, True
            row.next_run_at = min(row.next_run_at, now + timedelta(seconds=interval))
    elif row is not None:
        db.delete(row)
    audit.record(db, "migration.sync_scheduled", actor=by, target_type="migration_plan", target_id=plan.id,
                 details={"mode": wanted["mode"], "interval_hours": wanted.get("interval_hours")})  # fmt: skip
    db.flush()
    return plan


def unschedule(db: Session, plan_id: uuid.UUID) -> None:
    row = _task(db, plan_id)
    if row is not None:
        db.delete(row)
        db.flush()


def standing(job: MigrationJob) -> bool:
    """A sync under the plan owner's standing approval: a scheduled run, or one a workflow its owner set up asked for
    as that owner (:func:`request`)."""
    params = (job.params or {}).get("sync") or {}
    return job.kind == "sync" and bool(params.get("scheduled") or params.get("workflow_id"))


def auto_approve(db: Session, job: MigrationJob) -> str:
    """A standing sync's approval (the engine calls it when the preview is ready): approve it as the plan's owner
    when nothing in it is destructive, the owner may still migrate and the standing instruction still holds (a
    scheduled run: the plan is still scheduled; a workflow's: it asked as the plan's owner). Returns ``started``,
    ``waiting_for_approval`` (a person decides) or ``skipped`` (not a standing sync waiting for approval)."""
    from sonara.services.migrate import engine

    if not standing(job) or job.state != "ready" or job.approved_at is not None:
        return "skipped"
    params = (job.params or {}).get("sync") or {}
    plan = db.get(MigrationPlan, job.plan_id) if job.plan_id else None
    owner = db.get(User, plan.owner_id) if plan is not None else None
    if (plan is None or plan.state == "archived" or owner is None or not owner.is_active
            or not owner.has_permission("migration.use")):  # fmt: skip
        return "waiting_for_approval"
    if params.get("scheduled") and (plan.sync or {}).get("mode") != "scheduled":
        return "waiting_for_approval"  # the schedule was withdrawn since
    if not params.get("scheduled") and params.get("requested_by") != str(plan.owner_id):
        return "waiting_for_approval"  # a workflow acting for someone other than the plan's owner
    if (job.preview or {}).get("destructive"):
        return "waiting_for_approval"
    try:
        with db.begin_nested():
            engine.approve(db, job, owner, preview_fingerprint=job.preview_fingerprint)
    except SonaraError:  # a check refused it (storage, reachability…): a person decides
        db.refresh(job)
        return "waiting_for_approval"
    return "started"


def run_scheduled(db: Session, plan_id: uuid.UUID) -> str:
    """``migrate.sync`` (the scheduler, once per interval): preview a sync of the plan; the engine approves it as its
    owner when nothing in it is destructive (:func:`auto_approve`). Returns what happened: ``started``,
    ``waiting_for_approval``, ``busy``, ``failed`` or ``skipped``."""
    from sonara.services.migrate import engine

    plan = db.get(MigrationPlan, plan_id)
    if plan is None or plan.state == "archived" or (plan.sync or {}).get("mode") != "scheduled":
        unschedule(db, plan_id)
        return "skipped"
    source = db.get(MigrationSource, plan.source_id) if plan.source_id else None
    owner = db.get(User, plan.owner_id)
    if source is None or owner is None or not owner.is_active or not owner.has_permission("migration.use"):
        return "skipped"
    if source.state == "disconnected" or upload_only(db, source) or sources.credential_missing(db, source):
        return "skipped"
    if active_job(db, source.id) is not None:
        return "busy"
    job = request(db, plan, owner, scheduled=True, preview=False)
    job_id = job.id
    db.commit()
    engine.run(job_id, worker_id="scheduled-sync")  # the preview; auto_approve runs when it's ready
    db.expire_all()
    done = db.get(MigrationJob, job_id)
    if done is None or done.state in ("failed", "cancelled"):
        return "failed"
    if done.approved_at is not None:
        return "started"
    return "waiting_for_approval"


__all__ = [
    "TASK",
    "active_job",
    "auto_approve",
    "request",
    "run_scheduled",
    "schedule",
    "standing",
    "unschedule",
    "upload_only",
]
