"""WX: the Watch activity feed (§53.33): the person's own ``collection_history`` rows (Watch and Collections
actions) merged with ``catalog_change_events`` about what they follow or monitor (WR's ``changes.for_user``), newest
first; filters by kind, artist and date; restrictions applied explicitly; never another person's history.

* **History** is the person's own rows only (``collection_history.user_id``), shared collections included only as
  far as the rows are theirs; another person's follows, targets or reminders never show.
* **Catalog changes** are the shared ``catalog_change_events`` about what the person follows or monitors: an artist
  they follow or monitor (by library artist or MusicBrainz artist, and the release groups of those artists), a
  release group they monitor (their ``release_group`` collections), and what their monitoring targets found (events
  whose ``provider``/``source_kind``/``source_id`` are the target's reference). This is the scope of WR's
  ``changes.for_user``; the feed queries it itself because it merges two sources on one cursor and filters by artist,
  release and date, which ``for_user`` doesn't take.
* **Restrictions** (WX22): the catalog tables have no loader criteria, so release groups, tracks and artists hidden
  from a restricted person are filtered here explicitly: release groups by the full rule of
  ``releases.visible_clause`` (a hidden library artist, by id or by MusicBrainz id; a release whose every edition is
  explicit when explicit music is hidden), and an event's own artist by library id or by MusicBrainz id.

Both sources are ordered by time (history ``created_at``, changes ``observed_at``), then source, then id, so one
opaque cursor pages through the merge without repeating or skipping an entry.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy import exists, or_, select, tuple_
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.models import (
    Artist,
    CatalogChangeEvent,
    Collection,
    CollectionHistory,
    FollowedArtist,
    MonitoringTarget,
    ReleaseGroup,
    Track,
    TrackArtist,
    User,
)
from sonara.services.watch.base import Page
from sonara.services.watch.types import CHANGE_TYPES

HISTORY, CHANGE = "history", "change"
_RANK = {HISTORY: 1, CHANGE: 0}  # the merge's tie-break between the two sources at the same instant
MAX_KINDS = 30

# How a catalog change reads in the feed (the person's own wording for history rows is collections/history.LABELS).
CHANGE_LABELS = {
    "addition": "Added to the catalog",
    "update": "Catalog details changed",
    "removal": "Removed from the catalog",
    "correction": "Catalog corrected",
    "lifecycle": "Release status changed",
    "announcement": "Announcement (unconfirmed)",
    "collaboration": "Collaboration found",
    "video": "Music video found",
    "version": "New version found",
}


@dataclass(slots=True)
class ActivityFilters:
    kinds: list[str] = field(default_factory=list)  # history actions and change types
    artist_id: uuid.UUID | None = None
    release_group_id: uuid.UUID | None = None
    since: datetime | None = None
    until: datetime | None = None
    # WX addition: an artist outside the library (or its MusicBrainz identity)
    musicbrainz_artist_id: uuid.UUID | None = None


@dataclass(slots=True)
class ActivityEntry:
    id: uuid.UUID
    source: str  # history, change
    kind: str  # the history action or the change type
    at: datetime
    title: str
    release_group_id: uuid.UUID | None = None
    artist_id: uuid.UUID | None = None
    collection_id: uuid.UUID | None = None
    details: dict[str, Any] = field(default_factory=dict)
    # WX additions: what the entry is about (a collection's, release's or item's name), how often it happened
    subtitle: str | None = None
    count: int = 1
    musicbrainz_artist_id: uuid.UUID | None = None


def kinds() -> set[str]:
    """Every kind the feed knows: Collections' and Watch's history actions and the catalog change types."""
    from sonara.services.collections.history import LABELS
    from sonara.services.watch import history

    return set(LABELS) | set(history.ACTIONS) | set(CHANGE_TYPES)


def _validate(filters: ActivityFilters) -> None:
    wanted = [k for k in filters.kinds if k]
    if len(wanted) > MAX_KINDS:
        raise ValidationFailed({"kind": [f"at most {MAX_KINDS}"]})
    unknown = sorted(set(wanted) - kinds())
    if unknown:
        raise ValidationFailed({"kind": [f"unknown: {', '.join(unknown[:5])}"]})
    if filters.since is not None and filters.until is not None and filters.since > filters.until:
        raise ValidationFailed({"since": ["must be before until"]})


def _boundary(cursor: str | None) -> tuple[datetime, int, uuid.UUID] | None:
    if not cursor:
        return None
    at, rank, ident = decode_cursor(cursor, 3)
    try:
        return datetime.fromisoformat(str(at)), int(rank), uuid.UUID(str(ident))
    except (TypeError, ValueError) as exc:
        raise BadRequest("Invalid cursor.") from exc


def _before(column: Any, id_column: Any, rank: int, boundary: tuple[datetime, int, uuid.UUID] | None) -> Any:
    """Entries of one source after ``boundary`` in the feed's order (time, source, id; newest first)."""
    if boundary is None:
        return None
    at, b_rank, b_id = boundary
    if rank < b_rank:
        return column <= at
    if rank > b_rank:
        return column < at
    return tuple_(column, id_column) < tuple_(at, b_id)


