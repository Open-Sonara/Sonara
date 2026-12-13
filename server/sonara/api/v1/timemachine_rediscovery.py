"""Sonara Time Machine (Phase 41) routes owned by BR (rediscovery): Forgotten Favorites (``/timemachine/forgotten``:
list, dismiss, restore, exclude), milestones and first known listens (``/timemachine/milestones``,
``/timemachine/first-listens``), missing recordings (``/timemachine/missing``) and artist journeys
(``/timemachine/artists``, ``/timemachine/artists/{id}``).

Registered in ``api/v1/__init__.py`` (Phase 41 block); routes use ``api/timemachine_common.py`` (``TMUser``,
``timemachine_router``, ``accepted``, ``scope``, ``period``). Empty until its builder adds them.
"""

from __future__ import annotations

from sonara.api.timemachine_common import timemachine_router

router = timemachine_router()
