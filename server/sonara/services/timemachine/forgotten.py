"""Forgotten Favorites (decisions §7.1). **Owned by BR (rediscovery); stubs until then.**"""

from __future__ import annotations

from sqlalchemy.orm import Session

from sonara.models import TimeMachineForgotten, User

__all__ = ["candidates", "detect_rediscovered"]


def candidates(
    db: Session, user: User, *, limit: int = 50, state: str | None = None
) -> list[TimeMachineForgotten]:
    """The person's forgotten favorites by score (``state`` filters ``candidate``/``surfaced``/``rediscovered``/
    ``dismissed``; default: candidates and surfaced ones), restrictions applied (hidden ones left out)."""
    raise NotImplementedError("timemachine.forgotten.candidates is built by BR (rediscovery)")


def detect_rediscovered(db: Session, user: User) -> int:
    """Mark surfaced favorites the person played again since ``surfaced_at`` as ``rediscovered`` (emitting
    ``timemachine.memory_rediscovered`` once each, at most 3 per run). Returns how many changed."""
    raise NotImplementedError("timemachine.forgotten.detect_rediscovered is built by BR (rediscovery)")