# --- who and what ---------------------------------------------------------------------------------------------------


def _group_ok(user: User, column: Any) -> Any | None:
    """``column`` (a release group id) is empty or a release group the person may see (``releases.visible_clause``);
    None without restrictions."""
    from sonara.services.watch import releases

    clause = releases.visible_clause(user)
    if clause is None:
        return None
    return or_(column.is_(None), column.in_(select(ReleaseGroup.id).where(clause)))


def _artist_ok(user: User, column: Any) -> Any:
    """``column`` (a library artist id) is empty or an artist the person may see (one of their tracks is)."""
    return or_(column.is_(None), column.in_(_visible_artists(user)))


def _musicbrainz_ok(user: User, column: Any) -> Any:
    """``column`` (a MusicBrainz artist id) is empty, an artist the library doesn't have (not library content), or
    one with a library artist the person may see."""
    every = Artist.__table__  # Core: every artist row
    return or_(column.is_(None), ~exists(select(every.c.id).where(every.c.musicbrainz_id == column)),
               exists(select(every.c.id).where(every.c.musicbrainz_id == column,
                                               every.c.id.in_(_visible_artists(user)))))  # fmt: skip


def _visible_artists(user: User) -> Any:
    """Library artists with a track the person may see (written out: no loader criteria needed)."""
    from sonara.services import restrictions
    from sonara.services.watch.inbox import _visible_track_clause

    tracks, credits = Track.__table__, TrackArtist.__table__
    return (select(credits.c.artist_id).join(tracks, tracks.c.id == credits.c.track_id)
            .where(_visible_track_clause(restrictions.of(user), tracks)))  # fmt: skip


def _track_ok(user: User, column: Any) -> Any:
    from sonara.services import restrictions
    from sonara.services.watch.inbox import _visible_track_clause

    tracks = Track.__table__
    return or_(column.is_(None), column.in_(
        select(tracks.c.id).where(_visible_track_clause(restrictions.of(user), tracks))))  # fmt: skip


def _artist_identity(db: Session, filters: ActivityFilters) -> tuple[set[uuid.UUID], set[uuid.UUID]] | None:
    """The library artists and MusicBrainz artists an artist filter means (an artist in the library is also its
    MusicBrainz identity, and the reverse). None: no artist filter."""
    if filters.artist_id is None and filters.musicbrainz_artist_id is None:
        return None
    ids: set[uuid.UUID] = set()
    mbids: set[uuid.UUID] = set()
    if filters.artist_id is not None:
        ids.add(filters.artist_id)
        mbid = db.scalar(select(Artist.musicbrainz_id).where(Artist.id == filters.artist_id))
        if mbid is not None:
            mbids.add(mbid)
    if filters.musicbrainz_artist_id is not None:
        mbids.add(filters.musicbrainz_artist_id)
        ids |= set(
            db.scalars(select(Artist.id).where(Artist.musicbrainz_id == filters.musicbrainz_artist_id))
        )
    return ids, mbids


def _groups_of(ids: set[uuid.UUID], mbids: set[uuid.UUID]) -> Any:
    clauses = []
    if ids:
        clauses.append(ReleaseGroup.artist_id.in_(ids))
    if mbids:
        clauses.append(ReleaseGroup.musicbrainz_artist_id.in_(mbids))
    return select(ReleaseGroup.id).where(or_(*clauses))


