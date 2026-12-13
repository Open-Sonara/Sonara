"""Sonara Time Machine (Phase 41) routes owned by BM (mixes): On This Day (``/timemachine/on-this-day``), historical
soundtracks (``/timemachine/mixes``: create, generate, snapshots, save as playlist, dynamic refresh), the official
presets (``/timemachine/presets``), reconstructed sessions (``/timemachine/sessions``, ``/timemachine/sessions/{id}``)
and approved substitutions (``/timemachine/substitutions``).

Registered in ``api/v1/__init__.py`` (Phase 41 block); routes use ``api/timemachine_common.py`` (``TMUser``,
``timemachine_router``, ``accepted``, ``scope``, ``period``). Empty until its builder adds them.
"""

from __future__ import annotations

from sonara.api.timemachine_common import timemachine_router

router = timemachine_router()
