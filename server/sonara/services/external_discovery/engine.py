"""Hybrid Discover: new music from outside the library, for one person.

The pipeline:
1. Read the listener's taste from local data only: the artists they play most, hearted artists, artists they
   discovered recently, artists whose songs in the library sound like their favorites, followed artists, preferred
   genres, moods, their favorite era, skips, the interests they set (artists, genres, languages, periods) and what
   they told Discover (like, more, less, hide).
2. Ask the enabled sources (Deezer, Last.fm with a key, ListenBrainz, MusicBrainz relationships, modules) for similar
   artists, top tracks, recent releases, albums, similar tracks, genre and tag charts and recommendations, a bounded
   number of calls per source.
3. Normalize what comes back into external recordings, merged across providers (ISRC, else title and artist).
4. Match each against the library; owned music is left out when the listener asks for new music only.
5. Drop what the listener dismissed, hid (artists, genres) or excluded by version preferences.
6. Rank (feedback, skips, preferred periods) and group into sections, each item with its real reasons and the
   providers it came from. A reason only ever names a signal that was really used.

Nothing here trains models on third-party data, and feedback stays in Sonara.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    Album,
    Artist,
    DiscoveryCandidate,
    DiscoveryFeedback,
    ExternalRecording,
    ExternalRecordingIdentifier,
    FollowedArtist,
    Genre,
    Track,
    User,
    UserDiscoveryPreferences,
    WishlistItem,
)
from sonara.providers.catalog.base import ExternalTrack
from sonara.services import imported_history
from sonara.services.external_discovery import sources as src
from sonara.services.library.text import fold, search_key

logger = logging.getLogger(__name__)

SECTIONS: dict[str, tuple[str, str]] = {
    "new_for_you": ("New Music for You", "Tracks you don't have, picked from what you play."),
    "artists_like": ("Artists You Might Like", "Similar to the artists you play most."),
    "because": ("Because You Listen To {seed}", "Artists alike."),
    "new_releases": ("New Releases From Artists You Follow", "Released in the last 30 days."),
    "this_week": ("New Music This Week", "Released in the last 7 days by artists you follow or like."),
    "similar_songs": ("Similar to Your Favorite Songs", "Tracks Last.fm finds similar to songs you like."),
    "unheard_albums": ("Albums You Haven't Heard", "By artists you like, not in your library."),
    "explore_genre": ("Explore a New Genre: {seed}", "Popular in a genre you rarely play."),
    "hidden_gems": ("Hidden Gems", "Less-known artists close to your taste."),
    "favorite_era": (
        "Rediscover Your Favorite Era: the {seed}",
        "Popular music from the decade you play most.",
    ),
    "languages": ("Music in {seed}", "Tagged with a language you chose."),
    "trending_genres": ("Trending in {seed}", "Popular now in a genre you like."),
    "discovery_mix": ("Your Discovery Mix", "A bit of everything above."),
    "original_recordings": ("Original Recordings", "Originals of covers and edits in your library."),
    "alternative_versions": ("Other Versions", "Covers, remixes and edits of songs you love."),
}
SEEDED = ("because", "explore_genre", "trending_genres", "favorite_era", "languages")  # one section per seed
FEEDBACK_ACTIONS = ("like", "dislike", "heard", "own", "not_interested", "hide", "more", "less")
DISMISSING = ("dislike", "heard", "own", "not_interested")

# Why an artist is a seed, in words that are true for that signal.
WHY: dict[str, str] = {
    "interest": "an artist you said you like",
    "liked_here": "an artist you liked in Discover",
    "hearted": "an artist you hearted",
    "played": "an artist you play often",
    "recent": "an artist you discovered recently",
    "liked_tracks": "an artist whose songs you like",
    "sounds_like": "whose songs in your library sound like your favorites",
}
SEED_ORDER = ("interest", "liked_here", "hearted", "played", "recent", "sounds_like", "liked_tracks")
# Last.fm language tags for the codes and names people type (anything else is used as typed).
LANGUAGE_TAGS: dict[str, str] = {}
for _tag, _names in {
    "japanese": ("ja", "jpn", "japanese"), "french": ("fr", "fra", "fre", "french"), "german": ("de", "deu", "ger", "german"),
    "spanish": ("es", "spa", "spanish"), "italian": ("it", "ita", "italian"), "portuguese": ("pt", "por", "portuguese"),
    "korean": ("ko", "kor", "korean"), "chinese": ("zh", "zho", "chi", "chinese", "mandarin"),
    "russian": ("ru", "rus", "russian"), "swedish": ("sv", "swe", "swedish"), "finnish": ("fi", "fin", "finnish"),
    "polish": ("pl", "pol", "polish"), "turkish": ("tr", "tur", "turkish"), "arabic": ("ar", "ara", "arabic"),
    "hindi": ("hi", "hin", "hindi"), "dutch": ("nl", "nld", "dut", "dutch"), "greek": ("el", "ell", "gre", "greek"),
    "english": ("en", "eng", "english"),
}.items():  # fmt: skip
    for _name in _names:
        LANGUAGE_TAGS[_name] = _tag
DECADE_TAGS = {
    1950: "50s",
    1960: "60s",
    1970: "70s",
    1980: "80s",
    1990: "90s",
    2000: "00s",
    2010: "2010s",
    2020: "2020s",
}


def preferences(db: Session, user: User | uuid.UUID) -> UserDiscoveryPreferences:
    user_id = user if isinstance(user, uuid.UUID) else user.id
    row = db.get(UserDiscoveryPreferences, user_id)
    return row if row is not None else UserDiscoveryPreferences(user_id=user_id, enabled=True, interests={}, providers=[],
                                                               exclude_owned=True, auto_acquire=False,
                                                               original_mode="suggest", original_overrides={},
                                                               reverse_enabled=False, reverse_types=[],
                                                               reverse_max_per_composition=3, auto_per_day=5,
                                                               min_confidence=0.8, auto_per_week=20,
                                                               reverse_acquire=False, original_chosen=False)  # fmt: skip


# --- external recordings ---------------------------------------------------------------------------------------


def _keys(title: str, artists: list[str]) -> tuple[str, str]:
    from sonara.services.versions.detect import title_key

    return title_key(title) or search_key(title)[:500], search_key(artists[0] if artists else "")[:300]


# version types that don't make another recording: the same performance released again (Phase 38, MD9)
SAME_RECORDING_VERSIONS = frozenset({"original", "remastered", "clean", "explicit", "unknown"})


def version_key(title: str | None) -> str:
    """The versions a title names that make it another recording than the plain song ("nightcore", "acoustic+live"),
    sorted and joined; ``""`` for the song itself. ``title_key`` strips these decorations to find other versions, so
    "Song", "Song (Live)" and "Song (Nightcore)" share a title key: the version key keeps them apart (MD9)."""
    from sonara.services.versions.detect import parse

    return "+".join(sorted(parse(title).slugs - SAME_RECORDING_VERSIONS))


def find_recording(db: Session, *, title: str, artists: list[str], isrc: str | None = None,
                   musicbrainz_recording_id: uuid.UUID | str | None = None) -> ExternalRecording | None:  # fmt: skip
    """The external recording that is this one, version-aware: the same MusicBrainz recording or ISRC, else the same
    base title and first artist, and in every case the same version (a live, a cover or a nightcore edit of a song
    is never the song, whatever identifier it was tagged with)."""
    wanted = version_key(title)

    def first(query: Any) -> ExternalRecording | None:
        rows: list[ExternalRecording] = list(db.scalars(query.order_by(ExternalRecording.created_at,
                                                                       ExternalRecording.id).limit(50)))  # fmt: skip
        return next((row for row in rows if version_key(row.title) == wanted), None)

    if musicbrainz_recording_id:
        try:
            mbid = uuid.UUID(str(musicbrainz_recording_id))
        except ValueError:
            mbid = None
        if mbid is not None and (
            row := first(select(ExternalRecording).where(ExternalRecording.musicbrainz_recording_id == mbid))
        ):
            return row
    if isrc and (row := first(select(ExternalRecording).where(ExternalRecording.isrc == isrc.upper()[:15]))):
        return row
    title_key, artist_key = _keys(title, artists)
    if title_key and artist_key:
        return first(select(ExternalRecording).where(ExternalRecording.title_key == title_key,
                                                     ExternalRecording.artist_key == artist_key))  # fmt: skip
    return None


def upsert_recording(db: Session, track: ExternalTrack, genres: list[str] | None = None) -> ExternalRecording:
    """One row per real-world recording; the provider id is remembered and merged with others. Merging is
    version-aware (:func:`find_recording`): "Song (Live)" never becomes "Song"."""
    known = db.get(ExternalRecordingIdentifier, (track.provider, track.id[:200]))
    if known is not None:
        row = db.get(ExternalRecording, known.recording_id)
        assert row is not None
    else:
        title_key, artist_key = _keys(track.title, track.artists)
        row = find_recording(db, title=track.title, artists=track.artists, isrc=track.isrc)
        if row is None:
            row = ExternalRecording(title=track.title[:500], artists=[a[:300] for a in track.artists[:10]],
                                    title_key=title_key, artist_key=artist_key)  # fmt: skip
            db.add(row)
            db.flush()
        db.add(ExternalRecordingIdentifier(provider=track.provider, external_id=track.id[:200], recording_id=row.id,
                                           url=track.url))  # fmt: skip
    row.album = row.album or (track.album or None)
    row.duration_ms = row.duration_ms or track.duration_ms
    row.isrc = row.isrc or (track.isrc.upper() if track.isrc else None)
    row.release_year = row.release_year or track.release_year
    row.explicit = row.explicit if row.explicit is not None else track.explicit
    row.artwork_url = row.artwork_url or track.artwork_url
    row.preview_url = row.preview_url or track.preview_url
    if genres:
        row.genres = sorted(set(row.genres or []) | {g[:100] for g in genres})[:10]
    db.flush()
    return row


def match_local(db: Session, row: ExternalRecording) -> uuid.UUID | None:
    """The library track that is this recording, if any (ISRC first, then the matching engine), and only the same
    version: a nightcore edit or a live recording tagged with the original's ISRC is not the original (MD9)."""
    from sonara.services import matching
    from sonara.services.external_discovery.wishlist import same_version

    if row.isrc:
        ids = list(db.scalars(select(Track.id).where(Track.isrc == row.isrc, Track.available.is_(True))
                              .order_by(Track.id).limit(10)))  # fmt: skip
        same = same_version(db, row.title, ids) if ids else {}
        found = next((track_id for track_id in ids if same.get(track_id)), None)
        if found is not None:
            return found
    result = matching.match(db, matching.TrackRef(title=row.title, artists=tuple(row.artists), album=row.album,
                                                  duration_ms=row.duration_ms, isrc=row.isrc), matching.Thresholds())  # fmt: skip
    best = result.best[0] if result.decision == "auto" and result.best is not None else None
    return best if best is not None and same_version(db, row.title, [best]).get(best, False) else None


