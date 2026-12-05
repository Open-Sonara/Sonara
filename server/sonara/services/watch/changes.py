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
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import and_, exists, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.text import plain_text
from sonara.models import (
    CatalogChangeEvent,
    Collection,
    FollowedArtist,
    MonitoringTarget,
    ReleaseDateHistory,
    ReleaseEdition,
    ReleaseGroup,
    User,
)
from sonara.models.watch import CHANGE_SUBJECTS, CHANGE_TYPES, DATE_CONFIDENCES, LIFECYCLES_UPCOMING
from sonara.services.watch import clock
from sonara.services.watch.base import Page
from sonara.services.watch.types import (
    ChangeEventView,
    DateChange,
    InboxItem,
    InboxReason,
    date_precision,
    item_key,
)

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


# --- reading (WR) ------------------------------------------------------------------------------------------------

_CE = CatalogChangeEvent


def _dates(db: Session, release_group_id: uuid.UUID) -> list[DateChange]:
    rows = db.scalars(select(ReleaseDateHistory).where(ReleaseDateHistory.release_group_id == release_group_id)
                      .order_by(ReleaseDateHistory.observed_at, ReleaseDateHistory.id).limit(500))  # fmt: skip
    return [DateChange(observed_at=r.observed_at, provider=r.provider, edition_id=r.edition_id, old_value=r.old_value,
                       new_value=r.new_value, old_precision=r.old_precision,  # type: ignore[arg-type]
                       new_precision=r.new_precision,  # type: ignore[arg-type]
                       confidence=r.confidence)  # type: ignore[arg-type]
            for r in rows]  # fmt: skip


def _events_for(db: Session, release_group_id: uuid.UUID, *, limit: int) -> list[ChangeEventView]:
    editions = select(ReleaseEdition.id).where(ReleaseEdition.release_group_id == release_group_id)
    rows = db.scalars(select(_CE).where(or_(_CE.release_group_id == release_group_id, _CE.edition_id.in_(editions)))
                      .order_by(_CE.observed_at.desc(), _CE.id.desc()).limit(max(1, min(limit, 500))))  # fmt: skip
    return [ChangeEventView.from_row(r) for r in rows]


def for_release(
    db: Session, user: User, release_group_id: uuid.UUID, *, limit: int = 100
) -> list[ChangeEventView]:
    """A release group's change events, newest first (its editions and tracks included). NotFound when the
    person's restrictions hide the release."""
    from sonara.services.watch import releases

    releases.visible_group(db, user, release_group_id)
    return _events_for(db, release_group_id, limit=limit)


def _scope(user: User) -> Any:
    """Change events about what the person follows or monitors: their artists (library id or MusicBrainz id), their
    release collections' releases, their targets' references."""
    active = or_(FollowedArtist.followed.is_(True), FollowedArtist.monitoring != "disabled")
    artists = select(FollowedArtist.artist_id).where(FollowedArtist.user_id == user.id,
                                                     FollowedArtist.artist_id.isnot(None), active)  # fmt: skip
    mbids = select(FollowedArtist.musicbrainz_artist_id).where(
        FollowedArtist.user_id == user.id, FollowedArtist.musicbrainz_artist_id.isnot(None), active)  # fmt: skip
    mine = and_(Collection.owner_id == user.id, Collection.state != "archived")
    groups = select(Collection.release_group_id).where(mine, Collection.kind == "release_group",
                                                       Collection.release_group_id.isnot(None))  # fmt: skip
    editions = select(Collection.edition_id).where(
        mine, Collection.kind == "release", Collection.edition_id.isnot(None)
    )
    of_editions = select(ReleaseEdition.release_group_id).where(ReleaseEdition.id.in_(editions))
    targets = exists(select(MonitoringTarget.id).where(
        MonitoringTarget.user_id == user.id, MonitoringTarget.state != "archived",
        MonitoringTarget.ref_provider == _CE.provider, MonitoringTarget.ref_kind == _CE.source_kind,
        MonitoringTarget.ref_external_id == _CE.source_id))  # fmt: skip
    return or_(_CE.artist_id.in_(artists), _CE.musicbrainz_artist_id.in_(mbids), _CE.release_group_id.in_(groups),
               _CE.release_group_id.in_(of_editions), _CE.edition_id.in_(editions), targets)  # fmt: skip


def _visible(user: User) -> Any | None:
    """The person's content restrictions on change events (WX22): the release and the library artist they name must
    be visible to them."""
    from sonara.services import restrictions
    from sonara.services.watch import releases

    clause = releases.visible_clause(user)
    if clause is None:
        return None
    r = restrictions.of(user)
    group_ok = or_(_CE.release_group_id.is_(None),
                   exists(select(ReleaseGroup.id).where(ReleaseGroup.id == _CE.release_group_id, clause)))  # fmt: skip
    artist_ok = or_(_CE.artist_id.is_(None), releases._artist_visible(_CE.artist_id, r))
    return and_(group_ok, artist_ok)