def _history_query(db: Session, user: User, filters: ActivityFilters, actions: list[str],
                   who: tuple[set[uuid.UUID], set[uuid.UUID]] | None) -> Any:  # fmt: skip
    stmt = select(CollectionHistory).where(CollectionHistory.user_id == user.id)
    if actions:
        stmt = stmt.where(CollectionHistory.action.in_(actions))
    if filters.since is not None:
        stmt = stmt.where(CollectionHistory.created_at >= filters.since)
    if filters.until is not None:
        stmt = stmt.where(CollectionHistory.created_at <= filters.until)
    if filters.release_group_id is not None:
        stmt = stmt.where(or_(
            CollectionHistory.release_group_id == filters.release_group_id,
            CollectionHistory.collection_id.in_(select(Collection.id).where(
                Collection.release_group_id == filters.release_group_id)),
        ))  # fmt: skip
    if who is not None:
        ids, mbids = who
        clauses: list[Any] = [CollectionHistory.release_group_id.in_(_groups_of(ids, mbids))]
        if ids:
            clauses += [CollectionHistory.details["artist_id"].astext.in_([str(i) for i in ids]),
                        CollectionHistory.collection_id.in_(select(Collection.id).where(Collection.artist_id.in_(ids)))]  # fmt: skip
        if mbids:
            clauses.append(
                CollectionHistory.details["musicbrainz_artist_id"].astext.in_([str(m) for m in mbids])
            )
        stmt = stmt.where(or_(*clauses))
    groups = _group_ok(user, CollectionHistory.release_group_id)
    if groups is not None:
        stmt = stmt.where(groups)
    return stmt


def _scope(user: User) -> Any:
    """Change events about what the person follows or monitors (see the module docstring)."""
    follows = select(FollowedArtist.artist_id).where(FollowedArtist.user_id == user.id,
                                                     FollowedArtist.artist_id.isnot(None))  # fmt: skip
    follow_mbids = select(FollowedArtist.musicbrainz_artist_id).where(
        FollowedArtist.user_id == user.id, FollowedArtist.musicbrainz_artist_id.isnot(None))  # fmt: skip
    library_mbids = (select(Artist.musicbrainz_id).join(FollowedArtist, FollowedArtist.artist_id == Artist.id)
                     .where(FollowedArtist.user_id == user.id, Artist.musicbrainz_id.isnot(None)))  # fmt: skip
    artist_groups = select(ReleaseGroup.id).where(or_(ReleaseGroup.artist_id.in_(follows),
                                                      ReleaseGroup.musicbrainz_artist_id.in_(follow_mbids)))  # fmt: skip
    monitored_groups = select(Collection.release_group_id).where(
        Collection.owner_id == user.id, Collection.release_group_id.isnot(None), Collection.state != "archived",
        Collection.monitoring != "disabled")  # fmt: skip
    targets = select(MonitoringTarget.ref_provider, MonitoringTarget.ref_kind, MonitoringTarget.ref_external_id).where(
        MonitoringTarget.user_id == user.id, MonitoringTarget.state != "archived")  # fmt: skip
    event = CatalogChangeEvent
    return or_(
        event.artist_id.in_(follows),
        event.musicbrainz_artist_id.in_(follow_mbids),
        event.musicbrainz_artist_id.in_(library_mbids),
        event.release_group_id.in_(artist_groups),
        event.release_group_id.in_(monitored_groups),
        tuple_(event.provider, event.source_kind, event.source_id).in_(targets),
    )


def _change_query(db: Session, user: User, filters: ActivityFilters, types: list[str],
                  who: tuple[set[uuid.UUID], set[uuid.UUID]] | None) -> Any:  # fmt: skip
    event = CatalogChangeEvent
    stmt = select(event).where(_scope(user))
    if types:
        stmt = stmt.where(event.change_type.in_(types))
    if filters.since is not None:
        stmt = stmt.where(event.observed_at >= filters.since)
    if filters.until is not None:
        stmt = stmt.where(event.observed_at <= filters.until)
    if filters.release_group_id is not None:
        stmt = stmt.where(event.release_group_id == filters.release_group_id)
    if who is not None:
        ids, mbids = who
        clauses: list[Any] = [event.release_group_id.in_(_groups_of(ids, mbids))]
        if ids:
            clauses.append(event.artist_id.in_(ids))
        if mbids:
            clauses.append(event.musicbrainz_artist_id.in_(mbids))
        stmt = stmt.where(or_(*clauses))
    groups = _group_ok(user, event.release_group_id)
    if groups is not None:
        stmt = stmt.where(groups, _artist_ok(user, event.artist_id),
                          _musicbrainz_ok(user, event.musicbrainz_artist_id), _track_ok(user, event.track_id))  # fmt: skip
    return stmt


