"""On This Day (decisions §6.1). **Owned by BM (mixes); stub until then.**"""

from __future__ import annotations

from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.timemachine.history import HistoryScope

__all__ = ["collect"]


def collect(
    db: Session,
    user: User,
    sc: HistoryScope,
    day: date | None = None,
    *,
    window: int | None = None,
) -> dict[str, Any]:
    """Memories for the local date ``day`` (default ``sc.today``) in every earlier year with data: exact-date plays
    grouped by recording, then nearby ones within ``window`` days (default the ``on_this_day_window`` preference),
    labeled ``nearby`` and never mixed with exact ones; albums and artists first listened to that day, reconstructed
    sessions, own playlists created or changed, favorites added (only ``date_known``). Exclusions apply; years without
    data are left out. Returns ``{day, years: [{year, exact: [...], nearby: [...], ...}], coverage}``."""
    raise NotImplementedError("timemachine.on_this_day.collect is built by BM (mixes)")
