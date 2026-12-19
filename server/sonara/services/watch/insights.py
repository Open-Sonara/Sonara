"""WP: Watch insights (§53.42): Rewind's ``watch_insights`` cards and monitoring reports (``watch_report`` jobs).
Only verified timestamps and listening records; discovery, acquisition and playback kept separate; day precision only
for "time between release and first listen"; share cards off by default; privacy respected.

Rewind's section is ``{"discovery": [cards], "acquisition": [cards], "playback": [cards]}`` — three lists that are
never mixed — and only cards with real data are made:

* discovery: ``watch_artists_followed`` (``followed`` history rows and ``followed_at`` of follows still there; a
  person's monitored artists are Collections' ``collection_artists_monitored`` card, not repeated here),
  ``watch_releases_discovered`` (the releases Watch told them about: ``release_discovered``, ``release_announced``,
  ``older_release_discovered`` rows), ``watch_most_active_artist`` (the followed artist with the most of those, at
  least two), ``watch_versions_discovered`` (what their composition targets found: ``target_matched`` rows of
  composition targets), ``watch_videos_discovered`` (``video_discovered`` rows), ``watch_genres`` (the genres of the
  releases discovered, at least two releases with genres);
* acquisition: ``watch_release_day_acquisitions`` (verified ``recording_acquired`` rows of a release whose date is a
  day, on that day or the next where the person is), ``watch_preferred_quality`` (releases acquired in the period
  whose recordings all have the collection's preferred quality);
* playback: ``watch_new_favorites`` (tracks of releases Watch discovered that the person liked after the discovery),
  ``watch_release_to_listen`` (days from a release's day to the person's first play of it: only day dates, only
  their own listening records).

People who never used Watch pay one indexed lookup. Monitoring reports (``watch_report``) summarize a person's last
week, month or year: upcoming releases of the artists they follow or monitor (dates as precise as known), what was
discovered, their most active artists, reminders due soon and activity counts.
"""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from statistics import median
from typing import Any

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, NotFound
from sonara.core.sql import in_values
from sonara.models import (
    Collection,
    CollectionHistory,
    CollectionJob,
    CollectionRequirement,
    Favorite,
    FollowedArtist,
    ListeningEvent,
    MonitoringTarget,
    ReleaseEdition,
    ReleaseGroup,
    ReleaseReminder,
    Track,
    User,
)
from sonara.models.watch import LIFECYCLES_UPCOMING
from sonara.services import imported_history
from sonara.services.timemachine import sealing
from sonara.services.watch import clock
from sonara.services.watch import history as watch_history

DISCOVERY_CARDS = ("watch_artists_followed", "watch_releases_discovered", "watch_most_active_artist",
                   "watch_versions_discovered", "watch_videos_discovered", "watch_genres")  # fmt: skip
ACQUISITION_CARDS = ("watch_release_day_acquisitions", "watch_preferred_quality")
PLAYBACK_CARDS = ("watch_new_favorites", "watch_release_to_listen")
CARDS = (*DISCOVERY_CARDS, *ACQUISITION_CARDS, *PLAYBACK_CARDS)
SECTIONS = ("discovery", "acquisition", "playback")
# history actions that mean "Watch told the person about this release"
DISCOVERED = ("release_discovered", "release_announced", "older_release_discovered")
# a person's monitoring history (Watch's actions and Collections' monitoring ones)
MONITORING_ACTIONS = (*watch_history.ACTIONS, "artist_monitored", "artist_unmonitored", "release_discovered",
                      "profile_changed")  # fmt: skip
RELEASE_KINDS = ("release", "release_group")
PERIODS = {"week": 7, "month": 30, "year": 365}
MAX_ROWS = 5000


def _bounds(start: date, end: date, zone: tzinfo) -> tuple[datetime, datetime]:
    """UTC bounds of local days ``start`` … ``end`` (inclusive)."""
    low = datetime.combine(start, time.min, tzinfo=zone).astimezone(UTC)
    high = datetime.combine(end + timedelta(days=1), time.min, tzinfo=zone).astimezone(UTC)
    return low, high


