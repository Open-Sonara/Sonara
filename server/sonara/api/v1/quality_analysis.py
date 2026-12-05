"""Sonara Quality (Phase 36), QA: technical analysis, integrity, spectrograms and authenticity of audio files, and the
Quality center's Audio Health, Suspected Transcodes, Corrupted Recordings and Analysis Queue lists.

Long work never runs in a request: analysis, verification and spectrogram rendering start jobs (202 with the job).
Parts that aren't built yet answer ``501 not_supported``.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query
from pydantic import Field

from sonara.api.deps import DB, require
from sonara.api.v1.quality import keyset
from sonara.core.errors import NotFound
from sonara.core.pagination import MAX_LIMIT
from sonara.models import AudioFile, User
from sonara.schemas.common import Schema
from sonara.services.quality import analysis, authenticity, integrity, spectrogram

router = APIRouter(tags=["quality"])
QualityUser = Annotated[User, Depends(require("quality.use"))]
QualityManager = Annotated[User, Depends(require("quality.manage"))]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]
Level = Literal["metadata", "container", "partial_decode", "full_decode", "checksum", "comprehensive"]


class AnalyzeIn(Schema):
    audio_file_ids: list[uuid.UUID] = Field(default_factory=list, max_length=50)  # empty: every present file


class VerifyIn(Schema):
    level: Level = "full_decode"
    audio_file_ids: list[uuid.UUID] = Field(default_factory=list, max_length=50)  # empty: every present file


class BulkVerifyIn(Schema):
    level: Level = "partial_decode"
    track_ids: list[uuid.UUID] = Field(default_factory=list, max_length=1000)  # empty: the library


class AuthenticityIn(Schema):
    verdict: Literal["no_indicators", "possible_lossy_origin", "likely_lossy_origin", "confirmed_by_source",
                     "not_assessable"] | None  # fmt: skip
    note: str | None = Field(default=None, max_length=1000)


def _audio(db: DB, audio_file_id: uuid.UUID) -> AudioFile:
    audio = db.get(AudioFile, audio_file_id)
    if audio is None:
        raise NotFound("Audio file not found.")
    return audio


@router.get("/audio-files/{audio_file_id}/analysis")
def audio_file_analysis(audio_file_id: uuid.UUID, db: DB, user: QualityUser) -> Any:
    """QA: the file's technical analysis (measures, spectral summary, diagnostics, authenticity) with its algorithm
    version and whether it is current."""
    return analysis.view(db, user, _audio(db, audio_file_id))


@router.get("/audio-files/{audio_file_id}/integrity")
def audio_file_integrity(audio_file_id: uuid.UUID, db: DB, user: QualityUser, limit: Limit = 20) -> Any:
    """QA: the file's integrity status and its latest checks (``audio_integrity_checks``)."""
    return integrity.view(db, user, _audio(db, audio_file_id), limit=limit)


@router.get("/audio-files/{audio_file_id}/spectrogram")
def audio_file_spectrogram(audio_file_id: uuid.UUID, db: DB, user: QualityUser, start_ms: int | None = None,
                           end_ms: int | None = None, width: int = Query(default=1200, ge=200, le=4000),
                           height: int = Query(default=400, ge=100, le=2000)) -> Any:  # fmt: skip
    """QA: the PNG when it is cached, else 202 with the rendering job (then fetch again)."""
    return spectrogram.request(db, user, _audio(db, audio_file_id), start_ms=start_ms, end_ms=end_ms, width=width,
                               height=height)  # fmt: skip


@router.put("/audio-files/{audio_file_id}/authenticity")
def audio_file_authenticity(
    audio_file_id: uuid.UUID, body: AuthenticityIn, db: DB, user: QualityManager
) -> Any:
    """QA: a manager's authenticity verdict, recorded as evidence (null clears it)."""
    return authenticity.override(db, user, _audio(db, audio_file_id), body.verdict, note=body.note)


@router.post("/tracks/{track_id}/quality/analyze", status_code=202)
def track_quality_analyze(track_id: uuid.UUID, body: AnalyzeIn, db: DB, user: QualityUser) -> Any:
    """QA: analyse a recording's files (202 with the job)."""
    return analysis.request(db, user, body.audio_file_ids, track_id=track_id)


@router.post("/tracks/{track_id}/quality/verify", status_code=202)
def track_quality_verify(track_id: uuid.UUID, body: VerifyIn, db: DB, user: QualityUser) -> Any:
    """QA: verify a recording's files at a level (202 with the job)."""
    return integrity.request(db, user, body.audio_file_ids, level=body.level, track_id=track_id)


@router.post("/quality/verify", status_code=202)
def quality_verify(body: BulkVerifyIn, db: DB, user: QualityManager) -> Any:
    """QA: verify many recordings (or the library) at a level, as one budgeted job."""
    return integrity.request(db, user, [], level=body.level, track_ids=body.track_ids)


@router.get("/quality/health")
def quality_health(db: DB, user: QualityUser) -> Any:
    """QA: Audio Health (integrity and analysis summary of the library)."""
    return analysis.health(db, user)


@router.get("/quality/analysis/queue")
def quality_analysis_queue(db: DB, user: QualityUser, limit: Limit = 50, cursor: str | None = None) -> Any:
    """QA: files awaiting analysis or verification, and the active analysis jobs."""
    return analysis.queue(db, user, before=keyset(cursor), limit=limit)


@router.get("/quality/suspected-transcodes")
def quality_suspected_transcodes(
    db: DB, user: QualityUser, limit: Limit = 50, cursor: str | None = None
) -> Any:
    """QA: files whose authenticity verdict is possible or likely lossy origin, with the confidence and signals."""
    return analysis.suspected(db, user, before=keyset(cursor), limit=limit)


@router.get("/quality/integrity-failures")
def quality_integrity_failures(
    db: DB, user: QualityUser, limit: Limit = 50, cursor: str | None = None
) -> Any:
    """QA: files whose last verification failed (never ones that were only unavailable)."""
    return integrity.failures(db, user, before=keyset(cursor), limit=limit)
