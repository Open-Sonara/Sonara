"""WN: Watch notifications (§53.11, §53.35) through the existing ``notifications.notify`` with category ``watch``.
Every Watch notification goes through :func:`send`, which checks and writes the sent ledger
(``watch_notification_ledger``: person, subject key, event, variant) so a release announced by three providers or two
workflows notifies once and unchanged catalog information never re-notifies (WX2). It honours the person's
``preferences.watch.events`` (``preferences.wants``), the follow's ``notify``, the profile's notification keys (WP's
``profiles.resolve``) and quiet hours (webhooks and module delivery wait; the in-app row is written; WX4). No private
links, credentials or signed URLs in any notification.

Subject keys: ``rg:<release group id>``, ``target:<id>``, ``video:<id>``, ``subscription:<id>``, ``reference:<…>``.
Variants distinguish repeats that are real news (a new date: the date itself; a reminder: its offset).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Notification, User
from sonara.services.watch.base import not_built

# the notification kinds (= preferences.NOTIFY_EVENTS, which people turn off one by one)
KINDS = ("release_announced", "release_date_changed", "release_delayed", "release_cancelled", "release_day",
         "release_available", "reminder", "discovery", "collaboration", "music_video", "playlist_changed",
         "monitoring_problem")  # fmt: skip


def already_sent(db: Session, user_id: uuid.UUID, subject_key: str, event: str, variant: str = "") -> bool:
    """Whether this person was already notified of this (ledger lookup)."""
    not_built("Watch notifications")


def send(db: Session, user: User | uuid.UUID, kind: str, *, subject_key: str, title: str, body: str | None = None,
         variant: str = "", link: str | None = None, data: dict[str, Any] | None = None,
         severity: str = "info") -> Notification | None:  # fmt: skip
    """Notify one person once per (subject, kind, variant): None when the ledger has it or the person doesn't want
    it. ``link`` is an in-app path (``/watch/releases/<id>``), never an external URL."""
    not_built("Watch notifications")


def run_digest(db: Session) -> dict[str, Any]:
    """``watch.digest``: the Watch digest for people whose frequency is due, rebuilt from durable rows (change
    events, transitions, reminders, discoveries) since their last digest. Returns counts."""
    not_built("The Watch digest")


__all__ = ["KINDS", "already_sent", "run_digest", "send"]
