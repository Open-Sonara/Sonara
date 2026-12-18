"""WD: Release Radar (§53.24). A smart playlist per person with ``generator = 'release_radar'`` and
``generated_for_id`` the person, built from the existing engines (no new recommendation system): newly released owned
recordings from followed and monitored artists, favourite genres, compositions and preferred versions, with the
person's ``preferences.watch.radar`` settings (server defaults ``watch.radar_*``). Unavailable suggestions are shown
beside it, never as entries (WX21). Weekly snapshots (off by default) are ``playlists.kind = 'snapshot'`` copies kept
``snapshot_weeks`` (``watch.snapshot_keep_weeks``); :func:`cleanup_snapshots` is called by ``watch.cleanup``.

**What goes in.** Recordings in the library released within the age window (``release_date``, the day where the
person is; a year-only date only when the whole year lies inside), whose artist the person follows or monitors, or
that are recordings of a song they monitor, or by an artist they told Discover they like. With personalization on
also: artists they liked, the artists they play most and artists like those (``recommend.related_artists``), and
their most played genres. Explicit recordings stay out when they chose so; already played ones when they chose so.
The smart-playlist engine then applies their recording-version preferences, lists a recording once
(``distinct_recordings``), and :func:`generated.shape` keeps at most ``max_per_artist`` per lead artist and leaves
out what they rejected (recommendations hidden, artists hidden, disliked or "not interested" on Discover). Newest
first, at most ``size`` tracks.

**Beside it** (``include_suggestions``): releases of the artists they follow or monitor that came out in the window
(known to the day) and aren't in the library, and Discover's new-release candidates. They're never entries: nothing
here can play them. "Include authorized external playback" has no source that qualifies (Sonara plays the library;
Spotify is metadata only), so the setting says so instead of pretending.

**Refresh.** The playlist refreshes every ``refresh_hours`` (``watch.radar``), not on every library change, so it's
steady between refreshes; ``POST /watch/radar/refresh`` rebuilds it now (six times an hour at most). Changed settings
rebuild it the next time it's opened. Turning Radar off keeps the playlist as an ordinary smart playlist (or deletes
it when asked); music is never touched.
"""

from __future__ import annotations

import dataclasses
import logging
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import exists, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, SonaraError
from sonara.core.ratelimit import Limit, RateLimiter
from sonara.core.redis import get_redis
from sonara.models import (
    Album,
    Artist,
    DiscoveryCandidate,
    DiscoveryFeedback,
    ExternalRecording,
    Favorite,
    FollowedArtist,
    Genre,
    MonitoringTarget,
    Playlist,
    PlaylistEntry,
    RecordingRelationship,
    ReleaseEdition,
    ReleaseGroup,
    SmartPlaylist,
    Track,
    TrackArtist,
    TrackGenre,
    User,
    UserTrackStatistics,
)
from sonara.services import restrictions
from sonara.services.discovery import rules as rule_engine
from sonara.services.discovery import smart
from sonara.services.library.text import fold
from sonara.services.watch import base, clock, events, generated, inbox, preferences, releases, relevance
from sonara.services.watch.types import InboxReason, ReleaseSummary, item_key

logger = logging.getLogger("sonara.watch.radar")

RADAR = generated.RADAR
NAME = "Release Radar"
TOP_ARTISTS, TOP_GENRES, RELATED_SEEDS, RELATED_PER_SEED, DISCOVER_LIKES = 10, 5, 3, 2, 5
MIN_ARTIST_PLAYS = 3  # plays that make an artist one the person plays
SUGGESTIONS = 30
REFRESH_RATE = (6, 3600)  # manual rebuilds per person per hour
GONE = ("cancelled", "withdrawn", "unavailable", "archived")
EXTERNAL_PLAYBACK = ("Sonara plays the music in your library. Spotify is used for metadata only, never playback, so "
                     "no external source can play Radar entries.")  # fmt: skip


@dataclass(slots=True)
class RadarView:
    """``GET /watch/radar``."""

    enabled: bool
    playlist_id: uuid.UUID | None  # the smart playlist (open it in the player)
    refreshed_at: datetime | None
    next_refresh_at: datetime | None
    entries: list[dict[str, Any]] = field(default_factory=list)  # [{track_id, title, artist, reasons}]
    suggestions: list[dict[str, Any]] = field(
        default_factory=list
    )  # not playable: [{release_group_id, title, …}]
    settings: dict[str, Any] = field(default_factory=dict)  # effective (person's over server defaults)
    reasons: list[InboxReason] = field(default_factory=list)


# --- settings -----------------------------------------------------------------------------------------------------


