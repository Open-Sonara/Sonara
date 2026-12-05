"""Sonara Watch (Phase 37), notifications, reminders and the calendar (WN): upcoming releases, the release calendar
(imprecise dates in "Sometime in …" bands), your release reminders, your private calendar feeds and how Watch
notifications reach you (``/watch/digest``). The feed itself is served by ``GET /public/calendar/{token}.ics``."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, Response, status

from sonara.api.deps import DB
from sonara.api.watch_common import Listener, out
from sonara.core.config import get_settings
from sonara.core.errors import ValidationFailed
from sonara.schemas.watch import WatchCalendarFeedIn, WatchReminderIn
from sonara.schemas.watch_notify import WatchDigestIn
from sonara.services.watch import calendar, calendar_feeds, notify, reminders

router = APIRouter(prefix="/watch", tags=["watch"])
Many = Annotated[list[str] | None, Query(max_length=20)]
MAX_DAYS = 400


def _filters(followed: bool | None, monitored: bool | None, genre: list[str] | None, label: list[str] | None,
             primary_type: list[str] | None, confirmed: bool | None, acquired: bool | None, missing: bool | None,
             videos: bool, artist_id: uuid.UUID | None) -> calendar.CalendarFilters:  # fmt: skip
    return calendar.CalendarFilters(followed=followed, monitored=monitored, genres=genre or [], labels=label or [],
                                    primary_types=primary_type or [], confirmed=confirmed, acquired=acquired,
                                    missing=missing, include_videos=videos, artist_id=artist_id)  # fmt: skip


@router.get("/upcoming")
def watch_upcoming(db: DB, user: Listener, days: Annotated[int, Query(ge=1, le=365)] = 90,
                   followed: bool | None = None, monitored: bool | None = None, genre: Many = None,
                   label: Many = None, primary_type: Many = None, confirmed: bool | None = None,
                   artist_id: uuid.UUID | None = None,
                   limit: Annotated[int, Query(ge=1, le=500)] = 100) -> dict[str, Any]:  # fmt: skip
    """Upcoming releases, soonest first (provisional dates after the dated ones of their period)."""
    filters = _filters(
        followed, monitored, genre, label, primary_type, confirmed, None, None, False, artist_id
    )
    return {"items": out(calendar.upcoming(db, user, days=days, filters=filters, limit=limit))}


@router.get("/calendar")
def watch_calendar(db: DB, user: Listener, start: date, end: date, followed: bool | None = None,
                   monitored: bool | None = None, genre: Many = None, label: Many = None, primary_type: Many = None,
                   confirmed: bool | None = None, acquired: bool | None = None, missing: bool | None = None,
                   videos: bool = False, artist_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    """Releases between two days (inclusive, in your time zone; at most about a year)."""
    if end < start or (end - start).days > MAX_DAYS:
        raise ValidationFailed({"end": [f"on or after start, at most {MAX_DAYS} days later"]})
    filters = _filters(followed, monitored, genre, label, primary_type, confirmed, acquired, missing, videos,
                       artist_id)  # fmt: skip
    return out(calendar.releases(db, user, start, end, filters))  # type: ignore[no-any-return]


@router.get("/reminders")
def watch_reminders(db: DB, user: Listener, state: str | None = None,
                    release_group_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
    """Your release reminders, soonest first."""
    items = reminders.list_reminders(db, user, state=state, release_group_id=release_group_id)
    return {"items": out(items)}


@router.post("/reminders", status_code=status.HTTP_201_CREATED)
def watch_reminder_create(body: WatchReminderIn, db: DB, user: Listener) -> dict[str, Any]:
    """Remind you of an upcoming release (offsets in days before; your defaults when left out)."""
    items = reminders.create(db, user, body.release_group_id, offsets=body.offsets)
    return {"items": out(items)}


@router.delete("/reminders/{reminder_id}", status_code=status.HTTP_204_NO_CONTENT)
def watch_reminder_delete(reminder_id: uuid.UUID, db: DB, user: Listener) -> Response:
    reminders.delete(db, user, reminder_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/calendar-feeds")
def watch_calendar_feeds(db: DB, user: Listener) -> dict[str, Any]:
    """Your private calendar feeds (tokens are shown once, when created)."""
    return {"items": out(calendar_feeds.list_feeds(db, user))}


@router.post("/calendar-feeds", status_code=status.HTTP_201_CREATED)
def watch_calendar_feed_create(
    body: WatchCalendarFeedIn, request: Request, db: DB, user: Listener
) -> dict[str, Any]:
    """A new private calendar feed: ``token`` and ``url`` are in this answer only."""
    view, token = calendar_feeds.create(db, user, name=body.name, filters=body.filters)
    base = (get_settings().public_url or "").rstrip("/")
    return {**out(view), "token": token, "url": f"{base}/api/v1/public/calendar/{token}.ics"}


@router.delete("/calendar-feeds/{feed_id}", status_code=status.HTTP_204_NO_CONTENT)
def watch_calendar_feed_revoke(feed_id: uuid.UUID, db: DB, user: Listener) -> Response:
    """Revoke a feed now (calendar apps get 404 from then on)."""
    calendar_feeds.revoke(db, user, feed_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/digest")
def watch_digest(db: DB, user: Listener) -> dict[str, Any]:
    """How Watch notifications reach you: ``frequency`` (instant, daily or weekly), ``chosen`` (None: the server's
    default), ``server_default``, ``available`` (the server offers digests) and ``muted``."""
    return notify.digest_settings(db, user)


@router.put("/digest")
def watch_digest_set(body: WatchDigestIn, db: DB, user: Listener) -> dict[str, Any]:
    """Choose instant, daily or weekly Watch notifications (null: the server's default)."""
    return notify.set_digest(db, user, body.frequency)