def _used(db: Session, user_id: uuid.UUID) -> bool:
    history = select(exists().where(CollectionHistory.user_id == user_id,
                                    CollectionHistory.action.in_(MONITORING_ACTIONS)))  # fmt: skip
    if db.scalar(history):
        return True
    return bool(db.scalar(select(exists().where(FollowedArtist.user_id == user_id))))


def _day(value: str | None) -> date | None:
    if not value or len(value) != 10:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def _hidden(db: Session, user_id: uuid.UUID, group_ids: set[uuid.UUID]) -> set[uuid.UUID]:
    """The release groups the person's content restrictions hide (``releases.visible_clause``): left out of every
    card and report, counts included."""
    user = db.get(User, user_id) if group_ids else None
    if user is None:
        return set()
    from sonara.services.watch import inbox

    return inbox.hidden_groups(db, user, group_ids)


def _discovered(db: Session, user_id: uuid.UUID, low: datetime, high: datetime) -> dict[uuid.UUID, datetime]:
    """Release groups Watch told the person about in the window, with when it first did (those their content
    restrictions hide left out)."""
    rows = db.execute(select(CollectionHistory.release_group_id, func.min(CollectionHistory.created_at))
                      .where(CollectionHistory.user_id == user_id, CollectionHistory.action.in_(DISCOVERED),
                             CollectionHistory.release_group_id.isnot(None), CollectionHistory.created_at >= low,
                             CollectionHistory.created_at < high)
                      .group_by(CollectionHistory.release_group_id).limit(MAX_ROWS)).all()  # fmt: skip
    found = {rg: at for rg, at in rows if rg is not None}
    hidden = _hidden(db, user_id, set(found))
    return {rg: at for rg, at in found.items() if rg not in hidden}


def _followed_keys(db: Session, user_id: uuid.UUID, low: datetime, high: datetime) -> set[str]:
    keys: set[str] = set()
    for details in db.scalars(select(CollectionHistory.details).where(
            CollectionHistory.user_id == user_id, CollectionHistory.action == "followed",
            CollectionHistory.created_at >= low, CollectionHistory.created_at < high).limit(MAX_ROWS)):  # fmt: skip
        data = details or {}
        key = (
            data.get("artist_id")
            or data.get("musicbrainz_artist_id")
            or data.get("name")
            or data.get("follow_id")
        )
        if key:
            keys.add(str(key))
    for artist_id, mbid, name_key in db.execute(select(
            FollowedArtist.artist_id, FollowedArtist.musicbrainz_artist_id, FollowedArtist.name_key).where(
            FollowedArtist.user_id == user_id, FollowedArtist.followed.is_(True),
            FollowedArtist.followed_at >= low, FollowedArtist.followed_at < high)):  # fmt: skip
        keys.add(str(artist_id or mbid or name_key))
    return keys


def _sum(db: Session, user_id: uuid.UUID, action: str, low: datetime, high: datetime, *extra: Any) -> int:
    return int(db.scalar(select(func.coalesce(func.sum(CollectionHistory.count), 0)).where(
        CollectionHistory.user_id == user_id, CollectionHistory.action == action, CollectionHistory.created_at >= low,
        CollectionHistory.created_at < high, *extra)) or 0)  # fmt: skip


def _versions_found(db: Session, user_id: uuid.UUID, low: datetime, high: datetime) -> int:
    composition_targets = {str(t) for t in db.scalars(select(MonitoringTarget.id).where(
        MonitoringTarget.user_id == user_id, MonitoringTarget.kind == "composition"))}  # fmt: skip
    total = 0
    for count, details in db.execute(select(CollectionHistory.count, CollectionHistory.details).where(
            CollectionHistory.user_id == user_id, CollectionHistory.action == "target_matched",
            CollectionHistory.created_at >= low, CollectionHistory.created_at < high).limit(MAX_ROWS)):  # fmt: skip
        data = details or {}
        if data.get("target_kind") == "composition" or str(data.get("target_id")) in composition_targets:
            total += int(count or 1)
    return total


