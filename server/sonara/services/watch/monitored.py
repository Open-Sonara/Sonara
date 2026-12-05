"""WX: the Watch center's Monitored artists and Monitored releases lists (§53.33; moved from Collections, WX33).

Read views over the existing rows, nothing of their own: the person's ``followed_artists`` (followed, monitored or
both; ``followed`` and ``monitoring`` are independent since migration 0069) and their ``release_group`` / ``release``
collections, each with what the pages show next to it:

* the **effective policy** (mode, release types, acquisition, notifications, refresh interval), each value with where
  it comes from and the administrator limit that lowered it: WP's ``profiles.resolve`` when built, else today's
  Collections resolution (``collections/monitoring.effective_for_follow`` / ``effective_for_collection``), only for
  monitored rows and only for people with ``collections.use``;
* the **latest** and the **upcoming release** from the shared catalog (``release_groups`` of the artist, by library
  artist or MusicBrainz artist; release groups hidden by the person's content restrictions are left out, WX22);
* the **last successful refresh** and the next one from the catalog references (``external_catalog_references``:
  ``checked_at``, else ``fetched_at``).

Actions go to their owners' routes (WE's ``/watch/artists/{id}/…`` and ``/watch/releases/{id}/…``, Collections'
``/collections/{id}/…``); nothing here changes anything.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal

from sqlalchemy import and_, func, literal, or_, select, tuple_
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.models import (
    Album,
    Artist,
    Collection,
    CollectionProfile,
    ExternalCatalogReference,
    FollowedArtist,
    ReleaseEdition,
    ReleaseGroup,
    User,
)
from sonara.services.collections.base import settings as collection_settings
from sonara.services.watch.base import NotSupported, Page
from sonara.services.watch.types import LIFECYCLES_UPCOMING, ReleaseSummary

ArtistFilter = Literal["all", "followed", "monitored", "paused"]
ReleaseFilter = Literal["all", "active", "paused"]
POLICY_KEYS = ("mode", "release_types", "acquisition_mode", "notify", "refresh_interval_hours")
RELEASED = ("released", "available", "partially_released")
UPCOMING = tuple(s for s in LIFECYCLES_UPCOMING if s != "partially_released")
RELEASE_KINDS = ("release_group", "release")


@dataclass(slots=True)
class ProfileBrief:
    id: uuid.UUID
    name: str
    official: bool


@dataclass(slots=True)
class MonitoredArtistView:
    """One of the person's ``followed_artists`` rows as the Monitored artists page shows it."""

    follow_id: uuid.UUID
    name: str
    artist_id: uuid.UUID | None
    musicbrainz_artist_id: uuid.UUID | None
    in_library: bool
    artwork_url: str | None
    followed: bool
    followed_at: datetime | None
    monitoring: str  # the Collections mode; "disabled" = not monitored
    state: Literal["off", "active", "paused"]
    paused_reason: str | None  # person, cap
    monitoring_started_at: datetime | None
    profile: ProfileBrief | None
    acquisition_mode: str
    policy: dict[str, Any] = field(default_factory=dict)  # key -> {value, source, limited?}
    collection_id: uuid.UUID | None = None
    completion: float | None = None
    latest_release: ReleaseSummary | None = None
    upcoming_release: ReleaseSummary | None = None
    last_success_at: datetime | None = None
    next_check_at: datetime | None = None
    catalog_state: str = "none"  # none, pending, ok, error
    last_error: str | None = None


@dataclass(slots=True)
class MonitoredReleaseView:
    """One of the person's monitored releases (a ``release_group`` collection, or ``release`` while no release group
    is known for the album)."""

    collection_id: uuid.UUID
    name: str
    kind: str
    state: str  # active, paused
    monitoring: str
    acquisition_mode: str
    profile: ProfileBrief | None
    policy: dict[str, Any] = field(default_factory=dict)
    completion: float | None = None
    eligible: int = 0
    satisfied: int = 0
    release_group_id: uuid.UUID | None = None
    album_id: uuid.UUID | None = None
    artist_id: uuid.UUID | None = None
    artist_name: str | None = None
    release: ReleaseSummary | None = None  # None: no release group yet, or hidden by restrictions
    refreshed_at: datetime | None = None  # the collection's last rebuild
    last_success_at: datetime | None = None  # the release's last successful catalog check
    next_check_at: datetime | None = None


