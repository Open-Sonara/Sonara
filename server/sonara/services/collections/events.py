"""Collections' events: hook events (modules, event webhooks and Sonara Flow; ``HOOK_EVENTS``) and real-time events
for the web app (channel ``collection``).

Hook events about a collection go to its owner (``user`` scope); system collections emit without a person, so only
system workflows receive them. Payloads carry stable ids and names, never secrets, file paths or signed URLs.
Bulk work emits one event per collection and run (``count`` plus at most :data:`MAX_IDS` ids), never one per
requirement. Real-time events are snapshots: :func:`progress` sends at most one every :data:`PROGRESS_EVERY_S`
seconds per key; clients that reconnect refetch the REST state.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.models import Collection
from sonara.services import events as realtime
from sonara.services import hooks
from sonara.services.modules.manifest import HOOK_EVENTS

MAX_IDS = 100
PROGRESS_EVERY_S = 2
REALTIME = (
    "collection.progress",
    "collection.updated",
    "collection.review_changed",
    "collection.monitoring_changed",
)


def emit(db: Session, event_type: str, collection: Collection | None, payload: dict[str, Any], *,
         user_id: uuid.UUID | None = None) -> None:  # fmt: skip
    """Queue a hook event (delivered after commit). ``collection`` fills ``collection_id`` and the person (its
    owner); ``user_id`` overrides the person for events that aren't about one collection (artist monitoring)."""
    if event_type not in HOOK_EVENTS:
        raise ValueError(f"unknown hook event {event_type}")
    data = dict(payload)
    person = user_id
    if collection is not None:
        data.setdefault("collection_id", str(collection.id))
        person = person if person is not None else collection.owner_id
    if HOOK_EVENTS[event_type][0] == "system":
        person = None
    for key in ("requirement_ids", "track_ids"):
        if isinstance(data.get(key), list):
            data[key] = [str(v) for v in data[key][:MAX_IDS]]
    hooks.emit(db, event_type, data, user_id=person)


def publish(db: Session, collection: Collection, event_type: str, payload: dict[str, Any]) -> None:
    """A real-time event to the people who see the collection, after commit."""
    from sonara.services.collections.access import visible_user_ids

    if event_type not in REALTIME:
        raise ValueError(f"unknown collection event {event_type}")
    users = visible_user_ids(db, collection)
    if users:
        realtime.after_commit(db, users, event_type, {"collection_id": str(collection.id), **payload})


def publish_to(db: Session, user_ids: list[uuid.UUID], event_type: str, payload: dict[str, Any]) -> None:
    """A real-time event to these people after commit (monitoring changes, review queue changes)."""
    if event_type not in REALTIME:
        raise ValueError(f"unknown collection event {event_type}")
    if user_ids:
        realtime.after_commit(db, user_ids, event_type, payload)


def progress(
    db: Session, collection: Collection, key: str, payload: dict[str, Any], *, final: bool = False
) -> bool:
    """A throttled ``collection.progress`` snapshot (``key``: the job id, say). ``final`` always sends. Returns
    whether it was sent."""
    if not final:
        try:
            if not get_redis().set(f"collections:progress:{key}", "1", nx=True, ex=PROGRESS_EVERY_S):
                return False
        except Exception:  # Redis down: progress is best-effort
            return False
    publish(db, collection, "collection.progress", {"key": key, **payload, "final": final})
    return True
