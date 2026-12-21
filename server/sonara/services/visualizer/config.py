"""The server's ``visualizer`` settings group, cached for a few seconds and dropped when it's saved.

A part of the Visualizer that has to act when the group changes (the cache got smaller, lights were switched off) watches
it::

    @config.on_saved
    def _smaller(db: Session, before: VisualizerSettings, after: VisualizerSettings) -> None: ...

It runs in the transaction that saves the settings: queue work with ``dispatch.enqueue_after_commit``.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any, cast

from sqlalchemy.orm import Session

from sonara.services.settings import VisualizerSettings, get_group
from sonara.services.visualizer import registry

__all__ = ["VisualizerSettings", "enabled", "invalidate", "on_saved", "saved", "settings"]

Watcher = Callable[[Session, VisualizerSettings, VisualizerSettings], None]
_lock = threading.Lock()
_cache: tuple[float, VisualizerSettings] | None = None
_watchers: dict[str, Watcher] = {}
_TTL_S = 5.0


def settings(db: Session) -> VisualizerSettings:
    """The ``visualizer`` settings group (cached for 5 s)."""
    global _cache
    with _lock:
        entry = _cache
    if entry is not None and time.monotonic() - entry[0] < _TTL_S:
        return entry[1]
    fresh = get_group(db, "visualizer", VisualizerSettings)
    with _lock:
        _cache = (time.monotonic(), fresh)
    return fresh


def enabled(db: Session) -> bool:
    """Whether the Visualizer is on for this server."""
    return settings(db).enabled


def invalidate() -> None:
    global _cache
    with _lock:
        _cache = None


def on_saved(fn: Watcher) -> Watcher:
    """Decorator: run ``fn(db, before, after)`` when the group is saved with other values."""
    _watchers[f"{fn.__module__}.{fn.__qualname__}"] = fn
    return fn


def saved(db: Session, before: Any, after: Any) -> None:
    """The group was saved (``settings_changes.save_group``): forget the cached one here and after the commit, and tell who
    watches it."""
    from sonara.worker import dispatch

    invalidate()
    dispatch.after_commit(db, invalidate)
    earlier = before if isinstance(before, VisualizerSettings) else VisualizerSettings()
    if earlier == after:
        return
    registry.load()
    for watcher in list(_watchers.values()):
        watcher(db, earlier, cast(VisualizerSettings, after))