# --- shared helpers -------------------------------------------------------------------------------------------------


def _visible(user: User, stmt: Any) -> Any:
    """Leave out release groups the person's content restrictions hide (WX22): the full rule of
    ``releases.visible_clause`` (a hidden library artist, by id or by MusicBrainz id; a release whose every edition
    is explicit when explicit music is hidden)."""
    from sonara.services.watch import releases

    clause = releases.visible_clause(user)
    return stmt if clause is None else stmt.where(clause)


def _profiles(db: Session, ids: set[uuid.UUID]) -> dict[uuid.UUID, ProfileBrief]:
    if not ids:
        return {}
    return {p.id: ProfileBrief(id=p.id, name=p.name, official=p.official_key is not None)
            for p in db.scalars(select(CollectionProfile).where(CollectionProfile.id.in_(ids)))}  # fmt: skip


def _checked(refs: list[ExternalCatalogReference]) -> tuple[datetime | None, datetime | None]:
    done = [r.checked_at or r.fetched_at for r in refs if (r.checked_at or r.fetched_at) is not None]
    due = [r.next_refresh_at for r in refs if r.next_refresh_at is not None]
    return (max(done) if done else None), (min(due) if due else None)  # type: ignore[type-var]


def _q(value: str | None) -> str | None:
    text = (value or "").strip()
    if len(text) > 200:
        raise ValidationFailed({"q": ["at most 200 characters"]})
    return text.lower() or None


def _like(text: str) -> str:
    return "%" + text.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


# --- monitored artists ----------------------------------------------------------------------------------------------


def _artist_policy(db: Session, user: User, row: FollowedArtist, cfg: Any) -> dict[str, Any]:
    from sonara.services.collections import monitoring
    from sonara.services.watch import profiles

    try:
        eff = profiles.resolve(db, user, follow=row, keys=list(POLICY_KEYS))
    except NotSupported:
        eff = monitoring.effective_for_follow(db, user, row, cfg=cfg)
    return {k: eff[k].out() for k in POLICY_KEYS if k in eff}


def _artist_refs(db: Session, rows: list[FollowedArtist],
                 mb_of: dict[uuid.UUID, uuid.UUID]) -> dict[uuid.UUID, list[ExternalCatalogReference]]:  # fmt: skip
    """Each follow's artist references: by library artist, by MusicBrainz artist, by provider + id."""
    ids = {r.artist_id for r in rows if r.artist_id}
    keys: set[tuple[str, str]] = set()
    for r in rows:
        mbid = r.musicbrainz_artist_id or (mb_of.get(r.artist_id) if r.artist_id else None)
        if mbid:
            keys.add(("musicbrainz", str(mbid)))
        if r.provider and r.external_id:
            keys.add((r.provider, r.external_id))
    clauses: list[Any] = []
    if ids:
        clauses.append(ExternalCatalogReference.artist_id.in_(ids))
    if keys:
        clauses.append(
            tuple_(ExternalCatalogReference.provider, ExternalCatalogReference.external_id).in_(list(keys))
        )
    found: list[ExternalCatalogReference] = (
        list(db.scalars(select(ExternalCatalogReference).where(ExternalCatalogReference.kind == "artist", or_(*clauses))))
        if clauses else []
    )  # fmt: skip
    out: dict[uuid.UUID, list[ExternalCatalogReference]] = {}
    for r in rows:
        mbid = r.musicbrainz_artist_id or (mb_of.get(r.artist_id) if r.artist_id else None)
        mine = [ref for ref in found
                if (r.artist_id is not None and ref.artist_id == r.artist_id)
                or (mbid is not None and ref.provider == "musicbrainz" and ref.external_id == str(mbid))
                or (r.provider is not None and ref.provider == r.provider and ref.external_id == r.external_id)]  # fmt: skip
        out[r.id] = list({(ref.provider, ref.external_id): ref for ref in mine}.values())
    return out


