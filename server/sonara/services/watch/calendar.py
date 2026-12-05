"""WN: the release calendar (§53.10). One windowed query, :func:`releases`, behind ``GET /watch/calendar``,
``GET /watch/upcoming`` and the old ``GET /releases/upcoming`` (no second upcoming query, WX33). Restrictions applied
explicitly (WX22); imprecise dates are grouped in bands ("Sometime in May 2026", "Sometime in 2026") instead of a
day; with no catalog data, owned albums' ``release_date`` is the local-only fallback.

Whose releases: the person's own schedule only — release groups of artists they follow or monitor (by library artist
or MusicBrainz artist), release groups they monitor (``release_group`` collections) and releases they asked to be
reminded of. Nobody else's follows show up, even though the catalog rows are shared.

Dates stay as the catalog gives them (``YYYY``, ``YYYY-MM``, ``YYYY-MM-DD``): a month or a year date is never placed
on a day; it counts as upcoming until its whole period has passed (WC11). Windows are days in the person's calendar;
"today" is the person's (``clock.today_for``).

Restrictions (WX22): the catalog tables have no loader criteria, so for a person with content restrictions a release
shows only when its artist is a library artist they may see (by id or MusicBrainz id); with ``hide_explicit``,
releases whose editions are all explicit are left out too. Owned albums are read through the ORM (restrictions
apply).
"""

from __future__ import annotations

import uuid
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from datetime import UTC, date, timedelta
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.sql import in_values
from sonara.models import (
    Album,
    Artist,
    Collection,
    ExternalCatalogReference,
    FollowedArtist,
    ReleaseEdition,
    ReleaseGroup,
    ReleaseReminder,
    User,
    UserPreferences,
)
from sonara.services import restrictions
from sonara.services.watch import clock
from sonara.services.watch.base import NotSupported
from sonara.services.watch.types import ReleaseSummary, date_precision

MAX_DAYS = 400  # a calendar window: about a year
MAX_ROWS = 2000  # release groups one window reads at most
MAX_LOCAL_ALBUMS = 300
MAX_VIDEOS = 300
UPCOMING_DAYS = 90  # the overview's "upcoming releases"
# lifecycles with nothing left to come (cancelled and withdrawn ones still show in the calendar, labelled)
ENDED = ("cancelled", "withdrawn", "unavailable", "archived")
RELEASED = ("released", "available")
UNCERTAIN = ("unconfirmed", "conflicting")  # date confidences that aren't confirmed
_RANK = {"day": 0, "month": 1, "year": 2}
MONTHS = ("January", "February", "March", "April", "May", "June", "July", "August", "September", "October",
          "November", "December")  # fmt: skip


@dataclass(slots=True)
class CalendarFilters:
    followed: bool | None = None
    monitored: bool | None = None
    genres: list[str] = field(default_factory=list)
    labels: list[str] = field(default_factory=list)
    primary_types: list[str] = field(default_factory=list)
    confirmed: bool | None = None  # True: day precision only; False: provisional only
    acquired: bool | None = None
    missing: bool | None = None
    include_videos: bool = False  # music videos by discovery date
    artist_id: uuid.UUID | None = None


@dataclass(slots=True)
class CalendarDay:
    day: date
    releases: list[ReleaseSummary] = field(default_factory=list)
    videos: list[dict[str, Any]] = field(default_factory=list)
    # local-only fallback (no catalog data): owned albums released that day ({album_id, title, artist_id,
    # artist_name, date, precision})
    albums: list[dict[str, Any]] = field(default_factory=list)


@dataclass(slots=True)
class CalendarBand:
    """Releases known only to a month or a year ("Sometime in May 2026")."""

    precision: str  # month, year
    label: str  # 2026-05 or 2026
    releases: list[ReleaseSummary] = field(default_factory=list)
    albums: list[dict[str, Any]] = field(
        default_factory=list
    )  # local-only fallback: owned albums with a year only


@dataclass(slots=True)
class CalendarView:
    start: date
    end: date
    timezone: str  # the person's
    days: list[CalendarDay] = field(default_factory=list)
    bands: list[CalendarBand] = field(default_factory=list)
    local_only: bool = False  # built from owned albums only (no catalog data)
    # music videos were asked for but aren't available on this server yet (Watch's videos aren't built)
    videos_unavailable: bool = False


# --- dates --------------------------------------------------------------------------------------------------------


