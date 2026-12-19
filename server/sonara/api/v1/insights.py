"""Sonara Insights (Phase 43), foundation routes: where somebody stands, how numbers are calculated, what can be asked,
questions and their answers, comparing two periods, the recordings behind a row, jobs, preferences and saved filters. The
other areas have their own routers: ``insights_listening``, ``insights_taste``, ``insights_library``,
``insights_infrastructure``, ``insights_dashboards``, ``insights_reports``, ``insights_exports``, ``insights_sharing``,
``insights_public``, ``insights_automation`` and ``insights_data``. Who may call: ``api/insights_common.py``.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import Query, Response

from sonara.api.deps import DB
from sonara.api.insights_common import (
    Asking,
    InsightsPerson,
    InsightsUser,
    accepted,
    insights_router,
    job_out,
    obj,
    refuse_demo,
    visible_job,
)
from sonara.schemas.common import Storable
from sonara.schemas.insights import (
    InsightsFilterIn,
    InsightsFilterList,
    InsightsFilterOut,
    InsightsFilterUpdate,
    InsightsJobAccepted,
    InsightsJobList,
    InsightsJobOut,
    InsightsPreferencesIn,
    InsightsResult,
)
from sonara.services.insights import center, compare, jobs, methodology, query, saved_filters
from sonara.services.insights.query import CompareRequest, InsightsQuery, ItemsRequest
from sonara.services.insights.query import job as query_job

router = insights_router()


# --- the center -----------------------------------------------------------------------------------------------------


@router.get("/status")
def insights_status(ctx: Asking) -> dict[str, Any]:
    """What the pages open with: your first and last known play, your time zone, week and period, whether plays are
    recorded, and how far your history is counted."""
    return obj(center.status(ctx))


@router.get("/methodology")
def insights_methodology(db: DB, user: InsightsUser) -> dict[str, Any]:
    """How every number is calculated, in words, with this server's and your own values, and what they were before."""
    return obj(methodology.out(db, user))


@router.get("/datasets")
def insights_datasets(ctx: Asking) -> dict[str, Any]:
    """What can be asked: the datasets you may use with their metrics, dimensions and filter fields, the periods, the
    ways to draw an answer, the sections of a comparison and the limits."""
    return obj(center.vocabulary(ctx))


# --- asking -------------------------------------------------------------------------------------------------------------


@router.post(
    "/query",
    response_model=InsightsResult,
    response_model_exclude_unset=True,
    responses={202: {"model": InsightsJobAccepted, "description": "Counted in the background"}},
)
def insights_query(
    body: InsightsQuery, ctx: Asking, response: Response, background: Annotated[bool, Query()] = False
) -> Any:
    """Ask a question. 422 ``query_too_heavy`` when counting takes too long: with ``background=true`` a job counts for up
    to two minutes (202) and ``GET /insights/jobs/{id}/result`` gives the answer. Changes nothing."""
    if not background:
        return query.answer(ctx, body)
    center.refuse_key(ctx)
    if ctx.before_counting is not None:
        ctx.before_counting()
    job, _ = query_job.submit(ctx.db, ctx.user, body)
    return _accepted(accepted(job))


def _accepted(body: InsightsJobAccepted) -> Response:
    return Response(body.model_dump_json(), status_code=202, media_type="application/json")


@router.post("/items")
def insights_items(body: ItemsRequest, ctx: Asking) -> dict[str, Any]:
    """The recordings behind a filter (a row's ``drill``), a page at a time. ``track_id`` null: it isn't in your library
    (any more)."""
    return obj(query.items(ctx, body))


@router.post("/compare")
def insights_compare(body: CompareRequest, ctx: Asking) -> dict[str, Any]:
    """Two periods side by side, a section per subject. A period that isn't over is compared with the same part of the
    other. A section that takes too long or fails says so, the others are there."""
    return obj(compare.page(ctx, body))