def links(db: Session, recording_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[dict[str, str]]]:
    from sonara.providers.catalog import registry

    out: dict[uuid.UUID, list[dict[str, str]]] = defaultdict(list)
    if recording_ids:
        for ident in db.scalars(
            select(ExternalRecordingIdentifier).where(
                ExternalRecordingIdentifier.recording_id.in_(recording_ids)
            )
        ):
            provider = registry.get(ident.provider)
            name = (
                provider.name
                if provider
                else ("Last.fm" if ident.provider == "lastfm" else ident.provider.title())
            )
            out[ident.recording_id].append({"provider": ident.provider, "name": name, "url": ident.url or ""})
    return dict(out)


# --- taste -----------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Seed:
    name: str
    weight: float
    why: str  # a key of WHY

    @property
    def because(self) -> str:
        return WHY[self.why]


@dataclass(slots=True)
class Taste:
    seeds: list[Seed] = field(default_factory=list)  # unique by folded name, in SEED_ORDER
    genres: list[tuple[str, bool]] = field(default_factory=list)  # (name, chosen as an interest)
    rare_genres: list[str] = field(default_factory=list)
    followed: list[FollowedArtist] = field(default_factory=list)
    hidden_artists: set[str] = field(default_factory=set)
    hidden_genres: set[str] = field(default_factory=set)
    more: set[str] = field(default_factory=set)  # folded artists
    less: set[str] = field(default_factory=set)
    more_recordings: set[str] = field(default_factory=set)  # external recording ids (like, more)
    less_recordings: set[str] = field(default_factory=set)
    dismissed: set[str] = field(default_factory=set)  # external recording ids
    skipped_artists: dict[str, float] = field(default_factory=dict)  # folded artist -> penalty
    library_artists: set[str] = field(default_factory=set)
    favorite_songs: list[tuple[str, str, str]] = field(default_factory=list)  # (artist, title, why)
    periods: list[tuple[int, int]] = field(default_factory=list)  # preferred release years (inclusive)
    eras: list[tuple[int, str]] = field(default_factory=list)  # (decade, "listening" | "interest")
    languages: list[str] = field(default_factory=list)  # Last.fm language tags
    learns: bool = False  # what became of recommendations steers them (``insights/discovery/learning.py``)
    moods: list[str] = field(default_factory=list)  # names of moods the listener plays most

    @property
    def artists(self) -> list[tuple[str, float]]:
        return [(s.name, s.weight) for s in self.seeds]

    def pick(self, n: int, kinds: tuple[str, ...] = SEED_ORDER) -> list[Seed]:
        """Up to ``n`` seeds, taking turns between the kinds of signal so every input gets a say."""
        groups = [[s for s in self.seeds if s.why == kind] for kind in kinds]
        out: list[Seed] = []
        while len(out) < n and any(groups):
            for group in groups:
                if group and len(out) < n:
                    out.append(group.pop(0))
        return out

    def asked_for(self, section: str, seed: str | None) -> bool:
        """The person chose what this section is about themselves: an artist they follow, hearted or named, a genre, a
        period or a language."""
        if section in ("new_releases", "languages", "original_recordings", "alternative_versions"):
            return True
        if section == "because":
            return any(s.name == seed and s.why in ("interest", "liked_here", "hearted") for s in self.seeds)
        if section == "trending_genres":
            return any(chosen and name == seed for name, chosen in self.genres)
        return section == "favorite_era" and any(
            why == "interest" and seed == f"{decade}s" for decade, why in self.eras
        )

    def in_period(self, year: int | None) -> bool:
        return year is not None and any(a <= year <= b for a, b in self.periods)