def period_end(value: str) -> date:
    """The last day a catalog date can mean: the day itself, the month's last day, the year's last day."""
    precision = date_precision(value)
    if precision == "day":
        return date.fromisoformat(value)
    if precision == "month":
        year, month = int(value[:4]), int(value[5:7])
        first_next = date(year + (month == 12), month % 12 + 1, 1)
        return first_next - timedelta(days=1)
    return date(int(value[:4]), 12, 31)


def date_text(value: str | None, precision: str | None = None) -> str:
    """A catalog date at its precision: "12 March 2027", "March 2027", "2027" (never a day that wasn't given)."""
    if not value:
        return "date not announced"
    kind = precision if precision in _RANK else date_precision(value)
    parts = value.split("-")
    month = (
        MONTHS[int(parts[1]) - 1]
        if len(parts) > 1 and parts[1].isdigit() and 1 <= int(parts[1]) <= 12
        else None
    )
    if kind == "day" and month and len(parts) == 3:
        return f"{int(parts[2])} {month} {parts[0]}"
    if kind in ("day", "month") and month:
        return f"{month} {parts[0]}"
    return parts[0]


def in_window(start: date, end: date | None) -> Any:
    """Release groups whose date (at its precision) overlaps ``start``..``end`` (open-ended without ``end``)."""
    d, n = ReleaseGroup.first_release_date, func.length(ReleaseGroup.first_release_date)
    s = start.isoformat()

    def within(length: int) -> Any:
        low = d >= s[:length]
        return (
            and_(n == length, low, d <= end.isoformat()[:length])
            if end is not None
            else and_(n == length, low)
        )

    return or_(within(10), within(7), within(4))


# --- whose releases -----------------------------------------------------------------------------------------------


@dataclass(slots=True)
class _Scope:
    followed_ids: set[uuid.UUID] = field(default_factory=set)
    followed_mbids: set[uuid.UUID] = field(default_factory=set)
    monitored_ids: set[uuid.UUID] = field(default_factory=set)
    monitored_mbids: set[uuid.UUID] = field(default_factory=set)
    release_groups: dict[uuid.UUID, str] = field(default_factory=dict)  # monitored release → acquisition mode
    reminded: set[uuid.UUID] = field(default_factory=set)
    modes: dict[uuid.UUID, str] = field(
        default_factory=dict
    )  # artist id or MusicBrainz id → acquisition mode

    @property
    def empty(self) -> bool:
        return not (self.followed_ids or self.followed_mbids or self.monitored_ids or self.monitored_mbids
                    or self.release_groups or self.reminded)  # fmt: skip


def _scope(db: Session, user: User) -> _Scope:
    scope = _Scope()
    library: dict[uuid.UUID, tuple[bool, bool, str]] = {}
    for artist_id, mbid, followed, monitoring, mode in db.execute(
        select(FollowedArtist.artist_id, FollowedArtist.musicbrainz_artist_id, FollowedArtist.followed,
               FollowedArtist.monitoring, FollowedArtist.acquisition_mode).where(FollowedArtist.user_id == user.id)
    ):  # fmt: skip
        monitored = monitoring != "disabled"
        if artist_id is not None:
            library[artist_id] = (bool(followed), monitored, mode)
            if followed:
                scope.followed_ids.add(artist_id)
            if monitored:
                scope.monitored_ids.add(artist_id)
                scope.modes[artist_id] = mode
        if mbid is not None:
            if followed:
                scope.followed_mbids.add(mbid)
            if monitored:
                scope.monitored_mbids.add(mbid)
                scope.modes.setdefault(mbid, mode)
    if library:
        for artist_id, mbid in db.execute(select(Artist.id, Artist.musicbrainz_id).where(
                in_values(Artist.id, list(library)), Artist.musicbrainz_id.isnot(None))):  # fmt: skip
            if mbid is None:
                continue
            followed, monitored, mode = library[artist_id]
            if followed:
                scope.followed_mbids.add(mbid)
            if monitored:
                scope.monitored_mbids.add(mbid)
                scope.modes.setdefault(mbid, mode)
    for group_id, mode in db.execute(select(Collection.release_group_id, Collection.acquisition_mode).where(
            Collection.owner_id == user.id, Collection.kind == "release_group", Collection.state != "archived",
            Collection.monitoring != "disabled", Collection.release_group_id.isnot(None))):  # fmt: skip
        if group_id is not None:
            scope.release_groups[group_id] = mode
    scope.reminded = set(db.scalars(select(ReleaseReminder.release_group_id).where(
        ReleaseReminder.user_id == user.id, ReleaseReminder.state != "cancelled")))  # fmt: skip
    return scope