def _releases_of(db: Session, user: User, rows: list[FollowedArtist], *,
                 upcoming: bool) -> dict[uuid.UUID, ReleaseGroup]:  # fmt: skip
    """Each follow's newest released group (or soonest upcoming one), one query for the page (DISTINCT ON)."""
    if not rows:
        return {}
    artist = Artist
    match = or_(
        and_(FollowedArtist.artist_id.isnot(None), ReleaseGroup.artist_id == FollowedArtist.artist_id),
        and_(FollowedArtist.musicbrainz_artist_id.isnot(None),
             ReleaseGroup.musicbrainz_artist_id == FollowedArtist.musicbrainz_artist_id),
        and_(artist.musicbrainz_id.isnot(None), ReleaseGroup.musicbrainz_artist_id == artist.musicbrainz_id),
    )  # fmt: skip
    stmt = (select(FollowedArtist.id, ReleaseGroup)
            .select_from(FollowedArtist)
            .outerjoin(artist, artist.id == FollowedArtist.artist_id)
            .join(ReleaseGroup, match)
            .where(FollowedArtist.id.in_([r.id for r in rows]), ReleaseGroup.first_release_date.isnot(None),
                   ReleaseGroup.lifecycle.in_(UPCOMING if upcoming else RELEASED))
            .distinct(FollowedArtist.id))  # fmt: skip
    order = ReleaseGroup.first_release_date.asc() if upcoming else ReleaseGroup.first_release_date.desc()
    stmt = _visible(user, stmt.order_by(FollowedArtist.id, order, ReleaseGroup.id))
    return {row[0]: row[1] for row in db.execute(stmt)}


def _artist_match(db: Session, artist_id: uuid.UUID | None, musicbrainz_artist_id: uuid.UUID | None) -> Any:
    """Follows of one artist: by library artist, or by its MusicBrainz identity (a follow made before the artist was
    in the library, or of an artist outside it)."""
    mbids = {musicbrainz_artist_id} if musicbrainz_artist_id else set()
    clauses: list[Any] = []
    if artist_id is not None:
        clauses.append(FollowedArtist.artist_id == artist_id)
        mbid = db.scalar(select(Artist.musicbrainz_id).where(Artist.id == artist_id))
        if mbid is not None:
            mbids.add(mbid)
    if mbids:
        clauses.append(FollowedArtist.musicbrainz_artist_id.in_(mbids))
        clauses.append(
            FollowedArtist.artist_id.in_(select(Artist.id).where(Artist.musicbrainz_id.in_(mbids)))
        )
    return or_(*clauses)


