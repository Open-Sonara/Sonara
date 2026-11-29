"""What modules (and API clients) hand to Sonara: audio files for the Inbox and audio analysis results."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, File, Form, Request, Response, UploadFile, status

from sonara.api.deps import DB, require
from sonara.core.errors import ValidationFailed
from sonara.models import User
from sonara.services.modules import analysis, uploads

router = APIRouter(tags=["modules"])
Uploader = Annotated[User, Depends(require("inbox.upload"))]
Viewer = Annotated[User, Depends(require("library.view"))]


@router.post("/inbox/uploads", status_code=status.HTTP_201_CREATED)
def upload_to_inbox(
    request: Request,
    db: DB,
    user: Uploader,
    file: Annotated[UploadFile, File(description="One audio file of a type the Inbox imports")],
    batch: Annotated[str | None, Form(max_length=100)] = None,
    complete: Annotated[bool, Form()] = True,
) -> dict[str, Any]:
    """Hand an audio file to the Inbox, which sorts it into the library like any file put in the inbox folder
    (modules with ``inbox:upload``; people with the ``inbox.upload`` permission). Files of one album share a
    ``batch``; ``complete`` marks the batch complete when the Inbox waits for a marker file."""
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > uploads.MAX_BYTES + 1024 * 1024:
        raise ValidationFailed({"file": [f"files can be at most {uploads.MAX_BYTES // 1024**3} GB"]})
    return uploads.receive(db, user, file.filename, file.file, batch=batch, complete=complete)


@router.get("/tracks/{track_id}/analysis/modules")
def module_analysis(track_id: uuid.UUID, db: DB, _: Viewer) -> dict[str, Any]:
    """Analysis results modules stored for this track, each with its module and what differs from Sonara's own
    analysis (which is the one Sonara uses)."""
    return {"items": analysis.for_track(db, track_id)}


@router.put("/tracks/{track_id}/analysis/module")
def store_module_analysis(
    track_id: uuid.UUID, body: analysis.AnalysisValues, db: DB, user: Viewer
) -> dict[str, Any]:
    """Store the calling module's analysis result for a track (modules with ``analysis:write`` only). It replaces
    the module's previous result and never changes Sonara's own analysis."""
    return analysis.store(db, user, track_id, body)


@router.delete("/tracks/{track_id}/analysis/module", status_code=status.HTTP_204_NO_CONTENT)
def remove_module_analysis(track_id: uuid.UUID, db: DB, user: Viewer) -> Response:
    analysis.remove(db, user, track_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
