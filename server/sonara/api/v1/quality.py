"""Sonara Quality (Phase 36): durable quality jobs (foundation, implemented) and the Quality center's overview,
history, exports and comparison (QX). Other areas have their own routers: ``quality_analysis`` (QA),
``quality_profiles`` (QP), ``quality_upgrades`` (QU), ``quality_lifecycle`` (QL), ``quality_streaming`` (QS) and
``quality_automation`` (QC).

Thin: ``services.quality`` decides who may do what. Everything needs ``quality.use``; changes to shared assets need
``quality.manage``. Parts that aren't built yet answer ``501 not_supported``.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import StreamingResponse

from sonara.api.deps import DB, require
from sonara.core.pagination import MAX_LIMIT, decode_cursor, encode_cursor
from sonara.core.timeutil import utcnow
from sonara.models import QualityJob, User
from sonara.schemas.quality import QualityJobAccepted, QualityJobOut, QualityJobPage
from sonara.schemas.quality_experience import CompareOut, HistoryPage, OverviewOut
from sonara.services.library import browse
from sonara.services.quality import compare, exports, jobs, overview

router = APIRouter(tags=["quality"])
QualityUser = Annotated[User, Depends(require("quality.use"))]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]


def job_out(job: QualityJob) -> QualityJobOut:
    return QualityJobOut.model_validate(job)


def accepted(job: QualityJob) -> QualityJobAccepted:
    """The 202 answer of a route that started (or found) a job."""
    return QualityJobAccepted(job=job_out(job))


def keyset(cursor: str | None) -> tuple[datetime, uuid.UUID] | None:
    """A ``(created_at, id)`` keyset from an opaque cursor (every Quality list pages this way)."""
    if not cursor:
        return None
    created, ident = decode_cursor(cursor, 2)
    try:
        return datetime.fromisoformat(str(created)), uuid.UUID(str(ident))
    except ValueError as exc:
        from sonara.core.errors import BadRequest

        raise BadRequest("Invalid cursor.") from exc


def next_cursor(rows: list[Any], limit: int, *, field: str = "created_at") -> str | None:
    """The cursor after a full page of rows with ``id`` and ``field`` (None on the last page)."""
    if len(rows) < limit or not rows:
        return None
    last = rows[-1]
    return encode_cursor([getattr(last, field).isoformat(), str(last.id)])


# --- jobs (foundation) ------------------------------------------------------------------------------------------


@router.get("/quality/jobs")
def quality_jobs(db: DB, user: QualityUser, kind: str | None = Query(default=None, max_length=24),
                 state: str | None = Query(default=None, max_length=16), track_id: uuid.UUID | None = None,
                 active: bool = False, limit: Limit = 50, cursor: str | None = None) -> QualityJobPage:  # fmt: skip
    """Jobs you started (every job with ``quality.manage``), newest first."""
    rows = jobs.list_jobs(db, user, kind=kind, state=state, track_id=track_id, active_only=active,
                          before=keyset(cursor), limit=limit)  # fmt: skip
    return QualityJobPage(items=[job_out(j) for j in rows], next_cursor=next_cursor(rows, limit))


@router.get("/quality/jobs/{job_id}")
def quality_job(job_id: uuid.UUID, db: DB, user: QualityUser) -> QualityJobOut:
    return job_out(jobs.get(db, user, job_id))


@router.post("/quality/jobs/{job_id}/cancel")
def quality_job_cancel(job_id: uuid.UUID, db: DB, user: QualityUser) -> QualityJobOut:
    return job_out(jobs.cancel(db, user, jobs.get(db, user, job_id)))


@router.post("/quality/jobs/{job_id}/pause")
def quality_job_pause(job_id: uuid.UUID, db: DB, user: QualityUser) -> QualityJobOut:
    return job_out(jobs.pause(db, user, jobs.get(db, user, job_id)))


@router.post("/quality/jobs/{job_id}/resume")
def quality_job_resume(job_id: uuid.UUID, db: DB, user: QualityUser) -> QualityJobOut:
    return job_out(jobs.resume(db, user, jobs.get(db, user, job_id)))


@router.post("/quality/jobs/{job_id}/confirm", status_code=202)
def quality_job_confirm(job_id: uuid.UUID, db: DB, user: QualityUser) -> QualityJobAccepted:
    """Confirm a ready preview (backup cleanup, storage optimization): the kind's owner starts the work."""
    return accepted(jobs.confirm(db, user, jobs.get(db, user, job_id)))


# --- overview, history, exports, comparison (QX) ------------------------------------------------------------------


