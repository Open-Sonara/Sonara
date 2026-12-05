"""WR: release queries (§53.36-53.38; WX22) behind ``GET /watch/releases`` and ``GET /watch/releases/{id}``, used by
WX's release page and Monitored Releases, WN's calendar and WD's Radar. Every query applies the person's library
restrictions explicitly (the catalog tables have no RLS), and per-person fields (followed, monitored, owned,
acquired/missing, completeness) are computed for the asker only.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any, Literal

from sqlalchemy import and_, any_, case, exists, func, literal, or_, select
from sqlalchemy.orm import Session, aliased

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.models import (
    Artist,
    AudioFile,
    Collection,
    CollectionHistory,
    CollectionRequirement,
    ExternalCatalogReference,
    FollowedArtist,
    MissingRecording,
    ReleaseEdition,
    ReleaseEditionTrack,
    ReleaseGroup,
    Track,
    TrackArtist,
    User,
)
from sonara.models.watch import LIFECYCLES, LIFECYCLES_UPCOMING
from sonara.services import restrictions
from sonara.services.watch import clock
from sonara.services.watch.base import Page
from sonara.services.watch.types import ChangeEventView, DateChange, ReleaseSummary


@dataclass(slots=True)
class ReleaseFilters:
    """``GET /watch/releases`` query (all optional, combined with AND)."""

    lifecycle: list[str] = field(default_factory=list)  # LIFECYCLES
    upcoming: bool | None = None  # lifecycle in LIFECYCLES_UPCOMING
    confirmed: bool | None = None  # True: day precision with official/catalog confidence; False: provisional
    primary_type: list[str] = field(default_factory=list)
    secondary_types: list[str] = field(default_factory=list)
    followed: bool | None = None  # by an artist the person follows
    monitored: bool | None = None  # by an artist or release the person monitors
    owned: bool | None = None  # an edition is in the library
    missing: bool | None = None  # the person has missing recordings for it
    artist_id: uuid.UUID | None = None
    musicbrainz_artist_id: uuid.UUID | None = None
    album_id: uuid.UUID | None = (
        None  # groups with an edition linked to this local album (the album page's panel)
    )
    label: str | None = None
    genre: str | None = None
    date_from: date | None = None  # by the start of the date's period
    date_to: date | None = None
    q: str | None = None
    sort: Literal["date", "-date", "title", "changed"] = "-date"


@dataclass(slots=True)
class EditionView:
    id: uuid.UUID
    title: str
    format: str | None
    country: str | None
    date: str | None
    date_precision: str
    label: str | None
    catalog_number: str | None
    status: str | None  # official, cancelled, withdrawn …
    track_count: int | None
    album_id: uuid.UUID | None  # owned
    providers: list[str] = field(default_factory=list)


@dataclass(slots=True)
class TrackAvailability:
    """One track of the main edition and where the person stands with it."""

    position: int
    disc: int
    title: str
    recording_mbid: uuid.UUID | None
    available_since: str | None  # out on an earlier edition (a pre-released single)
    owned_track_id: uuid.UUID | None
    missing_recording_id: uuid.UUID | None
    state: str  # owned, released, upcoming, requested, missing


@dataclass(slots=True)
class ReleaseDetail:
    """``GET /watch/releases/{id}``: the release page's data. Sections whose owner isn't built are None."""

    summary: ReleaseSummary
    editions: list[EditionView]
    sources: list[dict[str, Any]]  # [{provider, external_id, checked_at}] (no URLs to private APIs)
    date_history: list[DateChange]
    changes: list[ChangeEventView]
    tracks: list[TrackAvailability]
    completion: dict[str, Any] | None  # {owned, released, total, partial} for the person
    collection_id: uuid.UUID | None  # the person's release collection, when they monitor it
    acquisition: dict[str, Any] | None  # {requested, in_progress, sources_available} for the person
    quality: dict[str, Any] | None  # from Quality (compliance of owned recordings), None without access
    storage: dict[str, Any] | None  # replication status from Storage, None without access
    regions: list[Any] | None = None  # availability.RegionAvailability


# --- who may see a release (WX22: the loader criteria cover tracks, albums and artists only) ---------------------

_VT = aliased(Track, name="watch_release_track")
_VTA = aliased(TrackArtist, name="watch_release_credit")
_ARTISTS = (
    Artist.__table__
)  # Core: every artist row, whatever the session's restrictions (trap: positive form)
_GONE = ("cancelled", "withdrawn")


def _track_ok(r: restrictions.Restrictions) -> list[Any]:
    out: list[Any] = []
    if r.hide_explicit:
        out.append(_VT.explicit.isnot(True))
    if r.library_root_ids:
        out.append(_VT.primary_audio_file_id.in_(
            select(AudioFile.id).where(AudioFile.library_root_id.in_(list(r.library_root_ids)))))  # fmt: skip
    return out


def _artist_visible(column: Any, r: restrictions.Restrictions) -> Any:
    return exists(
        select(_VT.id).join(_VTA, _VTA.track_id == _VT.id).where(_VTA.artist_id == column, *_track_ok(r))
    )


def visible_clause(user: User) -> Any | None:
    """SQL on ``ReleaseGroup`` for what the person may see (None: no restrictions). A release by a library artist is
    visible when that artist is (one of their tracks is); a release of an artist the library doesn't have stays
    visible (it isn't library content); hiding explicit music also hides releases whose every edition is explicit."""
    r = restrictions.of(user)
    if not r.active:
        return None
    by_mbid = select(_ARTISTS.c.id).where(_ARTISTS.c.musicbrainz_id == ReleaseGroup.musicbrainz_artist_id)
    clause: Any = or_(
        and_(ReleaseGroup.artist_id.isnot(None), _artist_visible(ReleaseGroup.artist_id, r)),
        and_(ReleaseGroup.artist_id.is_(None), or_(
            ReleaseGroup.musicbrainz_artist_id.is_(None), ~exists(by_mbid),
            exists(by_mbid.where(_artist_visible(_ARTISTS.c.id, r))))),
    )  # fmt: skip
    if r.hide_explicit:
        clause = and_(clause, not_only_explicit())
    return clause


def not_only_explicit() -> Any:
    """SQL on ``ReleaseGroup``: not a release whose every edition is explicit (one without editions passes)."""
    editions = select(ReleaseEdition.id).where(ReleaseEdition.release_group_id == ReleaseGroup.id)
    # (not "'explicit' != ANY(kinds)": that's false for an edition without kinds)
    return or_(~exists(editions), exists(editions.where(or_(
        ReleaseEdition.edition_kinds.is_(None), ~(literal("explicit") == any_(ReleaseEdition.edition_kinds))))))  # fmt: skip


def may_see(db: Session, user: User, group: ReleaseGroup) -> bool:
    """Whether the person's content restrictions let them see ``group``."""
    clause = visible_clause(user)
    if clause is None:
        return True
    return db.scalar(select(ReleaseGroup.id).where(ReleaseGroup.id == group.id, clause)) is not None


def visible_ids(db: Session, user: User, release_group_ids: Any) -> set[uuid.UUID]:
    """Which of these release groups the person may see (all of them without restrictions)."""
    ids = {i for i in release_group_ids if i is not None}
    clause = visible_clause(user)
    if not ids or clause is None:
        return ids
    return set(db.scalars(select(ReleaseGroup.id).where(ReleaseGroup.id.in_(ids), clause)))


def hidden_mbids(db: Session, user: User, musicbrainz_artist_ids: Any) -> set[uuid.UUID]:
    """Of these MusicBrainz artist ids, those of library artists the person's restrictions hide (an artist only the
    catalog knows isn't hidden: it isn't library content, as in :func:`visible_clause`)."""
    ids = {i for i in musicbrainz_artist_ids if i is not None}
    r = restrictions.of(user)
    if not ids or not r.active:
        return set()
    known = select(_ARTISTS.c.id, _ARTISTS.c.musicbrainz_id).where(_ARTISTS.c.musicbrainz_id.in_(ids))
    rows = db.execute(known).all()
    if not rows:
        return set()
    seen = set(db.scalars(select(_ARTISTS.c.musicbrainz_id).where(
        _ARTISTS.c.musicbrainz_id.in_(ids), _artist_visible(_ARTISTS.c.id, r))))  # fmt: skip
    return {mbid for _, mbid in rows if mbid not in seen}


def visible_group(db: Session, user: User, release_group_id: uuid.UUID) -> ReleaseGroup:
    """The release group, or NotFound when it doesn't exist or the person's restrictions hide it."""
    group = db.get(ReleaseGroup, release_group_id)
    if group is None or not may_see(db, user, group):
        raise NotFound("Release not found.")
    return group


# --- per-person conditions -----------------------------------------------------------------------------------------


def _follow_match() -> Any:
    return or_(and_(FollowedArtist.artist_id.isnot(None), FollowedArtist.artist_id == ReleaseGroup.artist_id),
               and_(FollowedArtist.musicbrainz_artist_id.isnot(None),
                    FollowedArtist.musicbrainz_artist_id == ReleaseGroup.musicbrainz_artist_id))  # fmt: skip


def followed_clause(user: User) -> Any:
    """By an artist the person follows (or monitors)."""
    return exists(select(FollowedArtist.id).where(FollowedArtist.user_id == user.id, _follow_match(), or_(
        FollowedArtist.followed.is_(True), FollowedArtist.monitoring != "disabled")))  # fmt: skip


def _release_collection(user: User) -> Any:
    editions = select(ReleaseEdition.id).where(ReleaseEdition.release_group_id == ReleaseGroup.id)
    return and_(Collection.owner_id == user.id, Collection.state != "archived", or_(
        and_(Collection.kind == "release_group", Collection.release_group_id == ReleaseGroup.id),
        and_(Collection.kind == "release", Collection.edition_id.in_(editions))))  # fmt: skip


def monitored_clause(user: User) -> Any:
    """By an artist the person monitors, or the release itself (a release collection that monitors)."""
    by_artist = exists(select(FollowedArtist.id).where(FollowedArtist.user_id == user.id, _follow_match(),
                                                       FollowedArtist.monitoring != "disabled"))  # fmt: skip
    by_release = exists(
        select(Collection.id).where(_release_collection(user), Collection.monitoring != "disabled")
    )
    return or_(by_artist, by_release)


def owned_clause(user: User) -> Any:
    """An edition of the release is an album in the library the person may see."""
    r = restrictions.of(user)
    album_has = exists(select(_VT.id).where(_VT.album_id == ReleaseEdition.album_id, *_track_ok(r)))
    return exists(select(ReleaseEdition.id).where(ReleaseEdition.release_group_id == ReleaseGroup.id,
                                                  ReleaseEdition.album_id.isnot(None), album_has))  # fmt: skip


def missing_clause(user: User) -> Any:
    """The person's collections miss recordings of the release."""
    return exists(select(CollectionRequirement.id)
                  .join(Collection, Collection.id == CollectionRequirement.collection_id)
                  .join(ReleaseEdition, ReleaseEdition.id == CollectionRequirement.edition_id)
                  .where(Collection.owner_id == user.id, Collection.state == "active",
                         CollectionRequirement.state == "eligible", CollectionRequirement.satisfaction == "missing",
                         ReleaseEdition.release_group_id == ReleaseGroup.id))  # fmt: skip


def _start() -> Any:
    """The first day of the release date's period, as YYYY-MM-DD text (NULL when undated)."""
    value = ReleaseGroup.first_release_date
    n = func.length(value)
    return case((n == 4, value + "-01-01"), (n == 7, value + "-01"), (n == 10, value), else_=None)


def _summaries(db: Session, user: User, groups: list[ReleaseGroup]) -> list[ReleaseSummary]:
    if not groups:
        return []
    ids = [g.id for g in groups]
    flags = {row[0]: row[1:] for row in db.execute(select(
        ReleaseGroup.id, followed_clause(user), monitored_clause(user), owned_clause(user),
    ).where(ReleaseGroup.id.in_(ids)))}  # fmt: skip
    editions: dict[uuid.UUID, list[ReleaseEdition]] = {}
    for edition in db.scalars(select(ReleaseEdition).where(ReleaseEdition.release_group_id.in_(ids))):
        editions.setdefault(edition.release_group_id, []).append(edition)  # type: ignore[arg-type]
    owned_albums = _visible_albums(
        db, user, [e.album_id for es in editions.values() for e in es if e.album_id]
    )
    out = []
    for group in groups:
        followed, monitored, owned = flags.get(group.id, (None, None, None))
        mine = editions.get(group.id, [])
        album = next((e.album_id for e in mine if e.album_id in owned_albums), None)
        artwork = next((e.artwork_url for e in _preferred(mine) if e.artwork_url), None)
        out.append(ReleaseSummary.from_group(group, album_id=album, artwork_url=artwork, followed=bool(followed),
                                             monitored=bool(monitored), owned=bool(owned)))  # fmt: skip
    return out


def _visible_albums(db: Session, user: User, album_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    if not album_ids:
        return set()
    r = restrictions.of(user)
    return set(db.scalars(select(_VT.album_id).where(_VT.album_id.in_(album_ids), *_track_ok(r)).distinct()))


def _preferred(editions: list[ReleaseEdition]) -> list[ReleaseEdition]:
    """Editions in the order a release stands for them: owned, official, complete, earliest, standard."""
    return sorted(editions, key=lambda e: (e.album_id is None, e.status not in (None, "official"),
                                           e.catalog_state != "complete", "deluxe" in (e.edition_kinds or []),
                                           e.release_date or "9999", e.track_count or 10_000, str(e.id)))  # fmt: skip


# --- queries -------------------------------------------------------------------------------------------------------


def _filtered(user: User, filters: ReleaseFilters) -> Any:
    stmt = select(ReleaseGroup)
    clause = visible_clause(user)
    if clause is not None:
        stmt = stmt.where(clause)
    bad = [v for v in filters.lifecycle if v not in LIFECYCLES]
    if bad:
        raise ValidationFailed({"lifecycle": [f"one of {', '.join(LIFECYCLES)}"]})
    if filters.lifecycle:
        stmt = stmt.where(ReleaseGroup.lifecycle.in_(filters.lifecycle))
    if filters.upcoming is not None:
        upcoming = ReleaseGroup.lifecycle.in_(LIFECYCLES_UPCOMING)
        stmt = stmt.where(upcoming if filters.upcoming else ~upcoming)
    if filters.confirmed is not None:
        confirmed = and_(
            ReleaseGroup.date_precision == "day", ReleaseGroup.date_confidence.in_(("official", "catalog"))
        )
        stmt = stmt.where(confirmed if filters.confirmed else ~confirmed)
    if filters.primary_type:
        stmt = stmt.where(ReleaseGroup.primary_type.in_(filters.primary_type))
    if filters.secondary_types:
        stmt = stmt.where(ReleaseGroup.secondary_types.overlap([s[:24] for s in filters.secondary_types]))
    for wanted, condition in ((filters.followed, followed_clause), (filters.monitored, monitored_clause),
                              (filters.owned, owned_clause), (filters.missing, missing_clause)):  # fmt: skip
        if wanted is not None:
            stmt = stmt.where(condition(user) if wanted else ~condition(user))
    if filters.artist_id is not None:
        mbid = select(_ARTISTS.c.musicbrainz_id).where(_ARTISTS.c.id == filters.artist_id).scalar_subquery()
        stmt = stmt.where(or_(ReleaseGroup.artist_id == filters.artist_id,
                              and_(ReleaseGroup.musicbrainz_artist_id.isnot(None),
                                   ReleaseGroup.musicbrainz_artist_id == mbid)))  # fmt: skip
    if filters.musicbrainz_artist_id is not None:
        stmt = stmt.where(ReleaseGroup.musicbrainz_artist_id == filters.musicbrainz_artist_id)
    if filters.album_id is not None:
        stmt = stmt.where(exists(select(ReleaseEdition.id).where(ReleaseEdition.release_group_id == ReleaseGroup.id,
                                                                 ReleaseEdition.album_id == filters.album_id)))  # fmt: skip
    if filters.label and filters.label.strip():
        like = f"%{_needle(filters.label)}%"
        stmt = stmt.where(exists(select(ReleaseEdition.id).where(ReleaseEdition.release_group_id == ReleaseGroup.id,
                                                                 ReleaseEdition.label.ilike(like))))  # fmt: skip
    if filters.genre and filters.genre.strip():
        stmt = stmt.where(literal(filters.genre.strip().lower()[:64]) == any_(ReleaseGroup.genres))
    if filters.date_from is not None:
        stmt = stmt.where(_start() >= filters.date_from.isoformat())
    if filters.date_to is not None:
        stmt = stmt.where(_start() <= filters.date_to.isoformat())
    if filters.q and filters.q.strip():
        like = f"%{_needle(filters.q)}%"
        stmt = stmt.where(or_(ReleaseGroup.title.ilike(like), ReleaseGroup.artist_name.ilike(like)))
    return stmt


def _needle(value: str) -> str:
    return value.strip().replace("\\", "").replace("%", "").replace("_", " ")[:100]


def _sort(sort: str) -> tuple[Any, bool]:
    """The sort key and whether it's descending (ties by id the same way)."""
    if sort == "date":
        return func.coalesce(_start(), "9999-99-99"), False
    if sort == "-date":
        return func.coalesce(_start(), "0000-00-00"), True
    if sort == "title":
        return func.lower(ReleaseGroup.title), False
    if sort == "changed":
        return func.coalesce(ReleaseGroup.lifecycle_changed_at, ReleaseGroup.created_at), True
    raise ValidationFailed({"sort": ["date, -date, title or changed"]})


def list_releases(db: Session, user: User, filters: ReleaseFilters, *, limit: int = 50,
                  cursor: str | None = None) -> Page[ReleaseSummary]:  # fmt: skip
    """Release groups matching ``filters`` that the person may see, with followed/monitored/owned filled."""
    key, descending = _sort(filters.sort)
    stmt = _filtered(user, filters)
    if cursor:
        value, last = decode_cursor(cursor, 2)
        try:
            last_id = uuid.UUID(str(last))
            bound: Any = datetime.fromisoformat(value) if filters.sort == "changed" else str(value)
        except (TypeError, ValueError) as exc:
            raise ValidationFailed({"cursor": ["not a cursor of this list"]}) from exc
        if descending:
            stmt = stmt.where(or_(key < bound, and_(key == bound, ReleaseGroup.id < last_id)))
        else:
            stmt = stmt.where(or_(key > bound, and_(key == bound, ReleaseGroup.id > last_id)))
    order = (key.desc(), ReleaseGroup.id.desc()) if descending else (key.asc(), ReleaseGroup.id.asc())
    rows = db.execute(stmt.add_columns(key).order_by(*order).limit(limit + 1)).all()
    groups = [row[0] for row in rows[:limit]]
    next_cursor = None
    if len(rows) > limit:
        value = rows[limit - 1][1]
        next_cursor = encode_cursor(
            [value.isoformat() if isinstance(value, datetime) else value, str(groups[-1].id)]
        )
    return Page(items=_summaries(db, user, groups), next_cursor=next_cursor)


def summaries(db: Session, user: User, release_group_ids: list[uuid.UUID]) -> list[ReleaseSummary]:
    """Summaries of these groups for the person, in the given order, hidden ones left out (for WN, WD and WX)."""
    ids = list(dict.fromkeys(release_group_ids))[:500]
    if not ids:
        return []
    stmt = select(ReleaseGroup).where(ReleaseGroup.id.in_(ids))
    clause = visible_clause(user)
    if clause is not None:
        stmt = stmt.where(clause)
    found = {g.id: g for g in db.scalars(stmt)}
    return _summaries(db, user, [found[i] for i in ids if i in found])


# --- one release ---------------------------------------------------------------------------------------------------


def _edition_view(edition: ReleaseEdition, owned: set[uuid.UUID]) -> EditionView:
    from sonara.services.watch.types import date_precision

    providers = [p for p in (edition.provenance or {}) if p != "library"]
    return EditionView(id=edition.id, title=edition.title, format=", ".join(edition.formats or []) or None,
                       country=edition.country, date=edition.release_date,
                       date_precision=date_precision(edition.release_date), label=edition.label,
                       catalog_number=edition.catalog_number, status=edition.status, track_count=edition.track_count,
                       album_id=edition.album_id if edition.album_id in owned else None, providers=providers)  # fmt: skip


def _sources(db: Session, group: ReleaseGroup, editions: list[ReleaseEdition]) -> list[dict[str, Any]]:
    """The catalog references the release is known through (no URLs: the release page links in-app)."""
    clauses = [ExternalCatalogReference.release_group_id == group.id]
    if editions:
        clauses.append(ExternalCatalogReference.edition_id.in_([e.id for e in editions]))
    refs = db.scalars(select(ExternalCatalogReference).where(
        or_(*clauses), ExternalCatalogReference.kind.in_(("release_group", "release")))
        .order_by(ExternalCatalogReference.provider, ExternalCatalogReference.kind))  # fmt: skip
    return [{"provider": r.provider, "kind": r.kind, "external_id": r.external_id, "state": r.state,
             "edition_id": r.edition_id, "checked_at": r.checked_at or r.fetched_at,
             "date": _provider_date(group, r)} for r in list(refs)[:50]]  # fmt: skip


def _provider_date(group: ReleaseGroup, ref: ExternalCatalogReference) -> str | None:
    """The provider's own date for the release: on its release group reference, or on its albums' references for a
    provider without groups (Deezer: grouped by title, its date is its earliest album's)."""
    entry = (group.provenance or {}).get(ref.provider)
    if not isinstance(entry, dict) or not (ref.kind == "release_group" or entry.get("grouped")):
        return None
    value = entry.get("date")
    return value if isinstance(value, str) else None


def _requirements(db: Session, user: User, edition_ids: list[uuid.UUID]) -> list[CollectionRequirement]:
    if not edition_ids:
        return []
    return list(db.scalars(select(CollectionRequirement).join(Collection, Collection.id == CollectionRequirement.collection_id)
                           .where(Collection.owner_id == user.id, Collection.state == "active",
                                  CollectionRequirement.edition_id.in_(edition_ids),
                                  CollectionRequirement.state == "eligible")))  # fmt: skip


_REQUESTED = ("awaiting_approval", "wishlisted", "queued")
_IN_PROGRESS = ("searching", "acquiring", "processing", "verifying")
_FOUND = ("candidate_found", "review")


def _tracks(db: Session, user: User, group: ReleaseGroup, edition: ReleaseEdition | None,
            ) -> tuple[list[TrackAvailability], dict[str, Any] | None, list[uuid.UUID], int]:  # fmt: skip
    """The main edition's tracks and where the person stands with each, the completion, the owned track ids and how
    many of them are replicated."""
    from sonara.services.collections import completeness
    from sonara.services.watch import lifecycle

    if edition is None:
        return [], None, [], 0
    evaluation = completeness.evaluate_edition(db, edition)
    slots = {(r.disc_number, r.position): r for r in db.scalars(select(ReleaseEditionTrack).where(
        ReleaseEditionTrack.edition_id == edition.id))}  # fmt: skip
    keys = [p.identity_key for p in evaluation.positions]
    missing = {m.identity_key: m for m in db.scalars(select(MissingRecording).where(
        MissingRecording.identity_key.in_(keys)))} if keys else {}  # fmt: skip
    wanted = {r.identity_key for r in _requirements(db, user, [edition.id]) if r.satisfaction == "missing"}
    today = clock.release_today(group)
    edition_out = lifecycle.date_out(edition.release_date or group.first_release_date, today,
                                     listed=edition.catalog_state == "complete") or group.lifecycle in lifecycle.OUT  # fmt: skip
    out: list[TrackAvailability] = []
    released = 0
    for p in evaluation.positions:
        slot = slots.get((p.disc_number, p.position))
        since = slot.available_since if slot is not None else None
        is_out = edition_out or lifecycle.date_out(since, today)
        released += is_out
        row = missing.get(p.identity_key) if p.identity_key in wanted else None
        if p.satisfaction in ("owned", "owned_quality_fail") and p.track_id is not None:
            state = "owned"
        elif row is not None and row.status in (*_REQUESTED, *_IN_PROGRESS):
            state = "requested"
        elif not is_out:
            state = "upcoming"
        elif p.identity_key in wanted:
            state = "missing"
        else:
            state = "released"
        recording = slot.musicbrainz_recording_id if slot is not None else None
        out.append(TrackAvailability(position=p.position, disc=p.disc_number, title=p.title or "",
                                     recording_mbid=recording,
                                     available_since=since if since and since != edition.release_date else None,
                                     owned_track_id=p.track_id if state == "owned" else None,
                                     missing_recording_id=row.id if row is not None else None, state=state))  # fmt: skip
    owned_ids = [t.owned_track_id for t in out if t.owned_track_id]
    total = len(out)
    owned = len(owned_ids)
    completion = {"owned": owned, "released": released, "total": total,
                  "partial": 0 < released < total, "edition_id": edition.id} if total else None  # fmt: skip
    return out, completion, owned_ids, evaluation.replicated


def _quality(db: Session, user: User, track_ids: list[uuid.UUID]) -> dict[str, Any] | None:
    """Sonara Quality's assessment of the owned recordings (people with ``quality.use``): counts by compliance and
    upgrade candidates, nothing claimed while unassessed."""
    if not track_ids or not user.has_permission("quality.use"):
        return None
    from sonara.models import RecordingQualityStatus

    counts: dict[str, int] = {}
    upgrades = 0
    rows = db.execute(select(RecordingQualityStatus.compliance, RecordingQualityStatus.upgrade_available)
                      .where(RecordingQualityStatus.track_id.in_(track_ids))).all()  # fmt: skip
    for compliance, upgrade in rows:
        counts[compliance or "unknown"] = counts.get(compliance or "unknown", 0) + 1
        upgrades += bool(upgrade)
    unassessed = len(set(track_ids)) - len(rows)
    if unassessed > 0:
        counts["unknown"] = counts.get("unknown", 0) + unassessed
    return {
        "compliance": counts,
        "upgrade_available": upgrades,
        "assessed": len(rows),
        "owned": len(set(track_ids)),
    }


def _acquisition(db: Session, user: User, tracks: list[TrackAvailability]) -> dict[str, Any] | None:
    if not user.has_permission("collections.use"):
        return None
    ids = [t.missing_recording_id for t in tracks if t.missing_recording_id]
    rows = list(db.scalars(select(MissingRecording).where(MissingRecording.id.in_(ids)))) if ids else []
    return {"requested": sum(r.status in _REQUESTED for r in rows),
            "in_progress": sum(r.status in _IN_PROGRESS for r in rows),
            "sources_available": sum(r.status in _FOUND or bool(r.source_candidates) for r in rows),
            "missing": sum(t.state == "missing" for t in tracks)}  # fmt: skip


def detail(db: Session, user: User, release_group_id: uuid.UUID) -> ReleaseDetail:
    """One release group for the person (NotFound when restrictions hide it)."""
    from sonara.services.watch import availability, changes

    group = visible_group(db, user, release_group_id)
    editions = list(db.scalars(select(ReleaseEdition).where(ReleaseEdition.release_group_id == group.id)))
    owned = _visible_albums(db, user, [e.album_id for e in editions if e.album_id])
    ordered = sorted(editions, key=lambda e: (e.release_date or "9999", e.title, str(e.id)))
    preferred = _preferred(editions)
    main = next((e for e in preferred if e.album_id in owned), None) or (preferred[0] if preferred else None)
    tracks, completion, owned_ids, replicated = _tracks(db, user, group, main)
    collection_id = db.scalar(select(Collection.id).where(
        Collection.owner_id == user.id, Collection.state != "archived", Collection.kind == "release_group",
        Collection.release_group_id == group.id).order_by(Collection.created_at).limit(1))  # fmt: skip
    return ReleaseDetail(
        summary=_summaries(db, user, [group])[0], editions=[_edition_view(e, owned) for e in ordered[:200]],
        sources=_sources(db, group, editions), date_history=changes._dates(db, group.id),
        changes=changes._events_for(db, group.id, limit=50), tracks=tracks, completion=completion,
        collection_id=collection_id, acquisition=_acquisition(db, user, tracks),
        quality=_quality(db, user, owned_ids),
        storage={"owned": len(set(owned_ids)), "replicated": replicated} if owned_ids else None,
        regions=availability.for_release(db, user, group.id),
    )  # fmt: skip


def metrics(db: Session, user: User) -> dict[str, Any]:
    """Overview metrics owned by WR: ``newly_discovered_recordings`` (last 7 days, the person's monitored scope) and
    ``recently_completed_releases`` (their release collections completed in the last 30 days)."""
    now = clock.now()
    found = (select(func.count(func.distinct(MissingRecording.id)))
             .select_from(CollectionRequirement)
             .join(Collection, Collection.id == CollectionRequirement.collection_id)
             .join(MissingRecording, MissingRecording.id == CollectionRequirement.missing_recording_id)
             .where(Collection.owner_id == user.id, Collection.state == "active",
                    CollectionRequirement.state == "eligible",
                    MissingRecording.discovered_at >= now - timedelta(days=7)))  # fmt: skip
    clause = visible_clause(user)
    if clause is not None:  # restricted: only recordings of releases the person may see
        found = (found.join(ReleaseEdition, ReleaseEdition.id == CollectionRequirement.edition_id)
                 .join(ReleaseGroup, ReleaseGroup.id == ReleaseEdition.release_group_id).where(clause))  # fmt: skip
    completed = (select(func.count(func.distinct(CollectionHistory.collection_id)))
                 .join(Collection, Collection.id == CollectionHistory.collection_id)
                 .where(CollectionHistory.user_id == user.id, CollectionHistory.action == "completed",
                        Collection.kind.in_(("release", "release_group")),
                        CollectionHistory.created_at >= now - timedelta(days=30)))  # fmt: skip
    return {"newly_discovered_recordings": int(db.scalar(found) or 0),
            "recently_completed_releases": int(db.scalar(completed) or 0)}  # fmt: skip


__all__ = ["EditionView", "ReleaseDetail", "ReleaseFilters", "TrackAvailability", "detail", "followed_clause",
           "list_releases", "may_see", "metrics", "missing_clause", "monitored_clause", "not_only_explicit", "owned_clause",
           "summaries",
           "visible_clause", "visible_group"]  # fmt: skip