_PERIOD = re.compile(r"^(?:(\d{4})\s*(?:-|\u2013|to)\s*(\d{4})|(\d{2,4})\s*'?s|(\d{4}))$")


def parse_period(text: str) -> tuple[int, int] | None:
    """ "1980s", "80s", "80's", "1994", "1985-1995" -> inclusive years; anything else -> None."""
    m = _PERIOD.match(text.strip().lower())
    if not m:
        return None
    if m[1] and m[2]:
        a, b = int(m[1]), int(m[2])
        return (min(a, b), max(a, b)) if min(a, b) >= 1900 and max(a, b) <= 2100 else None
    if m[3]:
        value = int(m[3])
        if value < 100:  # "80s" -> 1980s, "00s"/"10s"/"20s" -> 2000s
            value += 2000 if value < 30 else 1900
        decade = value - value % 10
        return (decade, decade + 9) if 1900 <= decade <= 2100 else None
    year = int(m[4])
    return (year, year) if 1900 <= year <= 2100 else None


def language_tag(text: str) -> str | None:
    value = fold(text)
    if not value or len(value) > 40:
        return None
    return LANGUAGE_TAGS.get(value, value)


def _add_seed(out: Taste, seen: set[str], name: str | None, weight: float, why: str) -> None:
    if not name or not name.strip():
        return
    key = fold(name)
    if key in seen or key in out.hidden_artists:
        return
    seen.add(key)
    out.seeds.append(Seed(name.strip()[:300], weight, why))


def _sounds_like(
    index: Any, profile: Any, exclude: set[uuid.UUID], limit: int = 2
) -> list[tuple[uuid.UUID, float]]:
    """Artists in the library whose songs sound like the listener's favorites (tempo, energy, danceability and key,
    from local audio analysis), other than the artists already in play."""
    from sonara.services.discovery import library_index

    favorites = [index.tracks[t] for t, _ in sorted(profile.track_scores.items(), key=lambda kv: -kv[1])
                 if t in index.tracks and index.tracks[t].bpm][:5]  # fmt: skip
    if not favorites:
        return []
    mine = {a for f in favorites for a in f.artists} | exclude
    scores: dict[uuid.UUID, float] = defaultdict(float)
    checked = 0
    for info in index.tracks.values():
        if not info.bpm or set(info.artists) & mine:
            continue
        checked += 1
        if checked > 5000:
            break
        best = 0.0
        for fav in favorites:
            sound = library_index.sound_similarity(fav, info)
            if sound is not None and sound >= 0.8 and library_index.similarity(fav, info) >= 0.55:
                best = max(best, sound)
        if best and info.artists:
            scores[info.artists[0]] += best
    return sorted(scores.items(), key=lambda kv: -kv[1])[:limit]


