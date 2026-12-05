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
* B5: ``shared``, ``imported``, ``exported``, ``cleanup``;
* Sonara Watch (Phase 37): the actions of ``services/watch/history.ACTIONS``, recorded through
  ``services/watch/history.record`` (which also sets ``release_group_id``).

``verified`` is true only for events backed by verified data (a requirement satisfied by a verified match, an
acquisition whose result was verified, a completion computed from a complete catalog): milestones count only those.
``details`` carries ids, names and counts, never file paths, storage keys, signed URLs or secrets.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import delete, select, tuple_
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.timeutil import utcnow
from sonara.models import Collection, CollectionHistory, CollectionMilestone, User

MERGE_WINDOW = timedelta(minutes=10)
# What each action reads as in the web app's activity list (B5); unknown actions show their name.
LABELS = {
    "created": "Collection created", "updated": "Collection updated", "paused": "Monitoring paused",
    "resumed": "Monitoring resumed", "archived": "Archived", "restored": "Restored", "deleted": "Deleted",
    "requirement_discovered": "Requirements discovered", "requirement_matched": "Requirements matched",
    "requirement_removed": "Requirements removed", "completed": "Collection completed",
    "incomplete": "Collection became incomplete", "preferred_edition_changed": "Preferred edition changed",
    "artist_monitored": "Artist monitored", "artist_unmonitored": "Artist no longer monitored",
    "release_discovered": "Release discovered", "requirement_excluded": "Recordings excluded",
    "requirement_restored": "Recordings restored", "monitoring_paused": "Monitoring paused",
    "monitoring_resumed": "Monitoring resumed", "profile_changed": "Profile changed",
    "recording_acquired": "Recordings acquired", "acquisition_requested": "Acquisition requested",
    "acquisition_failed": "Acquisition failed", "duplicate_avoided": "Duplicate acquisitions avoided",
    "replication_completed": "Cloud replication completed", "shared": "Sharing changed", "imported": "Imported",
    "exported": "Exported", "cleanup": "Media cleanup",
    # Phase 37 (Sonara Watch, services/watch/history.py)
    "followed": "Artist followed", "unfollowed": "Artist unfollowed", "enrolled": "Monitoring started automatically",
    "enrollment_proposed": "Monitoring suggested", "quota_reached": "Monitoring limit reached",
    "release_announced": "Release announced", "release_date_changed": "Release date changed",
    "release_delayed": "Release delayed", "release_cancelled": "Release cancelled",
    "release_available": "Release out", "older_release_discovered": "Older release found",
    "target_created": "Monitoring target added", "target_updated": "Monitoring target changed",
    "target_paused": "Monitoring target paused", "target_resumed": "Monitoring target resumed",
    "target_archived": "Monitoring target archived", "target_matched": "Monitoring target found something",
    "collaboration_discovered": "Collaboration found", "video_discovered": "Music video found",
    "playlist_changed": "External playlist changed", "reminder_created": "Reminder set",
    "reminder_sent": "Reminder sent", "reminder_rescheduled": "Reminder moved",
    "reminder_cancelled": "Reminder cancelled",
}  # fmt: skip


