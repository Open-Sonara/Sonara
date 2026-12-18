"""The server's ``insights`` settings group, cached for a few seconds and dropped when it's saved."""

from __future__ import annotations

import threading
import time

from sqlalchemy.orm import Session

from sonara.services.settings import InsightsSettings, get_group

__all__ = ["enabled", "invalidate", "settings"]

_lock = threading.Lock()
_cache: tuple[float, InsightsSettings] | None = None
_TTL_S = 5.0


def settings(db: Session) -> InsightsSettings:
    """The ``insights`` settings group (cached for 5 s)."""
    global _cache
    with _lock:
        entry = _cache
    if entry is not None and time.monotonic() - entry[0] < _TTL_S:
        return entry[1]
    fresh = get_group(db, "insights", InsightsSettings)
    with _lock:
        _cache = (time.monotonic(), fresh)
    return fresh


def enabled(db: Session) -> bool:
    """Whether the Insights pages are on for this server. Recording plays doesn't depend on it."""
    return settings(db).enabled


def invalidate() -> None:
    global _cache
    with _lock:
        _cache = None
