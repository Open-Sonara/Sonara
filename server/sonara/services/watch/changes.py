"""WR: catalog change events and release date history (§53.16, §53.8). The two writers are implemented here by the
foundation so every store function (WR's ``collections/catalog.py``, WS's feeds and collaborations, WM's videos)
writes the same shape; the classification, the queries and the Discovery Inbox source are WR's.

* :func:`record` inserts one ``catalog_change_events`` row unless its ``dedupe_key`` exists (``ON CONFLICT DO
  NOTHING``): the same change seen again (another provider, another monitor, a retried pass) is one event.
* :func:`record_date` writes ``release_date_history`` before a release group's or edition's date is overwritten (only
  when the value actually changes) with both precisions, so conflicts and delays stay visible.

Change events are shared facts: no person, no listening data, no URLs. ``title`` is passed through
``core/text.plain_text``. Classification (WR): ``addition`` (a new edition, track or recording on something known),
``update`` (a field changed), ``removal`` (an external listing went; owned music is never touched), ``correction``
(a provider corrected a value without a real change), ``lifecycle`` (a transition, ``field`` lifecycle),
``announcement`` (an unconfirmed release, e.g. from a feed), ``collaboration``, ``video``, ``version`` (an alternative
version of a monitored composition). ``is_new_release`` is true only for releases that are actually new — an older
release indexed late is an ``addition`` with ``is_new_release`` false (WC33).
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.text import plain_text
from sonara.models import CatalogChangeEvent, ReleaseDateHistory, User
from sonara.models.watch import CHANGE_SUBJECTS, CHANGE_TYPES, DATE_CONFIDENCES
from sonara.services.watch import clock
from sonara.services.watch.base import Page, not_built
from sonara.services.watch.types import ChangeEventView, DateChange, InboxItem, date_precision

MAX_KEY = 200


def dedupe_key(*parts: object) -> str:
    """A change event's dedupe key from its identifying parts (``change_type``, the subject id, the field, the new
    value …): joined with ``|``; longer than 200 characters → the first part plus a SHA-256 of the whole."""
    raw = "|".join("" if p is None else str(p) for p in parts)
    if len(raw) <= MAX_KEY:
        return raw
    head = "" if not parts or parts[0] is None else str(parts[0])[:64]
    return f"{head}|sha256:{hashlib.sha256(raw.encode()).hexdigest()}"


def record(db: Session, *, change_type: str, subject_kind: str, key: str, title: str | None = None,
           field: str | None = None, old_value: Any = None, new_value: Any = None, provider: str | None = None,
           source_kind: str | None = None, source_id: str | None = None, confidence: str | None = None,
           is_new_release: bool = False, artist_id: uuid.UUID | None = None,
           musicbrainz_artist_id: uuid.UUID | None = None, release_group_id: uuid.UUID | None = None,
           edition_id: uuid.UUID | None = None, track_id: uuid.UUID | None = None,
           external_recording_id: uuid.UUID | None = None, music_video_id: uuid.UUID | None = None,
           details: dict[str, Any] | None = None, observed_at: datetime | None = None) -> uuid.UUID | None:  # fmt: skip
    """Insert one change event; returns its id, or None when an event with ``key`` (see :func:`dedupe_key`) already
    exists. ``old_value``/``new_value`` and ``details`` must be JSON-serializable (ids, names, dates, counts)."""
    if change_type not in CHANGE_TYPES:
        raise ValueError(f"unknown change type {change_type}")
    if subject_kind not in CHANGE_SUBJECTS:
        raise ValueError(f"unknown change subject {subject_kind}")
    if confidence is not None and confidence not in DATE_CONFIDENCES:
        raise ValueError(f"unknown confidence {confidence}")
    if not key or len(key) > MAX_KEY:
        raise ValueError("a dedupe key of 1 to 200 characters")
    values = {
        "id": uuid.uuid4(), "change_type": change_type, "subject_kind": subject_kind, "dedupe_key": key,
        "title": plain_text(title, 500) or None if title is not None else None, "field": field,
        "old_value": old_value, "new_value": new_value, "provider": provider, "source_kind": source_kind,
        "source_id": source_id[:200] if source_id else source_id, "confidence": confidence,
        "is_new_release": is_new_release, "artist_id": artist_id, "musicbrainz_artist_id": musicbrainz_artist_id,
        "release_group_id": release_group_id, "edition_id": edition_id, "track_id": track_id,
        "external_recording_id": external_recording_id, "music_video_id": music_video_id,
        "details": dict(details or {}), "observed_at": observed_at or clock.now(),
    }  # fmt: skip
    stmt = (insert(CatalogChangeEvent).values(**values)
            .on_conflict_do_nothing(index_elements=["dedupe_key"]).returning(CatalogChangeEvent.id))  # fmt: skip
    return db.execute(stmt).scalar_one_or_none()


def record_date(db: Session, release_group_id: uuid.UUID, *, old: str | None, new: str | None,
                provider: str | None, edition_id: uuid.UUID | None = None, confidence: str | None = None,
                observed_at: datetime | None = None) -> ReleaseDateHistory | None:  # fmt: skip
    """Write ``release_date_history`` for a date about to change from ``old`` to ``new`` (catalog strings: YYYY,
    YYYY-MM or YYYY-MM-DD). Nothing when they're equal. Call it before overwriting the stored value."""
    if (old or None) == (new or None):
        return None
    if confidence is not None and confidence not in DATE_CONFIDENCES:
        raise ValueError(f"unknown confidence {confidence}")
    row = ReleaseDateHistory(release_group_id=release_group_id, edition_id=edition_id, provider=provider,
                             old_value=old or None, new_value=new or None,
                             old_precision=date_precision(old) if old else None,
                             new_precision=date_precision(new) if new else None, confidence=confidence,
                             observed_at=observed_at or clock.now())  # fmt: skip
    db.add(row)
    db.flush()
    return row


def for_release(
    db: Session, user: User, release_group_id: uuid.UUID, *, limit: int = 100
) -> list[ChangeEventView]:
    """A release group's change events, newest first (its editions and tracks included). NotFound when the
    person's restrictions hide the release."""
    not_built("Release change history")


def for_user(db: Session, user: User, *, since: datetime | None = None, types: list[str] | None = None,
             limit: int = 50, cursor: str | None = None) -> Page[ChangeEventView]:  # fmt: skip
    """Change events about what the person follows or monitors (artists by id or MusicBrainz id, release groups,
    their targets' references), newest first, library restrictions applied."""
    not_built("Catalog change activity")


def date_history(db: Session, user: User, release_group_id: uuid.UUID) -> list[DateChange]:
    """A release group's date history (editions included), oldest first. NotFound when the person's restrictions
    hide the release."""
    not_built("Release date history")


def inbox_items(db: Session, user: User, *, since: datetime | None, limit: int) -> list[InboxItem]:
    """Discovery Inbox source ``changes`` (WR): announcements, new releases, catalog additions, newly discovered
    older releases and upcoming releases of what the person follows or monitors (kinds ``announcement``,
    ``new_release``, ``catalog_addition``, ``older_release``, ``upcoming``; item keys ``rg:<id>``,
    ``edition:<id>`` or ``change:<id>``)."""
    not_built("Release discoveries in the Discovery Inbox")


__all__ = ["date_history", "dedupe_key", "for_release", "for_user", "inbox_items", "record", "record_date"]
