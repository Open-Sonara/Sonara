"""Time Machine notifications (category ``timemachine``, decisions §11.3): the category's rules for
``notifications.notify`` (:data:`notifications.CATEGORY_HOOKS`) and the sender the daily job uses.

Opt-in: :func:`wanted` refuses everything until the person turns on ``preferences.timemachine.notifications`` (and
while Time Machine is off for the server or for them). The category is in ``PRIVATE_CATEGORIES``: modules never get
these notifications.

BA (automation) owns :func:`send`: quiet hours (a notification due inside them is held in ``timemachine_ledger.due_at``
and delivered by the hourly tick), deduplication through the ledger (an anniversary once a year per subject) and the
daily limits.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.services.timemachine import config, preferences

CATEGORY = "timemachine"

__all__ = ["CATEGORY", "send", "wanted"]


def wanted(db: Session, user_id: uuid.UUID, data: dict[str, Any] | None) -> bool:
    """Whether the person gets this Time Machine notification: Time Machine on (server and person) and the person's
    ``notifications`` preference on (off by default)."""
    if not config.enabled(db):
        return False
    prefs = preferences.get(db, user_id)
    return prefs.enabled and prefs.notifications


def send(
    db: Session,
    user_id: uuid.UUID,
    kind: str,
    title: str,
    body: str = "",
    *,
    subject_key: str,
    period_key: str,
    data: dict[str, Any] | None = None,
) -> bool:
    """**Owned by BA (automation); stub until then.** Send one Time Machine notification of ``kind``
    (``memories_today``, ``anniversary``, ``reminder``, ``flow``) once per (``kind``, ``subject_key``,
    ``period_key``) through ``timemachine_ledger``: refused (False) when :func:`wanted` says no or the ledger already
    has it; held (``due_at``, True) during the person's Time Machine quiet hours and delivered by the hourly tick;
    otherwise sent through ``notifications.notify(db, user_id, "timemachine", title, body, link="/time-machine...",
    data={"kind": kind, **data})`` (True). ``data`` holds ids, day-precision dates and counts only."""
    raise NotImplementedError("timemachine.notify.send is built by BA (automation)")