@router.get("/quality/overview")
def quality_overview(db: DB, user: QualityUser, library_root_id: uuid.UUID | None = None,
                     artist_id: uuid.UUID | None = None, album_id: uuid.UUID | None = None,
                     collection_id: uuid.UUID | None = None, codec: str | None = Query(default=None, max_length=32),
                     tier_kind: str | None = Query(default=None, max_length=12),
                     location_id: uuid.UUID | None = None) -> OverviewOut:  # fmt: skip
    """QX: the eleven metrics (``overview.METRICS``), each ``{available, value}``; filters as ``overview.FILTERS``.
    A metric whose part of Quality isn't built says so (``available`` false) instead of showing zero."""
    filters = {"library_root_id": library_root_id, "artist_id": artist_id, "album_id": album_id,
               "collection_id": collection_id, "codec": codec, "tier_kind": tier_kind, "location_id": location_id}  # fmt: skip
    return OverviewOut.model_validate(
        overview.metrics(db, user, filters={k: v for k, v in filters.items() if v is not None})
    )


def _history_filters(track_id: uuid.UUID | None, action: list[str] | None, actor_id: uuid.UUID | None,
                     outcome: str | None, verified: bool | None, since: datetime | None,
                     until: datetime | None) -> dict[str, Any]:  # fmt: skip
    values = {"track_id": track_id, "action": action, "actor_id": actor_id, "outcome": outcome, "verified": verified,
              "since": since, "until": until}  # fmt: skip
    return {k: v for k, v in values.items() if v is not None and v != []}


Actions = Annotated[list[str] | None, Query(max_length=40)]


@router.get("/quality/history")
def quality_history(db: DB, user: QualityUser, track_id: uuid.UUID | None = None, action: Actions = None,
                    actor_id: uuid.UUID | None = None, outcome: str | None = Query(default=None, max_length=16),
                    verified: bool | None = None, since: datetime | None = None, until: datetime | None = None,
                    limit: Limit = 50, cursor: str | None = None) -> HistoryPage:  # fmt: skip
    """QX: quality history (``quality_history``), newest first, ``{items, next_cursor}``. ``action`` may repeat."""
    filters = _history_filters(track_id, action, actor_id, outcome, verified, since, until)
    rows = exports.history_page(db, user, filters=filters, before=keyset(cursor), limit=limit)
    return HistoryPage.model_validate(
        {"items": exports.serialize(db, user, rows), "next_cursor": next_cursor(rows, limit)}
    )


@router.get("/quality/history/export")
def quality_history_export(db: DB, user: QualityUser, format: Literal["csv", "json"] = "csv",
                           track_id: uuid.UUID | None = None, action: Actions = None,
                           actor_id: uuid.UUID | None = None, outcome: str | None = Query(default=None, max_length=16),
                           verified: bool | None = None, since: datetime | None = None,
                           until: datetime | None = None) -> StreamingResponse:  # fmt: skip
    """QX: the filtered history as a streamed CSV or JSON download (no paths, no signed URLs). Filters are checked
    before anything is sent; the body is read with its own session after this request's has closed."""
    filters = exports.clean_filters(db, user, _history_filters(track_id, action, actor_id, outcome, verified, since,
                                                               until))  # fmt: skip
    media = "application/json; charset=utf-8" if format == "json" else "text/csv; charset=utf-8"
    stamp = utcnow().strftime("%Y%m%d")
    return StreamingResponse(exports.stream(user.id, format=format, filters=filters), media_type=media, headers={
        "Content-Disposition": f'attachment; filename="sonara-quality-history-{stamp}.{format}"',
        "Cache-Control": "no-store"})  # fmt: skip


@router.get("/tracks/{track_id}/quality/history")
def track_quality_history(track_id: uuid.UUID, db: DB, user: QualityUser, limit: Limit = 50,
                          cursor: str | None = None) -> HistoryPage:  # fmt: skip
    """QX: one recording's quality history, newest first (404 for a recording you can't see)."""
    browse.get_track(db, track_id)
    rows = exports.history_page(db, user, filters={"track_id": track_id}, before=keyset(cursor), limit=limit)
    return HistoryPage.model_validate(
        {"items": exports.serialize(db, user, rows), "next_cursor": next_cursor(rows, limit)}
    )


@router.get("/quality/compare")
def quality_compare(db: DB, user: QualityUser,
                    audio_file_id: Annotated[list[uuid.UUID] | None, Query(max_length=6)] = None,
                    track_id: uuid.UUID | None = None) -> CompareOut:  # fmt: skip
    """QX: the fifteen comparison dimensions (``compare.DIMENSIONS``) for 2-6 assets (``audio_file_id`` repeated), or
    for a recording's own assets (``track_id``: one to six; retired ones only with ``quality.manage``)."""
    if track_id is not None and not audio_file_id:
        return CompareOut.model_validate(
            compare.compare(db, user, compare.track_assets(db, user, track_id), minimum=1)
        )
    return CompareOut.model_validate(compare.compare(db, user, audio_file_id or []))
