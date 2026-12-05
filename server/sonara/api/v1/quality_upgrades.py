"""Sonara Quality (Phase 36), QU: upgrade candidates ("upgrades": ``/quality/upgrades/{id}`` is the candidate id
through its whole life), temporary fallbacks, the watchlist, the review queue and a recording's monitoring. Without
``acquisition.request`` a request stays a request (never a download); approving a change to a shared asset needs
``quality.manage``.
"""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query, Response
from pydantic import Field
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.api.deps import DB, require
from sonara.api.v1.quality import accepted, job_out, keyset, next_cursor
from sonara.core.pagination import MAX_LIMIT
from sonara.models import (
    QualityJob,
    QualityUpgradeCandidate,
    QualityWatch,
    RecordingQualityStatus,
    Track,
    User,
)
from sonara.schemas.common import Schema
from sonara.schemas.quality import QualityJobAccepted
from sonara.schemas.quality_upgrades import (
    BudgetOut,
    CandidateOut,
    CandidatePage,
    DecisionOut,
    FallbackOut,
    FallbackPage,
    TrackRefOut,
    TrackUpgradesOut,
    WatchOut,
    WatchPage,
)
from sonara.services.library import browse
from sonara.services.quality import candidates, monitor, review, watch
from sonara.services.quality import status as status_rows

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


# --- shaping -------------------------------------------------------------------------------------------------------


def _tracks(db: Session, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, TrackRefOut]:
    wanted = list(dict.fromkeys(ids))
    if not wanted:
        return {}
    out: dict[uuid.UUID, TrackRefOut] = {}
    for track in db.scalars(select(Track).where(Track.id.in_(wanted))):
        artist = ", ".join(a.name for a in track.primary_artists) or None
        out[track.id] = TrackRefOut(id=track.id, title=track.title, artist=artist,
                                    primary_audio_file_id=track.primary_audio_file_id)  # fmt: skip
    return out


def _candidates(db: Session, rows: Sequence[QualityUpgradeCandidate]) -> list[CandidateOut]:
    tracks = _tracks(db, [r.track_id for r in rows])
    waiting = set(db.scalars(select(QualityJob.candidate_id).where(
        QualityJob.kind == "upgrade", QualityJob.state == "waiting", QualityJob.waiting_for == "approval",
        QualityJob.candidate_id.in_([r.id for r in rows])))) if rows else set()  # fmt: skip
    out = []
    for row in rows:
        item = CandidateOut.model_validate(row)
        item.track = tracks.get(row.track_id)
        item.review_reason = (row.improvement or {}).get("review_reason")
        item.awaiting_approval = row.id in waiting
        evidence = dict((row.match or {}).get("evidence") or {})
        item.match = {**{k: v for k, v in (row.match or {}).items() if k != "evidence"}, "evidence": evidence}
        out.append(item)
    return out


def _watches(db: Session, rows: Sequence[QualityWatch]) -> list[WatchOut]:
    tracks = _tracks(db, [r.track_id for r in rows])
    flags = {s.track_id: s for s in db.scalars(select(RecordingQualityStatus).where(
        RecordingQualityStatus.track_id.in_([r.track_id for r in rows])))} if rows else {}  # fmt: skip
    out = []
    for row in rows:
        item = WatchOut.model_validate(row)
        item.track = tracks.get(row.track_id)
        flag = flags.get(row.track_id)
        if flag is not None:
            item.monitoring = flag.monitoring  # type: ignore[assignment]
            item.upgrade_available = flag.upgrade_available
        out.append(item)
    return out


def _candidate_page(db: Session, rows: list[QualityUpgradeCandidate], limit: int) -> CandidatePage:
    return CandidatePage(
        items=_candidates(db, rows), next_cursor=next_cursor(rows, limit, field="updated_at")
    )


# --- candidates ----------------------------------------------------------------------------------------------------