def period(db: Session, prefs: preferences.WatchPreferences) -> int:
    """Hours between refreshes: the person's, else the server's."""
    return prefs.radar.refresh_hours or base.settings(db).radar_refresh_hours


def size(db: Session, prefs: preferences.WatchPreferences) -> int:
    return prefs.radar.size or base.settings(db).radar_size


def age_days(db: Session, prefs: preferences.WatchPreferences) -> int:
    return prefs.radar.age_days or base.settings(db).radar_age_days


def effective(db: Session, prefs: preferences.WatchPreferences) -> dict[str, Any]:
    """The settings Radar uses: the person's, else the server's (``server`` shows those)."""
    r, cfg = prefs.radar, base.settings(db)
    return {"enabled": r.enabled, "size": size(db, prefs), "age_days": age_days(db, prefs),
            "refresh_hours": period(db, prefs), "max_per_artist": r.max_per_artist, "explicit": r.explicit,
            "owned_only": r.owned_only, "include_suggestions": r.include_suggestions,
            "exclude_played": r.exclude_played, "exclude_rejected": True, "snapshots": r.snapshots,
            "snapshot_weeks": r.snapshot_weeks or cfg.snapshot_keep_weeks, "personalization": prefs.personalization,
            "external_playback": {"available": False, "reason": EXTERNAL_PLAYBACK},
            "server": {"size": cfg.radar_size, "age_days": cfg.radar_age_days,
                       "refresh_hours": cfg.radar_refresh_hours, "snapshot_weeks": cfg.snapshot_keep_weeks}}  # fmt: skip


# --- signals (the existing engines) -------------------------------------------------------------------------------


@dataclass(slots=True)
class Signals:
    """What the person's Radar draws on besides follows and monitoring. Listening-based parts are empty while
    personalization is off."""

    discover_liked: list[uuid.UUID] = field(default_factory=list)  # artists they told Discover they like
    top_artists: list[uuid.UUID] = field(default_factory=list)
    top_genres: list[uuid.UUID] = field(default_factory=list)
    related: dict[uuid.UUID, uuid.UUID] = field(
        default_factory=dict
    )  # related artist -> the artist it's like


