"""Recognition of unidentified music: the dashboard, jobs, review, the local fingerprint database, and identifying
what a microphone hears."""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Query, UploadFile, status
from pydantic import Field

from sonara.api.deps import DB, ClientIP, Limiter, require
from sonara.api.v1._tracks import track_outs
from sonara.core.errors import ValidationFailed
from sonara.core.ratelimit import Limit
from sonara.models import Track, TrackRecognition, User
from sonara.schemas.common import Schema, UTCDateTime
from sonara.schemas.library import TrackOut
from sonara.services import audit, demo
from sonara.services.recognition import remote, service, store
from sonara.worker import dispatch

router = APIRouter(prefix="/recognition", tags=["recognition"])
Editor = Annotated[User, Depends(require("metadata.edit"))]
Admin = Annotated[User, Depends(require("system.manage"))]
Listener = Annotated[User, Depends(require("library.view"))]
LISTENS_PER_HOUR = 30


class CandidateOut(Schema):
    key: str
    provider: str
    providers: list[str]
    score: float
    method: str
    recording_id: str | None
    track_id: str | None
    title: str | None
    artist: str | None
    album: str | None
    duration_s: float | None
    link: str | None = None
    provider_name: str | None = None


class JobOut(Schema):
    id: uuid.UUID
    status: str
    reason: str
    best_score: float | None
    candidates: list[CandidateOut]
    providers: list[str]
    error: str | None
    attempts: int
    next_attempt_at: UTCDateTime | None
    decided_at: UTCDateTime | None
    created_at: UTCDateTime
    updated_at: UTCDateTime
    track: TrackOut | None


class JobsOut(Schema):
    items: list[JobOut]
    total: int


class ServiceOut(Schema):
    id: str
    name: str
    configured: bool
    enabled: bool


class ListeningOut(Schema):
    available: bool
    reason: str | None
    services: list[str]


class ListenMatch(CandidateOut):
    isrc: str | None
    release_year: int | None
    library_track: TrackOut | None


class ListenOut(Schema):
    status: Literal["matched", "no_match"]
    matches: list[ListenMatch]
    providers: list[str]
    error: str | None


class SummaryOut(Schema):
    enabled: bool
    unidentified: int
    jobs: dict[str, int]
    needs_review: int
    potential_duplicates: int
    fingerprints: dict[str, int]
    fpcalc_available: bool
    acoustid_configured: bool
    services: list[ServiceOut]
    paid_used_today: int
    paid_daily_limit: int
    microphone: ListeningOut
    problem: str | None


class QueueIn(Schema):
    track_ids: list[uuid.UUID] | None = Field(default=None, max_length=1000)
    all_unidentified: bool = Field(
        default=False, description="Queue every unidentified track and retry failed ones."
    )


class ApplyIn(Schema):
    candidate: str | None = Field(
        default=None, max_length=80, description="A candidate key; the best when omitted."
    )


class ApproveIn(Schema):
    ids: list[uuid.UUID] = Field(min_length=1, max_length=200)


def _job_outs(db: DB, user: User, jobs: list[TrackRecognition]) -> list[JobOut]:
    tracks = (
        {t.id: t for t in db.query(Track).filter(Track.id.in_([j.track_id for j in jobs]))} if jobs else {}
    )
    outs = {o.id: o for o in track_outs(db, user, list(tracks.values()))}
    keep = set(CandidateOut.model_fields)

    def candidates(items: list[dict[str, Any]]) -> list[CandidateOut]:
        return [CandidateOut(**{k: v for k, v in item.items() if k in keep}) for item in items]

    return [
        JobOut(id=j.id, status=j.status, reason=j.reason, best_score=j.best_score, candidates=candidates(j.candidates or []),
               providers=list(j.providers or []), error=j.error, attempts=j.attempts, next_attempt_at=j.next_attempt_at,
               decided_at=j.decided_at, created_at=j.created_at, updated_at=j.updated_at, track=outs.get(j.track_id))
        for j in jobs
    ]  # fmt: skip


@router.get("/summary", response_model=SummaryOut)
def summary(db: DB, _: Editor) -> SummaryOut:
    return SummaryOut(**service.summary(db))


@router.get("/listen", response_model=ListeningOut)
def listening(db: DB, _: Listener) -> ListeningOut:
    """Whether music playing nearby can be identified here (needs AudD or ACRCloud)."""
    return ListeningOut(**remote.listening(db))


