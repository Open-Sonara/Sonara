"""B2 (monitoring): notification digests (§51.39). Notifications use the existing system (category
``collections``); people choose a frequency (``instant``, ``daily``, ``weekly``; server default
``collections.digest_frequency``, ``off`` meaning instant for everyone) and which events notify them (``EVENTS``).
While someone gets Collections as a digest, :func:`sonara.services.notifications.notify` holds the category's
notifications that this digest counts (:func:`summarizes`; anything else is sent at once, QD14); the hourly
``collections.digest`` pass sends one notification per person and period (``group_key`` ``collections-digest:<date>``)
counting what happened in their collections since the last one, from the durable collection history (so nothing is
lost when a worker restarts). Nothing is sent for an empty period. Bulk discovery never notifies per requirement.

Builders notify through :func:`notify` (it honours the person's event choices); the digest reads these history
actions: ``requirement_discovered`` (missing recordings found), ``recording_acquired``, ``acquisition_failed``,
``completed`` (an album or a collection) and ``replication_completed``.

Phase 37: releases and monitoring belong to Sonara Watch's one digest (``services/watch/notify.py``, WX29). This
digest no longer counts new and upcoming releases, artists monitored automatically, paused monitoring or catalog
services being unavailable (:data:`WATCH_EVENTS`); Collections notifications about them are sent at once. Release
announcements are Watch notifications, so a person's choices here offer :data:`PERSON_EVENTS`.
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
# What a person chooses in Collections → Notifications (``GET /me/collection-preferences``). Sonara Watch's
# notification settings own release news (Phase 37): ``upcoming_release`` no longer does anything for a person, so it
# isn't offered (a stored choice is kept and ignored; inside a profile it still silences Watch's announcements), and
# ``new_release`` here only covers new editions of the releases they monitor.
PERSON_LABELS = {"new_release": "New editions of releases you monitor"}
PERSON_EVENTS: tuple[tuple[str, str], ...] = tuple(
    (key, PERSON_LABELS.get(key, label)) for key, label in EVENTS if key != "upcoming_release"
)
PERIODS = {"daily": timedelta(days=1), "weekly": timedelta(days=7)}
SLACK = timedelta(minutes=10)  # the pass runs hourly: don't skip a period for a few minutes
MAX_PEOPLE = 500  # per run
# (event, one, many): the digest's lines, in this order
LINES: tuple[tuple[str, str, str], ...] = (
    ("missing_found", "1 missing recording found", "{n} missing recordings found"),
    ("acquisition_completed", "1 recording acquired", "{n} recordings acquired"),
    ("acquisition_failed", "1 acquisition failed", "{n} acquisitions failed"),
    ("album_completed", "1 album completed", "{n} albums completed"),
    ("collection_completed", "1 collection completed", "{n} collections completed"),
    ("replication_completed", "1 cloud replication completed", "{n} cloud replications completed"),
)
# events this digest counts: only notifications about these are held for it (QD14)
SUMMARIZED = frozenset(event for event, _, _ in LINES)
# release and monitoring events: Sonara Watch's digest summarizes those (Phase 37, WX29); sent at once here
WATCH_EVENTS = frozenset(
    {"new_release", "upcoming_release", "monitoring_started", "monitoring_paused", "provider_unavailable"}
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


def summarizes(data: dict[str, Any] | None) -> bool:
    """Whether this digest counts what a Collections notification says (only then may it be held for the digest;
    ``notifications.CATEGORY_HOOKS``)."""
    return bool(data) and str((data or {}).get("event") or "") in SUMMARIZED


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
    """What happened in the person's collections since ``since``, counted per event this digest summarizes (their
    muted events left out)."""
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
        if event is None or event in off or event not in SUMMARIZED:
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