def _visible_artists(db: Session, ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """The artists of ``ids`` the session may see (loader criteria apply to ``Artist``)."""
    return set(db.scalars(select(Artist.id).where(Artist.id.in_(ids)))) if ids else set()


def signals(db: Session, user_id: uuid.UUID, personal: bool) -> Signals:
    out = Signals()
    labels = [label.lower() for label in db.scalars(select(DiscoveryFeedback.label).where(
        DiscoveryFeedback.user_id == user_id, DiscoveryFeedback.subject == "artist",
        DiscoveryFeedback.action.in_(("like", "more")), DiscoveryFeedback.label.isnot(None))) if label]  # fmt: skip
    if labels:
        out.discover_liked = list(db.scalars(select(Artist.id).where(func.lower(Artist.name).in_(labels))
                                             .order_by(Artist.name).limit(DISCOVER_LIKES)))  # fmt: skip
    if not personal:
        return out
    plays = func.sum(UserTrackStatistics.play_count)
    out.top_artists = [a for a, _ in db.execute(
        select(Artist.id, plays).join(TrackArtist, TrackArtist.artist_id == Artist.id)
        .join(UserTrackStatistics, UserTrackStatistics.track_id == TrackArtist.track_id)
        .where(UserTrackStatistics.user_id == user_id, TrackArtist.role == "primary")
        .group_by(Artist.id).having(plays >= MIN_ARTIST_PLAYS).order_by(plays.desc(), Artist.id).limit(TOP_ARTISTS))]  # fmt: skip
    out.top_genres = [g for g, _ in db.execute(
        select(TrackGenre.genre_id, plays).join(UserTrackStatistics, UserTrackStatistics.track_id == TrackGenre.track_id)
        .where(UserTrackStatistics.user_id == user_id, UserTrackStatistics.play_count > 0)
        .group_by(TrackGenre.genre_id).order_by(plays.desc(), TrackGenre.genre_id).limit(TOP_GENRES))]  # fmt: skip
    if out.top_artists:
        from sonara.services.discovery import recommend

        for seed in out.top_artists[:RELATED_SEEDS]:
            try:
                alike = recommend.related_artists(db, seed, limit=RELATED_PER_SEED + len(out.top_artists))
            except SonaraError:
                continue
            for artist_id, _, _ in [a for a in alike if a[0] not in out.top_artists][:RELATED_PER_SEED]:
                out.related.setdefault(artist_id, seed)
        visible = _visible_artists(db, list(out.related))
        out.related = {a: s for a, s in out.related.items() if a in visible}
    return out


def _c(name: str, op: str, value: Any = None) -> dict[str, Any]:
    return {"field": name, "op": op} if value is None else {"field": name, "op": op, "value": value}


def build_rules(db: Session, prefs: preferences.WatchPreferences, sig: Signals) -> dict[str, Any]:
    """The Radar's smart rules from its settings and the person's signals (validated)."""
    r = prefs.radar
    sources = [_c("artist_followed", "eq", True), _c("artist_monitored", "eq", True),
               _c("composition_monitored", "eq", True)]  # fmt: skip
    sources += [_c("artist_id", "eq", str(a)) for a in sig.discover_liked]
    if prefs.personalization:
        sources.append(_c("artist_liked", "eq", True))
        sources += [_c("genre", "eq", str(g)) for g in sig.top_genres]
        artists = list(dict.fromkeys([*sig.top_artists, *sig.related]))
        sources += [_c("artist_id", "eq", str(a)) for a in artists]
    rules = [_c("release_date", "in_last", age_days(db, prefs)), generated.any_of(*sources)]
    if not r.explicit:
        rules.append(generated.any_of(_c("explicit", "eq", False), _c("explicit", "empty")))
    if r.exclude_played:
        rules.append(_c("play_count", "eq", 0))
    return rule_engine.validate(generated.all_of(*rules), db)


def _age_of(rules: dict[str, Any]) -> Any:
    first = (rules.get("rules") or [{}])[0]
    return first.get("value") if first.get("field") == "release_date" else None


def _stale(db: Session, sp: SmartPlaylist, prefs: preferences.WatchPreferences) -> bool:
    """Whether the Radar was built with other settings than the person's now (changed on the preferences page)."""
    want = (size(db, prefs), period(db, prefs), age_days(db, prefs), prefs.radar.explicit,
            prefs.radar.exclude_played, prefs.personalization)  # fmt: skip
    have = (sp.limit_tracks, sp.refresh_hours, _age_of(sp.rules), not rule_engine.mentions(sp.rules, "explicit"),
            rule_engine.mentions(sp.rules, "play_count"), rule_engine.mentions(sp.rules, "artist_liked"))  # fmt: skip
    return want != have


def _over_diverse(db: Session, sp: SmartPlaylist, prefs: preferences.WatchPreferences) -> bool:
    """Whether an artist has more entries than ``max_per_artist`` allows now (the setting was lowered)."""
    ids = list(db.scalars(select(PlaylistEntry.track_id).where(PlaylistEntry.playlist_id == sp.playlist_id,
                                                               PlaylistEntry.track_id.isnot(None))))  # fmt: skip
    counts: dict[uuid.UUID, int] = {}
    for artists in generated.lead_artists(db, [i for i in ids if i is not None]).values():
        counts[artists[0][0]] = counts.get(artists[0][0], 0) + 1
    return any(n > prefs.radar.max_per_artist for n in counts.values())


# --- building -----------------------------------------------------------------------------------------------------


def _create(
    db: Session, user: User, prefs: preferences.WatchPreferences, *, distinct: bool = True
) -> SmartPlaylist:
    config = smart.Config(build_rules(db, prefs, signals(db, user.id, prefs.personalization)), "release_date", "desc",
                          size(db, prefs), None, distinct, RADAR)  # fmt: skip
    playlist, sp = smart.create(db, user, name=NAME, description=generated.RADAR_DESCRIPTION, folder_id=None,
                                visibility="private", config=config, generator=RADAR,
                                refresh_hours=period(db, prefs))  # fmt: skip
    _remember_entries(db, user, playlist)
    events.publish(db, [user.id], "watch.radar_updated", {"playlist_id": playlist.id, "generator": RADAR})
    return sp


def rebuild(db: Session, user: User, sp: SmartPlaylist, prefs: preferences.WatchPreferences) -> None:
    """Rebuild the Radar's rules from its settings and the person's signals now, and refresh it."""
    sp.rules = build_rules(db, prefs, signals(db, user.id, prefs.personalization))
    sp.sort, sp.sort_direction = "release_date", "desc"
    sp.limit_tracks, sp.limit_minutes = size(db, prefs), None
    sp.refresh_hours = period(db, prefs)
    db.flush()
    playlist = db.get(Playlist, sp.playlist_id)
    if playlist is None:
        return
    smart.refresh(db, playlist, sp)
    _remember_entries(db, user, playlist)
    events.publish(db, [user.id], "watch.radar_updated", {"playlist_id": playlist.id, "generator": RADAR})


def _remember_entries(db: Session, user: User, playlist: Playlist) -> None:
    """What Release Radar recommends, for Insights (Phase 43; never fails)."""
    from sonara.services.insights.discovery import offers

    found = db.scalars(select(PlaylistEntry.track_id).where(PlaylistEntry.playlist_id == playlist.id,
                                                            PlaylistEntry.track_id.isnot(None))).all()  # fmt: skip
    offers.record(db, user, "watch", [offers.Offer(f"t:{t}", "release_radar", "radar") for t in found])


def _remember_suggestions(db: Session, user: User, suggestions: list[dict[str, Any]]) -> None:
    """The recordings shown beside it that aren't in the library (releases have no recording yet)."""
    from sonara.services.insights.discovery import offers

    found = [s["external_recording_id"] for s in suggestions if s["kind"] == "recording"]
    offers.record(db, user, "watch", [offers.Offer(f"x:{i}", "release_radar_outside", "radar-suggestions")
                                      for i in found])  # fmt: skip


def ensure(
    db: Session, user: User, prefs: preferences.WatchPreferences | None = None
) -> SmartPlaylist | None:
    """The person's Radar playlist when Radar is on: created when it's gone, rebuilt when its settings changed.
    None while Radar is off (a leftover Radar playlist is kept as an ordinary smart playlist)."""
    prefs = prefs or preferences.get(db, user)
    sp = generated.row(db, user.id, RADAR)
    if not prefs.radar.enabled:
        if sp is not None:
            generated.release(db, sp, keep=True)
        return None
    if sp is None:
        return _create(db, user, prefs)
    if _stale(db, sp, prefs) or _over_diverse(db, sp, prefs):
        rebuild(db, user, sp, prefs)
    return sp


def set_enabled(db: Session, user: User, enabled: bool, *, keep: bool = True, refresh_hours: int | None = None,
                distinct_recordings: bool | None = None) -> SmartPlaylist | None:  # fmt: skip
    """Turn Radar on (``radar.enabled``; ``refresh_hours`` None: the server's) and build it, or off (keep the
    playlist as an ordinary smart playlist, or delete it)."""
    current = preferences.get(db, user).radar.model_dump()
    changes = {**current, "enabled": enabled}
    if enabled:
        changes["refresh_hours"] = refresh_hours
    prefs = preferences.update(db, user, {"radar": changes})
    sp = generated.row(db, user.id, RADAR)
    if not enabled:
        if sp is not None:
            generated.release(db, sp, keep=keep)
        return None
    if sp is None:
        return _create(db, user, prefs, distinct=True if distinct_recordings is None else distinct_recordings)
    if distinct_recordings is not None:
        sp.distinct_recordings = distinct_recordings
    rebuild(db, user, sp, prefs)
    return sp


# --- the view -----------------------------------------------------------------------------------------------------


def _release_label(day: date | None, year: int | None) -> tuple[str | None, str]:
    if day is not None:
        return day.isoformat(), "day"
    if year is not None:
        return str(year), "year"
    return None, "unknown"


def _entries(db: Session, user: User, sp: SmartPlaylist, prefs: preferences.WatchPreferences,
             sig: Signals) -> list[dict[str, Any]]:  # fmt: skip
    """The playlist's entries in order, with why each is there (the owner's reasons)."""
    rows = db.execute(select(PlaylistEntry.track_id, Track.title, Track.album_id, Album.title, Album.release_date,
                             Album.release_year, Album.original_year)
                      .join(Track, Track.id == PlaylistEntry.track_id).outerjoin(Album, Album.id == Track.album_id)
                      .where(PlaylistEntry.playlist_id == sp.playlist_id).order_by(PlaylistEntry.position)).all()  # fmt: skip
    if not rows:
        return []
    ids = [r[0] for r in rows]
    credits: dict[uuid.UUID, list[tuple[uuid.UUID, str, uuid.UUID | None, str]]] = {}
    for credited, artist_id, name, mbid, role in db.execute(
        select(TrackArtist.track_id, Artist.id, Artist.name, Artist.musicbrainz_id, TrackArtist.role)
        .join(Artist, Artist.id == TrackArtist.artist_id).where(TrackArtist.track_id.in_(ids))
        .order_by(TrackArtist.track_id, TrackArtist.position)):  # fmt: skip
        credits.setdefault(credited, []).append((artist_id, name, mbid, role))
    follows = list(db.scalars(select(FollowedArtist).where(FollowedArtist.user_id == user.id)))
    followed_ids = {f.artist_id for f in follows if f.followed and f.artist_id} | {
        f.musicbrainz_artist_id for f in follows if f.followed and f.musicbrainz_artist_id}  # fmt: skip
    monitored_ids = {f.artist_id for f in follows if f.monitoring != "disabled" and f.artist_id} | {
        f.musicbrainz_artist_id for f in follows if f.monitoring != "disabled" and f.musicbrainz_artist_id}  # fmt: skip
    songs = set(db.scalars(select(RecordingRelationship.track_id)
                           .join(MonitoringTarget, MonitoringTarget.composition_id == RecordingRelationship.composition_id)
                           .where(RecordingRelationship.track_id.in_(ids), RecordingRelationship.kind == "recording_of",
                                  RecordingRelationship.status != "rejected", MonitoringTarget.user_id == user.id,
                                  MonitoringTarget.kind == "composition", MonitoringTarget.state == "active")))  # fmt: skip
    liked: set[uuid.UUID] = set()
    genres: dict[uuid.UUID, list[str]] = {}
    if prefs.personalization:
        artist_ids = {a for c in credits.values() for a, *_ in c}
        liked = set(db.scalars(select(Favorite.entity_id).where(Favorite.user_id == user.id,
                                                                Favorite.entity_type == "artist",
                                                                Favorite.entity_id.in_(artist_ids))))  # fmt: skip
        if sig.top_genres:
            for genre_track, name in db.execute(select(TrackGenre.track_id, Genre.name).join(Genre, Genre.id == TrackGenre.genre_id)
                                             .where(TrackGenre.track_id.in_(ids), TrackGenre.genre_id.in_(sig.top_genres))):  # fmt: skip
                genres.setdefault(genre_track, []).append(name)
    names = (
        dict(
            db.execute(select(Artist.id, Artist.name).where(Artist.id.in_(list(sig.related.values())))).all()
        )
        if sig.related
        else {}
    )
    out: list[dict[str, Any]] = []
    for track_id, title, album_id, album, day, year, original in rows:
        if track_id is None:
            continue
        people = credits.get(track_id, [])
        lead = next((p for p in people if p[3] == "primary"), people[0] if people else None)
        reasons: list[InboxReason] = []
        monitored = next(
            (p for p in people if p[0] in monitored_ids or (p[2] and p[2] in monitored_ids)), None
        )
        followed = next((p for p in people if p[0] in followed_ids or (p[2] and p[2] in followed_ids)), None)
        if monitored is not None:
            reasons.append(InboxReason("monitors_artist", f"You monitor {monitored[1]}."))
        elif followed is not None:
            reasons.append(InboxReason("follows_artist", f"You follow {followed[1]}."))
        if track_id in songs:
            reasons.append(InboxReason("monitors_composition", "A new recording of a song you monitor."))
        told = next((p for p in people if p[0] in sig.discover_liked), None)
        if told is not None:
            reasons.append(InboxReason("discovery_preference", f"You told Discover you like {told[1]}."))
        if prefs.personalization:
            fav = next((p for p in people if p[0] in liked), None)
            if fav is not None:
                reasons.append(InboxReason("likes_artist", f"You liked {fav[1]}."))
            often = next((p for p in people if p[0] in sig.top_artists), None)
            if often is not None:
                reasons.append(InboxReason("listens_often", f"You play {often[1]} often."))
            alike = next((p for p in people if p[0] in sig.related), None)
            if alike is not None and often is None:
                seed = names.get(sig.related[alike[0]])
                reasons.append(InboxReason("related_artist", f"Like {seed}, which you play often." if seed
                                           else f"{alike[1]} is like artists you play often."))  # fmt: skip
            if track_id in genres:
                reasons.append(
                    InboxReason(
                        "favourite_genre", f"{genres[track_id][0]} is one of your most played genres."
                    )
                )
        reissue = original is not None and day is not None and original < day.year
        released, precision = _release_label(None if reissue else day, original if reissue else year)
        if released is not None:
            shown = released
            if precision == "day" and day is not None:
                shown = f"{day.day} {day.strftime('%B')} {day.year}"  # 3 December 2026 (no %-d on Windows)
            reasons.append(InboxReason("recent", f"Released {'on' if precision == 'day' else 'in'} {shown}."))
        if not prefs.personalization:
            reasons = relevance.strip_listening(reasons)
        out.append({"track_id": track_id, "title": title, "artist": lead[1] if lead else None,
                    "artist_id": lead[0] if lead else None, "album": album, "album_id": album_id,
                    "release_date": released, "date_precision": precision, "reasons": reasons})  # fmt: skip
    return out


def _hidden_names(db: Session, user: User, names: set[str]) -> set[str]:
    """Lower-cased artist names whose library artists the person's restrictions all hide."""
    if not names or not restrictions.of(user).active:
        return set()
    table = Artist.__table__
    rows = db.execute(
        select(table.c.id, func.lower(table.c.name)).where(func.lower(table.c.name).in_(names))
    ).all()
    hidden, _ = inbox.hidden_artists(db, user, {r[0] for r in rows})
    by_name: dict[str, list[bool]] = {}
    for artist_id, name in rows:
        by_name.setdefault(name, []).append(artist_id in hidden)
    return {name for name, flags in by_name.items() if all(flags)}


def _suggestions(db: Session, user: User, prefs: preferences.WatchPreferences) -> list[dict[str, Any]]:
    """What's new from the person's artists but not in the library: shown beside Radar, never as entries."""
    out: list[dict[str, Any]] = []
    follows = [f for f in db.scalars(select(FollowedArtist).where(FollowedArtist.user_id == user.id))
               if f.followed or f.monitoring != "disabled"]  # fmt: skip
    _, hidden_artists, hidden_names = generated.rejected(db, user.id)
    ids = {f.artist_id for f in follows if f.artist_id} - hidden_artists
    mbids = {f.musicbrainz_artist_id for f in follows if f.musicbrainz_artist_id}
    by_id = {f.artist_id: f for f in follows if f.artist_id}
    by_mb = {f.musicbrainz_artist_id: f for f in follows if f.musicbrainz_artist_id}
    today = clock.today_for(db, user)
    since = today - timedelta(days=age_days(db, prefs))
    if ids or mbids:
        owned = or_(
            exists(select(ReleaseEdition.id).where(ReleaseEdition.release_group_id == ReleaseGroup.id,
                                                   ReleaseEdition.album_id.isnot(None))),
            exists(select(Album.__table__.c.id).where(Album.__table__.c.release_group_id == ReleaseGroup.id)),
        )  # fmt: skip
        whose = [
            c
            for c in (
                ReleaseGroup.artist_id.in_(ids) if ids else None,
                ReleaseGroup.musicbrainz_artist_id.in_(mbids) if mbids else None,
            )
            if c is not None
        ]
        stmt = select(ReleaseGroup).where(
            or_(*whose), func.length(ReleaseGroup.first_release_date) == 10,
            ReleaseGroup.first_release_date >= since.isoformat(), ReleaseGroup.first_release_date <= today.isoformat(),
            ReleaseGroup.lifecycle.not_in(GONE), ~owned)  # fmt: skip
        visible = releases.visible_clause(
            user
        )  # restrictions: hidden artists (by id or MusicBrainz id), explicit
        if visible is not None:
            stmt = stmt.where(visible)
        if (
            not prefs.radar.explicit
        ):  # the person's Radar leaves out explicit music: a release that's only explicit
            stmt = stmt.where(releases.not_only_explicit())
        groups = list(db.scalars(stmt.order_by(ReleaseGroup.first_release_date.desc(), ReleaseGroup.id)
                                 .limit(SUGGESTIONS)))  # fmt: skip
        for g in groups:
            if fold(g.artist_name) in hidden_names:
                continue
            follow = by_id.get(g.artist_id) or by_mb.get(g.musicbrainz_artist_id)  # type: ignore[arg-type]
            monitored = follow is not None and follow.monitoring != "disabled"
            name = (follow.name if follow else None) or g.artist_name or "this artist"
            reason = (InboxReason("monitors_artist", f"You monitor {name}.") if monitored
                      else InboxReason("follows_artist", f"You follow {name}."))  # fmt: skip
            summary = ReleaseSummary.from_group(g, owned=False, followed=bool(follow and follow.followed),
                                                monitored=monitored)  # fmt: skip
            out.append({**dataclasses.asdict(summary), "kind": "release", "item_key": item_key("rg", g.id),
                        "playable": False, "why_unavailable": "Not in your library yet.", "reasons": [reason]})  # fmt: skip
    sections = ["new_releases", "this_week"] if prefs.personalization else ["new_releases"]
    recs = db.execute(select(DiscoveryCandidate, ExternalRecording)
                      .join(ExternalRecording, ExternalRecording.id == DiscoveryCandidate.recording_id)
                      .where(DiscoveryCandidate.user_id == user.id, DiscoveryCandidate.section.in_(sections),
                             DiscoveryCandidate.status == "new", ExternalRecording.local_track_id.is_(None))
                      .order_by(DiscoveryCandidate.score.desc(), DiscoveryCandidate.id).limit(SUGGESTIONS * 2)).all()  # fmt: skip
    hide_explicit = restrictions.of(user).hide_explicit or not prefs.radar.explicit
    blocked = _hidden_names(db, user, {a.lower() for _, rec in recs for a in rec.artists or []})
    seen: set[uuid.UUID] = set()
    for candidate, rec in recs:
        if rec.id in seen or len(seen) >= SUGGESTIONS:
            continue
        artists = list(rec.artists or [])
        if (hide_explicit and rec.explicit is True) or any(
            a.lower() in blocked or fold(a) in hidden_names for a in artists
        ):
            continue
        seen.add(rec.id)
        reasons = [InboxReason(str(r.get("code") or "discovery"), str(r.get("text") or ""))
                   for r in candidate.reasons or [] if isinstance(r, dict) and r.get("text")]  # fmt: skip
        if not prefs.personalization:
            reasons = relevance.strip_listening(reasons)
        out.append({"kind": "recording", "item_key": item_key("ext", rec.id), "external_recording_id": rec.id,
                    "title": rec.title, "artist_name": ", ".join(artists) or None, "album": rec.album,
                    "date": rec.release_date or (str(rec.release_year) if rec.release_year else None),
                    "explicit": rec.explicit, "playable": False, "why_unavailable": "Not in your library yet.",
                    "reasons": reasons})  # fmt: skip
    return out


def _summary(prefs: preferences.WatchPreferences, sig: Signals) -> list[InboxReason]:
    """What this Radar is built from (the person's own view)."""
    out = [InboxReason("follows_artist", "New music from artists you follow."),
           InboxReason("monitors_artist", "New music from artists you monitor."),
           InboxReason("monitors_composition", "New recordings of songs you monitor.")]  # fmt: skip
    if sig.discover_liked:
        out.append(InboxReason("discovery_preference", "Artists you told Discover you like."))
    if prefs.personalization:
        out.append(InboxReason("likes_artist", "Artists you liked."))
        if sig.top_artists:
            out.append(InboxReason("listens_often", "The artists you play most, and artists like them."))
        if sig.top_genres:
            out.append(InboxReason("favourite_genre", "Your most played genres."))
    return out


def get(db: Session, user: User) -> RadarView:
    """The person's Radar (``enabled`` false and no playlist until they turn it on)."""
    prefs = preferences.get(db, user)
    settings = effective(db, prefs)
    sp = ensure(db, user, prefs)
    if sp is None:
        return RadarView(
            enabled=False, playlist_id=None, refreshed_at=None, next_refresh_at=None, settings=settings
        )
    hours = sp.refresh_hours or period(db, prefs)
    sig = signals(db, user.id, prefs.personalization)
    suggestions = _suggestions(db, user, prefs) if prefs.radar.include_suggestions else []
    _remember_suggestions(db, user, suggestions)
    return RadarView(enabled=True, playlist_id=sp.playlist_id, refreshed_at=sp.refreshed_at,
                     next_refresh_at=sp.refreshed_at + timedelta(hours=hours) if sp.refreshed_at else None,
                     entries=_entries(db, user, sp, prefs, sig),
                     suggestions=suggestions,
                     settings=settings, reasons=_summary(prefs, sig))  # fmt: skip


def refresh(db: Session, user: User) -> RadarView:
    """``POST /watch/radar/refresh``: rebuild now (rate limited)."""
    prefs = preferences.get(db, user)
    if not prefs.radar.enabled:
        raise Conflict("Turn Release Radar on first.", details={"generator": RADAR})
    RateLimiter(get_redis()).consume(Limit(f"watch-radar:{user.id}", *REFRESH_RATE))
    sp = generated.row(db, user.id, RADAR)
    if sp is None:
        _create(db, user, prefs)
    else:
        rebuild(db, user, sp, prefs)
    return get(db, user)


# --- the pass and the archive -------------------------------------------------------------------------------------


def week_start(day: date, starts: str) -> date:
    """The first day of ``day``'s week (``monday`` or ``sunday``)."""
    back = day.weekday() if starts == "monday" else (day.weekday() + 1) % 7
    return day - timedelta(days=back)


def _snapshot(db: Session, user: User, sp: SmartPlaylist, prefs: preferences.WatchPreferences) -> bool:
    """This week's snapshot of the person's Radar, once a week (their week, their time zone); never an empty one."""
    zone = clock.zone_for(db, user)
    today = clock.in_zone(clock.now(), zone).date()
    start = week_start(today, prefs.calendar.week_starts)
    if sp.snapshot_at is not None and clock.in_zone(sp.snapshot_at, zone).date() >= start:
        return False
    playlist = db.get(Playlist, sp.playlist_id)
    if playlist is None or playlist.entry_count == 0:
        return False
    weeks = prefs.radar.snapshot_weeks or base.settings(db).snapshot_keep_weeks
    copy = smart.snapshot(db, playlist, name=f"{NAME}, week of {start.isoformat()}",
                   description=f"Your Release Radar as it was in the week of {start.isoformat()}. "
                               f"Watch keeps weekly copies for {weeks} weeks.")  # fmt: skip
    copy.created_at = sp.snapshot_at = clock.now()  # its week and its retention follow Watch's clock
    db.flush()
    return True


def run_due(db: Session) -> dict[str, int]:
    """``watch.radar``: refresh generated playlists whose ``refresh_hours`` passed, take weekly snapshots."""
    out = {"refreshed": 0, "released": 0, "snapshots": 0, "failed": 0}
    now = clock.now()
    rows = list(db.scalars(select(SmartPlaylist).where(SmartPlaylist.generator.isnot(None),
                                                       or_(SmartPlaylist.refresh_hours.isnot(None),
                                                           SmartPlaylist.generator == RADAR))))  # fmt: skip
    owners: dict[uuid.UUID, list[SmartPlaylist]] = {}
    for sp in rows:
        owners.setdefault(sp.generated_for_id, []).append(sp)  # type: ignore[arg-type]
    for owner_id, playlists in owners.items():
        owner = db.get(User, owner_id)
        if owner is None or not owner.is_active:
            continue
        try:
            with db.begin_nested(), restrictions.scoped(db, owner):
                prefs = preferences.get(db, owner)
                for sp in playlists:
                    hours = sp.refresh_hours or (period(db, prefs) if sp.generator == RADAR else None)
                    due = hours is not None and (sp.refreshed_at is None
                                                 or sp.refreshed_at <= now - timedelta(hours=hours))  # fmt: skip
                    if sp.generator == RADAR:
                        if not prefs.radar.enabled:
                            generated.release(db, sp, keep=True)
                            out["released"] += 1
                            continue
                        if due:
                            rebuild(db, owner, sp, prefs)
                            out["refreshed"] += 1
                        if prefs.radar.snapshots and _snapshot(db, owner, sp, prefs):
                            out["snapshots"] += 1
                    elif due:
                        playlist = db.get(Playlist, sp.playlist_id)
                        if playlist is not None:
                            smart.refresh(db, playlist, sp)
                            events.publish(db, [owner.id], "watch.radar_updated",
                                           {"playlist_id": playlist.id, "generator": sp.generator})  # fmt: skip
                            out["refreshed"] += 1
        except Exception:  # one person's playlists never stop the pass
            logger.exception("watch radar pass failed for a person", extra={"user_id": str(owner_id)})
            out["failed"] += 1
    return out


def snapshots(db: Session, user: User) -> list[dict[str, Any]]:
    """``GET /watch/radar/snapshots``: ``[{playlist_id, week, entries}]``, newest first."""
    prefs = preferences.get(db, user)
    zone = clock.zone_for(db, user)
    rows = db.scalars(select(Playlist).where(Playlist.owner_id == user.id, Playlist.kind == "snapshot")
                      .order_by(Playlist.created_at.desc(), Playlist.id.desc()))  # fmt: skip
    return [{"playlist_id": p.id, "name": p.name, "created_at": p.created_at, "entries": p.entry_count,
             "week": week_start(clock.in_zone(p.created_at, zone).date(), prefs.calendar.week_starts).isoformat()}
            for p in rows]  # fmt: skip


def cleanup_snapshots(db: Session, *, keep_weeks: int) -> int:
    """Delete snapshot playlists older than each person's ``snapshot_weeks`` (default ``keep_weeks``). Returns the
    playlists deleted. Never touches other playlists."""
    now = clock.now()
    deleted = 0
    owners = list(db.scalars(select(Playlist.owner_id).where(Playlist.kind == "snapshot").distinct()))
    for owner_id in owners:
        weeks = preferences.get(db, owner_id).radar.snapshot_weeks or keep_weeks
        cutoff = now - timedelta(weeks=weeks)
        for playlist in db.scalars(select(Playlist).where(Playlist.owner_id == owner_id, Playlist.kind == "snapshot",
                                                          Playlist.created_at < cutoff)):  # fmt: skip
            db.delete(playlist)
            deleted += 1
    db.flush()
    return deleted


__all__ = [
    "NAME",
    "RadarView",
    "Signals",
    "build_rules",
    "cleanup_snapshots",
    "effective",
    "ensure",
    "get",
    "period",
    "rebuild",
    "refresh",
    "run_due",
    "set_enabled",
    "signals",
    "snapshots",
    "week_start",
]