def _whose(scope: _Scope) -> list[Any]:
    who: list[Any] = []
    ids = scope.followed_ids | scope.monitored_ids
    mbids = scope.followed_mbids | scope.monitored_mbids
    if ids:
        who.append(in_values(ReleaseGroup.artist_id, list(ids)))
    if mbids:
        who.append(in_values(ReleaseGroup.musicbrainz_artist_id, list(mbids)))
    groups = set(scope.release_groups) | scope.reminded
    if groups:
        who.append(in_values(ReleaseGroup.id, list(groups)))
    return who


def _query(db: Session, scope: _Scope, *, start: date | None, end: date | None,
           filters: CalendarFilters) -> list[ReleaseGroup]:  # fmt: skip
    """The person's release groups in the window (dated ones only; archived ones left out), oldest first."""
    who = _whose(scope)
    if not who:
        return []
    stmt = select(ReleaseGroup).where(or_(*who), ReleaseGroup.lifecycle != "archived",
                                      ReleaseGroup.first_release_date.isnot(None))  # fmt: skip
    if start is not None:
        stmt = stmt.where(in_window(start, end))
    if filters.artist_id is not None:
        artist_mbid = db.scalar(select(Artist.musicbrainz_id).where(Artist.id == filters.artist_id))
        one = [ReleaseGroup.artist_id == filters.artist_id]
        if artist_mbid is not None:
            one.append(ReleaseGroup.musicbrainz_artist_id == artist_mbid)
        stmt = stmt.where(or_(*one))
    if filters.primary_types:
        stmt = stmt.where(
            func.lower(ReleaseGroup.primary_type).in_([t.lower() for t in filters.primary_types])
        )
    return list(db.scalars(stmt.order_by(ReleaseGroup.first_release_date, ReleaseGroup.id).limit(MAX_ROWS)))


# --- one release for the person -----------------------------------------------------------------------------------


@dataclass(slots=True)
class _Row:
    group: ReleaseGroup
    summary: ReleaseSummary
    precision: str
    editions: int = 0
    labels: list[str] = field(default_factory=list)
    provider: str | None = None

    def key(self) -> tuple[str, int, str, str]:
        """Soonest first; a month or year date after the dated releases of its period."""
        value = self.group.first_release_date or "9999"
        return period_end(value).isoformat(), _RANK.get(self.precision, 3), value, str(self.group.id)


def _explicit(editions: list[ReleaseEdition]) -> bool:
    kinds = [set(e.edition_kinds or []) for e in editions]
    return any("explicit" in k for k in kinds) and not any("clean" in k for k in kinds)


def _hidden(db: Session, user: User, groups: list[ReleaseGroup],
            editions: dict[uuid.UUID, list[ReleaseEdition]]) -> set[uuid.UUID]:  # fmt: skip
    """Release groups the person's content restrictions hide (WX22): only releases of library artists they may see,
    and no all-explicit ones with ``hide_explicit``."""
    rules = restrictions.of(user)
    if not rules.active:
        return set()
    artist_ids = {g.artist_id for g in groups if g.artist_id is not None}
    mbids = {g.musicbrainz_artist_id for g in groups if g.artist_id is None and g.musicbrainz_artist_id}
    with restrictions.scoped(db, user):
        visible_ids = set(db.scalars(select(Artist.id).where(in_values(Artist.id, list(artist_ids))))) \
            if artist_ids else set()  # fmt: skip
        visible_mbids = set(db.scalars(select(Artist.musicbrainz_id).where(
            in_values(Artist.musicbrainz_id, list(mbids))))) if mbids else set()  # fmt: skip
    hidden: set[uuid.UUID] = set()
    for g in groups:
        seen = (
            g.artist_id in visible_ids
            if g.artist_id is not None
            else g.musicbrainz_artist_id in visible_mbids
        )
        if not seen or (rules.hide_explicit and _explicit(editions.get(g.id, []))):
            hidden.add(g.id)
    return hidden


