"""Request bodies of Sonara Watch's notification routes (Phase 37, WN). ``WatchReminderIn`` and
``WatchCalendarFeedIn`` live in ``schemas/watch.py`` with the other Watch bodies."""

from __future__ import annotations

from typing import Literal

from sonara.schemas.common import Schema


class WatchDigestIn(Schema):
    """``PUT /watch/digest``: how Watch notifications reach you (None: the server's default)."""

    frequency: Literal["instant", "daily", "weekly"] | None = None
