"""Shapes of the Visualizer's pictures (Phase 44; ``api/v1/visualizer_images.py``)."""

from __future__ import annotations

import uuid
from typing import Literal

from sonara.schemas.common import Schema, UTCDateTime

ImageKind = Literal["texture", "preview"]


class VisualizerImageOut(Schema):
    """A picture. ``asset`` is how a document names it (``asset:<uuid>``). ``used`` false: nothing uses it yet; it goes
    after a day."""

    id: uuid.UUID
    asset: str
    kind: ImageKind
    url: str
    width: int
    height: int
    bytes: int
    used: bool
    created_at: UTCDateTime


class VisualizerImageList(Schema):
    """``limit``: how many textures this person may keep (0: none on this server), ``textures`` how many there are,
    ``bytes`` the room all of them take, previews included."""

    items: list[VisualizerImageOut]
    limit: int
    textures: int
    bytes: int