def _discovery_cards(db: Session, user_id: uuid.UUID, low: datetime, high: datetime,
                     found: dict[uuid.UUID, datetime], groups: dict[uuid.UUID, ReleaseGroup]) -> list[dict[str, Any]]:  # fmt: skip
    cards: list[dict[str, Any]] = []
    followed = _followed_keys(db, user_id, low, high)
    if followed:
        cards.append({"type": "watch_artists_followed", "count": len(followed)})
    if found:
        recent = sorted(found.items(), key=lambda item: item[1], reverse=True)[:5]
        cards.append({"type": "watch_releases_discovered", "count": len(found),
                      "examples": [_release_card(groups[rg]) for rg, _ in recent if rg in groups]})  # fmt: skip
        following = set(db.scalars(select(FollowedArtist.artist_id).where(
            FollowedArtist.user_id == user_id, FollowedArtist.followed.is_(True),
            FollowedArtist.artist_id.isnot(None))))  # fmt: skip
        artists = Counter(
            g.artist_id for g in groups.values() if g.artist_id is not None and g.artist_id in following
        )
        if artists:
            artist_id, count = artists.most_common(1)[0]
            name = next((g.artist_name for g in groups.values() if g.artist_id == artist_id), None)
            if count >= 2:
                cards.append({"type": "watch_most_active_artist",
                              "artist": {"id": str(artist_id), "name": name}, "releases": count})  # fmt: skip
    versions = _versions_found(db, user_id, low, high)
    if versions:
        cards.append({"type": "watch_versions_discovered", "count": versions})
    videos = _sum(db, user_id, "video_discovered", low, high)
    if videos:
        cards.append({"type": "watch_videos_discovered", "count": videos})
    genres: Counter[str] = Counter()
    with_genres = 0
    for group in groups.values():
        names = [g for g in (group.genres or []) if isinstance(g, str) and g.strip()]
        if names:
            with_genres += 1
            genres.update(dict.fromkeys(names[:3], 1))
    if with_genres >= 2 and genres:
        cards.append({"type": "watch_genres", "genres": [{"genre": g, "releases": n} for g, n in genres.most_common(5)],
                      "releases": with_genres})  # fmt: skip
    return cards


def _release_card(group: ReleaseGroup) -> dict[str, Any]:
    return {"release_group_id": str(group.id), "title": group.title, "artist": group.artist_name,
            "release_date": group.first_release_date, "date_precision": group.date_precision}  # fmt: skip


def _acquired(db: Session, user_id: uuid.UUID, low: datetime, high: datetime) -> list[tuple[uuid.UUID, uuid.UUID | None, datetime]]:  # fmt: skip
    """(collection, release group, when) of verified acquisitions into the person's release collections."""
    rows = db.execute(select(CollectionHistory.collection_id,
                             func.coalesce(CollectionHistory.release_group_id, Collection.release_group_id),
                             CollectionHistory.created_at)
                      .join(Collection, Collection.id == CollectionHistory.collection_id)
                      .where(CollectionHistory.user_id == user_id, CollectionHistory.action == "recording_acquired",
                             CollectionHistory.verified.is_(True), Collection.kind.in_(RELEASE_KINDS),
                             CollectionHistory.created_at >= low, CollectionHistory.created_at < high)
                      .limit(MAX_ROWS)).all()  # fmt: skip
    return [(cid, rg, at) for cid, rg, at in rows if cid is not None]


