"""A listener's taste, built from their own history: plays (recent ones count more), completions, skips,
likes and ratings, folded into affinities for tracks, artists, genres and moods. A skip lowers a track's score
like a play raises it; for somebody who lets what became of recommendations steer them it says less
(``insights/discovery/learning.py``).

New listeners with almost no history are "cold"; recommendations then lean on the library itself (what is
new, what other people on this server play and like) instead of guessing.
"""

from __future__ import annotations

import math
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import Favorite, ListeningEvent, RecommendationHide, User, UserPreferences, UserRating
from sonara.services import imported_history
from sonara.services.discovery.library_index import LibraryIndex
from sonara.services.versions.prefs import Prefs
from sonara.services.versions.prefs import load as load_version_prefs

HALF_LIFE_DAYS = 45.0
HISTORY_DAYS = 365
SKIP_MEMORY_DAYS = 14
COLD_THRESHOLD = 3.0
DIVERSITY = {"low": 4, "balanced": 2, "high": 1}  # tracks per artist in a mix of ~40


@dataclass(slots=True)
class Profile:
    user_id: uuid.UUID
    cold: bool = True
    track_scores: dict[uuid.UUID, float] = field(default_factory=dict)
    artist_affinity: dict[uuid.UUID, float] = field(default_factory=dict)
    genre_affinity: dict[uuid.UUID, float] = field(default_factory=dict)
    mood_affinity: dict[uuid.UUID, float] = field(default_factory=dict)
    played: set[uuid.UUID] = field(default_factory=set)  # ever played (counted)
    recently_played: set[uuid.UUID] = field(default_factory=set)  # last 3 days
    recently_skipped: set[uuid.UUID] = field(default_factory=set)
    hidden_tracks: set[uuid.UUID] = field(default_factory=set)
    hidden_artists: set[uuid.UUID] = field(default_factory=set)
    hour_counts: dict[int, dict[uuid.UUID, float]] = field(default_factory=dict)  # UTC hour -> genre weights
    per_artist: int = 2
    on_repeat_days: int = 30
    versions: Prefs = field(default_factory=Prefs)  # recording version preferences (Phase 18)

    def allowed(self, info_id: uuid.UUID, artists: tuple[uuid.UUID, ...]) -> bool:
        return (info_id not in self.hidden_tracks and info_id not in self.recently_skipped
                and not (set(artists) & self.hidden_artists))  # fmt: skip

    def fit(self, info_genres: frozenset[uuid.UUID], artists: tuple[uuid.UUID, ...],
            moods: frozenset[uuid.UUID]) -> float:  # fmt: skip
        """How well a track matches this listener's taste (0-1)."""
        genre = max((self.genre_affinity.get(g, 0.0) for g in info_genres), default=0.0)
        artist = max((self.artist_affinity.get(a, 0.0) for a in artists), default=0.0)
        mood = max((self.mood_affinity.get(m, 0.0) for m in moods), default=0.0)
        return 0.5 * genre + 0.3 * artist + 0.2 * mood


def _normalize(values: dict[uuid.UUID, float]) -> dict[uuid.UUID, float]:
    top = max((v for v in values.values() if v > 0), default=0.0)
    return {k: v / top for k, v in values.items() if v > 0} if top else {}


def build(db: Session, user: User, index: LibraryIndex) -> Profile:
    from sonara.services.insights.discovery import learning

    now = utcnow()
    profile = Profile(user_id=user.id)
    learns = learning.on(db, user)
    skip_weight, skips_out = (learning.SKIP, learning.SKIPS_OUT) if learns else (1.0, 1)
    prefs = db.get(UserPreferences, user.id)
    discovery = dict((prefs.preferences or {}).get("discovery") or {}) if prefs else {}
    profile.per_artist = DIVERSITY.get(str(discovery.get("diversity", "balanced")), 2)
    days = discovery.get("on_repeat_days", 30)
    profile.on_repeat_days = days if isinstance(days, int) and 1 <= days <= 365 else 30
    profile.versions = load_version_prefs(db, user)
    if profile.versions.excluded_types:
        # Excluded versions (karaoke, live, slowed…) are never recommended; they stay in the library.
        profile.hidden_tracks |= {
            t.id for t in index.tracks.values() if profile.versions.excluded(t.versions)
        }

    scores: dict[uuid.UUID, float] = defaultdict(float)
    last_full: dict[uuid.UUID, datetime] = {}
    skips: dict[uuid.UUID, list[datetime]] = defaultdict(list)
    hours: dict[int, dict[uuid.UUID, float]] = defaultdict(lambda: defaultdict(float))
    for track_id, started, counted, completed, skipped in db.execute(
        select(
            ListeningEvent.track_id,
            ListeningEvent.started_at,
            ListeningEvent.counted,
            ListeningEvent.completed,
            ListeningEvent.skipped,
        ).where(
            *imported_history.mine(db, user, "recommendations"),
            ListeningEvent.track_id.isnot(None),
            ListeningEvent.started_at >= now - timedelta(days=HISTORY_DAYS),
        )
    ).all():
        if track_id is None:
            continue
        decay = math.pow(0.5, max(0.0, (now - started).total_seconds() / 86400.0) / HALF_LIFE_DAYS)
        if skipped:
            scores[track_id] -= skip_weight * decay
            skips[track_id].append(started)
        elif counted:
            scores[track_id] += (1.0 if completed else 0.6) * decay
            profile.played.add(track_id)
            last_full[track_id] = max(last_full.get(track_id, started), started)
            if started >= now - timedelta(days=3):
                profile.recently_played.add(track_id)
            info = index.tracks.get(track_id)
            if info is not None:
                for genre_id in info.genres:
                    hours[started.hour][genre_id] += decay
    for track_id, times in skips.items():
        # Skipped lately and not played through since: keep it out of recommendations for a while.
        lately = now - timedelta(days=SKIP_MEMORY_DAYS)
        since = max(lately, last_full.get(track_id, lately))
        if sum(1 for when in times if when >= since) >= skips_out:
            profile.recently_skipped.add(track_id)
    for (track_id,) in db.execute(
        select(Favorite.entity_id).where(Favorite.user_id == user.id, Favorite.entity_type == "track")
    ).all():
        scores[track_id] += 3.0
    for track_id, rating in db.execute(
        select(UserRating.track_id, UserRating.rating).where(UserRating.user_id == user.id)
    ).all():
        scores[track_id] += (int(rating) - 3) * 1.2
    for entity_type, entity_id in db.execute(
        select(RecommendationHide.entity_type, RecommendationHide.entity_id).where(
            RecommendationHide.user_id == user.id
        )
    ).all():
        (profile.hidden_tracks if entity_type == "track" else profile.hidden_artists).add(entity_id)

    artist: dict[uuid.UUID, float] = defaultdict(float)
    genre: dict[uuid.UUID, float] = defaultdict(float)
    mood: dict[uuid.UUID, float] = defaultdict(float)
    for track_id, score in scores.items():
        info = index.tracks.get(track_id)
        if info is None:
            continue
        for artist_id in info.artists:
            artist[artist_id] += score
        for genre_id in info.genres:
            genre[genre_id] += score
        for mood_id in info.moods:
            mood[mood_id] += score
    profile.track_scores = {k: v for k, v in scores.items() if v > 0 and k in index.tracks}
    profile.artist_affinity = _normalize(artist)
    profile.genre_affinity = _normalize(genre)
    profile.mood_affinity = _normalize(mood)
    profile.hour_counts = {h: dict(v) for h, v in hours.items()}
    profile.cold = sum(profile.track_scores.values()) < COLD_THRESHOLD
    return profile