def taste(db: Session, user: User) -> Taste:
    from sonara.models import Favorite, ListeningEvent, Mood, RecommendationHide, TrackArtist
    from sonara.services.discovery import library_index
    from sonara.services.discovery import profile as profiles
    from sonara.services.insights.discovery import learning
    from sonara.services.timemachine import sealing

    prefs = preferences(db, user)
    interests = prefs.interests or {}
    index = library_index.load(db)
    profile = profiles.build(db, user, index)
    out = Taste(learns=learning.on(db, user))
    now = utcnow()

    # What they told Discover.
    liked_recordings: list[uuid.UUID] = []
    for fb in db.scalars(select(DiscoveryFeedback).where(DiscoveryFeedback.user_id == user.id)):
        if fb.subject == "artist" and fb.action in ("hide", "dislike"):
            out.hidden_artists.add(fb.subject_key)
        elif fb.subject == "genre" and fb.action in ("hide", "dislike", "less"):
            out.hidden_genres.add(fb.subject_key)
        elif fb.subject == "artist" and fb.action in ("more", "like"):
            out.more.add(fb.subject_key)
        elif fb.subject == "artist" and fb.action == "less":
            out.less.add(fb.subject_key)
        elif fb.subject == "recording" and fb.action in DISMISSING:
            out.dismissed.add(fb.subject_key)
        elif fb.subject == "recording" and fb.action in ("like", "more", "less"):
            (out.less_recordings if fb.action == "less" else out.more_recordings).add(fb.subject_key)
            if fb.action != "less":
                try:
                    liked_recordings.append(uuid.UUID(fb.subject_key))
                except ValueError:
                    continue
    for rid in [*out.more_recordings, *out.less_recordings]:
        try:
            rec = db.get(ExternalRecording, uuid.UUID(rid))
        except ValueError:
            continue
        if rec is not None and rec.artists:
            # A recording's "more" or "less" also counts for its artist.
            (out.less if rid in out.less_recordings else out.more).add(fold(rec.artists[0])[:300])
    hidden_ids = list(db.scalars(select(RecommendationHide.entity_id).where(RecommendationHide.user_id == user.id,
                                                                            RecommendationHide.entity_type == "artist")))  # fmt: skip
    if hidden_ids:
        out.hidden_artists |= {
            fold(n) for n in db.scalars(select(Artist.name).where(Artist.id.in_(hidden_ids)))
        }

    # Skips: artists skipped again and again lately count against their music.
    since = now - timedelta(days=30)
    skip_rows = db.execute(
        select(TrackArtist.artist_id, func.count().filter(ListeningEvent.skipped.is_(True)),
               func.count().filter(ListeningEvent.counted.is_(True)))
        .select_from(ListeningEvent)
        .join(TrackArtist, TrackArtist.track_id == ListeningEvent.track_id)
        .where(*imported_history.mine(db, user, "recommendations"), ListeningEvent.started_at >= since)
        .group_by(TrackArtist.artist_id)
    ).all()  # fmt: skip
    skipped_ids = {a: (s, p) for a, s, p in skip_rows if s >= 3 and s > p}

    names: dict[uuid.UUID, str] = {}
    hearted = list(db.scalars(select(Favorite.entity_id).where(Favorite.user_id == user.id, Favorite.entity_type == "artist")
                              .order_by(Favorite.created_at.desc()).limit(10)))  # fmt: skip
    recent_rows = db.execute(
        select(TrackArtist.artist_id, func.count())
        .select_from(ListeningEvent)
        .join(TrackArtist, TrackArtist.track_id == ListeningEvent.track_id)
        .where(*imported_history.mine(db, user, "recommendations"), ListeningEvent.counted.is_(True))
        .group_by(TrackArtist.artist_id)
        .having(func.min(ListeningEvent.started_at) >= since, func.count() >= 2)
        .order_by(func.count().desc()).limit(5 if not sealing.held(db, user.id) else 50)
    ).all()  # fmt: skip
    if recent_rows and sealing.held(
        db, user.id
    ):  # whoever they played in a month that was summarized isn't new
        old = sealing.months(db, user, imported="recommendations").subquery()
        known = set(db.scalars(select(TrackArtist.artist_id).join(old, old.c.track_id == TrackArtist.track_id)
                               .where(TrackArtist.artist_id.in_([a for a, _ in recent_rows]))))  # fmt: skip
        recent_rows = [r for r in recent_rows if r[0] not in known][:5]
    ranked = sorted(profile.artist_affinity.items(), key=lambda kv: -kv[1])[:15]
    sounds = _sounds_like(index, profile, {a for a, _ in ranked[:5]} | set(hearted))
    wanted = (
        {a for a, _ in ranked}
        | set(hearted)
        | {a for a, _ in recent_rows}
        | set(skipped_ids)
        | {a for a, _ in sounds}
    )
    if wanted:
        names = {r[0]: r[1] for r in db.execute(select(Artist.id, Artist.name).where(Artist.id.in_(wanted)))}
    penalty = 0.3 * learning.SKIP if out.learns else 0.3
    out.skipped_artists = {fold(names[a]): penalty for a in skipped_ids if a in names}

    seen: set[str] = set()
    for name in interests.get("artists") or []:
        if isinstance(name, str):
            _add_seed(out, seen, name, 1.0, "interest")
    for liked_id in liked_recordings:
        rec = db.get(ExternalRecording, liked_id)
        if rec is not None and rec.artists:
            _add_seed(out, seen, rec.artists[0], 0.95, "liked_here")
    for artist_id in hearted:
        _add_seed(out, seen, names.get(artist_id), 0.95, "hearted")
    played_artists = {a for t in profile.played if t in index.tracks for a in index.tracks[t].artists}
    # Discovered lately (first played in the last 30 days), unless it is already their most played artist.
    top_count = max((count for _, count in recent_rows), default=0)
    for artist_id, count in recent_rows:
        if artist_id not in skipped_ids and count < top_count:
            _add_seed(out, seen, names.get(artist_id), 0.7, "recent")
    for artist_id, weight in ranked:
        name = names.get(artist_id)
        if name is None or (artist_id in skipped_ids and weight < 0.5):
            continue
        _add_seed(out, seen, name, weight, "played" if artist_id in played_artists else "liked_tracks")
    for artist_id, _ in sounds:
        if artist_id not in skipped_ids:
            _add_seed(out, seen, names.get(artist_id), 0.6, "sounds_like")
    out.seeds.sort(key=lambda s: SEED_ORDER.index(s.why))

    # Genres: their interests first, then what they play.
    genre_rows = list(db.execute(select(Genre.id, Genre.name, Genre.is_system)))
    genre_names = {g: n for g, n, _ in genre_rows}
    ranked_genres = sorted(profile.genre_affinity.items(), key=lambda kv: -kv[1])
    chosen = [g.strip() for g in interests.get("genres") or [] if isinstance(g, str) and g.strip()]
    out.genres = [(g, True) for g in chosen] + [(genre_names[g], False) for g, _ in ranked_genres[:6] if g in genre_names
                                                and genre_names[g] not in chosen]  # fmt: skip
    liked = {g for g, _ in ranked_genres[:12]}
    out.rare_genres = [n for g, n, system in genre_rows if g not in liked and system][:40]
    out.followed = list(db.scalars(select(FollowedArtist).where(FollowedArtist.user_id == user.id,
                                                               FollowedArtist.followed.is_(True))))  # fmt: skip
    out.library_artists = {fold(n) for n in db.scalars(select(Artist.name).limit(50_000))}

    # Songs they like (for similar tracks): hearted and most played tracks, and recordings liked in Discover.
    favorite_ids = list(db.scalars(select(Favorite.entity_id).where(Favorite.user_id == user.id, Favorite.entity_type == "track")
                                   .order_by(Favorite.created_at.desc()).limit(5)))  # fmt: skip
    top_ids = [t for t, _ in sorted(profile.track_scores.items(), key=lambda kv: -kv[1])[:5]]
    for track_id in list(dict.fromkeys([*favorite_ids, *top_ids]))[:5]:
        track = db.get(Track, track_id)
        if track is not None and track.display_artists:
            out.favorite_songs.append((track.display_artists[0].name, track.title, "a song you like"))
    for liked_id in liked_recordings[:3]:
        rec = db.get(ExternalRecording, liked_id)
        if rec is not None and rec.artists:
            out.favorite_songs.insert(0, (rec.artists[0], rec.title, "which you liked in Discover"))

    # Periods: the ones they chose, and the decade they play most.
    for text in interests.get("periods") or []:
        period = parse_period(text) if isinstance(text, str) else None
        if period:
            out.periods.append(period)
            decade = period[0]
            if period[1] == decade + 9 and decade in DECADE_TAGS and all(d != decade for d, _ in out.eras):
                out.eras.append((decade, "interest"))  # a whole decade ("1980s")
    decades: dict[int, float] = defaultdict(float)
    for track_id, score in profile.track_scores.items():
        info = index.tracks.get(track_id)
        if info is not None and info.year:
            decades[info.year - info.year % 10] += score
    total = sum(decades.values())
    if total >= 3:
        decade, weight = max(decades.items(), key=lambda kv: kv[1])
        if weight / total >= 0.3 and decade in DECADE_TAGS and all(d != decade for d, _ in out.eras):
            out.eras.append((decade, "listening"))

    out.languages = list(dict.fromkeys(t for t in (language_tag(v) for v in interests.get("languages") or []
                                                   if isinstance(v, str)) if t))  # fmt: skip
    top_moods = [m for m, w in sorted(profile.mood_affinity.items(), key=lambda kv: -kv[1]) if w >= 0.5][:2]
    if top_moods:
        out.moods = list(db.scalars(select(Mood.name).where(Mood.id.in_(top_moods), Mood.kind == "mood")))
    return out


