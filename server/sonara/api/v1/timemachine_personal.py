"""Sonara Time Machine (Phase 41) routes owned by BP (personal): life chapters (``/timemachine/chapters``), memories
(``/timemachine/memories``), images (``/timemachine/images``, owner-only serving), exclusions
(``/timemachine/exclusions``), in-instance shares (``/timemachine/shares``, ``/timemachine/shared-with-me``) and
deleting all Time Machine data (``DELETE /timemachine/data``).

Registered in ``api/v1/__init__.py`` (Phase 41 block); routes use ``api/timemachine_common.py`` (``TMUser``,
``timemachine_router``, ``accepted``, ``scope``, ``period``). Empty until its builder adds them.
"""

from __future__ import annotations

from sonara.api.timemachine_common import timemachine_router

router = timemachine_router()
