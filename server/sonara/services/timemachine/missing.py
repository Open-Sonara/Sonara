"""Missing recordings (decisions §7.4). **Owned by BR (rediscovery); stub until then.**"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.timemachine.periods import Period

__all__ = ["list_missing"]


def list_missing(
    db: Session, user: User, *, period: Period | None = None, limit: int = 100, offset: int = 0
) -> dict[str, Any]:
    """Recording keys with plays (in ``period``, else all history) that can't be played now, each with its reason
    (``registry.REFERENCE_REASONS``) and the actions the caller may take. ``{items, total, hidden}``."""
    raise NotImplementedError("timemachine.missing.list_missing is built by BR (rediscovery)")