# --- generation ------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Found:
    track: ExternalTrack
    section: str
    reason: dict[str, str]
    score: float
    seed: str | None = None
    genres: list[str] = field(default_factory=list)
    via: str | None = None  # the source that suggested it, when another one supplied the track


def _tracks_for(
    artist: src.ExtArtist, source: src.Source, others: list[src.Source], limit: int
) -> list[ExternalTrack]:
    """The artist's top tracks from the source that named it, else from a source that has top tracks."""
    if type(source).top_tracks is not src.Source.top_tracks:
        return source.top_tracks(artist, limit=limit)
    for other in others:  # e.g. MusicBrainz names related artists but has no popularity data
        if other is not source and type(other).top_tracks is not src.Source.top_tracks:
            tracks = other.top_tracks(src.ExtArtist(name=artist.name, provider=other.id), limit=limit)
            if tracks:
                return tracks
    return []


def _collect(db: Session, user: User, t: Taste, sources: list[src.Source], cfg: Any) -> list[Found]:
    from sonara.services.collections import refresh as collection_refresh

    stored_for = collection_refresh.covered(db, t.followed)
    found: list[Found] = []
    for followed, track in collection_refresh.stored_new_releases(db, [f for f in t.followed if f.id in stored_for],
                                                                  days=cfg.new_release_days):  # fmt: skip
        reason = {
            "code": "followed_release",
            "text": f"A new release from {followed.name}, an artist you follow.",
        }
        found.append(Found(track, "new_releases", reason, 1.0))
    picked = t.pick(6)
    library_seeds = [s for s in t.pick(8, ("hearted", "played", "recent", "liked_tracks", "sounds_like"))
                     if fold(s.name) in t.library_artists][:3]  # fmt: skip
    for source in sources:
        for rank, seed in enumerate(picked[:4]):
            similar = [
                a for a in source.similar_artists(seed.name, limit=8) if fold(a.name) not in t.hidden_artists
            ]
            for n, artist in enumerate(similar[:5]):
                new_artist = fold(artist.name) not in t.library_artists
                weight = (1.0 - rank * 0.12) * (1.0 - n * 0.08) * (0.7 + 0.3 * min(1.0, seed.weight))
                for m, track in enumerate(_tracks_for(artist, source, sources, 2)):
                    via = source.id if track.provider != source.id else None
                    reason = {"code": "similar_artist" if artist.relation is None else "related_artist",
                              "text": f"{artist.relation or 'Similar to'} {seed.name}, {seed.because}."}  # fmt: skip
                    found.append(Found(track, "because", reason, weight - m * 0.1, seed=seed.name, via=via))
                    if new_artist:
                        found.append(Found(track, "new_for_you", reason, weight - m * 0.1, via=via))
                        if m == 0:
                            line = (f"Fans of {seed.name} also listen to {artist.name}." if artist.relation is None
                                    else f"{artist.relation} {seed.name}, per MusicBrainz.")  # fmt: skip
                            found.append(
                                Found(
                                    track,
                                    "artists_like",
                                    {"code": reason["code"], "text": line},
                                    weight,
                                    via=via,
                                )
                            )
                        if artist.fans is not None and artist.fans < cfg.hidden_gem_fans and m == 0:
                            found.append(Found(track, "hidden_gems", {"code": "hidden_gem",
                                                                     "text": f"{artist.name} is less known and close to {seed.name}."},
                                               weight, via=via))  # fmt: skip
        # Artists whose catalog Sonara Collections keeps fresh come from stored releases (above); the music service
        # is asked only about the others (Phase 35, trap T13).
        for followed in [f for f in t.followed if f.id not in stored_for][:10]:
            ext = src.ExtArtist(name=followed.name, provider=followed.provider or source.id,
                                external_id=followed.external_id if followed.provider == source.id else None)  # fmt: skip
            for track in source.new_releases(ext, days=cfg.new_release_days):
                reason = {
                    "code": "followed_release",
                    "text": f"A new release from {followed.name}, an artist you follow.",
                }
                found.append(Found(track, "new_releases", reason, 1.0))
        for seed in picked[:3]:
            ext = src.ExtArtist(name=seed.name, provider=source.id)
            for track in source.new_releases(ext, days=7):
                found.append(Found(track, "this_week", {"code": "new_release",
                                                        "text": f"Just released by {seed.name}, {seed.because}."}, 1.0))  # fmt: skip
        for seed in library_seeds:
            ext = src.ExtArtist(name=seed.name, provider=source.id)
            owned = _owned_albums(db, seed.name)
            for n, (album, track) in enumerate(source.albums(ext, limit=3, skip=owned)):
                title = str(album.get("title") or track.album or "")
                year = str(album.get("release_date") or "")[:4]
                when = f" ({year})" if year.isdigit() else ""
                text = f"From “{title}”{when} by {seed.name}, {seed.because}; it isn't in your library."
                found.append(
                    Found(track, "unheard_albums", {"code": "unheard_album", "text": text}, 0.9 - n * 0.05)
                )
        for genre, chosen in [(g, c) for g, c in t.genres if fold(g) not in t.hidden_genres][:2]:
            why = "a genre you said you like" if chosen else "a genre you like"
            for n, track in enumerate(source.genre_tracks(genre, limit=12)):
                found.append(Found(track, "trending_genres", {"code": "genre", "text": f"Popular in {genre}, {why}."},
                                   1.0 - n * 0.03, seed=genre, genres=[genre]))  # fmt: skip
        explore = [g for g in t.rare_genres if fold(g) not in t.hidden_genres]
        if explore:
            genre = explore[(utcnow().toordinal() + user.id.int) % len(explore)]  # a different genre each day
            for n, track in enumerate(source.genre_tracks(genre, limit=10)):
                found.append(Found(track, "explore_genre", {"code": "explore", "text": f"Popular in {genre}, which you rarely play."},
                                   0.8 - n * 0.03, seed=genre, genres=[genre]))  # fmt: skip
        for seed in picked[:3]:
            for n, track in enumerate(source.recommendations(f"artist:{seed.name}", limit=10)):
                found.append(Found(track, "new_for_you", {"code": "provider", "text": f"Recommended by {source.name} for fans of {seed.name}."},
                                   0.9 - n * 0.04))  # fmt: skip
        for by, title, why in t.favorite_songs[:4]:
            for n, track in enumerate(source.similar_tracks(by, title, limit=8)):
                found.append(Found(track, "similar_songs", {"code": "similar_track",
                                                            "text": f"Similar to “{title}” by {by}, {why}, on {source.name}."},
                                   0.95 - n * 0.05))  # fmt: skip
        for decade, origin in t.eras[:2]:
            label = f"{decade}s"
            why = "a period you chose" if origin == "interest" else "the decade you play most"
            for n, track in enumerate(source.tag_tracks(DECADE_TAGS[decade], limit=12)):
                found.append(Found(track, "favorite_era", {"code": "era",
                                                           "text": f"Popular {label} music on {source.name}; the {label} are {why}."},
                                   0.85 - n * 0.03, seed=label))  # fmt: skip
        for tag in t.languages[:3]:
            label = tag.title()
            for n, track in enumerate(source.tag_tracks(tag, limit=12)):
                found.append(Found(track, "languages", {"code": "language",
                                                        "text": f"Tagged “{tag}” on {source.name}, a language you chose."},
                                   0.85 - n * 0.03, seed=label))  # fmt: skip
        for mood in t.moods[:1]:
            for n, track in enumerate(source.tag_tracks(mood.lower(), limit=8)):
                found.append(Found(track, "new_for_you", {"code": "mood",
                                                          "text": f"Tagged “{mood.lower()}” on {source.name}, a mood you play often."},
                                   0.75 - n * 0.03))  # fmt: skip
    return found


