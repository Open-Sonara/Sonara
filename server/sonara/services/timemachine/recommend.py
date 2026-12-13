"""Nostalgia recommendations (decisions §9.3). **Owned by BE (eras); stub until then.**"""

from __future__ import annotations

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.timemachine.items import Row
from sonara.services.timemachine.periods import Period

__all__ = ["MODES", "for_period"]

MODES = ("authentic", "historical_library", "era_discovery", "then_and_now", "extended")


def for_period(
    db: Session, user: User, period: Period, mode: str = "authentic", *, limit: int = 50
) -> list[Row]:
    """Rows for ``period`` in ``mode`` (:data:`MODES`): ``authentic`` rows are ``memory`` rows with ``played``
    evidence; every other mode's rows are ``recommendation`` (or ``owned_then``) rows with ``recommended`` evidence
    and a ``reason`` in their evidence ("Released in 2016, like your 2016 favorites"). Map them with
    ``items.resolve``."""
    raise NotImplementedError("timemachine.recommend.for_period is built by BE (eras)")
