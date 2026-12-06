"""Sonara Migration (Phase 38, builder MC): reviewing what a migration imported for automation, monitoring and
Quality. "Review imported monitoring" (``GET``/``POST /migration/jobs/{id}/monitoring``: what would start, the catalog
requests it would cost and the caps, then resume it staggered) and "Request quality analysis" of the imported media
(``POST /migration/jobs/{id}/quality-analysis``, bounded batches through Quality's queue). Every route needs
``migration.use``; someone else's job answers 404 unless you hold ``migration.manage``.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from fastapi import status
from pydantic import Field

from sonara.api.deps import DB
from sonara.api.migrate_common import Migrator, migration_router, obj
from sonara.schemas.common import Schema
from sonara.services.migrate import engine, monitoring, quality

router = migration_router()

ActivationKind = Literal["artists", "releases", "targets", "subscriptions", "collections"]


class MigrationMonitoringActivateIn(Schema):
    """``POST /migration/jobs/{id}/monitoring``: resume the imported monitoring of these kinds (all by default),
    staggered over the refresh interval. Automatic acquisition stays off."""

    kinds: list[ActivationKind] | None = Field(default=None, max_length=5)


class MigrationQualityAnalysisIn(Schema):
    """``POST /migration/jobs/{id}/quality-analysis``: files per Quality analysis job (at most 1,000)."""

    batch: int = Field(default=500, ge=1, le=quality.MAX_BATCH)


@router.get("/jobs/{job_id}/monitoring")
def migration_job_monitoring(job_id: uuid.UUID, db: DB, user: Migrator) -> dict[str, Any]:
    """What the job's imported monitoring would start: kinds and counts, expected catalog requests per day and week
    against the budget, the spread of first checks, each person's caps, and the acquisition effects (none)."""
    return obj(monitoring.activation_preview(db, engine.get_job(db, user, job_id), user))


@router.post("/jobs/{job_id}/monitoring")
def migration_job_monitoring_activate(
    job_id: uuid.UUID, body: MigrationMonitoringActivateIn, db: DB, user: Migrator
) -> dict[str, Any]:
    """Resume the imported monitoring, staggered (MX47); call again while ``remaining`` is above zero."""
    selection: dict[str, Any] = {"kinds": list(body.kinds)} if body.kinds else {}
    return obj(monitoring.activate(db, engine.get_job(db, user, job_id), user, selection))


@router.post("/jobs/{job_id}/quality-analysis", status_code=status.HTTP_202_ACCEPTED)
def migration_job_quality_analysis(
    job_id: uuid.UUID, body: MigrationQualityAnalysisIn, db: DB, user: Migrator
) -> dict[str, Any]:
    """Queue Quality analysis of the job's imported media (needs ``quality.use``; 503 ``ffmpeg_missing`` without
    FFmpeg). ``requested``: files queued by this call (asking again continues after them)."""
    job = engine.get_job(db, user, job_id)
    requested = quality.request_analysis(db, job, user, batch=body.batch)
    return obj({"job_id": job.id, "requested": requested,
                "analysis": (job.intent or {}).get("quality_analysis") or {}})  # fmt: skip