def _rows(db: Session, user: User, scope: _Scope, groups: list[ReleaseGroup], filters: CalendarFilters | None = None,
          *, with_provider: bool = False) -> list[_Row]:  # fmt: skip
    """The person's view of these release groups (hidden ones left out, filters applied), in the given order."""
    if not groups:
        return []
    ids = [g.id for g in groups]
    editions: dict[uuid.UUID, list[ReleaseEdition]] = defaultdict(list)
    for edition in db.scalars(select(ReleaseEdition).where(in_values(ReleaseEdition.release_group_id, ids))
                              .order_by(ReleaseEdition.release_date.nulls_last(), ReleaseEdition.id)):  # fmt: skip
        editions[edition.release_group_id].append(edition)  # type: ignore[index]
    hidden = _hidden(db, user, groups, editions)
    album_ids = {e.album_id for es in editions.values() for e in es if e.album_id is not None}
    owned: dict[uuid.UUID, uuid.UUID] = {}
    with restrictions.scoped(db, user):  # owned albums the person may see
        conditions = [in_values(Album.release_group_id, ids)]
        if album_ids:
            conditions.append(in_values(Album.id, list(album_ids)))
        visible_albums: dict[uuid.UUID, uuid.UUID | None] = dict(
            db.execute(select(Album.id, Album.release_group_id).where(or_(*conditions))).tuples().all())  # fmt: skip
    for owned_album, owned_group in visible_albums.items():
        if owned_group is not None:
            owned.setdefault(owned_group, owned_album)
    for group_id, es in editions.items():
        for e in es:
            if e.album_id is not None and e.album_id in visible_albums:
                owned.setdefault(group_id, e.album_id)
    providers: dict[uuid.UUID, str] = {}
    if with_provider:
        for ref_group, provider in db.execute(select(ExternalCatalogReference.release_group_id,
                                                     func.min(ExternalCatalogReference.provider))
                                              .where(in_values(ExternalCatalogReference.release_group_id, ids))
                                              .group_by(ExternalCatalogReference.release_group_id)):  # fmt: skip
            if ref_group is not None and provider:
                providers[ref_group] = provider
    f = filters or CalendarFilters()
    genres = {g.lower() for g in f.genres}
    labels = {x.lower() for x in f.labels}
    today = clock.today_for(db, user)
    rows: list[_Row] = []
    for g in groups:
        if g.id in hidden:
            continue
        es = editions.get(g.id, [])
        followed = (g.artist_id in scope.followed_ids) or (g.musicbrainz_artist_id in scope.followed_mbids)
        monitored = (g.artist_id in scope.monitored_ids or g.musicbrainz_artist_id in scope.monitored_mbids
                     or g.id in scope.release_groups)  # fmt: skip
        album_id = owned.get(g.id)
        precision = date_precision(g.first_release_date)
        confirmed = precision == "day" and g.date_confidence not in UNCERTAIN and g.lifecycle != "unconfirmed"
        out_now = g.lifecycle in RELEASED or (
            g.first_release_date is not None and period_end(g.first_release_date) < today)  # fmt: skip
        missing = album_id is None and out_now and g.lifecycle not in ENDED
        edition_labels = sorted({e.label for e in es if e.label})
        if f.followed is not None and followed != f.followed:
            continue
        if f.monitored is not None and monitored != f.monitored:
            continue
        if f.confirmed is not None and confirmed != f.confirmed:
            continue
        if f.acquired is not None and (album_id is not None) != f.acquired:
            continue
        if f.missing is not None and missing != f.missing:
            continue
        if genres and not genres & {x.lower() for x in (g.genres or [])}:
            continue
        if labels and not labels & {x.lower() for x in edition_labels}:
            continue
        mode = scope.release_groups.get(g.id) or (scope.modes.get(g.artist_id) if g.artist_id else None) or (
            scope.modes.get(g.musicbrainz_artist_id) if g.musicbrainz_artist_id else None)  # fmt: skip
        artwork = next((e.artwork_url for e in es if e.artwork_url), None)
        summary = ReleaseSummary.from_group(g, album_id=album_id, artwork_url=artwork, followed=followed,
                                            monitored=monitored, owned=album_id is not None,
                                            acquisition_mode=mode)  # fmt: skip
        summary.date_precision = precision  # from the date itself, never stale
        rows.append(_Row(group=g, summary=summary, precision=precision, editions=len(es), labels=edition_labels,
                         provider=providers.get(g.id)))  # fmt: skip
    return rows


def _zone_name(db: Session, user: User) -> str:
    """The person's IANA time zone name ("UTC" when unset or unknown here)."""
    prefs = db.get(UserPreferences, user.id)
    name = prefs.timezone if prefs is not None else None
    return name if name and clock.zone(name) is not UTC else "UTC"


# --- the calendar -------------------------------------------------------------------------------------------------


