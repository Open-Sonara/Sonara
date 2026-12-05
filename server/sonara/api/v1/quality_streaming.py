"""Sonara Quality (Phase 36), QS: Storage Optimization (estimated savings, labelled estimated; actions only through
existing safe paths) and streaming one specific asset (the comparison's level-matched and blind playback). The
player's quality display, stream info and playback modes extend the existing streaming and preference routes.
Parts that aren't built yet answer ``501 not_supported``.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request
from pydantic import Field

from sonara.api.deps import DB, require
from sonara.models import User
from sonara.schemas.common import Schema
from sonara.services.quality import optimize, playback

router = APIRouter(tags=["quality"])
QualityUser = Annotated[User, Depends(require("quality.use"))]
QualityListener = Annotated[User, Depends(require("quality.use", "library.stream"))]
QualityManager = Annotated[User, Depends(require("quality.manage"))]


class OptimizationPreviewIn(Schema):
    action: str = Field(min_length=1, max_length=48)
    filters: dict[str, Any] = Field(default_factory=dict)


@router.get("/quality/optimization")
def quality_optimization(db: DB, user: QualityUser) -> Any:
    """QS: the storage optimization report (estimates, labelled so)."""
    return optimize.report(db, user)


@router.post("/quality/optimization/preview", status_code=202)
def quality_optimization_preview(body: OptimizationPreviewIn, db: DB, user: QualityManager) -> Any:
    """QS: preview one action of the report (202 with the job; confirm it with ``/quality/jobs/{id}/confirm``)."""
    return optimize.preview(db, user, action=body.action, filters=body.filters)


@router.get("/audio-files/{audio_file_id}/stream", response_model=None)
@router.head("/audio-files/{audio_file_id}/stream", include_in_schema=False, response_model=None)
def audio_file_stream(audio_file_id: uuid.UUID, request: Request, db: DB, user: QualityListener,
                      quality: str | None = None) -> Any:  # fmt: skip
    """QS: stream one specific asset of a recording (never a retired asset or a backup-only copy)."""
    return playback.stream(db, user, audio_file_id, request, quality=quality)
