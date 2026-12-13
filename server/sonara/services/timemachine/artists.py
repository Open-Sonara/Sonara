"""Artist journeys (decisions §7.5). **Owned by BR (rediscovery); stub until then.**"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import User

__all__ = ["journey"]


def journey(db: Session, user: User, artist_id: uuid.UUID) -> dict[str, Any]:
    """The person's history with one artist: first known listen, plays per month, top recordings and albums, peak
    quarter, forgotten recordings and Watch releases after the last known play. NotFound when the artist doesn't exist
    or the person's restrictions hide it."""
    raise NotImplementedError("timemachine.artists.journey is built by BR (rediscovery)")