def releases(
    db: Session, user: User, start: date, end: date, filters: CalendarFilters | None = None
) -> CalendarView:
    """Releases (and optionally videos) between ``start`` and ``end`` inclusive in the person's time zone; at most
    a year."""
    if end < start or (end - start).days > MAX_DAYS:
        raise ValidationFailed({"end": [f"on or after start, at most {MAX_DAYS} days later"]})
    f = filters or CalendarFilters()
    view = CalendarView(start=start, end=end, timezone=_zone_name(db, user))
    days: dict[date, CalendarDay] = {}
    bands: dict[str, CalendarBand] = {}
    with restrictions.scoped(db, user):
        scope = _scope(db, user)
        rows = _rows(db, user, scope, _query(db, scope, start=start, end=end, filters=f), f)
        for row in rows:
            value = row.group.first_release_date or ""
            if row.precision == "day":
                day = date.fromisoformat(value)
                days.setdefault(day, CalendarDay(day=day)).releases.append(row.summary)
            elif row.precision in ("month", "year"):
                bands.setdefault(value, CalendarBand(precision=row.precision, label=value)).releases.append(
                    row.summary
                )
        if not rows and not _has_catalog(db, scope):
            view.local_only = True
            _local_albums(db, scope, start, end, days, bands, f)
        if f.include_videos:
            view.videos_unavailable = not _videos(db, user, start, end, days)
    for entry in days.values():
        entry.releases.sort(key=lambda s: ((s.artist_name or "").lower(), s.title.lower()))
    view.days = [days[d] for d in sorted(days)]
    view.bands = [bands[k] for k in sorted(bands, key=lambda k: (k[:4], len(k) == 4, k))]
    return view


def _has_catalog(db: Session, scope: _Scope) -> bool:
    who = _whose(scope)
    return bool(who) and db.scalar(select(ReleaseGroup.id).where(or_(*who)).limit(1)) is not None


def _local_albums(db: Session, scope: _Scope, start: date, end: date, days: dict[date, CalendarDay],
                  bands: dict[str, CalendarBand], filters: CalendarFilters) -> None:  # fmt: skip
    """No catalog data for the person: owned albums by their tagged release date (restrictions apply through the
    ORM). The followed and monitored artists' albums when there are any, else the library's."""
    artists = scope.followed_ids | scope.monitored_ids
    if filters.artist_id is not None:
        artists = {filters.artist_id}
    stmt = select(Album).where(or_(and_(Album.release_date >= start, Album.release_date <= end),
                                   and_(Album.release_date.is_(None), Album.release_year >= start.year,
                                        Album.release_year <= end.year)))  # fmt: skip
    if artists:
        stmt = stmt.where(in_values(Album.album_artist_id, list(artists)))
    for album in db.scalars(stmt.order_by(Album.release_date, Album.title).limit(MAX_LOCAL_ALBUMS)):
        item = {"album_id": album.id, "title": album.title, "artist_id": album.album_artist_id,
                "artist_name": album.album_artist.name if album.album_artist else None,
                "date": album.release_date.isoformat() if album.release_date else str(album.release_year),
                "precision": "day" if album.release_date else "year"}  # fmt: skip
        if album.release_date is not None:
            days.setdefault(album.release_date, CalendarDay(day=album.release_date)).albums.append(item)
        else:
            label = str(album.release_year)
            bands.setdefault(label, CalendarBand(precision="year", label=label)).albums.append(item)


def _videos(db: Session, user: User, start: date, end: date, days: dict[date, CalendarDay]) -> bool:
    """Music videos found between ``start`` and ``end`` (by the day they were found, in the person's zone; videos
    have no reliable release dates). False when Watch's videos aren't built on this server."""
    from sonara.services.watch import videos

    zone = clock.zone_for(db, user)
    cursor: str | None = None
    seen = 0
    try:
        while seen < MAX_VIDEOS:
            page = videos.list_videos(db, user, limit=100, cursor=cursor)
            for video in page.items:
                seen += 1
                day = clock.in_zone(video.discovered_at, zone).date()
                if day < start:
                    return True
                if day <= end:
                    days.setdefault(day, CalendarDay(day=day)).videos.append(asdict(video))
            if not page.next_cursor or not page.items:
                return True
            cursor = page.next_cursor
    except NotSupported:
        return False
    return True