def record(db: Session, collection: Collection | None, action: str, *, actor_id: uuid.UUID | None = None,
           details: dict[str, Any] | None = None, verified: bool = False, merge: bool = False,
           user_id: uuid.UUID | None = None) -> CollectionHistory:  # fmt: skip
    """Add a history row (inside the caller's transaction). ``merge``: a row with the same collection, owner, action
    and actor from the last ten minutes counts one more instead (bursts such as many requirements matched in a run;
    ``details`` of the newest call replace the old ones). ``user_id`` defaults to the collection's owner; the
    collection's name is kept in ``details["name"]`` so the row still reads after the collection is deleted."""
    data = dict(details or {})
    owner = user_id if user_id is not None else (collection.owner_id if collection is not None else None)
    if collection is not None:
        data.setdefault("name", collection.name)
    if merge:
        # One person's burst only: rows without a collection or an actor (Sonara acting for someone) must never
        # count into another person's row, so the owner is part of the match (NULL matches NULL only).
        row = db.scalar(select(CollectionHistory).where(
            CollectionHistory.collection_id.is_(None) if collection is None
            else CollectionHistory.collection_id == collection.id,
            CollectionHistory.user_id.is_(None) if owner is None else CollectionHistory.user_id == owner,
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
            if verified:
                _milestones(db, row)
            return row
    row = CollectionHistory(collection_id=collection.id if collection is not None else None, user_id=owner,
                            actor_id=actor_id, action=action, verified=verified, details=data)  # fmt: skip
    db.add(row)
    db.flush()
    if verified:
        _milestones(db, row)
    return row


def _milestones(db: Session, row: CollectionHistory) -> None:
    """Verified rows may reach a milestone (B5): cheap, only for the few actions milestones read."""
    from sonara.services.collections import milestones

    if row.user_id is not None and row.action in milestones.ACTIONS:
        milestones.evaluate(db, row)


def _uuid(value: object) -> uuid.UUID:
    try:
        return uuid.UUID(str(value))
    except ValueError as exc:
        raise BadRequest("Invalid cursor.") from exc


def _when(value: object) -> datetime:
    try:
        return datetime.fromisoformat(str(value))
    except ValueError as exc:
        raise BadRequest("Invalid cursor.") from exc


def page(db: Session, collection: Collection, *, limit: int, cursor: str | None,
         actions: list[str] | None = None) -> tuple[list[CollectionHistory], str | None]:  # fmt: skip
    """B5: a collection's history, newest first (cursor on ``created_at``, ``id``); ``actions`` filters."""
    stmt = select(CollectionHistory).where(CollectionHistory.collection_id == collection.id)
    wanted = [a for a in (actions or []) if a]
    if wanted:
        stmt = stmt.where(CollectionHistory.action.in_(wanted[:50]))
    if cursor:
        at, ident = decode_cursor(cursor, 2)
        stmt = stmt.where(
            tuple_(CollectionHistory.created_at, CollectionHistory.id) < tuple_(_when(at), _uuid(ident))
        )
    rows = list(db.scalars(stmt.order_by(CollectionHistory.created_at.desc(), CollectionHistory.id.desc())
                           .limit(limit + 1)))  # fmt: skip
    nxt = None
    if len(rows) > limit:
        last = rows[limit - 1]
        nxt = encode_cursor([last.created_at.isoformat(), str(last.id)])
    return rows[:limit], nxt


def out(db: Session, rows: list[CollectionHistory]) -> list[dict[str, Any]]:
    """History rows as the API shows them: who did it (a name, or Sonara), what, how often, and its details (ids,
    names and counts only: ``record`` never stores paths, keys or secrets)."""
    actor_ids = {r.actor_id for r in rows if r.actor_id is not None}
    names = (
        {u.id: (u.display_name or u.username) for u in db.scalars(select(User).where(User.id.in_(actor_ids)))}
        if actor_ids
        else {}
    )
    return [{"id": str(r.id), "collection_id": str(r.collection_id) if r.collection_id else None,
             "action": r.action, "label": LABELS.get(r.action, r.action.replace("_", " ").capitalize()),
             "verified": r.verified, "count": r.count, "details": dict(r.details or {}),
             "actor": {"id": str(r.actor_id), "name": names.get(r.actor_id)} if r.actor_id else None,
             "created_at": r.created_at.isoformat(), "updated_at": r.updated_at.isoformat()}
            for r in rows]  # fmt: skip


def cleanup(db: Session, *, keep_days: int) -> int:
    """B5: delete history older than ``keep_days`` (settings ``history_days``) that no milestone references; returns
    how many rows went. Called daily by ``collections.cleanup``."""
    cutoff = utcnow() - timedelta(days=max(1, int(keep_days)))
    referenced = select(CollectionMilestone.history_id).where(CollectionMilestone.history_id.isnot(None))
    result = db.execute(delete(CollectionHistory).where(CollectionHistory.updated_at < cutoff,
                                                        CollectionHistory.id.notin_(referenced))
                        .returning(CollectionHistory.id)).all()  # fmt: skip
    return len(result)
