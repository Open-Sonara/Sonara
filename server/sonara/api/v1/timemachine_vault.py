"""Sonara Time Machine (Phase 41) routes owned by BV (vault): playlist time travel (``/timemachine/playlists``), the
historical library (``/timemachine/library``: recovery points with ``vault.use``, or the approximation from when files
were added) and historical Rewind (``/timemachine/rewind``: generate, save, list saved).

Registered in ``api/v1/__init__.py`` (Phase 41 block); routes use ``api/timemachine_common.py`` (``TMUser``,
``timemachine_router``, ``accepted``, ``scope``, ``period``). Empty until its builder adds them.
"""

from __future__ import annotations

from sonara.api.timemachine_common import timemachine_router

router = timemachine_router()
