"""WN: private calendar feeds (§53.10). ``watch_calendar_feeds`` tokens follow the widget token pattern (SHA-256 hash
for lookup, an encrypted copy so the person can copy it again, a short prefix to recognize it, revocation, last
used). ``GET /public/calendar/{token}.ics`` (the ``/public`` router and limiter) serves hand-written RFC 5545 all-day
events: UID per release group, SEQUENCE bumped on date changes, day-precision releases only, no artwork, no stream,
download or storage links. Demo mode refuses feeds; revocation is immediate; ``watch.calendar_feeds_enabled`` and
``watch.max_calendar_feeds_per_user`` (``usage.check_cap(…, "calendar_feed")``) apply.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.watch.base import not_built


@dataclass(slots=True)
class CalendarFeedView:
    id: uuid.UUID
    name: str
    prefix: str
    filters: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None


def list_feeds(db: Session, user: User) -> list[CalendarFeedView]:
    """``GET /watch/calendar-feeds``: the person's feeds (revoked ones last)."""
    not_built("Calendar feeds")


def create(
    db: Session, user: User, *, name: str, filters: dict[str, Any] | None = None
) -> tuple[CalendarFeedView, str]:
    """``POST /watch/calendar-feeds``: a new feed and its token (shown once in the response's ``token`` and
    ``url``)."""
    not_built("Calendar feeds")


def revoke(db: Session, user: User, feed_id: uuid.UUID) -> None:
    """``DELETE /watch/calendar-feeds/{id}``: revoke now."""
    not_built("Calendar feeds")


def ics(db: Session, token: str) -> str:
    """The feed's ``text/calendar`` body (NotFound for an unknown or revoked token; nothing tells them apart)."""
    not_built("Calendar feeds")


__all__ = ["CalendarFeedView", "create", "ics", "list_feeds", "revoke"]
