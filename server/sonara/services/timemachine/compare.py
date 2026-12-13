"""Taste evolution (decisions §9.2). **Owned by BE (eras); stub until then.**"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.timemachine.periods import Period

__all__ = ["compare"]


def compare(
    db: Session, user: User, periods: Sequence[Period], dimensions: Sequence[str] | None = None
) -> dict[str, Any]:
    """Compare 2 to 6 periods on ``dimensions`` (default all): values per day and as shares, each period's
    coverage, differences labeled ``measured``/``estimated``, trends across 3 or more periods ``inferred``. Cached in
    ``timemachine_comparisons``."""
    raise NotImplementedError("timemachine.compare.compare is built by BE (eras)")
