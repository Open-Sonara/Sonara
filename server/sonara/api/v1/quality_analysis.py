"""Sonara Quality (Phase 36), QA: technical analysis, integrity, spectrograms and authenticity of audio files, and the
Quality center's Audio Health, Suspected Transcodes, Corrupted Recordings and Analysis Queue lists.

Long work never runs in a request: analysis, verification and spectrogram rendering start jobs (202 with the job).
Without FFmpeg on the server, starting one answers ``503 ffmpeg_missing``.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Query
from fastapi.responses import FileResponse, JSONResponse
from pydantic import Field
from sqlalchemy import select

from sonara.api.deps import DB, require
from sonara.api.v1.quality import accepted, keyset
from sonara.core.errors import NotFound
from sonara.core.pagination import MAX_LIMIT
from sonara.models import AudioFile, Track, User
from sonara.schemas.common import Schema
from sonara.schemas.quality import QualityJobAccepted
from sonara.schemas.quality_analysis import (
    AnalysisOut,
    FailurePage,
    HealthOut,
    IntegrityOut,
    QueuePage,
    SuspectedPage,
    TechnicalOut,
)
from sonara.services.library import browse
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
    """A file in the library; for a person with content restrictions, only a file of a recording they can see (the
    join reads ``tracks``, which the restrictions narrow)."""
    from sonara.services import restrictions

    query = select(AudioFile).where(AudioFile.id == audio_file_id)
    restricted = restrictions.current(db)
    if restricted is not None and restricted.active:
        query = query.join(Track, Track.id == AudioFile.track_id)
    audio = db.scalar(query)
    if audio is None:
        raise NotFound("Audio file not found.")
    return audio


@router.get("/audio-files/{audio_file_id}/analysis")
def audio_file_analysis(audio_file_id: uuid.UUID, db: DB, user: QualityUser) -> AnalysisOut:
    """QA: the file's technical analysis (measures, spectral summary, diagnostics, authenticity) with its algorithm
    version and whether it is current."""
    return AnalysisOut.model_validate(analysis.view(db, user, _audio(db, audio_file_id)))


@router.get("/audio-files/{audio_file_id}/integrity")
def audio_file_integrity(
    audio_file_id: uuid.UUID, db: DB, user: QualityUser, limit: Limit = 20
) -> IntegrityOut:
    """QA: the file's integrity status and its latest checks (``audio_integrity_checks``)."""
    return IntegrityOut.model_validate(integrity.view(db, user, _audio(db, audio_file_id), limit=limit))


@router.get(
    "/audio-files/{audio_file_id}/spectrogram",
    response_model=None,
    responses={200: {"content": {"image/png": {}}, "description": "The rendering (PNG)."},
               202: {"model": QualityJobAccepted, "description": "Not rendered yet: the job rendering it."}},
)  # fmt: skip
def audio_file_spectrogram(audio_file_id: uuid.UUID, db: DB, user: QualityUser,
                           start_ms: int | None = Query(default=None, ge=0),
                           end_ms: int | None = Query(default=None, ge=1),
                           width: int = Query(default=1200, ge=spectrogram.MIN_WIDTH, le=spectrogram.MAX_WIDTH),
                           height: int = Query(default=400, ge=spectrogram.MIN_HEIGHT, le=spectrogram.MAX_HEIGHT),
                           ) -> FileResponse | JSONResponse:  # fmt: skip
    """QA: the PNG when it is cached, else 202 with the rendering job (then fetch again). Never renders in the
    request. ``start_ms``/``end_ms`` zoom into a segment."""
    path, job = spectrogram.request(db, user, _audio(db, audio_file_id), start_ms=start_ms, end_ms=end_ms,
                                    width=width, height=height)  # fmt: skip
    if path is not None:
        return FileResponse(path, media_type="image/png", headers={"Cache-Control": "private, max-age=86400"})
    assert job is not None
    return JSONResponse(accepted(job).model_dump(mode="json"), status_code=202)


