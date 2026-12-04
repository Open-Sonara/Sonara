"""B2 (monitoring): automatic enrollment (§51.23). Off by default (``collections.enrollment_enabled`` and each
person's opt-in). The daily ``collections.enroll`` pass evaluates rules in set-based SQL (artist favorited, play
count above a threshold, in a chosen playlist, several albums imported, a genre), never per playback event, within
``max_monitored_artists_per_user``. Removing a favorite never deletes acquired music. ``artist.liked`` may enroll at
once; Flow templates can do the same.

A person's rules live in ``/me/collection-preferences`` (``enrollment``). The pass monitors at most
:data:`PER_PERSON` artists per person and run, most clearly wanted first (favorites, then plays, playlists, albums
and genres), never an artist the person is already monitoring, stopped monitoring or unfollowed, and never
"Various Artists". Each enrolled artist is monitored like the person did it (``origin`` ``enrollment``, no actor),
with the rules' mode and profile or the person's defaults; one notification per person and run says which.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from sqlalchemy import distinct, func, select
from sqlalchemy.orm import Session

from sonara.core.errors import SonaraError
from sonara.models import (
    Album,
    Artist,
    Favorite,
    Genre,
    Playlist,
    PlaylistEntry,
    TrackArtist,
    TrackGenre,
    User,
    UserPreferences,
    UserTrackStatistics,
)
from sonara.services.collections.base import settings

PER_PERSON = 20
MAX_PEOPLE = 500
MIN_GENRE_TRACKS = 3
CANDIDATES = 500  # per rule
SKIP_NAMES = ("various artists", "various", "va")
RULE_ORDER = ("favorites", "min_plays", "playlist_ids", "min_albums", "genres")


def candidates(db: Session, user: User, rules: dict[str, Any]) -> list[tuple[uuid.UUID, str]]:
    """Library artists the person's rules point to, most clearly wanted first, with the rule that found each."""
    found: dict[uuid.UUID, str] = {}

    def add(ids: Any, rule: str) -> None:
        for artist_id in ids:
            found.setdefault(artist_id, rule)

    primary = TrackArtist.role == "primary"
    if rules.get("favorites"):
        add(db.scalars(select(Favorite.entity_id).where(Favorite.user_id == user.id, Favorite.entity_type == "artist")
                       .order_by(Favorite.created_at.desc()).limit(CANDIDATES)), "favorites")  # fmt: skip
    if rules.get("min_plays"):
        plays = func.sum(UserTrackStatistics.play_count)
        add(db.scalars(select(TrackArtist.artist_id).join(UserTrackStatistics, UserTrackStatistics.track_id == TrackArtist.track_id)
                       .where(UserTrackStatistics.user_id == user.id, primary).group_by(TrackArtist.artist_id)
                       .having(plays >= int(rules["min_plays"])).order_by(plays.desc()).limit(CANDIDATES)), "min_plays")  # fmt: skip
    playlist_ids = [uuid.UUID(str(p)) for p in rules.get("playlist_ids") or []]
    if playlist_ids:
        add(db.scalars(select(distinct(TrackArtist.artist_id)).join(PlaylistEntry, PlaylistEntry.track_id == TrackArtist.track_id)
                       .join(Playlist, Playlist.id == PlaylistEntry.playlist_id)
                       .where(PlaylistEntry.playlist_id.in_(playlist_ids), Playlist.owner_id == user.id, primary)
                       .limit(CANDIDATES)), "playlist_ids")  # fmt: skip
    if rules.get("min_albums"):
        count = func.count(Album.id)
        add(db.scalars(select(Album.album_artist_id).group_by(Album.album_artist_id)
                       .having(count >= int(rules["min_albums"])).order_by(count.desc()).limit(CANDIDATES)), "min_albums")  # fmt: skip
    genres = [g.casefold() for g in rules.get("genres") or []]
    if genres:
        tracks = func.count(distinct(TrackArtist.track_id))
        add(db.scalars(select(TrackArtist.artist_id).join(TrackGenre, TrackGenre.track_id == TrackArtist.track_id)
                       .join(Genre, Genre.id == TrackGenre.genre_id)
                       .where(func.lower(Genre.name).in_(genres), primary).group_by(TrackArtist.artist_id)
                       .having(tracks >= MIN_GENRE_TRACKS).order_by(tracks.desc()).limit(CANDIDATES)), "genres")  # fmt: skip
    if not found:
        return []
    skip = set(
        db.scalars(
            select(Artist.id).where(Artist.id.in_(list(found)), Artist.name_normalized.in_(SKIP_NAMES))
        )
    )
    return sorted(((a, r) for a, r in found.items() if a not in skip), key=lambda x: RULE_ORDER.index(x[1]))


def enroll_person(db: Session, user: User, rules: dict[str, Any], result: dict[str, Any]) -> list[str]:
    """Monitor the artists one person's rules point to, within their limit. Returns the names monitored."""
    from sonara.services.collections import monitoring

    cfg = settings(db)
    monitored = monitoring.monitored_artist_ids(db, user.id)
    declined = monitoring.declined(db, user.id)
    room = min(PER_PERSON, cfg.max_monitored_artists_per_user - len(monitored))
    values: dict[str, Any] = {}
    if rules.get("mode"):
        values["mode"] = rules["mode"]
    if rules.get("profile_id"):
        values["profile_id"] = uuid.UUID(str(rules["profile_id"]))
    names: list[str] = []
    for artist_id, _rule in candidates(db, user, rules):
        if artist_id in monitored or str(artist_id) in declined:
            continue
        if room <= 0:
            result["limited"] += 1
            break
        try:
            with db.begin_nested():
                monitoring.monitor_artist(
                    db, user, artist_id, dict(values), origin="enrollment", actor_id=None
                )
        except (
            SonaraError
        ):  # a limit (collections, follows), a profile that needs review…: tried again tomorrow
            result["failed"] += 1
            continue
        artist = db.get(Artist, artist_id)
        names.append(artist.name if artist else str(artist_id))
        room -= 1
    return names


def run(db: Session) -> dict[str, Any]:
    """The scheduled pass (``collections.enroll``). Returns counts."""
    from sonara.services.collections import digest, monitoring

    cfg = settings(db)
    if not cfg.enrollment_enabled:
        return {"skipped": "enrollment_disabled"}
    if not cfg.monitoring_enabled:
        return {"skipped": "monitoring_disabled"}
    result = {"people": 0, "enrolled": 0, "limited": 0, "failed": 0}
    opted = UserPreferences.preferences["collections"]["enrollment"]["enabled"].astext == "true"
    for user_id in list(db.scalars(select(UserPreferences.user_id).where(opted).limit(MAX_PEOPLE))):
        user = db.get(User, user_id)
        if (
            user is None
            or not user.is_active
            or user.kind != "person"
            or not user.has_permission("collections.use")
        ):
            continue
        rules = monitoring.enrollment_rules(monitoring.prefs(db, user_id))
        if not rules.get("enabled") or not any(rules.get(k) for k in RULE_ORDER):
            continue
        result["people"] += 1
        names = enroll_person(db, user, rules, result)
        if names:
            result["enrolled"] += len(names)
            shown = ", ".join(names[:5]) + (f" and {len(names) - 5} more" if len(names) > 5 else "")
            digest.notify(db, user.id, "monitoring_started",
                          f"Sonara started monitoring {len(names)} artist{'s' if len(names) != 1 else ''}",
                          f"Following your automatic monitoring rules: {shown}. Stop monitoring any of them from its "
                          "page; nothing is removed.", group_key=f"collections-enrolled:{date.today().isoformat()}")  # fmt: skip
    db.flush()
    return result