def _acquisition_cards(db: Session, user_id: uuid.UUID, low: datetime, high: datetime,
                       zone: tzinfo) -> list[dict[str, Any]]:  # fmt: skip
    cards: list[dict[str, Any]] = []
    acquired = _acquired(db, user_id, low, high)
    if not acquired:
        return cards
    group_ids = {rg for _, rg, _ in acquired if rg is not None}
    group_ids -= _hidden(db, user_id, group_ids)
    groups = {g.id: g for g in db.scalars(select(ReleaseGroup).where(in_values(ReleaseGroup.id, group_ids)))} \
        if group_ids else {}  # fmt: skip
    on_the_day: dict[uuid.UUID, ReleaseGroup] = {}
    for _, rg, at in acquired:
        group = groups.get(rg) if rg is not None else None
        if group is None or group.date_precision != "day" or group.lifecycle == "unconfirmed":
            continue
        day = _day(group.first_release_date)
        if day is not None and 0 <= (clock.in_zone(at, zone).date() - day).days <= 1:
            on_the_day[group.id] = group
    if on_the_day:
        cards.append({"type": "watch_release_day_acquisitions", "count": len(on_the_day),
                      "examples": [_release_card(g) for g in list(on_the_day.values())[:5]]})  # fmt: skip
    collections = {cid for cid, _, _ in acquired}
    states: dict[uuid.UUID, list[str | None]] = {}
    for cid, state in db.execute(select(CollectionRequirement.collection_id, CollectionRequirement.quality_state)
                                 .where(in_values(CollectionRequirement.collection_id, collections),
                                        CollectionRequirement.satisfaction.in_(("owned", "owned_quality_fail")),
                                        CollectionRequirement.satisfied_at >= low,
                                        CollectionRequirement.satisfied_at < high)):  # fmt: skip
        states.setdefault(cid, []).append(state)
    preferred = [cid for cid, found in states.items() if found and all(s == "preferred" for s in found)]
    if preferred:
        cards.append({"type": "watch_preferred_quality", "count": len(preferred)})
    return cards


def _playback_cards(db: Session, user_id: uuid.UUID, low: datetime, high: datetime, zone: tzinfo,
                    found: dict[uuid.UUID, datetime], groups: dict[uuid.UUID, ReleaseGroup]) -> list[dict[str, Any]]:  # fmt: skip
    cards: list[dict[str, Any]] = []
    if not found:
        return cards
    albums: dict[uuid.UUID, uuid.UUID] = {}  # album -> release group
    for rg, album_id in db.execute(select(ReleaseEdition.release_group_id, ReleaseEdition.album_id).where(
            in_values(ReleaseEdition.release_group_id, set(found)), ReleaseEdition.album_id.isnot(None))):  # fmt: skip
        if album_id is not None and rg is not None:
            albums.setdefault(album_id, rg)
    if not albums:
        return cards
    tracks: dict[uuid.UUID, uuid.UUID] = {
        tid: aid
        for tid, aid in db.execute(
            select(Track.id, Track.album_id).where(in_values(Track.album_id, set(albums)))
        )
        if aid is not None
    }
    if not tracks:
        return cards
    liked = [(tid, when) for tid, when in db.execute(select(Favorite.entity_id, Favorite.created_at).where(
        Favorite.user_id == user_id, Favorite.entity_type == "track", in_values(Favorite.entity_id, set(tracks)),
        Favorite.created_at >= low, Favorite.created_at < high)).all()
        if when >= found[albums[tracks[tid]]]]  # fmt: skip
    if liked:
        from sonara.services.rewind.report import track_cards

        examples = [t for t, _ in sorted(liked, key=lambda x: x[1], reverse=True)[:3]]
        snaps = track_cards(db, examples)
        cards.append({"type": "watch_new_favorites", "count": len(liked),
                      "tracks": [snaps[t] for t in examples if t in snaps]})  # fmt: skip
    first = dict(db.execute(select(Track.album_id, func.min(ListeningEvent.started_at))
                            .join(Track, Track.id == ListeningEvent.track_id)
                            .where(*imported_history.mine(db, user_id), in_values(Track.album_id, set(albums)),
                                   ListeningEvent.started_at < high)
                            .group_by(Track.album_id)).all())  # fmt: skip
    user = db.get(User, user_id)
    for row in sealing.recordings(db, user, tracks=tracks) if user is not None else []:
        album_id = (
            tracks.get(row.track_id) if row.track_id is not None else None
        )  # (plays that are only left in sums)
        if album_id is not None and row.first_at is not None and row.first_at < high:
            first[album_id] = min(first.get(album_id) or row.first_at, row.first_at)
    waits: list[tuple[int, ReleaseGroup]] = []
    for album_id, played in first.items():
        group = groups.get(albums[album_id]) if album_id in albums else None
        if group is None or group.date_precision != "day" or played is None or played < low:
            continue
        day = _day(group.first_release_date)
        if day is None:
            continue
        days = (clock.in_zone(played, zone).date() - day).days
        if days >= 0:
            waits.append((days, group))
    if waits:
        values = [d for d, _ in waits]
        fastest = min(waits, key=lambda w: w[0])
        cards.append({"type": "watch_release_to_listen", "releases": len(waits), "median_days": median(values),
                      "fastest": {**_release_card(fastest[1]), "days": fastest[0]}})  # fmt: skip
    return cards