@router.get("/quality/upgrades")
def quality_upgrades(db: DB, user: QualityUser, state: str | None = Query(default=None, max_length=16),
                     track_id: uuid.UUID | None = None, source: str | None = Query(default=None, max_length=12),
                     open_only: bool = True, limit: Limit = 50, cursor: str | None = None) -> CandidatePage:  # fmt: skip
    """QU: Available Upgrades (candidates; claimed qualities labelled claimed until measured)."""
    rows = candidates.list_candidates(db, user, state=state, track_id=track_id, source=source, open_only=open_only,
                                      before=keyset(cursor), limit=limit)  # fmt: skip
    return _candidate_page(db, rows, limit)


@router.get("/quality/upgrades/{candidate_id}")
def quality_upgrade(candidate_id: uuid.UUID, db: DB, user: QualityUser) -> CandidateOut:
    return _candidates(db, [candidates.get(db, user, candidate_id)])[0]


@router.post("/quality/upgrades/{candidate_id}/approve", status_code=202)
def quality_upgrade_approve(candidate_id: uuid.UUID, db: DB, user: QualityManager) -> QualityJobAccepted:
    """QU: approve a candidate; QL's pipeline starts (202 with the upgrade job)."""
    return accepted(candidates.approve(db, user, candidates.get(db, user, candidate_id)))


@router.post("/quality/upgrades/{candidate_id}/reject")
def quality_upgrade_reject(
    candidate_id: uuid.UUID, body: RejectIn, db: DB, user: QualityUser
) -> CandidateOut:
    """QU: reject a candidate once or for good (for good needs ``quality.manage``)."""
    row = candidates.reject(db, user, candidates.get(db, user, candidate_id), permanently=body.permanently,
                            reason=body.reason)  # fmt: skip
    return _candidates(db, [row])[0]


# --- watchlist, fallbacks, reviews ---------------------------------------------------------------------------------


@router.get("/quality/fallbacks")
def quality_fallbacks(
    db: DB, user: QualityUser, limit: Limit = 50, cursor: str | None = None
) -> FallbackPage:
    """QU: Temporary Fallbacks."""
    page = watch.fallbacks(db, user, before=keyset(cursor), limit=limit)
    return FallbackPage(
        items=[FallbackOut.model_validate(i) for i in page["items"]], next_cursor=page["next_cursor"]
    )


@router.get("/quality/watchlist")
def quality_watchlist(db: DB, user: QualityUser, status: str | None = Query(default=None, max_length=16),
                      reason: str | None = Query(default=None, max_length=24), collection_id: uuid.UUID | None = None,
                      limit: Limit = 50, cursor: str | None = None) -> WatchPage:  # fmt: skip
    """QU: the Quality Watchlist."""
    rows = watch.list_entries(db, user, status=status, reason=reason, collection_id=collection_id,
                              before=keyset(cursor), limit=limit)  # fmt: skip
    return WatchPage(items=_watches(db, rows), next_cursor=next_cursor(rows, limit))


@router.get("/quality/reviews")
def quality_reviews(db: DB, user: QualityUser, reason: str | None = Query(default=None, max_length=48),
                    limit: Limit = 50, cursor: str | None = None) -> CandidatePage:  # fmt: skip
    """QU: candidates waiting for a person (matches, masterings, ask-before-fallback, manual approval), oldest
    first."""
    rows = review.queue(db, user, reason=reason, before=keyset(cursor), limit=limit)
    return CandidatePage(items=_candidates(db, rows), next_cursor=next_cursor(rows, limit))


@router.post("/quality/reviews/{candidate_id}")
def quality_review_decide(
    candidate_id: uuid.UUID, body: DecisionIn, db: DB, user: QualityUser
) -> DecisionOut:
    """QU: decide on a reviewed candidate (approving, keeping both and rejecting for good need ``quality.manage``,
    checked by the service)."""
    row = candidates.get(db, user, candidate_id)
    job = review.decide(db, user, row, body.decision, collection_id=body.collection_id, note=body.note)
    db.refresh(row)
    return DecisionOut(candidate=_candidates(db, [row])[0], job=job_out(job) if job is not None else None)


@router.get("/quality/monitoring/budget")
def quality_monitoring_budget(db: DB, user: QualityManager) -> BudgetOut:
    """QU: what is left of today's upgrade search budget, per provider."""
    return BudgetOut.model_validate(monitor.budget(db))