def _owned_albums(db: Session, artist: str) -> set[str]:
    """Folded titles of the artist's albums in the library."""
    return {fold(title) for title in db.scalars(select(Album.title).join(Artist, Artist.id == Album.album_artist_id)
                                                .where(Artist.name_normalized == fold(artist)))}  # fmt: skip


def rank(item_score: float, row: ExternalRecording, t: Taste) -> float:
    """A candidate's score after feedback, skips and preferred periods."""
    artist = fold(row.artists[0]) if row.artists else ""
    rid = str(row.id)
    score = item_score
    score += 0.2 if artist in t.more else 0.0
    score -= 0.3 if artist in t.less else 0.0
    score += 0.3 if rid in t.more_recordings else 0.0
    score -= 0.5 if rid in t.less_recordings else 0.0
    score -= t.skipped_artists.get(artist, 0.0)
    if t.periods and t.in_period(row.release_year):
        score += 0.15
    return score


def hidden_by_genre(t: Taste, item: Found, row: ExternalRecording) -> bool:
    if not t.hidden_genres:
        return False
    tags = {fold(g) for g in [*item.genres, *(row.genres or [])]}
    return bool(tags & t.hidden_genres)


def generate(db: Session, user: User) -> dict[str, int]:
    """Build this person's external sections (replaces their previous suggestions; decisions are kept)."""
    from sonara.services.versions import prefs as version_prefs
    from sonara.services.versions.detect import parse

    cfg = config(db)
    prefs = preferences(db, user)
    if not cfg.enabled or not prefs.enabled:
        return {"disabled": 1}
    started = time.monotonic()
    sources = src.available(db, prefs.providers or None)
    t = taste(db, user)
    found = _collect(db, user, t, sources, cfg)
    versions = version_prefs.load(db, user)
    wishlisted = set(db.scalars(select(WishlistItem.recording_id).where(WishlistItem.user_id == user.id,
                                                                       WishlistItem.recording_id.is_not(None),
                                                                       WishlistItem.status != "dismissed")))  # fmt: skip
    db.execute(delete(DiscoveryCandidate).where(DiscoveryCandidate.user_id == user.id,
                                                DiscoveryCandidate.section.notin_(("original_recordings", "alternative_versions"))))  # fmt: skip
    best: dict[tuple[str, uuid.UUID, str | None], DiscoveryCandidate] = {}
    owned_cache: dict[uuid.UUID, uuid.UUID | None] = {}
    for item in found:
        track = item.track
        if not track.title or not track.artists:
            continue
        if fold(track.artists[0]) in t.hidden_artists or versions.excluded(parse(track.title).slugs):
            continue
        row = upsert_recording(db, track, item.genres)
        if str(row.id) in t.dismissed or hidden_by_genre(t, item, row):
            continue
        if row.id not in owned_cache:
            owned_cache[row.id] = match_local(db, row)
            row.local_track_id, row.matched_at = owned_cache[row.id], utcnow()
        if owned_cache[row.id] is not None and prefs.exclude_owned:
            continue
        score = rank(item.score, row, t)
        reasons = [item.reason]
        if t.periods and t.in_period(row.release_year):
            reasons.append(
                {"code": "period", "text": f"Released in {row.release_year}, in a period you chose."}
            )
        providers = list(dict.fromkeys(p for p in (item.via, track.provider) if p))
        key = (item.section, row.id, item.seed if item.section in SEEDED else None)
        current = best.get(key)
        if current is None:
            current = DiscoveryCandidate(user_id=user.id, recording_id=row.id, section=item.section, score=score,
                                         reasons=reasons, providers=providers, seed=item.seed,
                                         status="wishlisted" if row.id in wishlisted else "new")  # fmt: skip
            best[key] = current
        else:
            current.score = max(current.score, score) + 0.05  # several providers agree
            current.providers = list(dict.fromkeys([*current.providers, *providers]))
            for reason in reasons:
                if reason not in current.reasons:
                    current.reasons = [*current.reasons, reason][:3]
    mix = sorted(
        (
            c
            for c in best.values()
            if c.section in ("new_for_you", "hidden_gems", "this_week", "similar_songs")
        ),
        key=lambda c: -c.score,
    )
    seen_mix: set[uuid.UUID] = set()
    for c in mix:
        if len(seen_mix) >= 25 or c.recording_id in seen_mix:
            continue
        seen_mix.add(c.recording_id)
        best[("discovery_mix", c.recording_id, None)] = DiscoveryCandidate(
            user_id=user.id, recording_id=c.recording_id, section="discovery_mix", score=c.score, reasons=c.reasons,
            providers=c.providers, status=c.status)  # fmt: skip
    from sonara.services.insights.discovery import learning

    ignored = learning.ignored(db, user)  # empty unless they let what became of recommendations steer them
    per_section: dict[str, int] = defaultdict(int)
    offered: list[DiscoveryCandidate] = []
    for c in sorted(best.values(), key=lambda c: -c.score):
        limit = 30 if c.section != "because" else 12
        if c.section in ignored and not t.asked_for(c.section, c.seed):
            limit = learning.room(limit)
        bucket = c.section + ":" + (c.seed or "")
        if per_section[bucket] >= limit:
            continue
        per_section[bucket] += 1
        db.add(c)
        offered.append(c)
    db.flush()
    _remember(db, user, offered)
    from sonara.core.redis import get_redis

    try:
        get_redis().set(f"discovery:generated:{user.id}", utcnow().isoformat(), ex=30 * 86400)
    except Exception:
        logger.debug("could not remember the generation time", exc_info=True)
    logger.info("external discovery generated", extra={"user_id": str(user.id), "candidates": sum(per_section.values()),
                                                       "seconds": round(time.monotonic() - started, 1)})  # fmt: skip
    return {"candidates": sum(per_section.values()), "sources": len(sources),
            "errors": sum(len(s.errors) for s in sources)}  # fmt: skip


