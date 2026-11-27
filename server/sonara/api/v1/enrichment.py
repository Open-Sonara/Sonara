"""MusicBrainz enrichment: per-track status, manual lookup and choice, review queue, runner status."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status
from pydantic import Field

from sonara.api.deps import DB, require
from sonara.api.v1._tracks import track_outs
from sonara.core.errors import ServiceUnavailable
from sonara.models import TrackEnrichment, User
from sonara.providers.metadata import musicbrainz as mb
from sonara.schemas.common import Schema, UTCDateTime
from sonara.schemas.library import TrackOut
from sonara.services.metadata import editor, enrichment
from sonara.worker import dispatch

router = APIRouter(tags=["metadata"])
Editor = Annotated[User, Depends(require("metadata.edit"))]


class EnrichmentOut(Schema):
    provider: str
    status: str  # pending | matched | review | no_match | rejected | error
    method: str | None
    score: int | None
    recording_id: uuid.UUID | None
    release_id: uuid.UUID | None
    candidates: list[dict[str, Any]]
    last_error: str | None
    attempted_at: UTCDateTime | None
    next_attempt_at: UTCDateTime | None

    @classmethod
    def from_state(cls, state: TrackEnrichment | None) -> EnrichmentOut:
        if state is None:
            return cls(provider=enrichment.PROVIDER, status="pending", method=None, score=None, recording_id=None,
                       release_id=None, candidates=[], last_error=None, attempted_at=None, next_attempt_at=None)  # fmt: skip
        return cls(
            provider=state.provider, status=state.status, method=state.method, score=state.score,
            recording_id=state.recording_id, release_id=state.release_id, candidates=list(state.candidates or []),
            last_error=state.last_error, attempted_at=state.attempted_at, next_attempt_at=state.next_attempt_at,
        )  # fmt: skip


class ChoiceIn(Schema):
    recording_id: uuid.UUID
    release_id: uuid.UUID | None = None


class RefreshIn(Schema):
    track_ids: list[uuid.UUID] = Field(min_length=1, max_length=5000)


class ReviewItem(Schema):
    track: TrackOut
    enrichment: EnrichmentOut


class ReviewOut(Schema):
    items: list[ReviewItem]
    total: int


class EnrichmentStatusOut(Schema):
    musicbrainz_enabled: bool
    cover_art_enabled: bool
    lastfm_enabled: bool
    lastfm_key_configured: bool
    counts: dict[str, int]
    lastfm_counts: dict[str, int]
    user_agent: str


def _unavailable(exc: mb.Unavailable) -> ServiceUnavailable:
    return ServiceUnavailable(str(exc))


@router.get("/tracks/{track_id}/enrichment", response_model=EnrichmentOut)
def get_enrichment(track_id: uuid.UUID, db: DB, _: Editor) -> EnrichmentOut:
    editor.get_track(db, track_id)
    return EnrichmentOut.from_state(enrichment.get_state(db, track_id))


@router.post("/tracks/{track_id}/enrichment/refresh", response_model=EnrichmentOut)
def refresh_now(track_id: uuid.UUID, db: DB, user: Editor) -> EnrichmentOut:
    """Look the track up on MusicBrainz right away (a few seconds)."""
    track = editor.get_track(db, track_id)
    try:
        state = enrichment.enrich_track(db, track, enrichment.config(db), actor=user)
    except mb.Unavailable as exc:
        raise _unavailable(exc) from exc
    return EnrichmentOut.from_state(state)


@router.get("/tracks/{track_id}/enrichment/search")
def search(
    track_id: uuid.UUID,
    db: DB,
    _: Editor,
    title: Annotated[str | None, Query(max_length=300)] = None,
    artist: Annotated[str | None, Query(max_length=300)] = None,
) -> dict[str, list[dict[str, Any]]]:
    track = editor.get_track(db, track_id)
    try:
        return {"items": enrichment.search(db, track, title=title, artist=artist)}
    except mb.Unavailable as exc:
        raise _unavailable(exc) from exc


@router.post("/tracks/{track_id}/enrichment", response_model=EnrichmentOut)
def choose(track_id: uuid.UUID, body: ChoiceIn, db: DB, user: Editor) -> EnrichmentOut:
    track = editor.get_track(db, track_id)
    try:
        return EnrichmentOut.from_state(
            enrichment.apply_choice(db, user, track, body.recording_id, body.release_id)
        )
    except mb.Unavailable as exc:
        raise _unavailable(exc) from exc


@router.delete("/tracks/{track_id}/enrichment", response_model=EnrichmentOut)
def reject(track_id: uuid.UUID, db: DB, _: Editor) -> EnrichmentOut:
    return EnrichmentOut.from_state(enrichment.reject(db, editor.get_track(db, track_id)))


@router.post("/metadata/enrichment/refresh", status_code=status.HTTP_202_ACCEPTED)
def queue_refresh(body: RefreshIn, db: DB, _: Editor) -> dict[str, int]:
    queued = enrichment.request_refresh(db, body.track_ids)
    dispatch.enqueue_after_commit(db, "metadata.enrich", queue="default")
    return {"queued": queued}


@router.post("/metadata/enrichment/run", status_code=status.HTTP_202_ACCEPTED)
def run_now(db: DB, _: Editor) -> dict[str, bool]:
    dispatch.enqueue_after_commit(db, "metadata.enrich", queue="default")
    return {"queued": True}


@router.get("/metadata/enrichment", response_model=EnrichmentStatusOut)
def enrichment_status(db: DB, _: Editor) -> EnrichmentStatusOut:
    cfg = enrichment.config(db)
    return EnrichmentStatusOut(
        musicbrainz_enabled=cfg.musicbrainz,
        cover_art_enabled=cfg.cover_art,
        lastfm_enabled=cfg.lastfm,
        lastfm_key_configured=bool(cfg.lastfm_key),
        counts=enrichment.status_counts(db),
        lastfm_counts=enrichment.status_counts(db, enrichment.LASTFM),
        user_agent=mb.user_agent(cfg.contact),
    )


@router.get("/metadata/review/enrichment", response_model=ReviewOut)
def review_queue(
    db: DB,
    user: Editor,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0, le=100000)] = 0,
) -> ReviewOut:
    rows, total = enrichment.review_queue(db, limit=limit, offset=offset)
    outs = track_outs(db, user, [t for t, _ in rows])
    return ReviewOut(
        items=[
            ReviewItem(track=o, enrichment=EnrichmentOut.from_state(e))
            for o, (_, e) in zip(outs, rows, strict=True)
        ],
        total=total,
    )
