"""Sonara Watch's events: hook events (modules, event webhooks and Sonara Flow; ``HOOK_EVENTS``) and real-time
events for the web app (channel ``watch``).

* **System events** (:data:`SYSTEM`) are about the shared catalog (a release's date, lifecycle, a change, a provider
  failing, a budget reached): sent once however many people monitor it, without a person. People receive them in
  their webhooks and workflows only with ``collections.use`` (``hooks.EVENT_PERMISSIONS``); modules need
  ``library:read``.
* **User events** (:data:`USER`) are one person's (their monitoring paused, their reminder, their discovery search's
  match, their external playlist's change): they reach only that person's webhooks and workflows (and modules
  they share activity with). Never send a person's follows, targets or reminders as a system event.

Payloads carry stable ids (release group, edition, artist, MusicBrainz ids, target, reminder, subscription, change
event), dates, states and counts; never URLs, file paths, tokens, credentials or listening data — :func:`emit_system`
and :func:`emit_user` refuse keys that look like those (the guard Quality uses, WX28). Lists of ids are capped at
:data:`MAX_IDS` with ``count`` kept.

Real-time events (:data:`REALTIME`) go to the people concerned only (``user_ids``); the channel needs
``library.stream`` (API keys: ``library:read``). They are hints to refetch, never the source of truth.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy.orm import Session

from sonara.services import events as realtime
from sonara.services import hooks
from sonara.services.modules.manifest import HOOK_EVENTS

MAX_IDS = 100
SYSTEM = (
    "watch.release_date_changed",
    "watch.release_delayed",
    "watch.release_cancelled",
    "watch.release_available",
    "watch.catalog_changed",
    "watch.collaboration_discovered",
    "watch.music_video_discovered",
    "watch.monitoring_failed",
    "watch.quota_reached",
)
USER = (
    "watch.monitoring_paused",
    "watch.monitoring_resumed",
    "watch.release_approaching",
    "watch.release_due",
    "watch.discovery_matched",
    "watch.playlist_changed",
)
REALTIME = (
    "watch.progress",  # {job_id, kind, state, progress}: a Watch job (collection_jobs watch_*), throttled
    "watch.release_changed",  # {release_group_ids, count, change}: dates or lifecycles changed (batched per pass)
    "watch.discoveries_changed",  # {count, kinds}: the person's Discovery Inbox has new items
    "watch.reminder_due",  # {reminder_id, release_group_id, offset_days}
    "watch.monitoring_changed",  # {followed_artist_id | target_id, state}: the person's monitoring changed
    "watch.radar_updated",  # {playlist_id, generator}: a generated playlist was refreshed
)
_FORBIDDEN_KEYS = ("path", "relative_path", "url", "signed_url", "presigned_url", "token", "secret", "password",
                   "credential", "listening", "plays", "play_count", "history")  # fmt: skip
_ID_LISTS = ("release_group_ids", "edition_ids", "artist_ids", "target_ids", "track_ids", "item_keys")


def clean(payload: dict[str, Any]) -> dict[str, Any]:
    """The payload as sent: UUIDs and dates as strings, id lists capped; refuses forbidden keys (ValueError)."""
    data: dict[str, Any] = {}
    for key, value in payload.items():
        lowered = key.lower()
        if any(lowered == bad or lowered.endswith(f"_{bad}") for bad in _FORBIDDEN_KEYS):
            raise ValueError(f"watch event payloads never carry {key!r}")
        if isinstance(value, uuid.UUID):
            value = str(value)
        elif isinstance(value, datetime | date):
            value = value.isoformat()
        if key in _ID_LISTS and isinstance(value, list | tuple):
            data.setdefault("count", len(value))
            value = [str(v) for v in list(value)[:MAX_IDS]]
        data[key] = value
    return data


def emit_system(db: Session, event_type: str, payload: dict[str, Any]) -> None:
    """Queue a shared-catalog hook event (delivered after commit; no person)."""
    if event_type not in SYSTEM or event_type not in HOOK_EVENTS:
        raise ValueError(f"unknown watch system event {event_type}")
    hooks.emit(db, event_type, clean(payload), user_id=None)


def emit_user(db: Session, event_type: str, user_id: uuid.UUID, payload: dict[str, Any]) -> None:
    """Queue one person's hook event (their webhooks and workflows only)."""
    if event_type not in USER or event_type not in HOOK_EVENTS:
        raise ValueError(f"unknown watch user event {event_type}")
    hooks.emit(db, event_type, clean(payload), user_id=user_id)


def publish(db: Session, user_ids: list[uuid.UUID], event_type: str, payload: dict[str, Any]) -> None:
    """A real-time event to these people after commit (nothing is sent on rollback or to nobody)."""
    if event_type not in REALTIME:
        raise ValueError(f"unknown watch real-time event {event_type}")
    if user_ids:
        realtime.after_commit(db, list(user_ids), event_type, clean(payload))


__all__ = ["MAX_IDS", "REALTIME", "SYSTEM", "USER", "clean", "emit_system", "emit_user", "publish"]