def _remember(db: Session, user: User, offered: list[DiscoveryCandidate]) -> None:
    """What was recommended, for Insights (Phase 43; never fails): by the section it is in and where it came from."""
    from sonara.services.insights.discovery import offers

    offers.record(db, user, "discover", [
        offers.Offer(f"x:{c.recording_id}", c.section, f"{c.section}:{c.seed}" if c.section in SEEDED and c.seed else c.section,
                     tuple(c.providers)) for c in offered if c.status == "new"
    ])  # fmt: skip


def config(db: Session) -> Any:
    from sonara.services.settings import DiscoverySettings, get_group

    return get_group(db, "discovery", DiscoverySettings)


def generated_at(user: User) -> str | None:
    from sonara.core.redis import get_redis

    try:
        value = get_redis().get(f"discovery:generated:{user.id}")
    except Exception:
        return None
    return value.decode() if isinstance(value, bytes) else value


def request(db: Session, user: User) -> bool:
    """Queue a refresh (at most one every ten minutes per person)."""
    from sonara.core.redis import get_redis
    from sonara.worker import dispatch

    try:
        if not get_redis().set(f"discovery:requested:{user.id}", "1", nx=True, ex=600):
            return False
    except Exception:
        logger.debug("rate limit unavailable", exc_info=True)
    dispatch.enqueue_after_commit(db, "discovery.generate", queue="default", user_id=str(user.id))
    return True