def monitored_artists(db: Session, user: User, *, filter: ArtistFilter = "all", q: str | None = None,
                      limit: int = 50, cursor: str | None = None, artist_id: uuid.UUID | None = None,
                      musicbrainz_artist_id: uuid.UUID | None = None) -> Page[MonitoredArtistView]:  # fmt: skip
    """``GET /watch/monitoring/artists``: the artists the person follows or monitors (``filter``: ``followed``,
    ``monitored``, ``paused``; ``artist_id`` / ``musicbrainz_artist_id``: one artist, as the artist page asks), by
    name, with their effective policy, latest and upcoming release and last check."""
    from sonara.schemas.library import artwork_url
    from sonara.services.collections import monitoring
    from sonara.services.collections.service import completion

    text = _q(q)
    stmt = select(FollowedArtist).where(FollowedArtist.user_id == user.id)
    if artist_id is not None or musicbrainz_artist_id is not None:
        stmt = stmt.where(_artist_match(db, artist_id, musicbrainz_artist_id))
    if filter == "followed":
        stmt = stmt.where(FollowedArtist.followed.is_(True))
    elif filter == "monitored":
        stmt = stmt.where(FollowedArtist.monitoring != "disabled")
    elif filter == "paused":
        stmt = stmt.where(
            FollowedArtist.monitoring != "disabled", FollowedArtist.monitoring_paused_at.isnot(None)
        )
    if text:
        stmt = stmt.where(FollowedArtist.name_key.ilike(_like(text)))
    if cursor:
        key, ident = decode_cursor(cursor, 2)
        try:
            stmt = stmt.where(tuple_(FollowedArtist.name_key, FollowedArtist.id)
                              > tuple_(literal(str(key)), literal(uuid.UUID(str(ident)))))  # fmt: skip
        except ValueError as exc:
            raise BadRequest("Invalid cursor.") from exc
    rows = list(db.scalars(stmt.order_by(FollowedArtist.name_key, FollowedArtist.id).limit(limit + 1)))
    nxt = encode_cursor([rows[limit - 1].name_key, str(rows[limit - 1].id)]) if len(rows) > limit else None
    rows = rows[:limit]
    ids = {r.artist_id for r in rows if r.artist_id}
    artists = {a.id: a for a in db.scalars(select(Artist).where(Artist.id.in_(ids)))} if ids else {}
    mb_of = {a.id: a.musicbrainz_id for a in artists.values() if a.musicbrainz_id}
    refs = _artist_refs(db, rows, mb_of)
    latest = _releases_of(db, user, rows, upcoming=False)
    upcoming = _releases_of(db, user, rows, upcoming=True)
    collections = {c.id: c for c in db.scalars(select(Collection).where(
        Collection.id.in_({r.collection_id for r in rows if r.collection_id})))}  # fmt: skip
    profiles = _profiles(db, {r.profile_id for r in rows if r.profile_id})
    member = user.has_permission("collections.use")
    cfg = collection_settings(db)
    items = []
    for row in rows:
        artist = artists.get(row.artist_id) if row.artist_id else None
        monitored = row.monitoring != "disabled"
        mine = refs.get(row.id, [])
        last, due = _checked(mine)
        collection = collections.get(row.collection_id) if row.collection_id else None
        art = artwork_url(artist.artwork_id) if artist is not None and artist.artwork_id else row.artwork_url
        errors = [ref.last_error for ref in mine if ref.state in ("error", "not_found") and ref.last_error]
        items.append(MonitoredArtistView(
            follow_id=row.id, name=artist.name if artist is not None else row.name, artist_id=row.artist_id,
            musicbrainz_artist_id=row.musicbrainz_artist_id or (artist.musicbrainz_id if artist is not None else None),
            in_library=artist is not None, artwork_url=art, followed=row.followed, followed_at=row.followed_at,
            monitoring=row.monitoring,
            state="off" if not monitored else ("paused" if row.monitoring_paused_at is not None else "active"),
            paused_reason=row.monitoring_paused_reason if monitored and row.monitoring_paused_at else None,
            monitoring_started_at=row.monitoring_started_at if monitored else None,
            profile=profiles.get(row.profile_id) if row.profile_id else None,
            acquisition_mode=row.acquisition_mode,
            policy=_artist_policy(db, user, row, cfg) if monitored and member else {},
            collection_id=collection.id if collection is not None else None,
            completion=completion(collection) if collection is not None else None,
            latest_release=ReleaseSummary.from_group(latest[row.id]) if row.id in latest else None,
            upcoming_release=ReleaseSummary.from_group(upcoming[row.id]) if row.id in upcoming else None,
            last_success_at=last, next_check_at=due if monitored and row.monitoring_paused_at is None else None,
            catalog_state=monitoring.catalog_state(mine), last_error=errors[0] if errors else None,
        ))  # fmt: skip
    return Page(items=items, next_cursor=nxt)


# --- monitored releases ---------------------------------------------------------------------------------------------


def _release_policy(db: Session, user: User, collection: Collection, cfg: Any) -> dict[str, Any]:
    from sonara.services.collections import monitoring
    from sonara.services.watch import profiles

    try:
        eff = profiles.resolve(db, user, collection=collection, keys=list(POLICY_KEYS))
    except NotSupported:
        eff = monitoring.effective_for_collection(db, collection, cfg=cfg)
    return {k: eff[k].out() for k in POLICY_KEYS if k in eff}


