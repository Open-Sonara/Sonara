"""WN: private calendar feeds (§53.10). ``watch_calendar_feeds`` keeps only a token's SHA-256 hash (for lookup), a
short prefix to recognize it, revocation and when it was last used: the address is shown once, when the feed is
created, and can't be shown again (migration 0076 dropped the encrypted copy). ``GET /public/calendar/{token}.ics``
(the ``/public`` router and limiter) serves hand-written RFC 5545 all-day events: UID per release group, SEQUENCE bumped on date changes, day-precision releases only, no artwork, no stream,
download or storage links. Demo mode refuses feeds; revocation is immediate; ``watch.calendar_feeds_enabled`` and
``watch.max_calendar_feeds_per_user`` (``usage.check_cap(…, "calendar_feed")``) apply.

A feed shows what its owner may see at the time it is fetched: their follows, monitored artists and releases,
reminded releases, and their content restrictions. A revoked or unknown token, an owner who was deactivated or lost
``library.stream``, and feeds turned off on the server all answer the same 404. Releases known only to a month or a
year aren't in feeds (a calendar event needs a day); cancelled and withdrawn releases stay as cancelled events so
subscribed calendars remove them.
"""

from __future__ import annotations

import hashlib
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.sql import in_values
from sonara.core.text import plain_text
from sonara.models import ReleaseDateHistory, User, WatchCalendarFeed
from sonara.models.collections import RELEASE_PRIMARY_TYPES as PRIMARY_TYPES
from sonara.services import demo
from sonara.services.watch import calendar, clock, usage
from sonara.services.watch.base import settings
from sonara.services.watch.types import ReleaseSummary

PREFIX = "cal_"
PAST_DAYS = 30  # releases this many days back stay in the feed
AHEAD_DAYS = 365
REFRESH = "PT12H"
USED_EVERY = timedelta(minutes=5)  # last_used_at is written at most this often
MAX_LINE = 75  # octets per line before folding (RFC 5545 §3.1)
TYPE_NAMES = {"album": "Album", "single": "Single", "ep": "EP", "broadcast": "Broadcast"}


class FeedFilters(BaseModel):
    """What one feed shows (all of the person's releases by default)."""

    model_config = ConfigDict(extra="forbid")

    followed_only: bool = False
    monitored_only: bool = False
    primary_types: list[str] = Field(default_factory=list, max_length=len(PRIMARY_TYPES))
    genres: list[str] = Field(default_factory=list, max_length=20)
    labels: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("primary_types")
    @classmethod
    def _types(cls, value: list[str]) -> list[str]:
        out = [v.strip().lower() for v in value]
        if any(v not in PRIMARY_TYPES for v in out):
            raise ValueError(f"one of {', '.join(PRIMARY_TYPES)}")
        return list(dict.fromkeys(out))

    @field_validator("genres", "labels")
    @classmethod
    def _words(cls, value: list[str]) -> list[str]:
        out = [plain_text(v, 100) for v in value]
        return list(dict.fromkeys(v for v in out if v))

    def to_calendar(self) -> calendar.CalendarFilters:
        return calendar.CalendarFilters(followed=True if self.followed_only else None,
                                        monitored=True if self.monitored_only else None,
                                        genres=list(self.genres), labels=list(self.labels),
                                        primary_types=list(self.primary_types))  # fmt: skip


@dataclass(slots=True)
class CalendarFeedView:
    id: uuid.UUID
    name: str
    prefix: str
    filters: dict[str, Any] = field(default_factory=dict)
    created_at: datetime | None = None
    last_used_at: datetime | None = None
    revoked_at: datetime | None = None


