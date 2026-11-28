"""Hybrid Discover: new music from outside the library, for one person.

The pipeline:
1. Read the listener's taste from local data only: their most played and liked artists, preferred genres,
   recently discovered artists, followed artists, and the interests they set.
2. Ask the enabled sources (Deezer, Last.fm with a key, modules) for similar artists, top tracks, recent
   releases, genre charts and recommendations — a bounded number of calls per source.
3. Normalize what comes back into external recordings, merged across providers (ISRC, else title and artist).
4. Match each against the library; owned music is left out when the listener asks for new music only.
5. Drop what the listener dismissed, hid (artists, genres) or excluded by version preferences.
6. Rank and group into sections, each item with its real reasons and the providers it came from.

Nothing here trains models on third-party data, and feedback stays in Sonara.
"""

from __future__ import annotations

import logging
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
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
from sonara.services.external_discovery import sources as src
from sonara.services.library.text import fold, search_key

logger = logging.getLogger(__name__)

SECTIONS: dict[str, tuple[str, str]] = {
    "new_for_you": ("New Music for You", "Tracks you don't have, picked from what you play."),
    "artists_like": ("Artists You Might Like", "Similar to the artists you play most."),
    "because": ("Because You Listen To {seed}", "Artists alike."),
    "new_releases": ("New Releases From Artists You Follow", "Released in the last 30 days."),
    "this_week": ("New Music This Week", "Released in the last 7 days by artists you follow or like."),
    "similar_songs": ("Similar to Your Favorite Songs", "Recommended for songs you like."),
    "unheard_albums": ("Albums You Haven't Heard", "By artists you like, not in your library."),
    "explore_genre": ("Explore a New Genre: {seed}", "Popular in a genre you rarely play."),
    "hidden_gems": ("Hidden Gems", "Less-known artists close to your taste."),
    "trending_genres": ("Trending in {seed}", "Popular now in a genre you like."),
    "discovery_mix": ("Your Discovery Mix", "A bit of everything above."),
    "original_recordings": ("Original Recordings", "Originals of covers and edits in your library."),
    "alternative_versions": ("Other Versions", "Covers, remixes and edits of songs you love."),
}
FEEDBACK_ACTIONS = ("like", "dislike", "heard", "own", "not_interested", "hide", "more", "less")


def preferences(db: Session, user: User | uuid.UUID) -> UserDiscoveryPreferences:
    user_id = user if isinstance(user, uuid.UUID) else user.id
    row = db.get(UserDiscoveryPreferences, user_id)
    return row if row is not None else UserDiscoveryPreferences(user_id=user_id, enabled=True, interests={}, providers=[],
                                                               exclude_owned=True, auto_acquire=False,
                                                               original_mode="suggest", original_overrides={},
                                                               reverse_enabled=False, reverse_types=[],
                                                               reverse_max_per_composition=3, auto_per_day=5,
                                                               min_confidence=0.8)  # fmt: skip


# --- external recordings ---------------------------------------------------------------------------------------


def _keys(title: str, artists: list[str]) -> tuple[str, str]:
    from sonara.services.versions.detect import title_key

    return title_key(title) or search_key(title)[:500], search_key(artists[0] if artists else "")[:300]


