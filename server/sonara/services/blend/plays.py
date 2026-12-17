"""Plays that came from a Blend (decisions §10.1; builder BX)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from sonara.models import Blend


@dataclass(frozen=True)
class BlendPlay:
    """Plays of one recording by one participant in a period."""

    member_id: uuid.UUID
    key: str
    plays: int
    listened_ms: int
    first_at: datetime
    last_at: datetime


def for_blend(db: Session, blend: Blend, start: datetime, end: datetime) -> list[BlendPlay]:
    """The plays in ``[start, end)`` that started from the Blend or a kept playlist, of people who allow ``history`` and
    ``statistics`` now (``taste.allowing``), only of recordings that were in the playlist then, without private
    sessions unless the person allows them."""
    raise NotImplementedError("BX (experience) builds blend.plays.for_blend")
