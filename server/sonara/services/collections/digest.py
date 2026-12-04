"""B2 (monitoring): notification digests (§51.39). Notifications use the existing system (category
``collections``); people choose a frequency (``instant``, ``daily``, ``weekly``; server default
``collections.digest_frequency``, ``off`` meaning instant for everyone) and which events notify them (``EVENTS``).
While someone gets Collections as a digest, :func:`sonara.services.notifications.notify` holds the category's
instant notifications; the hourly ``collections.digest`` pass sends one notification per person and period
(``group_key`` ``collections-digest:<date>``) counting what happened in their collections since the last one, from
the durable collection history (so nothing is lost when a worker restarts). Nothing is sent for an empty period.
Bulk discovery never notifies per requirement.

Builders notify through :func:`notify` (it honours the person's event choices); the digest reads these history
actions: ``release_discovered`` (new or upcoming release), ``requirement_discovered`` (missing recordings found),
``recording_acquired``, ``acquisition_failed``, ``completed`` (an album or a collection), ``replication_completed``,
``artist_monitored`` with origin ``enrollment``, ``monitoring_paused`` and ``provider_unavailable``.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Collection, CollectionHistory, User
from sonara.services.collections.base import settings

EVENTS: tuple[tuple[str, str], ...] = (
    ("new_release", "New releases of artists you monitor"),
    ("upcoming_release", "Upcoming releases announced"),
    ("missing_found", "Missing recordings found"),
    ("approval_required", "Acquisitions waiting for approval"),
    ("acquisition_completed", "Recordings acquired"),
    ("acquisition_failed", "Acquisitions that failed"),
    ("album_completed", "Albums completed"),
    ("collection_completed", "Collections completed"),
    ("review_required", "Collections that need your review"),
    ("quota_reached", "Storage or acquisition limits reached"),
    ("replication_completed", "Cloud replication completed"),
    ("monitoring_started", "Artists monitored automatically"),
    ("monitoring_paused", "Monitoring paused"),
    ("provider_unavailable", "Catalog services unavailable"),
)
EVENT_KEYS = frozenset(k for k, _ in EVENTS)
PERIODS = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}
SLACK = timedelta(minutes=10)  # the pass runs hourly: don't skip a period for a few minutes
MAX_PEOPLE = 500  # per run
# (event, one, many): the digest's lines, in this order
LINES: tuple[tuple[str, str, str], ...] = (
    ("new_release", "1 new release from an artist you monitor", "{n} new releases from artists you monitor"),
    ("upcoming_release", "1 upcoming release announced", "{n} upcoming releases announced"),
    ("missing_found", "1 missing recording found", "{n} missing recordings found"),
    ("acquisition_completed", "1 recording acquired", "{n} recordings acquired"),
    ("acquisition_failed", "1 acquisition failed", "{n} acquisitions failed"),
    ("album_completed", "1 album completed", "{n} albums completed"),
    ("collection_completed", "1 collection completed", "{n} collections completed"),
    ("replication_completed", "1 cloud replication completed", "{n} cloud replications completed"),
    ("monitoring_started", "1 artist monitored automatically", "{n} artists monitored automatically"),
    ("monitoring_paused", "Monitoring paused for 1 artist", "Monitoring paused for {n} artists"),
    ("provider_unavailable", "1 catalog service unavailable", "{n} catalog service problems"),
)


def disabled_events(db: Session, user_id: uuid.UUID) -> set[str]:
    from sonara.services.collections import monitoring

    return set(monitoring.prefs(db, user_id).get("events_off") or [])


def notify(db: Session, user_id: uuid.UUID, event: str, title: str, body: str = "", *,
           data: dict[str, Any] | None = None, group_key: str | None = None) -> bool:  # fmt: skip
    """A Collections notification for one person, unless they turned this event off; held for their digest when
    they get Collections as one. Returns whether it was sent now."""
    from sonara.services import notifications

    if event not in EVENT_KEYS:
        raise ValueError(f"unknown Collections event {event}")
    if event in disabled_events(db, user_id):
        return False
    row = notifications.notify(db, user_id, "collections", title, body, data={**(data or {}), "event": event},
                               group_key=group_key)  # fmt: skip
    return row is not None


def _event_of(row: CollectionHistory, kinds: dict[uuid.UUID, str]) -> str | None:
    details = row.details or {}
    if row.action == "release_discovered":
        return "upcoming_release" if details.get("upcoming") else "new_release"
    if row.action == "completed":
        kind = kinds.get(row.collection_id) if row.collection_id else details.get("kind")
        return "album_completed" if kind in ("release", "release_group") else "collection_completed"
    if row.action == "artist_monitored":
        return "monitoring_started" if details.get("origin") == "enrollment" else None
    return {"requirement_discovered": "missing_found", "recording_acquired": "acquisition_completed",
            "acquisition_failed": "acquisition_failed", "replication_completed": "replication_completed",
            "monitoring_paused": "monitoring_paused", "provider_unavailable": "provider_unavailable"}.get(row.action)  # fmt: skip


def summary(db: Session, user_id: uuid.UUID, since: datetime) -> dict[str, int]:
    """What happened in the person's collections since ``since``, counted per event (their muted events left out)."""
    rows = list(db.scalars(select(CollectionHistory).where(CollectionHistory.user_id == user_id,
                                                           CollectionHistory.created_at > since)))  # fmt: skip
    ids = {r.collection_id for r in rows if r.collection_id}
    kinds = (
        {c.id: c.kind for c in db.scalars(select(Collection).where(Collection.id.in_(ids)))} if ids else {}
    )
    off = disabled_events(db, user_id)
    counts: dict[str, int] = {}
    for row in rows:
        event = _event_of(row, kinds)
        if event is None or event in off:
            continue
        raw = (row.details or {}).get("count")
        n = raw if isinstance(raw, int) and not isinstance(raw, bool) and raw > 0 else row.count
        counts[event] = counts.get(event, 0) + n
    return counts