@router.put("/audio-files/{audio_file_id}/authenticity")
def audio_file_authenticity(
    audio_file_id: uuid.UUID, body: AuthenticityIn, db: DB, user: QualityManager
) -> AnalysisOut:
    """QA: a manager's authenticity verdict, recorded as evidence (null clears it); returns the analysis."""
    audio = _audio(db, audio_file_id)
    authenticity.override(db, user, audio, body.verdict, note=body.note)
    return AnalysisOut.model_validate(analysis.view(db, user, audio))


@router.get("/tracks/{track_id}/quality/technical")
def track_quality_technical(track_id: uuid.UUID, db: DB, user: QualityUser) -> TechnicalOut:
    """QA: the track page's technical part: every file of the recording that isn't retired (the primary first) with
    its facts, analysis and integrity, and whether FFmpeg is available."""
    return TechnicalOut.model_validate(analysis.track_view(db, user, track_id))


@router.post("/tracks/{track_id}/quality/analyze", status_code=202)
def track_quality_analyze(
    track_id: uuid.UUID, body: AnalyzeIn, db: DB, user: QualityUser
) -> QualityJobAccepted:
    """QA: analyse a recording's files (202 with the job: ``analyze`` for one file, ``analyze_scan`` for several)."""
    browse.get_track(db, track_id)  # 404 for a recording the person can't see (content restrictions)
    return accepted(analysis.request(db, user, body.audio_file_ids, track_id=track_id))


@router.post("/tracks/{track_id}/quality/verify", status_code=202)
def track_quality_verify(
    track_id: uuid.UUID, body: VerifyIn, db: DB, user: QualityUser
) -> QualityJobAccepted:
    """QA: verify a recording's files at a level (202 with the job: ``verify`` or ``verify_scan``)."""
    browse.get_track(db, track_id)  # 404 for a recording the person can't see (content restrictions)
    return accepted(integrity.request(db, user, body.audio_file_ids, level=body.level, track_id=track_id))


@router.post("/quality/verify", status_code=202)
def quality_verify(body: BulkVerifyIn, db: DB, user: QualityManager) -> QualityJobAccepted:
    """QA: verify many recordings (or the library) at a level, as one budgeted job."""
    return accepted(integrity.request(db, user, [], level=body.level, track_ids=body.track_ids))


@router.get("/quality/health")
def quality_health(db: DB, user: QualityUser) -> HealthOut:
    """QA: Audio Health (integrity and analysis summary of the library)."""
    return HealthOut.model_validate(analysis.health(db, user))


@router.get("/quality/analysis/queue")
def quality_analysis_queue(
    db: DB, user: QualityUser, limit: Limit = 50, cursor: str | None = None
) -> QueuePage:
    """QA: files awaiting analysis or verification, and the active analysis jobs."""
    return QueuePage.model_validate(analysis.queue(db, user, before=keyset(cursor), limit=limit))


@router.get("/quality/suspected-transcodes")
def quality_suspected_transcodes(
    db: DB, user: QualityUser, limit: Limit = 50, cursor: str | None = None,
    kind: Literal["lossy_origin", "resolution"] = "lossy_origin",
) -> SuspectedPage:  # fmt: skip
    """QA: files whose authenticity verdict is possible or likely lossy origin, with the confidence and signals
    (``kind=resolution``: files with inflated resolution, upsampled or padded, instead)."""
    return SuspectedPage.model_validate(
        analysis.suspected(db, user, before=keyset(cursor), limit=limit, kind=kind)
    )


@router.get("/quality/integrity-failures")
def quality_integrity_failures(
    db: DB, user: QualityUser, limit: Limit = 50, cursor: str | None = None
) -> FailurePage:
    """QA: files whose last verification failed (never ones that were only unavailable)."""
    return FailurePage.model_validate(integrity.failures(db, user, before=keyset(cursor), limit=limit))