# --- jobs ---------------------------------------------------------------------------------------------------------------


@router.get("/jobs")
def insights_jobs(
    db: DB,
    user: InsightsUser,
    kind: Annotated[list[Storable] | None, Query(max_length=10)] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> InsightsJobList:
    """Your latest jobs, newest first (and those about the server that you may see)."""
    return InsightsJobList(items=[job_out(j) for j in jobs.listing(db, user, kinds=kind, limit=limit)])


@router.get("/jobs/{job_id}")
def insights_job(job_id: uuid.UUID, db: DB, user: InsightsUser) -> InsightsJobOut:
    return job_out(visible_job(db, user, job_id))


@router.post("/jobs/{job_id}/cancel")
def insights_job_cancel(job_id: uuid.UUID, db: DB, user: InsightsUser) -> InsightsJobOut:
    """Stop a job: at once when it hasn't started, else at its next step."""
    return job_out(jobs.cancel(db, visible_job(db, user, job_id)))


@router.get("/jobs/{job_id}/result", response_model=InsightsResult, response_model_exclude_unset=True)
def insights_job_result(job_id: uuid.UUID, db: DB, user: InsightsUser) -> Any:
    """The answer a job counted (kept for a few days). 409 while it isn't there, or when what your account may see has
    changed since."""
    return query_job.result(db, user, job_id)


# --- preferences --------------------------------------------------------------------------------------------------------


@router.get("/preferences")
def insights_preferences(db: DB, user: InsightsPerson) -> dict[str, Any]:
    """Your Insights preferences; also while Insights is off."""
    return center.preferences_out(db, user)


@router.put("/preferences")
def insights_preferences_update(body: InsightsPreferencesIn, db: DB, user: InsightsPerson) -> dict[str, Any]:
    """Change some of them. Turning Insights off hides its pages; plays are still recorded."""
    center.update_preferences(db, user, body.model_dump(exclude_unset=True))
    return center.preferences_out(db, user)


# --- saved filters ------------------------------------------------------------------------------------------------------


def _filter_out(ctx: query.Context, row: Any) -> InsightsFilterOut:
    return InsightsFilterOut.model_validate(saved_filters.out(ctx, [row])[0])


@router.get("/filters")
def insights_filters(
    ctx: Asking, dataset: Annotated[Storable | None, Query(max_length=64)] = None
) -> InsightsFilterList:
    """The filters you saved, by name."""
    rows = saved_filters.out(ctx, saved_filters.listing(ctx.db, ctx.user, dataset))
    return InsightsFilterList(items=[InsightsFilterOut.model_validate(r) for r in rows])


@router.post("/filters", status_code=201)
def insights_filter_create(body: InsightsFilterIn, ctx: Asking) -> InsightsFilterOut:
    """Save a filter to use again."""
    refuse_demo(ctx.user)
    return _filter_out(
        ctx, saved_filters.create(ctx, name=body.name, dataset=body.dataset, tree=body.filters)
    )


@router.get("/filters/{filter_id}")
def insights_filter(filter_id: uuid.UUID, ctx: Asking) -> InsightsFilterOut:
    return _filter_out(ctx, saved_filters.get(ctx.db, ctx.user, filter_id))


@router.patch("/filters/{filter_id}")
def insights_filter_update(
    filter_id: uuid.UUID, body: InsightsFilterUpdate, ctx: Asking
) -> InsightsFilterOut:
    """Rename it or replace its conditions."""
    refuse_demo(ctx.user)
    return _filter_out(ctx, saved_filters.update(ctx, filter_id, name=body.name, tree=body.filters))


@router.delete("/filters/{filter_id}", status_code=204)
def insights_filter_delete(filter_id: uuid.UUID, ctx: Asking) -> Response:
    refuse_demo(ctx.user)
    saved_filters.delete(ctx.db, ctx.user, filter_id)
    return Response(status_code=204)