def text(counts: dict[str, int]) -> str:
    lines = [(one if counts[event] == 1 else many.format(n=counts[event])) for event, one, many in LINES
             if counts.get(event)]  # fmt: skip
    return " · ".join(lines)


def _when(value: Any) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


def run(db: Session) -> dict[str, Any]:
    """The scheduled pass (``collections.digest``). Returns counts."""
    from sonara.services import notifications
    from sonara.services.collections import monitoring

    if settings(db).digest_frequency == "off":
        return {"skipped": "digests_off"}
    now = utcnow()
    people = list(db.scalars(select(CollectionHistory.user_id).where(
        CollectionHistory.user_id.isnot(None), CollectionHistory.created_at >= now - PERIODS["weekly"],
    ).group_by(CollectionHistory.user_id).limit(MAX_PEOPLE)))  # fmt: skip
    result = {"people": 0, "sent": 0, "empty": 0}
    for user_id in [p for p in people if p is not None]:
        user = db.get(User, user_id)
        if user is None or not user.is_active or not user.has_permission("collections.use"):
            continue
        frequency = notifications.frequency(db, user_id, "collections")
        if frequency not in PERIODS:
            continue
        data = monitoring.prefs(db, user_id)
        last = _when(data.get("digest_sent_at"))
        period = PERIODS[frequency]
        if last is not None and now - last < period - SLACK:
            continue
        result["people"] += 1
        counts = summary(db, user_id, last or now - period)
        data["digest_sent_at"] = now.isoformat()
        monitoring.save_prefs(db, user_id, data)
        if not counts:
            result["empty"] += 1
            continue
        title = "Your collections today" if frequency == "daily" else "Your collections this week"
        notifications.notify(db, user_id, "collections", title, text(counts),
                             data={"digest": True, "frequency": frequency, "counts": counts,
                                   "since": (last or now - period).isoformat()},
                             group_key=f"collections-digest:{date.today().isoformat()}", digest=True)  # fmt: skip
        result["sent"] += 1
    return result