def rewind_cards(db: Session, user_id: uuid.UUID, start: date, end: date, *,
                 zone: tzinfo | None = None) -> dict[str, Any] | None:  # fmt: skip
    """The ``watch_insights`` section of a Rewind report (None when the person has no Watch activity). ``start`` and
    ``end`` are local days (inclusive) in ``zone`` (default: the person's time zone)."""
    if not _used(db, user_id):
        return None
    where = zone or clock.zone_for(db, user_id)
    low, high = _bounds(start, end, where)
    found = _discovered(db, user_id, low, high)
    groups = {g.id: g for g in db.scalars(select(ReleaseGroup).where(in_values(ReleaseGroup.id, set(found))))} \
        if found else {}  # fmt: skip
    return {"discovery": _discovery_cards(db, user_id, low, high, found, groups),
            "acquisition": _acquisition_cards(db, user_id, low, high, where),
            "playback": _playback_cards(db, user_id, low, high, where, found, groups)}  # fmt: skip


def without(section: Any, hidden: set[str]) -> Any:
    """A stored ``watch_insights`` section without the cards the person turned off."""
    if not isinstance(section, dict) or not hidden:
        return section
    return {key: [c for c in cards if not (isinstance(c, dict) and c.get("type") in hidden)]
            if isinstance(cards, list) else cards for key, cards in section.items()}  # fmt: skip


# --- monitoring reports --------------------------------------------------------------------------------------------


def _watched_artists(db: Session, user_id: uuid.UUID) -> tuple[set[uuid.UUID], set[uuid.UUID]]:
    """(library artist ids, MusicBrainz ids) the person follows or monitors."""
    rows = db.execute(select(FollowedArtist.artist_id, FollowedArtist.musicbrainz_artist_id).where(
        FollowedArtist.user_id == user_id,
        or_(FollowedArtist.followed.is_(True), FollowedArtist.monitoring != "disabled"))).all()  # fmt: skip
    return {a for a, _ in rows if a is not None}, {m for _, m in rows if m is not None}


def _visible(user: User) -> list[Any]:
    """The person's content restrictions on release groups (``releases.visible_clause``), as a WHERE list."""
    from sonara.services.watch import releases

    clause = releases.visible_clause(user)
    return [] if clause is None else [clause]