def _upcoming(db: Session, user: User, filters: CalendarFilters, *, until: date | None,
              with_provider: bool = False) -> list[_Row]:  # fmt: skip
    """The person's releases still to come, soonest first: a day from today on (today's release included), a month
    or year whose period hasn't ended (and isn't already out); cancelled and withdrawn ones left out."""
    today = clock.today_for(db, user)
    with restrictions.scoped(db, user):
        scope = _scope(db, user)
        groups = _query(db, scope, start=today, end=until, filters=filters)
        rows = _rows(db, user, scope, groups, filters, with_provider=with_provider)
    kept = [r for r in rows if r.group.lifecycle not in ENDED
            and (r.precision == "day" or r.group.lifecycle not in RELEASED)]  # fmt: skip
    return sorted(kept, key=_Row.key)


def upcoming(db: Session, user: User, *, days: int = 90, filters: CalendarFilters | None = None,
             limit: int = 100) -> list[ReleaseSummary]:  # fmt: skip
    """``GET /watch/upcoming``: upcoming releases soonest first (provisional ones after dated ones in their
    period)."""
    until = clock.today_for(db, user) + timedelta(days=days)
    return [r.summary for r in _upcoming(db, user, filters or CalendarFilters(), until=until)[:limit]]


def upcoming_page(db: Session, user: User, *, filters: CalendarFilters | None = None, limit: int = 50,
                  cursor: str | None = None) -> tuple[list[_Row], str | None]:  # fmt: skip
    """Every upcoming release (no end date), a page at a time, for the old ``GET /releases/upcoming``
    (``collections/monitoring.upcoming``): the same query as :func:`upcoming`."""
    rows = _upcoming(db, user, filters or CalendarFilters(), until=None, with_provider=True)
    if cursor:
        after = tuple(decode_cursor(cursor, 4))
        rows = [r for r in rows if r.key() > after]
    page = rows[:limit]
    return page, (encode_cursor(list(page[-1].key())) if len(rows) > limit else None)


def release_summaries(db: Session, user: User, ids: list[uuid.UUID]) -> dict[uuid.UUID, ReleaseSummary]:
    """These release groups as the person sees them (hidden ones left out), for reminders and notifications."""
    if not ids:
        return {}
    with restrictions.scoped(db, user):
        scope = _scope(db, user)
        groups = list(db.scalars(select(ReleaseGroup).where(in_values(ReleaseGroup.id, list(set(ids))))))
        return {r.group.id: r.summary for r in _rows(db, user, scope, groups)}


def visible_group(db: Session, user: User, release_group_id: uuid.UUID) -> ReleaseGroup:
    """A release group the person may see (NotFound otherwise, the same for one that doesn't exist)."""
    group = db.get(ReleaseGroup, release_group_id)
    if group is None or group.id in _hidden(db, user, [group], _editions(db, [group.id])):
        raise NotFound("Release not found.")
    return group


def _editions(db: Session, ids: list[uuid.UUID]) -> dict[uuid.UUID, list[ReleaseEdition]]:
    found: dict[uuid.UUID, list[ReleaseEdition]] = defaultdict(list)
    for edition in db.scalars(select(ReleaseEdition).where(in_values(ReleaseEdition.release_group_id, ids))):
        found[edition.release_group_id].append(edition)  # type: ignore[index]
    return found


def week_of(day: date, week_starts: str) -> tuple[date, date]:
    """The week ``day`` is in (Monday or Sunday first)."""
    back = day.weekday() if week_starts == "monday" else (day.weekday() + 1) % 7
    first = day - timedelta(days=back)
    return first, first + timedelta(days=6)


def metrics(db: Session, user: User) -> dict[str, Any]:
    """Overview metrics owned by WN: ``upcoming_releases`` (next 90 days) and ``releases_this_week`` (the person's
    week)."""
    from sonara.services.watch import preferences

    today = clock.today_for(db, user)
    upcoming_count = len(_upcoming(db, user, CalendarFilters(), until=today + timedelta(days=UPCOMING_DAYS)))
    first, last = week_of(today, preferences.get(db, user).calendar.week_starts)
    with restrictions.scoped(db, user):
        scope = _scope(db, user)
        rows = _rows(db, user, scope, _query(db, scope, start=first, end=last, filters=CalendarFilters()))
    this_week = sum(1 for r in rows if r.precision == "day" and r.group.lifecycle not in ENDED)
    return {"upcoming_releases": upcoming_count, "releases_this_week": this_week}


__all__ = [
    "CalendarBand",
    "CalendarDay",
    "CalendarFilters",
    "CalendarView",
    "date_text",
    "in_window",
    "metrics",
    "period_end",
    "release_summaries",
    "releases",
    "upcoming",
    "upcoming_page",
    "visible_group",
    "week_of",
]