def sections(db: Session, user: User) -> list[dict[str, Any]]:
    """The stored sections, best first within each, with recordings, links and owned tracks."""
    rows = list(db.scalars(select(DiscoveryCandidate).where(DiscoveryCandidate.user_id == user.id,
                                                            DiscoveryCandidate.status != "dismissed",
                                                            DiscoveryCandidate.section.notin_(("original_recordings",)))
                           .order_by(DiscoveryCandidate.section, DiscoveryCandidate.score.desc())))  # fmt: skip
    groups: dict[tuple[str, str | None], list[DiscoveryCandidate]] = defaultdict(list)
    for row in rows:
        groups[(row.section, row.seed if row.section in SEEDED else None)].append(row)
    order = list(SECTIONS)
    out = []
    for (section, seed), items in sorted(
        groups.items(), key=lambda kv: (order.index(kv[0][0]) if kv[0][0] in order else 99, kv[0][1] or "")
    ):
        title, subtitle = SECTIONS.get(section, (section.replace("_", " ").title(), ""))
        out.append({"id": f"{section}:{seed}" if seed else section, "section": section, "seed": seed,
                    "title": title.format(seed=seed or ""), "subtitle": subtitle, "items": items})  # fmt: skip
    return out


def feedback(
    db: Session, user: User, *, subject: str, key: str, action: str, label: str | None = None
) -> None:
    from sqlalchemy.dialects.postgresql import insert

    if action not in FEEDBACK_ACTIONS:
        from sonara.core.errors import ValidationFailed

        raise ValidationFailed({"action": [f"one of {', '.join(FEEDBACK_ACTIONS)}"]})
    key = fold(key)[:300] if subject in ("artist", "genre") else key
    db.execute(insert(DiscoveryFeedback).values(user_id=user.id, subject=subject, subject_key=key, action=action,
                                                label=(label or None) and label[:300]).on_conflict_do_nothing())  # fmt: skip
    table = DiscoveryCandidate.__table__
    if subject == "recording" and action in DISMISSING:
        db.execute(table.update().where(  # type: ignore[attr-defined]
            DiscoveryCandidate.user_id == user.id, DiscoveryCandidate.recording_id == uuid.UUID(key)).values(status="dismissed"))  # fmt: skip
    if subject == "artist" and action in ("hide", "dislike"):
        ids = select(ExternalRecording.id).where(ExternalRecording.artist_key == search_key(key))
        db.execute(table.update().where(  # type: ignore[attr-defined]
            DiscoveryCandidate.user_id == user.id, DiscoveryCandidate.recording_id.in_(ids)).values(status="dismissed"))  # fmt: skip
    if subject == "genre" and action in ("hide", "dislike", "less"):
        # Everything known to be in the genre goes: genre sections about it and recordings tagged with it.
        rows = db.execute(select(DiscoveryCandidate.id, DiscoveryCandidate.seed, ExternalRecording.genres)
                          .join(ExternalRecording, ExternalRecording.id == DiscoveryCandidate.recording_id)
                          .where(DiscoveryCandidate.user_id == user.id, DiscoveryCandidate.status != "dismissed")).all()  # fmt: skip
        gone = [
            cid for cid, seed, genres in rows if fold(seed) == key or key in {fold(g) for g in genres or []}
        ]
        if gone:
            db.execute(table.update().where(DiscoveryCandidate.id.in_(gone)).values(status="dismissed"))  # type: ignore[attr-defined]
    db.flush()
    _taste_changed(db, user)


def _taste_changed(db: Session, user: User) -> None:
    from sonara.services.blend import taste

    taste.mark_stale(db, user.id)  # Phase 42: their taste profiles for Blends follow


def undo_feedback(db: Session, user: User, feedback_id: uuid.UUID) -> None:
    row = db.get(DiscoveryFeedback, feedback_id)
    if row is None or row.user_id != user.id:
        from sonara.core.errors import NotFound

        raise NotFound("Feedback not found.")
    db.delete(row)
    db.flush()
    _taste_changed(db, user)


def list_feedback(db: Session, user: User) -> list[DiscoveryFeedback]:
    return list(db.scalars(select(DiscoveryFeedback).where(DiscoveryFeedback.user_id == user.id)
                           .order_by(DiscoveryFeedback.created_at.desc()).limit(500)))  # fmt: skip


def run_due() -> int:
    """Scheduled: refresh people whose suggestions are older than the configured interval."""
    from sonara.db.session import session_scope

    made = 0
    with session_scope() as db:
        cfg = config(db)
        if not cfg.enabled:
            return 0
        recent = utcnow() - timedelta(days=21)
        from sonara.models import ListeningEvent

        users = list(db.scalars(select(User).where(User.is_active.is_(True), User.kind == "person",
                                                   User.id.in_(select(ListeningEvent.user_id).where(
                                                       ListeningEvent.started_at >= recent,
                                                       ListeningEvent.origin.is_(None))))))  # fmt: skip
        ids = [u.id for u in users]
    for user_id in ids:
        with session_scope() as db:
            user = db.get(User, user_id)
            if user is None:
                continue
            stamp = generated_at(user)
            if (
                stamp
                and utcnow().isoformat() < (_parse(stamp) + timedelta(hours=cfg.refresh_hours)).isoformat()
            ):
                continue
            try:
                generate(db, user)
                made += 1
            except Exception:
                logger.exception("external discovery failed", extra={"user_id": str(user_id)})
    return made


def _parse(value: str) -> Any:
    from datetime import datetime

    return datetime.fromisoformat(value)