@router.post("/listen", response_model=ListenOut)
def listen(db: DB, user: Listener, limiter: Limiter, audio: Annotated[UploadFile, File()]) -> ListenOut:
    """Identify a few seconds recorded with the microphone. The recording is converted, sent to the configured
    service and deleted; nothing is stored."""
    limiter.consume(Limit(f"recognition:listen:{user.id}", LISTENS_PER_HOUR, 3600))
    paid = not demo.is_guest(user)
    if not paid and not remote.free_listeners(db):
        demo.refuse(user, "paid_services")
    data = audio.file.read(remote.LISTEN_MAX_BYTES + 1)
    result = remote.listen(db, data, audio.filename or "recording.webm", paid=paid)
    del data
    candidates = result["candidates"]
    found = {c.key: remote.library_track(db, c) for c in candidates}
    tracks = (
        {t.id: t for t in db.query(Track).filter(Track.id.in_([i for i in found.values() if i]))}
        if any(found.values())
        else {}
    )
    outs = {o.id: o for o in track_outs(db, user, list(tracks.values()))}
    keep = set(CandidateOut.model_fields)
    matches = []
    for c in candidates:
        item = {k: v for k, v in c.to_json().items() if k in keep}
        track_id = found.get(c.key)
        matches.append(ListenMatch(**item, isrc=c.values.get("isrc"), release_year=c.values.get("year"),
                                   library_track=outs.get(track_id) if track_id else None))  # fmt: skip
    return ListenOut(
        status=result["status"], matches=matches, providers=result["providers"], error=result["error"]
    )


@router.get("", response_model=JobsOut)
def list_jobs(
    db: DB,
    user: Editor,
    status_filter: Annotated[
        Literal["queued", "matched", "review", "needs_review", "no_match", "failed", "applied", "rejected"]
        | None,
        Query(alias="status"),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=100000)] = 0,
) -> JobsOut:
    jobs, total = service.list_jobs(db, status=status_filter, limit=limit, offset=offset)
    return JobsOut(items=_job_outs(db, user, jobs), total=total)


@router.post("/queue", status_code=status.HTTP_202_ACCEPTED)
def queue(body: QueueIn, db: DB, user: Editor, ip: ClientIP) -> dict[str, int]:
    if not body.track_ids and not body.all_unidentified:
        raise ValidationFailed({"track_ids": ["choose tracks or all unidentified tracks"]})
    count = service.queue_tracks(db, body.track_ids) if body.track_ids else 0
    if body.all_unidentified:
        count += service.queue_unidentified(db, limit=100000, retry=True)
    audit.record(db, "recognition.queue", actor=user, ip_address=ip, details={"tracks": count})
    dispatch.enqueue_after_commit(db, "recognition.run", queue="default")
    return {"queued": count}


@router.get("/{job_id}", response_model=JobOut)
def get_job(job_id: uuid.UUID, db: DB, user: Editor) -> JobOut:
    return _job_outs(db, user, [service.get_job(db, job_id)])[0]


@router.post("/{job_id}/apply", response_model=JobOut)
def apply(job_id: uuid.UUID, body: ApplyIn, db: DB, user: Editor, ip: ClientIP) -> JobOut:
    job = service.get_job(db, job_id)
    service.apply(db, job, body.candidate, actor=user)
    audit.record(db, "recognition.apply", actor=user, target_type="track", target_id=job.track_id, ip_address=ip,
                 details={"candidate": body.candidate or "best"})  # fmt: skip
    return _job_outs(db, user, [job])[0]


@router.post("/{job_id}/reject", response_model=JobOut)
def reject(job_id: uuid.UUID, db: DB, user: Editor) -> JobOut:
    job = service.reject(db, service.get_job(db, job_id), actor=user)
    return _job_outs(db, user, [job])[0]


@router.post("/approve")
def approve(body: ApproveIn, db: DB, user: Editor, ip: ClientIP) -> dict[str, Any]:
    result = service.approve(db, body.ids, actor=user)
    audit.record(db, "recognition.approve", actor=user, ip_address=ip,
                 details={"applied": result["applied"], "skipped": result["skipped"]})  # fmt: skip
    return result


@router.get("/fingerprints/summary")
def fingerprints(db: DB, _: Admin) -> dict[str, int]:
    return store.counts(db)


@router.delete("/fingerprints")
def delete_fingerprints(
    db: DB, user: Admin, ip: ClientIP, scope: Annotated[Literal["orphaned", "all"], Query()] = "orphaned"
) -> dict[str, int]:
    deleted = store.purge(db, scope=scope)
    audit.record(db, "recognition.fingerprints.delete", actor=user, ip_address=ip,
                 details={"scope": scope, "deleted": deleted})  # fmt: skip
    return {"deleted": deleted}


@router.delete("/{job_id}", status_code=status.HTTP_204_NO_CONTENT)
def remove(job_id: uuid.UUID, db: DB, user: Editor, ip: ClientIP) -> None:
    job = service.get_job(db, job_id)
    audit.record(
        db, "recognition.remove", actor=user, target_type="track", target_id=job.track_id, ip_address=ip
    )
    service.remove(db, job)
