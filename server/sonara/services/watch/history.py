"""Sonara Watch's activity log: ``collection_history`` rows with Watch's actions (decisions 9), recorded through
:func:`record` so they carry the release they're about (``release_group_id``) and stay one person's.

Actions and who records them (``ACTIONS``; labels for the web app are in ``collections/history.LABELS``):

* WE: ``followed``, ``unfollowed``, ``monitoring_paused``, ``monitoring_resumed`` (``details.reason`` ``person`` or
  ``cap``), ``enrolled``, ``enrollment_proposed``, ``quota_reached``;
* WR: ``release_announced``, ``release_date_changed``, ``release_delayed``, ``release_cancelled``,
  ``release_available``, ``older_release_discovered``;
* WS: ``target_created``, ``target_updated``, ``target_paused``, ``target_resumed``, ``target_archived``,
  ``target_matched``, ``collaboration_discovered``;
* WM: ``video_discovered``, ``playlist_changed``;
* WN: ``reminder_created``, ``reminder_sent``, ``reminder_rescheduled``, ``reminder_cancelled``.

Existing Collections actions (``artist_monitored``, ``artist_unmonitored``, ``release_discovered``,
``profile_changed``, ``provider_unavailable`` …) keep being recorded by Collections' own code.
``details`` carries ids, names, dates and counts only: never URLs, file paths, tokens or listening data (refused).
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Collection, CollectionHistory
from sonara.services.collections import history as collection_history

ACTIONS = (
    "followed", "unfollowed", "monitoring_paused", "monitoring_resumed", "enrolled", "enrollment_proposed",
    "quota_reached",
    "release_announced", "release_date_changed", "release_delayed", "release_cancelled", "release_available",
    "older_release_discovered",
    "target_created", "target_updated", "target_paused", "target_resumed", "target_archived", "target_matched",
    "collaboration_discovered",
    "video_discovered", "playlist_changed",
    "reminder_created", "reminder_sent", "reminder_rescheduled", "reminder_cancelled",
)  # fmt: skip
_FORBIDDEN = ("url", "path", "token", "secret", "password", "credential", "listening", "plays")


def record(db: Session, action: str, *, user_id: uuid.UUID | None, actor_id: uuid.UUID | None = None,
           collection: Collection | None = None, release_group_id: uuid.UUID | None = None,
           details: dict[str, Any] | None = None, verified: bool = False,
           merge: bool = False) -> CollectionHistory:  # fmt: skip
    """Add (or, with ``merge``, count into a recent identical) history row for one person (``user_id``; None only
    for server-wide rows such as a provider failing). ``actor_id`` None means Sonara did it."""
    if action not in ACTIONS:
        raise ValueError(f"unknown watch history action {action}")
    data = dict(details or {})
    for key in data:
        lowered = key.lower()
        if any(lowered == bad or lowered.endswith(f"_{bad}") for bad in _FORBIDDEN):
            raise ValueError(f"watch history never stores {key!r}")
    if release_group_id is not None:
        data.setdefault("release_group_id", str(release_group_id))
    row = collection_history.record(db, collection, action, actor_id=actor_id, details=data, verified=verified,
                                    merge=merge, user_id=user_id)  # fmt: skip
    if release_group_id is not None and row.release_group_id != release_group_id:
        row.release_group_id = release_group_id
        db.flush()
    return row


__all__ = ["ACTIONS", "record"]