def upsert_recording(db: Session, track: ExternalTrack, genres: list[str] | None = None) -> ExternalRecording:
    """One row per real-world recording; the provider id is remembered and merged with others."""
    known = db.get(ExternalRecordingIdentifier, (track.provider, track.id[:200]))
    if known is not None:
        row = db.get(ExternalRecording, known.recording_id)
        assert row is not None
    else:
        title_key, artist_key = _keys(track.title, track.artists)
        row = None
        if track.isrc:
            row = db.scalar(
                select(ExternalRecording).where(ExternalRecording.isrc == track.isrc.upper()).limit(1)
            )
        if row is None and title_key and artist_key:
            row = db.scalar(select(ExternalRecording).where(ExternalRecording.title_key == title_key,
                                                            ExternalRecording.artist_key == artist_key).limit(1))  # fmt: skip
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
    """The library track that is this recording, if any (ISRC first, then the matching engine)."""
    from sonara.services import matching

    if row.isrc:
        found = db.scalar(select(Track.id).where(Track.isrc == row.isrc, Track.available.is_(True)).limit(1))
        if found is not None:
            return found
    result = matching.match(db, matching.TrackRef(title=row.title, artists=tuple(row.artists), album=row.album,
                                                  duration_ms=row.duration_ms, isrc=row.isrc), matching.Thresholds())  # fmt: skip
    return result.best[0] if result.decision == "auto" and result.best is not None else None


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
            out[ident.recording_id].append({"provider": ident.provider, "name": provider.name if provider else ident.provider.title(),
                                            "url": ident.url or ""})  # fmt: skip
    return dict(out)


# --- taste -----------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Taste:
    artists: list[tuple[str, float]] = field(default_factory=list)  # (name, weight), most liked first
    genres: list[str] = field(default_factory=list)
    rare_genres: list[str] = field(default_factory=list)
    followed: list[FollowedArtist] = field(default_factory=list)
    hidden_artists: set[str] = field(default_factory=set)
    hidden_genres: set[str] = field(default_factory=set)
    more: set[str] = field(default_factory=set)
    less: set[str] = field(default_factory=set)
    dismissed: set[str] = field(default_factory=set)  # external recording ids
    library_artists: set[str] = field(default_factory=set)


def taste(db: Session, user: User) -> Taste:
    from sonara.models import RecommendationHide
    from sonara.services.discovery import library_index
    from sonara.services.discovery import profile as profiles

    prefs = preferences(db, user)
    index = library_index.load(db)
    profile = profiles.build(db, user, index)
    out = Taste()
    ranked = sorted(profile.artist_affinity.items(), key=lambda kv: -kv[1])[:15]
    names: dict[uuid.UUID, str] = {}
    if ranked:
        names = {
            r[0]: r[1]
            for r in db.execute(select(Artist.id, Artist.name).where(Artist.id.in_([a for a, _ in ranked])))
        }
    out.artists = [(names[a], w) for a, w in ranked if a in names]
    for name in (prefs.interests or {}).get("artists") or []:
        if isinstance(name, str) and name.strip():
            out.artists.insert(0, (name.strip()[:300], 1.0))
    genres = sorted(profile.genre_affinity.items(), key=lambda kv: -kv[1])
    genre_rows = list(db.execute(select(Genre.id, Genre.name, Genre.is_system)))
    genre_names = {g: n for g, n, _ in genre_rows}
    out.genres = [genre_names[g] for g, _ in genres[:6] if g in genre_names]
    out.genres = [
        *[g for g in (prefs.interests or {}).get("genres") or [] if isinstance(g, str)],
        *out.genres,
    ]
    liked = {g for g, _ in genres[:12]}
    out.rare_genres = [n for g, n, system in genre_rows if g not in liked and system][:40]
    out.followed = list(db.scalars(select(FollowedArtist).where(FollowedArtist.user_id == user.id)))
    for fb in db.scalars(select(DiscoveryFeedback).where(DiscoveryFeedback.user_id == user.id)):
        if fb.subject == "artist" and fb.action in ("hide", "dislike"):
            out.hidden_artists.add(fb.subject_key)
        elif fb.subject == "genre" and fb.action in ("hide", "dislike", "less"):
            out.hidden_genres.add(fb.subject_key)
        elif fb.subject == "artist" and fb.action == "more":
            out.more.add(fb.subject_key)
        elif fb.subject == "artist" and fb.action == "less":
            out.less.add(fb.subject_key)
        elif fb.subject == "recording" and fb.action in ("dislike", "heard", "own", "not_interested"):
            out.dismissed.add(fb.subject_key)
    hidden_ids = list(db.scalars(select(RecommendationHide.entity_id).where(RecommendationHide.user_id == user.id,
                                                                            RecommendationHide.entity_type == "artist")))  # fmt: skip
    if hidden_ids:
        out.hidden_artists |= {
            fold(n) for n in db.scalars(select(Artist.name).where(Artist.id.in_(hidden_ids)))
        }
    out.library_artists = {fold(n) for n in db.scalars(select(Artist.name).limit(50_000))}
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


