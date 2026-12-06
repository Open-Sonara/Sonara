"""Sonara Migration in Sonara Flow (builder MC; decisions §16, spec §54.46): the ``migration`` entity's values (a job,
as a workflow's conditions and ``{{trigger.migration.<key>}}`` see it) and the lookups the Migration actions share.

The entity (``migration_job_id`` in every ``migration.*`` event): id, kind, state, step (the job's step: validate,
discover, preview, apply, media, verify or finalize), waiting_for, adapter (the source type: subsonic, plex,
spotify_export …), source_id, source_name, plan_id, mode (the plan's simple or advanced mode), media_mode (zero_copy,
read_only, copy, move, metadata_only, reference_only or cloud), approved, automation_policy, counters (records,
imported, matched, merged, skipped, rejected, failed, duplicates_prevented), review_items (open review items: what a
person still has to decide), match_rate (the share of handled records that were imported or matched without
needing a person, 0-100; None before anything was handled), rollback_available, followup_pending (a finished import
whose follow-up automation nobody reviewed), created_at, started_at, finished_at, and lazily storage_permits (MA's
space and quota check for the job right now: True, False, or None when the server can't tell).

Only the job's owner, people with ``migration.manage`` and system workflows see a job (others get nothing, like a
job that doesn't exist).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import (
    MigrationJob,
    MigrationJobStage,
    MigrationPlan,
    MigrationReviewItem,
    MigrationSource,
    User,
)
from sonara.models.migrate import JOB_FINISHED, REVIEW_OPEN

COUNTERS = ("imported", "matched", "merged", "skipped", "rejected", "failed", "duplicates_prevented")
HANDLED = ("imported", "matched", "merged", "review", "failed", "rejected")


def visible(user: User | None, job: MigrationJob) -> bool:
    """System workflows see every job; people their own, or every job with ``migration.manage``."""
    return user is None or job.owner_id == user.id or user.has_permission("migration.manage")


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


def _totals(db: Session, job: MigrationJob) -> dict[str, int]:
    out = dict.fromkeys(("discovered", *COUNTERS, "review"), 0)
    for counters in db.scalars(select(MigrationJobStage.counters).where(MigrationJobStage.job_id == job.id)):
        for key in out:
            value = (counters or {}).get(key)
            if isinstance(value, int | float) and not isinstance(value, bool):
                out[key] += int(value)
    return out


def rollback_available(db: Session, job: MigrationJob) -> bool:
    """A finished import or sync that journaled something not rolled back yet."""
    from sonara.services.migrate import journal

    if job.kind not in ("import", "sync") or job.state not in JOB_FINISHED or job.state == "rolled_back":
        return False
    return journal.has_entries(db, job.id)


def storage_permits(db: Session, job: MigrationJob) -> bool | None:
    """MA's approval-time space and quota check for the job (True: nothing in the way), None when not known."""
    from sonara.services.migrate import estimates
    from sonara.services.migrate.base import NotSupported

    owner = db.get(User, job.owner_id) if job.owner_id else None
    if owner is None:
        return None
    try:
        return not estimates.check_space(db, job, owner)
    except NotSupported:
        return None


def job_values(db: Session, job: MigrationJob) -> dict[str, Any]:
    """The ``migration`` entity (see the module docstring)."""
    from sonara.services.flow.entities import LazyDict

    source = db.get(MigrationSource, job.source_id) if job.source_id else None
    plan = db.get(MigrationPlan, job.plan_id) if job.plan_id else None
    totals = _totals(db, job)
    open_items = int(db.scalar(select(func.count()).select_from(MigrationReviewItem).where(
        MigrationReviewItem.job_id == job.id, MigrationReviewItem.state.in_(REVIEW_OPEN))) or 0)  # fmt: skip
    handled = sum(totals[k] for k in HANDLED)
    good = totals["imported"] + totals["matched"] + totals["merged"]
    values: dict[str, Any] = {
        "id": str(job.id), "kind": job.kind, "state": job.state, "step": job.step, "waiting_for": job.waiting_for,
        "adapter": (job.params or {}).get("adapter") or (source.adapter if source is not None else None),
        "source_id": str(job.source_id) if job.source_id else None,
        "source_name": source.name if source is not None else None,
        "plan_id": str(job.plan_id) if job.plan_id else None,
        "mode": plan.mode if plan is not None else None,
        "media_mode": plan.media_mode if plan is not None else None,
        "approved": job.approved_at is not None,
        "automation_policy": (job.automation_policy or {}).get("mode"),
        "records": totals["discovered"], **{k: totals[k] for k in COUNTERS},
        "review_items": open_items,
        "match_rate": round(100.0 * good / handled, 1) if handled else None,
        "rollback_available": rollback_available(db, job),
        "followup_pending": bool(job.kind in ("import", "sync") and job.approved_at is not None
                                 and job.state in JOB_FINISHED and job.followup_reviewed_at is None),
        "created_at": _iso(job.created_at), "started_at": _iso(job.started_at),
        "finished_at": _iso(job.finished_at),
    }  # fmt: skip
    return LazyDict(values, {"storage_permits": lambda: storage_permits(db, job)})


def job_for(db: Session, user: User | None, job_id: uuid.UUID | None) -> MigrationJob | None:
    """A job the viewer may see (None otherwise)."""
    job = db.get(MigrationJob, job_id) if job_id is not None else None
    return job if job is not None and visible(user, job) else None


def latest_plan(db: Session, user: User, source_id: uuid.UUID) -> MigrationPlan | None:
    """The person's (or, for ``migration.manage``, anyone's) most recently changed plan of a source that isn't
    archived."""
    query = select(MigrationPlan).where(
        MigrationPlan.source_id == source_id, MigrationPlan.state != "archived"
    )
    if not user.has_permission("migration.manage"):
        query = query.where(MigrationPlan.owner_id == user.id)
    return db.scalar(query.order_by(MigrationPlan.updated_at.desc()).limit(1))


__all__ = ["job_for", "job_values", "latest_plan", "rollback_available", "storage_permits", "visible"]