# --- one recording -------------------------------------------------------------------------------------------------


@router.get("/tracks/{track_id}/quality/candidates")
def track_quality_candidates(track_id: uuid.UUID, db: DB, user: QualityUser, open_only: bool = True,
                             limit: Limit = 50, cursor: str | None = None) -> CandidatePage:  # fmt: skip
    """QU: a recording's alternatives and candidates."""
    rows = candidates.list_candidates(db, user, track_id=track_id, open_only=open_only, before=keyset(cursor),
                                      limit=limit)  # fmt: skip
    return _candidate_page(db, rows, limit)


@router.get("/tracks/{track_id}/quality/upgrades")
def track_quality_upgrades(track_id: uuid.UUID, db: DB, user: QualityUser) -> TrackUpgradesOut:
    """QU: the recording's monitoring, pinned mastering and watchlist entry (its Quality section)."""
    del user
    browse.get_track(db, track_id)  # 404 for a recording the person can't see (content restrictions)
    row = status_rows.get(db, track_id)
    entry = watch.active_for(db, track_id)
    return TrackUpgradesOut(track_id=track_id, monitoring=row.monitoring if row else "off",
                            pinned_mastering=row.pinned_mastering if row else None,
                            upgrade_available=row.upgrade_available if row else False,
                            accepted_permanently=row.accepted_permanently if row else False,
                            watch=_watches(db, [entry])[0] if entry is not None else None)  # fmt: skip


@router.post("/tracks/{track_id}/quality/search-upgrades", status_code=202)
def track_quality_search(track_id: uuid.UUID, db: DB, user: QualityUser) -> QualityJobAccepted:
    """QU: search for a better asset now (202 with the search job; within Quality's search budget)."""
    browse.get_track(db, track_id)  # 404 for a recording the person can't see (content restrictions)
    return accepted(candidates.request_search(db, user, track_id))


@router.post("/tracks/{track_id}/quality/request-upgrade")
def track_quality_request(track_id: uuid.UUID, body: RequestIn, db: DB, user: QualityUser) -> WatchOut:
    """QU: put the recording on the watchlist (a request only, without ``acquisition.request``)."""
    browse.get_track(db, track_id)  # 404 for a recording the person can't see (content restrictions)
    entry = watch.request(
        db, user, track_id, profile_id=body.profile_id, target_tier_rank=body.target_tier_rank
    )
    return _watches(db, [entry])[0]


@router.put("/tracks/{track_id}/quality/monitor")
def track_quality_monitor(track_id: uuid.UUID, body: MonitorIn, db: DB, user: QualityUser) -> WatchOut:
    """QU: enable upgrade monitoring for the recording (``auto`` needs ``quality.manage``)."""
    browse.get_track(db, track_id)  # 404 for a recording the person can't see (content restrictions)
    entry = watch.enable_monitoring(db, user, track_id, mode=body.mode)
    return _watches(db, [entry])[0]


@router.delete("/tracks/{track_id}/quality/monitor", status_code=204)
def track_quality_unmonitor(track_id: uuid.UUID, db: DB, user: QualityUser) -> Response:
    """QU: disable upgrade monitoring for the recording."""
    browse.get_track(db, track_id)  # 404 for a recording the person can't see (content restrictions)
    watch.disable_monitoring(db, user, track_id)
    return Response(status_code=204)


@router.put("/tracks/{track_id}/quality/pinned-mastering")
def track_quality_pin(track_id: uuid.UUID, body: PinIn, db: DB, user: QualityManager) -> TrackUpgradesOut:
    """QU: pin the mastering upgrades must match (null unpins)."""
    browse.get_track(db, track_id)  # 404 for a recording the person can't see (content restrictions)
    row = watch.pin_mastering(db, user, track_id, body.mastering)
    entry = watch.active_for(db, track_id)
    return TrackUpgradesOut(track_id=track_id, monitoring=row.monitoring,
                            pinned_mastering=row.pinned_mastering, upgrade_available=row.upgrade_available,
                            accepted_permanently=row.accepted_permanently,
                            watch=_watches(db, [entry])[0] if entry is not None else None)  # fmt: skip
