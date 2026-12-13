"""Life chapters (decisions §10). **Owned by BP (personal); stub until then.**"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from sonara.models import TimeMachineChapter, User

__all__ = ["get_chapter"]


def get_chapter(db: Session, user: User, chapter_id: uuid.UUID) -> TimeMachineChapter:
    """The person's own life chapter (NotFound for anyone else's or a missing one)."""
    raise NotImplementedError("timemachine.chapters.get_chapter is built by BP (personal)")