def for_user(db: Session, user: User, *, since: datetime | None = None, types: list[str] | None = None,
             limit: int = 50, cursor: str | None = None) -> Page[ChangeEventView]:  # fmt: skip
    """Change events about what the person follows or monitors (artists by id or MusicBrainz id, release groups,
    their targets' references), newest first, library restrictions applied."""
    bad = [t for t in types or [] if t not in CHANGE_TYPES]
    if bad:
        raise ValidationFailed({"types": [f"one of {', '.join(CHANGE_TYPES)}"]})
    stmt = select(_CE).where(_scope(user))
    visible = _visible(user)
    if visible is not None:
        stmt = stmt.where(visible)
    if types:
        stmt = stmt.where(_CE.change_type.in_(types))
    if since is not None:
        stmt = stmt.where(_CE.observed_at >= since)
    if cursor:
        at, last = decode_cursor(cursor, 2)
        try:
            when, last_id = datetime.fromisoformat(str(at)), uuid.UUID(str(last))
        except ValueError as exc:
            raise ValidationFailed({"cursor": ["not a cursor of this list"]}) from exc
        stmt = stmt.where(or_(_CE.observed_at < when, and_(_CE.observed_at == when, _CE.id < last_id)))
    limit = max(1, min(limit, 200))
    rows = list(db.scalars(stmt.order_by(_CE.observed_at.desc(), _CE.id.desc()).limit(limit + 1)))
    page = rows[:limit]
    next_cursor = (
        encode_cursor([page[-1].observed_at.isoformat(), str(page[-1].id)]) if len(rows) > limit else None
    )
    return Page(items=[ChangeEventView.from_row(r) for r in page], next_cursor=next_cursor)


def date_history(db: Session, user: User, release_group_id: uuid.UUID) -> list[DateChange]:
    """A release group's date history (editions included), oldest first. NotFound when the person's restrictions
    hide the release."""
    from sonara.services.watch import releases

    releases.visible_group(db, user, release_group_id)
    return _dates(db, release_group_id)


# --- the Discovery Inbox source ``changes`` ---------------------------------------------------------------------------

UPCOMING_DAYS = 60  # upcoming releases dated this soon are worth a reminder
_BASE_ACTIONS = ["dismiss", "snooze", "ignore", "done"]


def _reasons(
    db: Session, user: User
) -> tuple[dict[Any, FollowedArtist], set[uuid.UUID], dict[uuid.UUID, uuid.UUID]]:
    """The person's follows by library artist id and MusicBrainz id, the release groups they monitor and the
    collection monitoring each."""
    follows: dict[Any, FollowedArtist] = {}
    for follow in db.scalars(select(FollowedArtist).where(FollowedArtist.user_id == user.id)):
        if follow.artist_id is not None:
            follows[follow.artist_id] = follow
        if follow.musicbrainz_artist_id is not None:
            follows[follow.musicbrainz_artist_id] = follow
    collections: dict[uuid.UUID, uuid.UUID] = {}
    for collection in db.scalars(select(Collection).where(Collection.owner_id == user.id, Collection.state != "archived",
                                                          Collection.kind.in_(("release_group", "release")))):  # fmt: skip
        group_id = collection.release_group_id
        if group_id is None and collection.edition_id is not None:
            group_id = db.scalar(
                select(ReleaseEdition.release_group_id).where(ReleaseEdition.id == collection.edition_id)
            )
        if group_id is not None:
            collections.setdefault(group_id, collection.id)
    monitored = {g for g, _ in collections.items()}
    return follows, monitored, collections


def _item(user: User, group: ReleaseGroup | None, *, key: str, kind: str, title: str, observed_at: datetime,
          follows: dict[Any, FollowedArtist], collections: dict[uuid.UUID, uuid.UUID],
          event: CatalogChangeEvent | None = None, details: dict[str, Any] | None = None) -> InboxItem:  # fmt: skip
    from sonara.services.watch import lifecycle

    reasons: list[InboxReason] = []
    follow = None
    if group is not None:
        follow = follows.get(group.artist_id) or follows.get(group.musicbrainz_artist_id)
    elif event is not None:
        follow = follows.get(event.artist_id) or follows.get(event.musicbrainz_artist_id)
    name = (group.artist_name if group is not None else None) or (follow.name if follow is not None else None)
    if follow is not None:
        monitors = follow.monitoring != "disabled"
        reasons.append(InboxReason("monitors_artist" if monitors else "follows_artist",
                                   f"You {'monitor' if monitors else 'follow'} {follow.name}."))  # fmt: skip
    collection_id = collections.get(group.id) if group is not None else None
    if collection_id is not None:
        reasons.append(InboxReason("monitors_release", "You monitor this release."))
    actions: list[str] = []
    upcoming = group is not None and group.lifecycle in LIFECYCLES_UPCOMING
    if group is not None and collection_id is None and user.has_permission("collections.use"):
        actions.append("monitor_release")
    if upcoming and user.has_permission("library.stream"):
        actions.append("remind")
    subtitle_parts = [name] if name else []
    if group is not None:
        subtitle_parts.append(lifecycle.format_date(group.first_release_date))
    return InboxItem(item_key=key, kind=kind, title=title, subtitle=" · ".join(p for p in subtitle_parts if p) or None,
                     source="changes", observed_at=observed_at, reasons=reasons, actions=[*actions, *_BASE_ACTIONS],
                     release_group_id=group.id if group is not None else (event.release_group_id if event else None),
                     artist_id=(group.artist_id if group is not None else event.artist_id if event else None),
                     musicbrainz_artist_id=(group.musicbrainz_artist_id if group is not None
                                            else event.musicbrainz_artist_id if event else None),
                     collection_id=collection_id, change_event_id=event.id if event is not None else None,
                     details={**({"lifecycle": group.lifecycle, "date": group.first_release_date,
                                  "date_precision": group.date_precision, "date_confidence": group.date_confidence,
                                  "primary_type": group.primary_type} if group is not None else {}),
                              **(details or {})})  # fmt: skip