# --- entries --------------------------------------------------------------------------------------------------------


def _history_entry(row: CollectionHistory) -> ActivityEntry:
    from sonara.services.collections.history import LABELS

    details = dict(row.details or {})
    subtitle = details.get("name") or details.get("title")
    artist = details.get("artist_id")
    mbid = details.get("musicbrainz_artist_id")
    return ActivityEntry(id=row.id, source=HISTORY, kind=row.action, at=row.created_at,
                         title=LABELS.get(row.action, row.action.replace("_", " ").capitalize()),
                         release_group_id=row.release_group_id, artist_id=_as_uuid(artist),
                         collection_id=row.collection_id, details=details,
                         subtitle=str(subtitle) if subtitle else None, count=row.count,
                         musicbrainz_artist_id=_as_uuid(mbid))  # fmt: skip


def _change_entry(row: CatalogChangeEvent) -> ActivityEntry:
    title = (
        "New release"
        if row.change_type == "addition" and row.is_new_release
        else CHANGE_LABELS.get(row.change_type, row.change_type.capitalize())
    )
    details: dict[str, Any] = {"subject_kind": row.subject_kind, "field": row.field, "old_value": row.old_value,
                               "new_value": row.new_value, "provider": row.provider, "confidence": row.confidence,
                               "is_new_release": row.is_new_release, "edition_id": row.edition_id,
                               "track_id": row.track_id, "external_recording_id": row.external_recording_id,
                               "music_video_id": row.music_video_id}  # fmt: skip
    return ActivityEntry(id=row.id, source=CHANGE, kind=row.change_type, at=row.observed_at, title=title,
                         release_group_id=row.release_group_id, artist_id=row.artist_id, collection_id=None,
                         details={k: v for k, v in details.items() if v is not None}, subtitle=row.title,
                         musicbrainz_artist_id=row.musicbrainz_artist_id)  # fmt: skip


def _as_uuid(value: Any) -> uuid.UUID | None:
    if value is None:
        return None
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


def feed(db: Session, user: User, filters: ActivityFilters, *, limit: int = 50,
         cursor: str | None = None) -> Page[ActivityEntry]:  # fmt: skip
    """``GET /watch/activity``."""
    _validate(filters)
    boundary = _boundary(cursor)
    wanted = [k for k in filters.kinds if k]
    actions = [k for k in wanted if k not in CHANGE_TYPES]
    types = [k for k in wanted if k in CHANGE_TYPES]
    who = _artist_identity(db, filters)
    entries: list[ActivityEntry] = []
    if not wanted or actions:
        stmt = _history_query(db, user, filters, actions, who)
        after = _before(CollectionHistory.created_at, CollectionHistory.id, _RANK[HISTORY], boundary)
        if after is not None:
            stmt = stmt.where(after)
        stmt = stmt.order_by(CollectionHistory.created_at.desc(), CollectionHistory.id.desc()).limit(
            limit + 1
        )
        entries += [_history_entry(r) for r in db.scalars(stmt)]
    if not wanted or types:
        stmt = _change_query(db, user, filters, types, who)
        after = _before(CatalogChangeEvent.observed_at, CatalogChangeEvent.id, _RANK[CHANGE], boundary)
        if after is not None:
            stmt = stmt.where(after)
        stmt = stmt.order_by(CatalogChangeEvent.observed_at.desc(), CatalogChangeEvent.id.desc()).limit(
            limit + 1
        )
        entries += [_change_entry(r) for r in db.scalars(stmt)]
    entries.sort(key=lambda e: (e.at, _RANK[e.source], e.id), reverse=True)
    nxt = None
    if len(entries) > limit:
        last = entries[limit - 1]
        nxt = encode_cursor([last.at.isoformat(), _RANK[last.source], str(last.id)])
    return Page(items=entries[:limit], next_cursor=nxt)


__all__ = ["CHANGE_LABELS", "ActivityEntry", "ActivityFilters", "feed", "kinds"]
