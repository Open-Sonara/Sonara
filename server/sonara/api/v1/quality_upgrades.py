"""Sonara Quality (Phase 36), QU: upgrade candidates ("upgrades": ``/quality/upgrades/{id}`` is the candidate id
through its whole life), temporary fallbacks, the watchlist, the review queue and a recording's monitoring. Without
``acquisition.request`` a request stays a request (never a download); approving a change to a shared asset needs
``quality.manage``. Parts that aren't built yet answer ``501 not_supported``.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import Field

from sonara.api.deps import DB, require
from sonara.api.v1.quality import keyset
from sonara.core.pagination import MAX_LIMIT
from sonara.models import User
from sonara.schemas.common import Schema
from sonara.services.quality import candidates, monitor, review, watch

router = APIRouter(tags=["quality"])
QualityUser = Annotated[User, Depends(require("quality.use"))]
QualityManager = Annotated[User, Depends(require("quality.manage"))]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]


class RejectIn(Schema):
    permanently: bool = False
    reason: str | None = Field(default=None, max_length=500)


class DecisionIn(Schema):
    decision: Literal["approve", "reject", "reject_permanently", "keep_both", "use_for_collection"]
    collection_id: uuid.UUID | None = None  # use_for_collection
    note: str | None = Field(default=None, max_length=1000)


class RequestIn(Schema):
    profile_id: uuid.UUID | None = None  # your own profile to judge by (default: the effective one)
    target_tier_rank: int | None = Field(default=None, ge=0, le=20)


class MonitorIn(Schema):
    mode: Literal["manual", "auto"] = "manual"


class PinIn(Schema):
    mastering: str | None = Field(default=None, max_length=64)


@router.get("/quality/upgrades")
def quality_upgrades(db: DB, user: QualityUser, state: str | None = Query(default=None, max_length=16),
                     track_id: uuid.UUID | None = None, source: str | None = Query(default=None, max_length=12),
                     open_only: bool = True, limit: Limit = 50, cursor: str | None = None) -> Any:  # fmt: skip
    """QU: Available Upgrades (candidates; claimed qualities labelled claimed until measured)."""
    return candidates.list_candidates(db, user, state=state, track_id=track_id, source=source, open_only=open_only,
                                      before=keyset(cursor), limit=limit)  # fmt: skip


@router.get("/quality/upgrades/{candidate_id}")
def quality_upgrade(candidate_id: uuid.UUID, db: DB, user: QualityUser) -> Any:
    return candidates.get(db, user, candidate_id)


@router.post("/quality/upgrades/{candidate_id}/approve", status_code=202)
def quality_upgrade_approve(candidate_id: uuid.UUID, db: DB, user: QualityManager) -> Any:
    """QU: approve a candidate; QL's pipeline starts (202 with the upgrade job)."""
    return candidates.approve(db, user, candidates.get(db, user, candidate_id))


@router.post("/quality/upgrades/{candidate_id}/reject")
def quality_upgrade_reject(candidate_id: uuid.UUID, body: RejectIn, db: DB, user: QualityUser) -> Any:
    """QU: reject a candidate once or for good."""
    return candidates.reject(db, user, candidates.get(db, user, candidate_id), permanently=body.permanently,
                             reason=body.reason)  # fmt: skip


@router.get("/quality/fallbacks")
def quality_fallbacks(db: DB, user: QualityUser, limit: Limit = 50, cursor: str | None = None) -> Any:
    """QU: Temporary Fallbacks."""
    return watch.fallbacks(db, user, before=keyset(cursor), limit=limit)


@router.get("/quality/watchlist")
def quality_watchlist(db: DB, user: QualityUser, status: str | None = Query(default=None, max_length=16),
                      reason: str | None = Query(default=None, max_length=24), collection_id: uuid.UUID | None = None,
                      limit: Limit = 50, cursor: str | None = None) -> Any:  # fmt: skip
    """QU: the Quality Watchlist."""
    return watch.list_entries(db, user, status=status, reason=reason, collection_id=collection_id,
                              before=keyset(cursor), limit=limit)  # fmt: skip


@router.get("/quality/reviews")
def quality_reviews(db: DB, user: QualityUser, reason: str | None = Query(default=None, max_length=48),
                    limit: Limit = 50, cursor: str | None = None) -> Any:  # fmt: skip
    """QU: candidates waiting for a person (matches, masterings, ask-before-fallback, manual approval)."""
    return review.queue(db, user, reason=reason, before=keyset(cursor), limit=limit)


@router.post("/quality/reviews/{candidate_id}")
def quality_review_decide(candidate_id: uuid.UUID, body: DecisionIn, db: DB, user: QualityUser) -> Any:
    """QU: decide on a reviewed candidate (approving needs ``quality.manage``, checked by the service)."""
    return review.decide(db, user, candidates.get(db, user, candidate_id), body.decision,
                         collection_id=body.collection_id, note=body.note)  # fmt: skip


@router.get("/quality/monitoring/budget")
def quality_monitoring_budget(db: DB, user: QualityManager) -> Any:
    """QU: what is left of today's upgrade search budget, per provider."""
    return monitor.budget(db)


@router.get("/tracks/{track_id}/quality/candidates")
def track_quality_candidates(track_id: uuid.UUID, db: DB, user: QualityUser, open_only: bool = True,
                             limit: Limit = 50, cursor: str | None = None) -> Any:  # fmt: skip
    """QU: a recording's alternatives and candidates."""
    return candidates.list_candidates(db, user, track_id=track_id, open_only=open_only, before=keyset(cursor),
                                      limit=limit)  # fmt: skip


@router.post("/tracks/{track_id}/quality/search-upgrades", status_code=202)
def track_quality_search(track_id: uuid.UUID, db: DB, user: QualityUser) -> Any:
    """QU: search for a better asset now (202 with the search job; within Quality's search budget)."""
    return candidates.request_search(db, user, track_id)


@router.post("/tracks/{track_id}/quality/request-upgrade")
def track_quality_request(track_id: uuid.UUID, body: RequestIn, db: DB, user: QualityUser) -> Any:
    """QU: put the recording on the watchlist (a request only, without ``acquisition.request``)."""
    return watch.request(
        db, user, track_id, profile_id=body.profile_id, target_tier_rank=body.target_tier_rank
    )


@router.put("/tracks/{track_id}/quality/monitor")
def track_quality_monitor(track_id: uuid.UUID, body: MonitorIn, db: DB, user: QualityUser) -> Any:
    """QU: enable upgrade monitoring for the recording."""
    return watch.enable_monitoring(db, user, track_id, mode=body.mode)


@router.delete("/tracks/{track_id}/quality/monitor", status_code=204)
def track_quality_unmonitor(track_id: uuid.UUID, db: DB, user: QualityUser) -> Response:
    """QU: disable upgrade monitoring for the recording."""
    watch.disable_monitoring(db, user, track_id)
    return Response(status_code=204)


@router.put("/tracks/{track_id}/quality/pinned-mastering")
def track_quality_pin(track_id: uuid.UUID, body: PinIn, db: DB, user: QualityManager) -> Any:
    """QU: pin the mastering upgrades must match (null unpins)."""
    return watch.pin_mastering(db, user, track_id, body.mastering)
