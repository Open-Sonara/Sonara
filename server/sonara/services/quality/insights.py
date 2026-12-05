"""QC: Sonara Rewind's ``quality_insights`` (§52.41): library quality changes, upgrades completed (history entries
with ``verified`` true), the compliance trend; listening quality only for periods with ``listening_events.delivered``
(captured from 1.8.0 on by QS), and said so; nothing fabricated for earlier periods (QD30).
"""

from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built

if TYPE_CHECKING:
    from sonara.models import User


def for_period(db: Session, user: User, start: datetime, end: datetime) -> dict[str, Any]:
    """The ``quality_insights`` block of a Rewind report (``{"available": false, "reason"}`` parts where data
    doesn't exist for the period)."""
    not_built("Quality insights")


__all__ = ["for_period"]
