"""Sonara Time Machine (Phase 41) routes owned by BE (eras): listening eras (``/timemachine/eras``: list, analyze,
accept, rename, edit, merge, split, hide, delete, create), taste evolution (``/timemachine/compare``) and nostalgia
recommendations (``/timemachine/recommendations``).

Registered in ``api/v1/__init__.py`` (Phase 41 block); routes use ``api/timemachine_common.py`` (``TMUser``,
``timemachine_router``, ``accepted``, ``scope``, ``period``). Empty until its builder adds them.
"""

from __future__ import annotations

from sonara.api.timemachine_common import timemachine_router

router = timemachine_router()
