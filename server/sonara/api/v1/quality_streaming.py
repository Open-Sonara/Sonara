"""Sonara Quality (Phase 36), QS: Storage Optimization (estimated savings, labelled estimated; actions only through
existing safe paths), a recording's storage and playback view, and streaming one specific asset (the comparison's
level-matched and blind playback). The player's quality display, stream info and playback modes extend the existing
streaming and preference routes.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request
from fastapi.responses import FileResponse, Response

from sonara.api.deps import DB, require
from sonara.api.v1.quality import accepted
from sonara.models import User
from sonara.schemas.quality import QualityJobAccepted
from sonara.schemas.quality_streaming import (
    OptimizationKind,
    OptimizationPreviewIn,
    OptimizationReportOut,
    TrackQualityStorageOut,
)
from sonara.services.library import browse
from sonara.services.quality import optimize, playback

router = APIRouter(tags=["quality"])
QualityUser = Annotated[User, Depends(require("quality.use"))]
QualityListener = Annotated[User, Depends(require("quality.use", "library.stream"))]
QualityManager = Annotated[User, Depends(require("quality.manage"))]
Quality = Annotated[
    Literal["original", "lossless", "high", "standard", "data_saver", "custom"] | None, Query()
]
Codec = Annotated[Literal["opus", "aac", "mp3"] | None, Query(description="Custom quality's codec")]
Formats = Annotated[str | None, Query(max_length=100, pattern=r"^[a-z0-9_,]+$")]


@router.get("/quality/optimization", response_model=OptimizationReportOut)
def quality_optimization(
    db: DB, user: QualityUser, kinds: Annotated[list[OptimizationKind] | None, Query(max_length=12)] = None
) -> OptimizationReportOut:
    """QS: the storage optimization report (estimates, labelled so). ``kinds`` limits it to some items. Location
    costs, and the items about places (``busy_locations``, ``nearly_full``), only for ``storage.manage``; the items about what
    everybody plays (``popular_not_remote``, ``idle_copies``, ``idle_videos``) for ``storage.manage`` or ``quality.manage``."""
    filters = {"kinds": list(kinds)} if kinds else None
    return OptimizationReportOut.model_validate(optimize.report(db, user, filters=filters))


@router.post("/quality/optimization/preview", status_code=202, response_model=QualityJobAccepted)
def quality_optimization_preview(
    body: OptimizationPreviewIn, db: DB, user: QualityManager
) -> QualityJobAccepted:
    """QS: preview one action of the report (202 with the job; it becomes ``ready`` with what would be removed;
    confirm it with ``/quality/jobs/{id}/confirm``). Removing variants also needs ``storage.manage``."""
    return accepted(optimize.preview(db, user, action=body.action, filters=body.filters))


@router.get("/tracks/{track_id}/quality/storage", response_model=TrackQualityStorageOut)
def track_quality_storage(track_id: uuid.UUID, db: DB, user: QualityUser) -> TrackQualityStorageOut:
    """QS: where each asset of the recording is stored, its stored streaming variants and what a stream would play
    from inside and outside the local network. Retired assets only for ``quality.manage``; location names only for
    people who manage Quality or Storage."""
    track = browse.get_track(db, track_id)
    return TrackQualityStorageOut.model_validate(playback.track_storage(db, user, track))


@router.head("/audio-files/{audio_file_id}/stream", include_in_schema=False, response_model=None)
@router.get(
    "/audio-files/{audio_file_id}/stream",
    response_class=FileResponse,
    response_model=None,
    responses={200: {"content": {"audio/*": {}}}, 206: {"description": "Partial content"},
               307: {"description": "Direct streaming or the location's cloud gateway"}},
)  # fmt: skip
def audio_file_stream(
    audio_file_id: uuid.UUID,
    request: Request,
    db: DB,
    user: QualityListener,
    quality: Quality = None,
    bitrate: Annotated[int | None, Query(ge=32, le=512)] = None,
    formats: Formats = None,
    device_id: uuid.UUID | None = None,
    proxy: Annotated[bool, Query(description="Never redirect to the storage location")] = False,
    codec: Codec = None,
) -> Response | Any:
    """QS: stream one specific asset of a recording (QX's comparison), like ``/tracks/{id}/stream`` (ranges,
    transcoding, Phase 34 budgets): never a retired asset or a backup-only copy without ``quality.manage``."""
    return playback.stream(db, user, audio_file_id, request, quality=quality, bitrate=bitrate, formats=formats,
                           device_id=device_id, proxy=proxy, codec=codec)  # fmt: skip
