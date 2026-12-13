"""Sonara Time Machine (Phase 41) routes owned by BA (automation): what automation needs over HTTP, if anything (the
daily job, anniversaries, reminders, notifications with quiet hours and the ledger, and the Flow nodes run without
routes of their own).

Registered in ``api/v1/__init__.py`` (Phase 41 block); routes use ``api/timemachine_common.py`` (``TMUser``,
``timemachine_router``, ``accepted``, ``scope``, ``period``). Empty until its builder adds them.
"""

from __future__ import annotations

from sonara.api.timemachine_common import timemachine_router

router = timemachine_router()
