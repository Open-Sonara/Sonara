"""Names, permissions, events and limits of the Visualizer. Text that people read about an event is here once: Sonara
Flow describes its triggers from it.

Everything under ``services/visualizer`` that registers something at import time (tick steps, merge handlers, template
kinds, watchers of the settings) is found by :func:`load`, called by whoever asks a registry.
"""

from __future__ import annotations

import importlib
import pkgutil
import threading
from dataclasses import dataclass

READ = "library.stream"  # looking, choosing, one's own settings
USE = "visualizer.use"  # making, importing, sharing, overlays, displays
MANAGE = "system.manage"  # the server's settings, lights
SCOPE = "visualizer:read"  # API keys and modules
MODULE_READ = "visualizer:read"
CHANNEL = "visualizer"
# pg_advisory_xact_lock(LOCK_CLASS, …): one at a time per person, so limits hold when two requests come together
LOCK_CLASS = 47

# --- sizes of request bodies in bytes, checked before anything is parsed ------------------------------------------------

BODY_SMALL = 32 * 1024  # settings, marks, a rule
BODY_DOCUMENT = 320 * 1024  # a document (at most 256 KB) with what is around it
BODY_IMPORT = 3 * 1024 * 1024  # a document with its pictures inside, or somebody else's file
MAX_SOURCE_TEXT = 512 * 1024
# A document refers to at most so many pictures; the catalog's limits say how large one may be in a file.

# --- realtime events (channel "visualizer") -----------------------------------------------------------------------------

REALTIME_TYPES = (
    "visualizer.started",
    "visualizer.stopped",
    "visualizer.preset.changed",
    "visualizer.palette.changed",
    "visualizer.settings.updated",
    "visualizer.session.updated",
    "visualizer.companion.connected",
    "visualizer.companion.disconnected",
    "visualizer.error",
    "visualizer.analysis.ready",
)

# --- hook events --------------------------------------------------------------------------------------------------------

T, N = "text", "number"


@dataclass(frozen=True, slots=True)
class Event:
    """A ``visualizer.*`` hook event: its label and description in Sonara Flow, and its payload keys with their Flow
    types. All are about one person (their own workflows, their webhooks, and modules when they share their activity).
    Payloads carry ids, references, codes and counts only (``events.clean`` refuses anything else)."""

    name: str
    label: str
    description: str
    payload: dict[str, str]


_WHERE = {"device_id": T, "device_type": T, "preset_ref": T}
EVENTS: dict[str, Event] = {
    e.name: e
    for e in (
        Event("visualizer.started", "Visualizer started", "The Visualizer was opened on one of your devices.",
              {**_WHERE, "mode": T}),
        Event("visualizer.stopped", "Visualizer stopped", "The Visualizer was closed on one of your devices.",
              {**_WHERE, "mode": T, "seconds": N}),
        Event("visualizer.preset.changed", "Preset changed",
              "Somebody at one of your devices chose another preset. Changes made by a rule, a rotation or a workflow "
              "don't count, so a workflow can't start itself.", {**_WHERE, "previous_preset_ref": T}),
        Event("visualizer.companion.connected", "Display connected",
              "A display or an overlay began to show what one of your devices plays.",
              {"session_id": T, "device_id": T, "role": T}),
        Event("visualizer.companion.disconnected", "Display disconnected",
              "A display or an overlay stopped showing what one of your devices plays.",
              {"session_id": T, "device_id": T, "role": T}),
        Event("visualizer.error", "Preset failed",
              "A preset couldn't be drawn on one of your devices, and a simpler picture took its place.",
              {**_WHERE, "code": T, "backend": T}),
    )
}  # fmt: skip


# --- everything that registers itself -----------------------------------------------------------------------------------

_lock = threading.RLock()
_loaded = False
_loading = False


def load() -> None:
    """Import every module of ``services/visualizer`` once, packages in it included (names that begin with ``_`` aren't)."""
    global _loaded, _loading
    if _loaded:
        return
    with _lock:
        if _loaded or _loading:  # loading: a module asks a registry while it is imported (same thread)
            return
        import sonara.services.visualizer as package

        _loading = True
        try:
            for info in pkgutil.walk_packages(package.__path__, f"{package.__name__}."):
                if not info.name.rsplit(".", 1)[-1].startswith("_"):
                    importlib.import_module(info.name)
            _loaded = True
        finally:
            _loading = False


__all__ = [
    "BODY_DOCUMENT",
    "BODY_IMPORT",
    "BODY_SMALL",
    "CHANNEL",
    "EVENTS",
    "LOCK_CLASS",
    "MANAGE",
    "MAX_SOURCE_TEXT",
    "MODULE_READ",
    "READ",
    "REALTIME_TYPES",
    "SCOPE",
    "USE",
    "Event",
    "load",
]
