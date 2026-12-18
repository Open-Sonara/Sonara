"""The server's ``scrobbling`` settings group, cached for a few seconds and dropped when it's saved."""

from __future__ import annotations

import threading
import time

from sqlalchemy.orm import Session

from sonara.models import ScrobbleAccount
from sonara.services.scrobble import registry
from sonara.services.settings import ScrobblingSettings, get_group

__all__ = ["invalidate", "service_on", "settings"]

_lock = threading.Lock()
_cache: tuple[float, ScrobblingSettings] | None = None
_TTL_S = 5.0


def settings(db: Session) -> ScrobblingSettings:
    """The ``scrobbling`` settings group (cached for 5 s)."""
    global _cache
    with _lock:
        entry = _cache
    if entry is not None and time.monotonic() - entry[0] < _TTL_S:
        return entry[1]
    fresh = get_group(db, "scrobbling", ScrobblingSettings)
    with _lock:
        _cache = (time.monotonic(), fresh)
    return fresh


def invalidate() -> None:
    global _cache
    with _lock:
        _cache = None


def service_on(cfg: ScrobblingSettings, account: ScrobbleAccount) -> bool:
    """Whether the administrator lets plays go where this account is."""
    if not cfg.enabled:
        return False
    if account.service == registry.LASTFM:
        return cfg.lastfm
    return cfg.custom_servers if account.base_url else cfg.listenbrainz
