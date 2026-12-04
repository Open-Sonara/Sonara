"""Collection history (§51.37). :func:`record` is shared (every builder writes history through it); listing,
retention and Rewind's reading of it belong to the experience builder (B5).

Actions (``collection_history.action``), with the builder that records them:

* core: ``created``, ``updated``, ``paused``, ``resumed``, ``archived``, ``restored``, ``deleted``;
* B1: ``requirement_discovered``, ``requirement_matched``, ``requirement_removed``, ``completed``, ``incomplete``,
  ``preferred_edition_changed``;
* B2: ``artist_monitored``, ``artist_unmonitored``, ``release_discovered``, ``requirement_excluded``,
  ``requirement_restored``, ``monitoring_paused``, ``monitoring_resumed``, ``profile_changed``,
  ``provider_unavailable``;
* B3: ``recording_acquired``, ``acquisition_requested``, ``acquisition_failed``, ``duplicate_avoided``;
* B4: ``replication_completed``;
* B5: ``shared``, ``imported``, ``exported``, ``cleanup``.

``verified`` is true only for events backed by verified data (a requirement satisfied by a verified match, an
acquisition whose result was verified, a completion computed from a complete catalog): milestones count only those.
``details`` carries ids, names and counts, never file paths, storage keys, signed URLs or secrets.
"""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Collection, CollectionHistory
from sonara.services.collections.base import not_built

MERGE_WINDOW = timedelta(minutes=10)


def record(db: Session, collection: Collection | None, action: str, *, actor_id: uuid.UUID | None = None,
           details: dict[str, Any] | None = None, verified: bool = False, merge: bool = False,
           user_id: uuid.UUID | None = None) -> CollectionHistory:  # fmt: skip
    """Add a history row (inside the caller's transaction). ``merge``: a row with the same collection, action and
    actor from the last ten minutes counts one more instead (bursts such as many requirements matched in a run;
    ``details`` of the newest call replace the old ones). ``user_id`` defaults to the collection's owner; the
    collection's name is kept in ``details["name"]`` so the row still reads after the collection is deleted."""
    data = dict(details or {})
    owner = user_id if user_id is not None else (collection.owner_id if collection is not None else None)
    if collection is not None:
        data.setdefault("name", collection.name)
    if merge:
        row = db.scalar(select(CollectionHistory).where(
            CollectionHistory.collection_id == (collection.id if collection is not None else None),
            CollectionHistory.action == action,
            CollectionHistory.actor_id.is_(None) if actor_id is None else CollectionHistory.actor_id == actor_id,
            CollectionHistory.updated_at >= utcnow() - MERGE_WINDOW,
        ).order_by(CollectionHistory.updated_at.desc()).limit(1).with_for_update(skip_locked=True))  # fmt: skip
        if row is not None:
            row.count += 1
            row.details = data
            row.verified = row.verified or verified
            row.updated_at = utcnow()
            db.flush()
            return row
    row = CollectionHistory(collection_id=collection.id if collection is not None else None, user_id=owner,
                            actor_id=actor_id, action=action, verified=verified, details=data)  # fmt: skip
    db.add(row)
    db.flush()
    return row


def page(db: Session, collection: Collection, *, limit: int, cursor: str | None,
         actions: list[str] | None = None) -> tuple[list[CollectionHistory], str | None]:  # fmt: skip
    """B5: a collection's history, newest first (cursor on ``created_at``, ``id``); ``actions`` filters."""
    not_built("Collection history")


def cleanup(db: Session, *, keep_days: int) -> int:
    """B5: delete history older than ``keep_days`` (settings ``history_days``) that no milestone references; returns
    how many rows went. Called daily by ``collections.cleanup``."""
    not_built("Collection history retention")