def report(db: Session, user: User, period: str) -> dict[str, Any]:
    """A monitoring report of the person's last ``period`` (week, month or year); releases the person's content
    restrictions hide are neither listed nor counted."""
    days = PERIODS.get(period)
    if days is None:
        raise NotFound("Unknown report period.")
    high = clock.now()
    low = high - timedelta(days=days)
    counts = {action: int(n) for action, n in db.execute(
        select(CollectionHistory.action, func.coalesce(func.sum(CollectionHistory.count), 0))
        .where(CollectionHistory.user_id == user.id, CollectionHistory.action.in_(MONITORING_ACTIONS),
               CollectionHistory.created_at >= low, CollectionHistory.created_at < high)
        .group_by(CollectionHistory.action)).all() if n}  # fmt: skip
    artist_ids, mbids = _watched_artists(db, user.id)
    upcoming: list[dict[str, Any]] = []
    if artist_ids or mbids:
        who = []
        if artist_ids:
            who.append(in_values(ReleaseGroup.artist_id, artist_ids))
        if mbids:
            who.append(in_values(ReleaseGroup.musicbrainz_artist_id, mbids))
        for group in db.scalars(select(ReleaseGroup).where(or_(*who), ReleaseGroup.lifecycle.in_(LIFECYCLES_UPCOMING),
                                                           *_visible(user))
                                .order_by(ReleaseGroup.first_release_date.nulls_last(), ReleaseGroup.title)
                                .limit(20)):  # fmt: skip
            upcoming.append({**_release_card(group), "date_confidence": group.date_confidence,
                             "lifecycle": group.lifecycle})  # fmt: skip
    found = _discovered(db, user.id, low, high)
    groups = {g.id: g for g in db.scalars(select(ReleaseGroup).where(in_values(ReleaseGroup.id, set(found)),
                                                                     *_visible(user)))} if found else {}  # fmt: skip
    found = {rg: at for rg, at in found.items() if rg in groups}  # restricted releases aren't counted either
    recent = sorted(found.items(), key=lambda item: item[1], reverse=True)
    discovered = [{**_release_card(groups[rg]), "discovered_at": at.isoformat()} for rg, at in recent[:20]
                  if rg in groups]  # fmt: skip
    active = Counter((g.artist_id, g.artist_name) for g in groups.values() if g.artist_name)
    today = clock.today_for(db, user)
    reminders = int(db.scalar(select(func.count()).select_from(ReleaseReminder).where(
        ReleaseReminder.user_id == user.id, ReleaseReminder.state == "pending", ReleaseReminder.due_on.isnot(None),
        ReleaseReminder.due_on >= today, ReleaseReminder.due_on <= today + timedelta(days=7))) or 0)  # fmt: skip
    parts = [f"{len(upcoming)} upcoming release{'s' if len(upcoming) != 1 else ''}" if upcoming else None,
             f"{len(found)} release{'s' if len(found) != 1 else ''} discovered" if found else None,
             f"{counts['followed']} artist{'s' if counts['followed'] != 1 else ''} followed"
             if counts.get("followed") else None,
             f"{reminders} reminder{'s' if reminders != 1 else ''} this week" if reminders else None]  # fmt: skip
    return {
        "period": period, "start": low.isoformat(), "end": high.isoformat(), "counts": counts,
        "upcoming": upcoming, "discovered": discovered, "discovered_count": len(found),
        "active_artists": [{"artist_id": str(a) if a else None, "name": n, "releases": c}
                           for (a, n), c in active.most_common(5)],
        "reminders_due": reminders,
        "text": " · ".join(p for p in parts if p) or "Nothing new from the artists you follow or monitor.",
    }  # fmt: skip


def run_report_job(db: Session, job: CollectionJob) -> dict[str, Any]:
    """The ``watch_report`` job (``params.user_id``, ``params.period``): a monitoring report as the job's result."""
    params = job.params or {}
    try:
        user = db.get(User, uuid.UUID(str(params.get("user_id"))))
    except ValueError:
        user = None
    if user is None or not user.is_active:
        raise NotFound("The person this report is for doesn't exist any more.")
    if not user.has_permission("collections.use"):
        raise Forbidden("Monitoring reports need the permission collections.use.",
                        details={"missing": ["collections.use"]})  # fmt: skip
    return report(db, user, str(params.get("period") or "week"))


__all__ = ["ACQUISITION_CARDS", "CARDS", "DISCOVERY_CARDS", "MONITORING_ACTIONS", "PLAYBACK_CARDS", "SECTIONS",
           "report", "rewind_cards", "run_report_job", "without"]  # fmt: skip
