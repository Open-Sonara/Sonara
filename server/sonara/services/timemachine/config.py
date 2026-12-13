"""The ``timemachine`` settings group, read on every Time Machine request and job claim: cached for a few seconds per
process and dropped when an administrator saves the group (``settings_changes.save_group`` calls
:func:`invalidate`)."""

from __future__ import annotations

import threading
import time

from sqlalchemy.orm import Session

from sonara.services.settings import TimeMachineSettings, get_group

__all__ = ["enabled", "invalidate", "settings"]

_lock = threading.Lock()
_cache: tuple[float, TimeMachineSettings] | None = None
_TTL_S = 5.0


def settings(db: Session) -> TimeMachineSettings:
    """The ``timemachine`` settings group (cached for 5 s)."""
    global _cache
    with _lock:
        entry = _cache
    if entry is not None and time.monotonic() - entry[0] < _TTL_S:
        return entry[1]
    fresh = get_group(db, "timemachine", TimeMachineSettings)
    with _lock:
        _cache = (time.monotonic(), fresh)
    return fresh


def enabled(db: Session) -> bool:
    """Whether Time Machine is on for this server."""
    return settings(db).enabled


def invalidate() -> None:
    global _cache
    with _lock:
        _cache = None
