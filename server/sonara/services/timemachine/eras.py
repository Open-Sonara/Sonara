"""Listening eras (decisions §9.1). **Owned by BE (eras); stub until then.**"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from sonara.models import TimeMachineEra, User

__all__ = ["get_era"]


def get_era(db: Session, user: User, era_id: uuid.UUID) -> TimeMachineEra:
    """The person's own listening era (NotFound for anyone else's or a missing one)."""
    raise NotImplementedError("timemachine.eras.get_era is built by BE (eras)")
