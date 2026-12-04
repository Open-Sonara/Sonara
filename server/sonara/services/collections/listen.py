"""B5 (experience): listening modes (§51.29). Server-side ordered lists of owned, available track ids (album
marathon, discography journey, evolution, original and cover, version explorer, newly completed, rediscover) played
through the normal queue (context type ``collection``), streaming, routing and allowances. External requirements
never enter a queue.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Collection, User
from sonara.services.collections.base import not_built

MODES = ("in_order", "album_marathon", "discography_journey", "evolution", "original_and_cover", "version_explorer",
         "newly_completed", "rediscover")  # fmt: skip


def tracks(db: Session, user: User, collection: Collection, *, mode: str = "in_order",
           limit: int = 500) -> dict[str, Any]:  # fmt: skip
    """``GET /collections/{id}/listen?mode=``: ``{mode, tracks: [TrackOut], skipped_unavailable}``."""
    not_built("Collection listening modes")