def inbox_items(db: Session, user: User, *, since: datetime | None, limit: int) -> list[InboxItem]:
    """Discovery Inbox source ``changes`` (WR): announcements, new releases, catalog additions, newly discovered
    older releases and upcoming releases of what the person follows or monitors (kinds ``announcement``,
    ``new_release``, ``catalog_addition``, ``older_release``, ``upcoming``; item keys ``rg:<id>``,
    ``edition:<id>`` or ``change:<id>``)."""
    from sonara.services.watch import lifecycle, releases

    limit = max(1, min(limit, 500))
    stmt = select(_CE).where(_scope(user), or_(
        and_(_CE.change_type == "addition", _CE.subject_kind.in_(("release_group", "edition", "track"))),
        and_(_CE.change_type == "lifecycle", _CE.subject_kind == "release_group")))  # fmt: skip
    visible = _visible(user)
    if visible is not None:
        stmt = stmt.where(visible)
    if since is not None:
        stmt = stmt.where(_CE.observed_at >= since)
    rows = list(db.scalars(stmt.order_by(_CE.observed_at.desc(), _CE.id.desc()).limit(limit * 3)))
    ids = {r.release_group_id for r in rows if r.release_group_id is not None}
    groups = (
        {g.id: g for g in db.scalars(select(ReleaseGroup).where(ReleaseGroup.id.in_(ids)))} if ids else {}
    )
    follows, _, collections = _reasons(db, user)
    items: dict[str, InboxItem] = {}
    for row in rows:
        group = groups.get(row.release_group_id) if row.release_group_id else None
        if row.change_type == "lifecycle":
            # a release coming out is news; other transitions show on the release page and in the activity
            if (
                group is None
                or row.new_value not in lifecycle.OUT
                or row.old_value not in LIFECYCLES_UPCOMING
            ):
                continue
            key, kind, title = item_key("rg", group.id), "new_release", group.title
        elif row.subject_kind == "release_group":
            if group is None:
                continue
            key, title = item_key("rg", group.id), group.title
            if not row.is_new_release:
                # an older release found late; an undated one is just a catalog addition
                kind = "catalog_addition" if (row.details or {}).get("date_unknown") else "older_release"
            else:
                kind = "announcement" if group.lifecycle in LIFECYCLES_UPCOMING else "new_release"
        elif row.subject_kind == "edition" and row.edition_id is not None:
            key, kind, title = (
                item_key("edition", row.edition_id),
                "catalog_addition",
                row.title or "A new edition",
            )
        else:
            key, kind = item_key("change", row.id), "catalog_addition"
            title = row.title or (group.title if group is not None else "New tracks")
        if key in items:
            continue  # newest first: the latest news about a release stands for it
        items[key] = _item(user, group, key=key, kind=kind, title=title, observed_at=row.observed_at,
                           follows=follows, collections=collections, event=row,
                           details={"change_type": row.change_type, "field": row.field,
                                    **({"edition_id": str(row.edition_id)} if row.edition_id else {})})  # fmt: skip
    # upcoming releases soon enough for a reminder (the calendar lists the rest)
    today = clock.today_utc()
    soon = (today + timedelta(days=UPCOMING_DAYS)).isoformat()
    up = select(ReleaseGroup).where(ReleaseGroup.lifecycle.in_(LIFECYCLES_UPCOMING),
                                    ReleaseGroup.first_release_date.isnot(None),
                                    ReleaseGroup.first_release_date <= soon,
                                    or_(releases.followed_clause(user), releases.monitored_clause(user)))  # fmt: skip
    clause = releases.visible_clause(user)
    if clause is not None:
        up = up.where(clause)
    for group in db.scalars(up.order_by(ReleaseGroup.first_release_date).limit(limit)):
        key = item_key("rg", group.id)
        observed = group.announced_at or group.lifecycle_changed_at or group.created_at
        if key in items or (since is not None and observed < since):
            continue
        if not (lifecycle.passes_on(group.first_release_date) or today) >= today:
            continue
        items[key] = _item(user, group, key=key, kind="upcoming", title=group.title, observed_at=observed,
                           follows=follows, collections=collections)  # fmt: skip
    return sorted(items.values(), key=lambda i: i.observed_at, reverse=True)[:limit]


__all__ = ["date_history", "dedupe_key", "for_release", "for_user", "inbox_items", "record", "record_date"]