def _collect(db: Session, user: User, t: Taste, sources: list[src.Source], cfg: Any) -> list[Found]:
    found: list[Found] = []
    seeds = [name for name, _ in t.artists[:6]]
    for source in sources:
        for rank, seed in enumerate(seeds[:4]):
            similar = [
                a for a in source.similar_artists(seed, limit=8) if fold(a.name) not in t.hidden_artists
            ]
            for n, artist in enumerate(similar[:5]):
                new_artist = fold(artist.name) not in t.library_artists
                weight = (1.0 - rank * 0.12) * (1.0 - n * 0.08)
                for m, track in enumerate(source.top_tracks(artist, limit=2)):
                    reason = {
                        "code": "similar_artist",
                        "text": f"Similar to {seed}, an artist you play often.",
                    }
                    found.append(Found(track, "because", reason, weight - m * 0.1, seed=seed))
                    if new_artist:
                        found.append(Found(track, "new_for_you", reason, weight - m * 0.1))
                        if m == 0:
                            found.append(Found(track, "artists_like", {"code": "similar_artist",
                                                                      "text": f"Fans of {seed} also listen to {artist.name}."},
                                               weight))  # fmt: skip
                        if artist.fans is not None and artist.fans < cfg.hidden_gem_fans and m == 0:
                            found.append(Found(track, "hidden_gems", {"code": "hidden_gem",
                                                                     "text": f"{artist.name} is less known and close to {seed}."},
                                               weight))  # fmt: skip
        for followed in t.followed[:10]:
            ext = src.ExtArtist(name=followed.name, provider=followed.provider or source.id,
                                external_id=followed.external_id if followed.provider == source.id else None)  # fmt: skip
            for track in source.new_releases(ext, days=cfg.new_release_days):
                reason = {
                    "code": "followed_release",
                    "text": f"A new release from {followed.name}, an artist you follow.",
                }
                found.append(Found(track, "new_releases", reason, 1.0))
        for name, _ in t.artists[:3]:
            ext = src.ExtArtist(name=name, provider=source.id)
            for track in source.new_releases(ext, days=7):
                found.append(Found(track, "this_week", {"code": "new_release",
                                                        "text": f"Just released by {name}, an artist you play often."}, 1.0))  # fmt: skip
        for genre in [g for g in t.genres if fold(g) not in t.hidden_genres][:2]:
            for n, track in enumerate(source.genre_tracks(genre, limit=12)):
                found.append(Found(track, "trending_genres", {"code": "genre", "text": f"Popular in {genre}, a genre you like."},
                                   1.0 - n * 0.03, seed=genre, genres=[genre]))  # fmt: skip
        explore = [g for g in t.rare_genres if fold(g) not in t.hidden_genres]
        if explore:
            genre = explore[(utcnow().toordinal() + user.id.int) % len(explore)]  # a different genre each day
            for n, track in enumerate(source.genre_tracks(genre, limit=10)):
                found.append(Found(track, "explore_genre", {"code": "explore", "text": f"Popular in {genre}, which you rarely play."},
                                   0.8 - n * 0.03, seed=genre, genres=[genre]))  # fmt: skip
        for seed in seeds[:3]:
            for n, track in enumerate(source.recommendations(f"artist:{seed}", limit=10)):
                found.append(Found(track, "new_for_you", {"code": "provider", "text": f"Recommended by {source.name} for fans of {seed}."},
                                   0.9 - n * 0.04))  # fmt: skip
    return found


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
                                                                       WishlistItem.recording_id.is_not(None))))  # fmt: skip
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
        if str(row.id) in t.dismissed:
            continue
        if row.id not in owned_cache:
            owned_cache[row.id] = match_local(db, row)
            row.local_track_id, row.matched_at = owned_cache[row.id], utcnow()
        if owned_cache[row.id] is not None and prefs.exclude_owned:
            continue
        score = (
            item.score
            + (0.2 if fold(track.artists[0]) in t.more else 0)
            - (0.3 if fold(track.artists[0]) in t.less else 0)
        )
        key = (
            item.section,
            row.id,
            item.seed if item.section in ("because", "explore_genre", "trending_genres") else None,
        )
        current = best.get(key)
        if current is None:
            current = DiscoveryCandidate(user_id=user.id, recording_id=row.id, section=item.section, score=score,
                                         reasons=[item.reason], providers=[track.provider], seed=item.seed,
                                         status="wishlisted" if row.id in wishlisted else "new")  # fmt: skip
            best[key] = current
        else:
            current.score = max(current.score, score) + 0.05  # several providers agree
            if track.provider not in current.providers:
                current.providers = [*current.providers, track.provider]
            if item.reason not in current.reasons:
                current.reasons = [*current.reasons, item.reason][:3]
    mix = sorted(
        (c for c in best.values() if c.section in ("new_for_you", "hidden_gems", "this_week")),
        key=lambda c: -c.score,
    )[:25]
    for c in mix:
        best[("discovery_mix", c.recording_id, None)] = DiscoveryCandidate(
            user_id=user.id, recording_id=c.recording_id, section="discovery_mix", score=c.score, reasons=c.reasons,
            providers=c.providers, status=c.status)  # fmt: skip
    per_section: dict[str, int] = defaultdict(int)
    for c in sorted(best.values(), key=lambda c: -c.score):
        limit = 30 if c.section != "because" else 12
        bucket = c.section + ":" + (c.seed or "")
        if per_section[bucket] >= limit:
            continue
        per_section[bucket] += 1
        db.add(c)
    db.flush()
    from sonara.core.redis import get_redis

    try:
        get_redis().set(f"discovery:generated:{user.id}", utcnow().isoformat(), ex=30 * 86400)
    except Exception:
        logger.debug("could not remember the generation time", exc_info=True)
    logger.info("external discovery generated", extra={"user_id": str(user.id), "candidates": sum(per_section.values()),
                                                       "seconds": round(time.monotonic() - started, 1)})  # fmt: skip
    return {"candidates": sum(per_section.values()), "sources": len(sources),
            "errors": sum(len(s.errors) for s in sources)}  # fmt: skip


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
        groups[
            (
                row.section,
                row.seed if row.section in ("because", "explore_genre", "trending_genres") else None,
            )
        ].append(row)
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
    if subject == "recording" and action in ("dislike", "heard", "own", "not_interested"):
        db.execute(DiscoveryCandidate.__table__.update().where(  # type: ignore[attr-defined]
            DiscoveryCandidate.user_id == user.id, DiscoveryCandidate.recording_id == uuid.UUID(key)).values(status="dismissed"))  # fmt: skip
    if subject == "artist" and action in ("hide", "dislike"):
        ids = select(ExternalRecording.id).where(ExternalRecording.artist_key == search_key(key))
        db.execute(DiscoveryCandidate.__table__.update().where(  # type: ignore[attr-defined]
            DiscoveryCandidate.user_id == user.id, DiscoveryCandidate.recording_id.in_(ids)).values(status="dismissed"))  # fmt: skip
    db.flush()


def undo_feedback(db: Session, user: User, feedback_id: uuid.UUID) -> None:
    row = db.get(DiscoveryFeedback, feedback_id)
    if row is None or row.user_id != user.id:
        from sonara.core.errors import NotFound

        raise NotFound("Feedback not found.")
    db.delete(row)
    db.flush()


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
                                                   User.id.in_(select(ListeningEvent.user_id).where(ListeningEvent.started_at >= recent)))))  # fmt: skip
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
