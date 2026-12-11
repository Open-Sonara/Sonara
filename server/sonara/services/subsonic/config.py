"""The ``subsonic`` settings group, read on every ``/rest`` request: cached for a few seconds per process (like
``maintenance.settings``) and dropped when an administrator saves the group."""

from __future__ import annotations

import threading
import time

from sqlalchemy.orm import Session

from sonara.services.settings import SubsonicSettings, get_group

_lock = threading.Lock()
_cache: tuple[float, SubsonicSettings] | None = None
_TTL_S = 5.0


def settings(db: Session) -> SubsonicSettings:
    global _cache
    now = time.monotonic()
    with _lock:
        if _cache is not None and now - _cache[0] < _TTL_S:
            return _cache[1]
    value = get_group(db, "subsonic", SubsonicSettings)
    with _lock:
        _cache = (now, value)
    return value


def invalidate() -> None:
    global _cache
    with _lock:
        _cache = None
