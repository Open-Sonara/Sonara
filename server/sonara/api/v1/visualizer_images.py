"""Sonara Visualizer (Phase 44), pictures: uploading one for a preset, opening it and deleting it.

``POST`` takes a form (``multipart/form-data``) with ``file`` and ``kind``: ``texture`` for a picture a preset draws with,
``preview`` for the still picture a list shows it by (the browser makes it). A document names a texture ``asset:<id>``; a
preview is set with ``PATCH /visualizer/presets/{ref}``. Never by an API key.
"""

from __future__ import annotations

import uuid
from typing import Annotated

from fastapi import File, Form, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse

from sonara.api.deps import DB, Limiter
from sonara.api.visualizer_common import (
    VizEditor,
    VizUser,
    body_limit,
    limit_images,
    limit_writes,
    refuse_demo,
    visualizer_router,
)
from sonara.core.errors import NotFound
from sonara.schemas.visualizer_images import ImageKind, VisualizerImageList, VisualizerImageOut
from sonara.services.visualizer import images

router = visualizer_router()
_FORM = 64 * 1024  # what a form has around its file


@router.get("/images")
def visualizer_images(
    db: DB, user: VizUser, kind: Annotated[ImageKind | None, Query()] = None
) -> VisualizerImageList:
    """Your pictures, the newest first, and how many you may keep."""
    return VisualizerImageList.model_validate(images.listing(db, user, kind))


@router.post("/images", status_code=201)
@body_limit(images.MAX_BYTES + _FORM)
def visualizer_image_upload(
    db: DB,
    user: VizEditor,
    limiter: Limiter,
    file: Annotated[UploadFile, File(description="JPEG, PNG, WebP or GIF, at most 8 MB")],
    kind: Annotated[ImageKind, Form()] = "texture",
) -> VisualizerImageOut:
    """Upload a picture. It's kept as WebP without what a camera noted in it, at most 2048 px (a preview 640 px), and only
    you can open it until you share a preset that uses it."""
    refuse_demo(user, "uploads")
    limit_images(limiter, user)
    row = images.store(db, user, file.file.read(images.MAX_BYTES + 1), kind)
    return VisualizerImageOut.model_validate(images.out(row))


@router.get("/images/{image_id}", response_class=FileResponse)
def visualizer_image(image_id: uuid.UUID, request: Request, db: DB, user: VizUser) -> Response:
    """A picture: yours, or one of a preset somebody shares here."""
    row = images.readable(db, user, image_id)
    path, tag = images.file_path(row), f'"{row.id.hex}"'
    # what an id stands for never changes, but who may see it does: a browser asks again after a while
    headers = {"Cache-Control": "private, max-age=3600", "ETag": tag, "X-Content-Type-Options": "nosniff"}
    if not path.is_file():
        raise NotFound("Picture not found.")
    if tag in request.headers.get("if-none-match", ""):
        return Response(status_code=304, headers=headers)
    return FileResponse(path, media_type=images.MIME, content_disposition_type="inline", headers=headers)


@router.delete("/images/{image_id}", status_code=204)
def visualizer_image_delete(image_id: uuid.UUID, db: DB, user: VizEditor, limiter: Limiter) -> Response:
    """Delete one of your pictures. 409 while one of your presets draws with it."""
    limit_writes(limiter, user)
    images.delete(db, user, image_id)
    return Response(status_code=204)
