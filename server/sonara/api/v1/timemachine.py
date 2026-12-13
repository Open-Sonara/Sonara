"""Sonara Time Machine (Phase 41), foundation routes: preferences, the overview, coverage, periods and their
statistics, the timeline, jobs and rebuilding the rollups. ``library.stream``; one's own data only. The other areas
have their own routers (``timemachine_mixes``, ``timemachine_rediscovery``, ``timemachine_eras``,
``timemachine_personal``, ``timemachine_vault``, ``timemachine_automation``).
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any, Literal

from fastapi import Query
from sqlalchemy import select, tuple_

from sonara.api import timemachine_common as tc
from sonara.api.deps import DB
from sonara.api.timemachine_common import (
    DEFAULT,
    Cursor,
    Limit,
    PeriodSpec,
    TMSettingsUser,
    TMUser,
    accepted,
    job_out,
    next_time_cursor,
    obj,
    scope,
    time_cursor,
    timemachine_router,
    visible_job,
)
from sonara.core.errors import BadRequest, ValidationFailed
from sonara.models import TimeMachineJob
from sonara.schemas.timemachine import (
    TimeMachineJobAccepted,
    TimeMachineJobOut,
    TimeMachineJobPage,
    TimeMachinePreferencesIn,
)
from sonara.services import audit
from sonara.services.timemachine import (
    aggregates,
    coverage,
    jobs,
    overview,
    periods,
    preferences,
    registry,
    stats,
)
from sonara.services.timemachine.history import month_end

router = timemachine_router()


# --- preferences ----------------------------------------------------------------------------------------------------


@router.get("/preferences")
def timemachine_preferences(db: DB, user: TMSettingsUser) -> dict[str, Any]:
    """Your Time Machine preferences (defaults when you haven't chosen). Answers while Time Machine is off."""
    return preferences.get(db, user).model_dump(mode="json")


@router.put("/preferences")
def timemachine_preferences_update(
    body: TimeMachinePreferencesIn, db: DB, user: TMSettingsUser
) -> dict[str, Any]:
    """Change some of your Time Machine preferences (fields left out keep their value)."""
    return preferences.update(db, user, body.model_dump(exclude_unset=True)).model_dump(mode="json")


# --- overview, coverage, periods ------------------------------------------------------------------------------------


@router.get("/overview")
def timemachine_overview(db: DB, user: TMUser) -> dict[str, Any]:
    """Your Time Machine overview: the registered blocks with something to show (never placeholders)."""
    return obj(overview.build(db, user, scope(db, user)))


@router.get("/coverage")
def timemachine_coverage(db: DB, user: TMUser) -> dict[str, Any]:
    """How much of your listening Sonara knows: sources and their spans, counts, imported totals without dates,
    gaps, pauses and warnings."""
    return obj(coverage.summary(db, scope(db, user)))


@router.get("/periods")
def timemachine_periods(db: DB, user: TMUser) -> dict[str, Any]:
    """Years and months with activity, your first and last known listen, source spans, presets and the lists other
    areas add (listening eras, life chapters)."""
    return obj(periods.available(db, scope(db, user)))


@router.get("/periods/resolve")
def timemachine_periods_resolve(db: DB, user: TMUser, period: PeriodSpec) -> dict[str, Any]:
    """Resolve one or more period specs (comma list, at most 6) to their days, labels and coverage."""
    sc = scope(db, user)
    return obj({"items": [{**p.out(), "coverage": coverage.for_period(db, sc, p)}
                          for p in tc.period_list(db, sc, period)]})  # fmt: skip


@router.get("/periods/statistics")
def timemachine_period_statistics(db: DB, user: TMUser, period: PeriodSpec,
                                  top: int = Query(default=10, ge=1, le=100)) -> dict[str, Any]:  # fmt: skip
    """Statistics of one period: totals, top recordings, artists, albums and genres, first known listens, the
    busiest day and coverage."""
    sc = scope(db, user)
    return obj(stats.period_statistics(db, user, sc, tc.period(db, sc, period), top=top))


@router.get("/timeline")
def timemachine_timeline(
    db: DB,
    user: TMUser,
    zoom: Literal["year", "month", "day"] = "year",
    start: date | None = None,
    end: date | None = None,
    markers: str | None = Query(default=None, max_length=400, description="Comma list of marker sources"),
) -> dict[str, Any]:
    """Buckets (months for ``year``, days for ``month``, hours for ``day``) with plays, listening time and a bucket
    state, plus markers. Defaults: the current year, month or day."""
    sc = scope(db, user)
    today = sc.today
    if start is None:
        start = {"year": today.replace(month=1, day=1), "month": today.replace(day=1), "day": today}[zoom]
    if end is None:
        if zoom == "year":
            end = start.replace(month=12, day=31)
        elif zoom == "month":
            end = month_end(start)
        else:
            end = start
    only = {m.strip() for m in markers.split(",") if m.strip()} if markers else None
    return obj(stats.timeline(db, user, sc, zoom, start, end, markers=only))


# --- jobs -----------------------------------------------------------------------------------------------------------


@router.get("/jobs")
def timemachine_jobs(db: DB, user: TMUser, kind: str | None = Query(default=None, max_length=16),
                     status: str | None = Query(default=None, max_length=16), active: bool = False,
                     limit: Limit = DEFAULT, cursor: Cursor = None) -> TimeMachineJobPage:  # fmt: skip
    """Your Time Machine jobs, newest first."""
    if kind is not None and kind not in registry.JOB_KINDS:
        raise BadRequest("Unknown job kind.", details={"kinds": list(registry.JOB_KINDS)})
    if status is not None and status not in registry.JOB_STATUSES:
        raise BadRequest("Unknown job status.", details={"statuses": list(registry.JOB_STATUSES)})
    query = select(TimeMachineJob).where(TimeMachineJob.user_id == user.id)
    if kind is not None:
        query = query.where(TimeMachineJob.kind == kind)
    if status is not None:
        query = query.where(TimeMachineJob.status == status)
    if active:
        query = query.where(TimeMachineJob.status.in_(registry.ACTIVE_JOB_STATUSES))
    after = time_cursor(cursor)
    if after is not None:
        query = query.where(tuple_(TimeMachineJob.created_at, TimeMachineJob.id) < tuple_(*after))
    rows = list(
        db.scalars(query.order_by(TimeMachineJob.created_at.desc(), TimeMachineJob.id.desc()).limit(limit))
    )
    return TimeMachineJobPage(items=[job_out(r) for r in rows], next_cursor=next_time_cursor(rows, limit))


@router.get("/jobs/{job_id}")
def timemachine_job(job_id: uuid.UUID, db: DB, user: TMUser) -> TimeMachineJobOut:
    return job_out(visible_job(db, user, job_id))


@router.post("/jobs/{job_id}/cancel")
def timemachine_job_cancel(job_id: uuid.UUID, db: DB, user: TMUser) -> TimeMachineJobOut:
    """Cancel at once when the job isn't running, else at its next checkpoint (``cancel_requested``)."""
    job = jobs.cancel(db, visible_job(db, user, job_id))
    audit.record(db, "timemachine.job.cancel", actor=user, target_type="timemachine_job", target_id=job.id,
                 details={"kind": job.kind, "status": job.status})  # fmt: skip
    return job_out(job)


@router.post("/rebuild", status_code=202)
def timemachine_rebuild(db: DB, user: TMUser) -> TimeMachineJobAccepted:
    """Rebuild your Time Machine rollups from your listening history (reads stay correct meanwhile: they use the
    raw events until each month is rebuilt)."""
    job = aggregates.request_full_rebuild(db, user.id, actor_id=user.id)
    if job is None:
        raise ValidationFailed({"timemachine": ["Time Machine is turned off."]})
    return accepted(job)
