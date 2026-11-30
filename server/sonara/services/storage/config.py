"""The ``storage`` settings group, cached per process for a few seconds (adapters read it on every call path)."""

from __future__ import annotations

import threading
import time
from pathlib import Path

from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.services.settings import StorageSettings, get_group

_TTL_S = 15.0
_lock = threading.Lock()
_cached: tuple[float, StorageSettings] | None = None


def settings(db: Session) -> StorageSettings:
    global _cached
    with _lock:
        if _cached is not None and time.monotonic() - _cached[0] < _TTL_S:
            return _cached[1]
    value = get_group(db, "storage", StorageSettings)
    with _lock:
        _cached = (time.monotonic(), value)
    return value


def invalidate() -> None:
    global _cached
    with _lock:
        _cached = None


def staging_dir() -> Path:
    """Temporary downloads of remote files (``data_dir/cache/staging``); never scanned, emptied as files close."""
    return get_settings().resolved_cache_dir / "staging"


def cache_dir() -> Path:
    """The local cache of remote media (``data_dir/cache/storage``), managed by :mod:`storage.cache`."""
    return get_settings().resolved_cache_dir / "storage"


def ca_dir() -> Path:
    return get_settings().resolved_config_dir / "storage-ca"