def monitored_releases(db: Session, user: User, *, filter: ReleaseFilter = "all", q: str | None = None,
                       limit: int = 50, cursor: str | None = None) -> Page[MonitoredReleaseView]:  # fmt: skip
    """``GET /watch/monitoring/releases``: the releases the person monitors (their ``release_group`` and ``release``
    collections that aren't archived), by name, with the release's lifecycle and date, the effective policy and the
    last catalog check."""
    from sonara.services.collections.service import completion

    text = _q(q)
    stmt = select(Collection).where(Collection.owner_id == user.id, Collection.kind.in_(RELEASE_KINDS),
                                    Collection.monitoring != "disabled", Collection.state != "archived")  # fmt: skip
    if filter == "active":
        stmt = stmt.where(Collection.state == "active")
    elif filter == "paused":
        stmt = stmt.where(Collection.state == "paused")
    if text:
        stmt = stmt.where(func.lower(Collection.name).like(_like(text)))
    if cursor:
        key, ident = decode_cursor(cursor, 2)
        try:
            stmt = stmt.where(tuple_(func.lower(Collection.name), Collection.id)
                              > tuple_(literal(str(key)), literal(uuid.UUID(str(ident)))))  # fmt: skip
        except ValueError as exc:
            raise BadRequest("Invalid cursor.") from exc
    rows = list(db.scalars(stmt.order_by(func.lower(Collection.name), Collection.id).limit(limit + 1)))
    nxt = (
        encode_cursor([rows[limit - 1].name.lower(), str(rows[limit - 1].id)]) if len(rows) > limit else None
    )
    rows = rows[:limit]
    group_ids = {c.release_group_id for c in rows if c.release_group_id}
    groups = {g.id: g for g in db.scalars(_visible(user, select(ReleaseGroup).where(ReleaseGroup.id.in_(group_ids))))} \
        if group_ids else {}  # fmt: skip
    hidden = group_ids - set(groups)
    refs: dict[uuid.UUID, list[ExternalCatalogReference]] = {}
    if groups:
        for ref in db.scalars(select(ExternalCatalogReference).where(
                ExternalCatalogReference.release_group_id.in_(set(groups)))):  # fmt: skip
            if ref.release_group_id is not None:
                refs.setdefault(ref.release_group_id, []).append(ref)
    albums = _albums(db, rows)
    artist_ids = {g.artist_id for g in groups.values() if g.artist_id} | {
        a.album_artist_id for a in albums.values() if a is not None and a.album_artist_id}  # fmt: skip
    artists = (
        {a.id: a for a in db.scalars(select(Artist).where(Artist.id.in_(artist_ids)))} if artist_ids else {}
    )
    profiles = _profiles(db, {c.profile_id for c in rows if c.profile_id})
    cfg = collection_settings(db)
    items = []
    for c in rows:
        group = groups.get(c.release_group_id) if c.release_group_id else None
        album = albums.get(c.id)
        artist_id = (group.artist_id if group is not None else None) or (
            album.album_artist_id if album else None
        )
        artist = artists.get(artist_id) if artist_id else None
        last, due = _checked(refs.get(group.id, []) if group is not None else [])
        summary = ReleaseSummary.from_group(group, album_id=album.id if album else None, monitored=True,
                                            owned=album is not None) if group is not None else None  # fmt: skip
        items.append(MonitoredReleaseView(
            collection_id=c.id, name=c.name, kind=c.kind, state=c.state, monitoring=c.monitoring,
            acquisition_mode=c.acquisition_mode, profile=profiles.get(c.profile_id) if c.profile_id else None,
            policy=_release_policy(db, user, c, cfg), completion=completion(c), eligible=c.eligible_count,
            satisfied=c.satisfied_count,
            release_group_id=c.release_group_id if c.release_group_id not in hidden else None,
            album_id=album.id if album is not None else None, artist_id=artist.id if artist is not None else None,
            artist_name=artist.name if artist is not None else (group.artist_name if group is not None else None),
            release=summary, refreshed_at=c.refreshed_at, last_success_at=last,
            next_check_at=due if c.state == "active" else None,
        ))  # fmt: skip
    return Page(items=items, next_cursor=nxt)


def _albums(db: Session, rows: list[Collection]) -> dict[uuid.UUID, Album | None]:
    """The owned album of each release collection (its own album, its edition's, or an owned edition of its group)."""
    out: dict[uuid.UUID, Album | None] = {}
    for c in rows:
        album_id = c.album_id
        if album_id is None and c.edition_id is not None:
            album_id = db.scalar(select(ReleaseEdition.album_id).where(ReleaseEdition.id == c.edition_id))
        if album_id is None and c.release_group_id is not None:
            album_id = db.scalar(select(ReleaseEdition.album_id).where(
                ReleaseEdition.release_group_id == c.release_group_id, ReleaseEdition.album_id.isnot(None)).limit(1))  # fmt: skip
        out[c.id] = db.get(Album, album_id) if album_id else None
    return out


__all__ = ["POLICY_KEYS", "MonitoredArtistView", "MonitoredReleaseView", "ProfileBrief", "monitored_artists",
           "monitored_releases"]  # fmt: skip