def _hash(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def _filters(raw: dict[str, Any] | None) -> FeedFilters:
    try:
        return FeedFilters.model_validate(raw or {})
    except ValidationError as exc:
        raise ValidationFailed({"filters": [str(e["msg"]) for e in exc.errors()]}) from exc


def _stored(raw: dict[str, Any] | None) -> FeedFilters:
    try:
        return FeedFilters.model_validate(raw or {})
    except ValidationError:
        return FeedFilters()


def _view(feed: WatchCalendarFeed) -> CalendarFeedView:
    return CalendarFeedView(id=feed.id, name=feed.name, prefix=feed.prefix,
                            filters=_stored(feed.filters).model_dump(mode="json"), created_at=feed.created_at,
                            last_used_at=feed.last_used_at, revoked_at=feed.revoked_at)  # fmt: skip


def list_feeds(db: Session, user: User) -> list[CalendarFeedView]:
    """``GET /watch/calendar-feeds``: the person's feeds (revoked ones last). Tokens are never listed."""
    rows = db.scalars(select(WatchCalendarFeed).where(WatchCalendarFeed.user_id == user.id).order_by(
        WatchCalendarFeed.revoked_at.is_not(None), WatchCalendarFeed.created_at.desc(), WatchCalendarFeed.id))  # fmt: skip
    return [_view(f) for f in rows]


def create(
    db: Session, user: User, *, name: str, filters: dict[str, Any] | None = None
) -> tuple[CalendarFeedView, str]:
    """``POST /watch/calendar-feeds``: a new feed and its token (shown once in the response's ``token`` and
    ``url``)."""
    demo.refuse(user, "public_sharing")
    if not settings(db).calendar_feeds_enabled:
        raise Conflict(
            "Calendar feeds are turned off on this server.", details={"setting": "calendar_feeds_enabled"}
        )
    chosen = _filters(filters)
    label = plain_text(name, 100)
    if not label:
        raise ValidationFailed({"name": ["give the feed a name"]})
    usage.check_cap(db, user, "calendar_feed")
    token = PREFIX + secrets.token_urlsafe(24)
    # only the hash is kept: the address is in this answer only, never recoverable from the server
    feed = WatchCalendarFeed(user_id=user.id, name=label, token_hash=_hash(token), prefix=token[:10],
                             filters=chosen.model_dump(mode="json"))  # fmt: skip
    db.add(feed)
    db.flush()
    return _view(feed), token


def revoke(db: Session, user: User, feed_id: uuid.UUID) -> None:
    """``DELETE /watch/calendar-feeds/{id}``: revoke now (the address stops working at once). Revoking a revoked feed
    removes it from the list."""
    feed = db.get(WatchCalendarFeed, feed_id)
    if feed is None or feed.user_id != user.id:
        raise NotFound("Calendar feed not found.")
    if feed.revoked_at is not None:
        db.delete(feed)
    else:
        feed.revoked_at = clock.now()
    db.flush()


def _resolve(db: Session, token: str) -> tuple[WatchCalendarFeed, User]:
    feed = db.scalar(select(WatchCalendarFeed).where(WatchCalendarFeed.token_hash == _hash(token))) \
        if token.startswith(PREFIX) and len(token) <= 200 else None  # fmt: skip
    owner = db.get(User, feed.user_id) if feed is not None else None
    if feed is None or feed.revoked_at is not None or owner is None or not owner.is_active \
            or not owner.has_permission("library.stream") or not settings(db).calendar_feeds_enabled:  # fmt: skip
        raise NotFound("Calendar feed not found.")
    now = clock.now()
    if feed.last_used_at is None or now - feed.last_used_at > USED_EVERY:
        db.execute(update(WatchCalendarFeed).where(WatchCalendarFeed.id == feed.id).values(last_used_at=now))
    return feed, owner


# --- RFC 5545 -----------------------------------------------------------------------------------------------------


def escape(value: str) -> str:
    """TEXT value escaping (RFC 5545 §3.3.11): backslash, semicolon, comma and newlines; other control characters
    dropped."""
    out = value.replace("\\", "\\\\").replace(";", "\\;").replace(",", "\\,")
    out = out.replace("\r\n", "\n").replace("\r", "\n").replace("\n", "\\n")
    return "".join(c for c in out if c >= " " or c == "\t")


def fold(line: str) -> str:
    """Fold a content line at 75 octets (continuations start with one space), never inside a UTF-8 character."""
    data = line.encode("utf-8")
    if len(data) <= MAX_LINE:
        return line
    parts: list[str] = []
    start, limit = 0, MAX_LINE
    while start < len(data):
        end = min(start + limit, len(data))
        while end < len(data) and (data[end] & 0xC0) == 0x80:  # don't split a character
            end -= 1
        parts.append(data[start:end].decode("utf-8"))
        start, limit = end, MAX_LINE - 1
    return "\r\n ".join(parts)


def _stamp(at: datetime) -> str:
    return at.astimezone(UTC).strftime("%Y%m%dT%H%M%SZ")


def _event(release: ReleaseSummary, day: date, sequence: int, stamp: str) -> list[str]:
    title = plain_text(release.title, 200) or "Untitled release"
    artist = plain_text(release.artist_name, 200)
    kind = TYPE_NAMES.get(release.primary_type or "", "Release")
    ended = release.lifecycle in ("cancelled", "withdrawn")
    tentative = release.date_confidence in calendar.UNCERTAIN or release.lifecycle == "unconfirmed"
    if ended:
        status, note = "CANCELLED", f"{kind} · {release.lifecycle}"
    elif tentative:
        status, note = "TENTATIVE", f"{kind} · the date isn't confirmed yet"
    else:
        status, note = "CONFIRMED", f"{kind} · expected {calendar.date_text(release.date, 'day')}"
    summary = f"{artist} – {title}" if artist else title  # noqa: RUF001 - an en dash
    return ["BEGIN:VEVENT", f"UID:{release.release_group_id}@sonara", f"DTSTAMP:{stamp}",
            f"DTSTART;VALUE=DATE:{day.strftime('%Y%m%d')}",
            f"DTEND;VALUE=DATE:{(day + timedelta(days=1)).strftime('%Y%m%d')}", f"SEQUENCE:{sequence}",
            f"SUMMARY:{escape(summary)}", f"DESCRIPTION:{escape(note)}", f"STATUS:{status}", "TRANSP:TRANSPARENT",
            "END:VEVENT"]  # fmt: skip


def _sequences(db: Session, ids: list[uuid.UUID]) -> dict[uuid.UUID, int]:
    if not ids:
        return {}
    return {g: int(n) for g, n in db.execute(
        select(ReleaseDateHistory.release_group_id, func.count()).where(
            in_values(ReleaseDateHistory.release_group_id, ids), ReleaseDateHistory.edition_id.is_(None))
        .group_by(ReleaseDateHistory.release_group_id))}  # fmt: skip


def ics(db: Session, token: str) -> str:
    """The feed's ``text/calendar`` body (NotFound for an unknown or revoked token; nothing tells them apart)."""
    feed, owner = _resolve(db, token)
    today = clock.today_for(db, owner)
    view = calendar.releases(db, owner, today - timedelta(days=PAST_DAYS), today + timedelta(days=AHEAD_DAYS),
                             _stored(feed.filters).to_calendar())  # fmt: skip
    dated = [(day.day, r) for day in view.days for r in day.releases]  # day dates only (bands aren't events)
    sequences = _sequences(db, [r.release_group_id for _, r in dated])
    stamp = _stamp(clock.now())
    lines = ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Sonara//Release calendar//EN", "CALSCALE:GREGORIAN",
             "METHOD:PUBLISH", f"X-WR-CALNAME:{escape(plain_text(feed.name, 100) or 'Releases')}",
             f"X-WR-TIMEZONE:{view.timezone}", f"REFRESH-INTERVAL;VALUE=DURATION:{REFRESH}",
             f"X-PUBLISHED-TTL:{REFRESH}"]  # fmt: skip
    for day, release in dated:
        bump = 1 if release.lifecycle in ("cancelled", "withdrawn") else 0
        lines.extend(_event(release, day, sequences.get(release.release_group_id, 0) + bump, stamp))
    lines.append("END:VCALENDAR")
    return "".join(fold(line) + "\r\n" for line in lines)


__all__ = ["CalendarFeedView", "FeedFilters", "create", "escape", "fold", "ics", "list_feeds", "revoke"]
