"""Reverse discovery (§48.11): other versions (covers, nightcore, remixes, music box arrangements…) of songs.

For the originals someone plays most (``run_for_user``, after their Discover refresh), or for one track on request
(:func:`find_versions`, the track page's "Find versions on services"), Sonara searches the enabled providers for
each version type they chose, in words that name it ("music box", "slowed reverb", "8 bit"…). A result counts only
when it is the same song (base title), says it is that kind of version (a title decoration), names the original
artist (as an artist, or in the title: "Song (Artist cover)", "Nightcore - Song [Artist]") and, for speed edits,
has a length that fits the speed change. A nightcore of another song with the same title is never offered.

Results are ranked by how sure the match is, how much the person plays the original, whether they play the version's
artist or genres, and what they told Discover (more, less, dismissed, hidden artists). Types they excluded in their
version preferences are never searched or offered.

They are suggestions. People who allow it (``reverse_acquire``, with permission to request downloads) get the best
ones acquired, within their daily and weekly limits for automatic acquisitions, the storage quota and their minimum
confidence, at most three a run. Recordings acquired this way, and anything Sonara acquired by itself, never seed
reverse discovery or start an original search, so one acquisition can't lead to hundreds.
"""

from __future__ import annotations

import logging
import re
import uuid
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from sonara.models import (
    Artist,
    DiscoveryCandidate,
    DiscoveryFeedback,
    ExternalRecording,
    Genre,
    Track,
    TrackArtist,
    TrackGenre,
    User,
    UserTrackStatistics,
    WishlistItem,
)
from sonara.providers.catalog.base import ExternalTrack
from sonara.services.external_discovery import engine, sources
from sonara.services.external_discovery.policy import Policy, automatic_tracks, policy, room
from sonara.services.library.text import fold
from sonara.services.versions import detect

logger = logging.getLogger(__name__)
PLAIN = {"original", "remastered", "explicit", "clean", "radio_edit"}
# Search words for version types; other types (from administrators and modules) are searched by their name.
KEYWORDS = {"nightcore": "nightcore", "daycore": "daycore", "sped_up": "sped up", "slowed": "slowed",
            "slowed_reverb": "slowed reverb", "cover": "cover", "remix": "remix", "mashup": "mashup",
            "acoustic": "acoustic", "instrumental": "instrumental", "karaoke": "karaoke", "live": "live",
            "orchestral": "orchestral", "piano": "piano", "vocal_arrangement": "a cappella", "music_box": "music box",
            "lofi": "lofi", "chiptune": "8 bit", "extended_mix": "extended mix", "radio_edit": "radio edit",
            "remastered": "remastered", "re_recorded": "re-recorded", "demo": "demo", "fan_edit": "fan edit",
            "translation": "english version", "medley": "medley", "8d_audio": "8d audio"}  # fmt: skip
UNSEARCHABLE = {"original", "other", "unknown", "clean", "explicit"}
DEFAULT_TYPES = ("cover", "nightcore", "remix", "acoustic", "live", "instrumental", "sped_up", "slowed")
MAX_TYPES = 8  # version types searched for one track on request
ACQUIRE_PER_RUN = 3


def keyword(slug: str, types: dict[str, Any]) -> str | None:
    if slug in UNSEARCHABLE:
        return None
    if slug in KEYWORDS:
        return KEYWORDS[slug]
    known = types.get(slug)
    return fold(known.name) if known is not None else None


def has_type(title: str, slug: str, word: str) -> bool:
    """Does the title say it is this kind of version (in a decoration, as version detection reads titles)?"""
    if slug in detect.NAMES:
        return slug in detect.parse(title).slugs
    parts, _ = detect.decorations(title)
    return any(re.search(rf"\b{re.escape(word)}\b", fold(p)) for p in parts)


def names_artist(ext: ExternalTrack, artist: str) -> str | None:
    """How a result names the original artist: ``artist`` (credited), ``title`` (in its title), else None."""
    wanted = fold(artist)
    if not wanted:
        return None
    if any(fold(a) == wanted or re.search(rf"\b{re.escape(wanted)}\b", fold(a)) for a in ext.artists):
        return "artist"
    if re.search(rf"\b{re.escape(wanted)}\b", fold(ext.title)):
        return "title"
    if any(h.role == "original_artist" and fold(h.name) == wanted for h in detect.parse(ext.title).credits):
        return "title"
    return None


@dataclass(slots=True)
class Seed:
    track: Track | None  # None for a composition seed (Sonara Watch): the song needn't be in the library
    title: str
    artist: str | None
    weight: float = 0.5  # how much the person plays the original, 0-1
    # Without a track (a composition target): what's known about the original, and how reasons name the song
    isrc: str | None = None
    duration_ms: int | None = None
    name: str | None = None

    @property
    def original_isrc(self) -> str | None:
        return self.track.isrc if self.track is not None else self.isrc

    @property
    def original_ms(self) -> int | None:
        return self.track.duration_ms if self.track is not None else self.duration_ms

    @property
    def song(self) -> str:
        return self.track.title if self.track is not None else (self.name or self.title)

    @property
    def key(self) -> str:
        return detect.title_key(self.title)


@dataclass(slots=True)
class Assessment:
    confidence: float
    slugs: set[str]
    reasons: list[dict[str, str]] = field(default_factory=list)


def assess(ext: ExternalTrack, seed: Seed, slug: str, word: str) -> Assessment | None:
    from sonara.services.external_discovery.originals import length_fits, same_song

    if not ext.artists or seed.artist is None or not same_song(ext.title, seed.key, seed.artist):
        return None
    if not has_type(ext.title, slug, word):
        return None
    how = names_artist(ext, seed.artist)
    if how is None:
        return None  # possibly another song with the same title
    if seed.original_isrc and ext.isrc and ext.isrc.upper() == seed.original_isrc.upper():
        return None
    slugs = (detect.parse(ext.title).slugs - PLAIN) or {slug}
    out = Assessment(0.8 if how == "artist" else 0.75, slugs)
    name = detect.NAMES.get(slug, word).lower()
    out.reasons.append({"code": "version", "text": f"A {name} version of “{seed.song}”"
                        + (f", crediting {seed.artist}." if how == "artist" else f", naming {seed.artist}.")})  # fmt: skip
    fits, ratio = length_fits(slugs, ext.duration_ms, seed.original_ms)
    if fits is False:
        return None
    if fits and slugs & (detect.FASTER_EDITS | detect.SLOWER_EDITS):
        out.confidence += 0.1
        out.reasons.append({"code": "length", "text": f"Its length fits the speed change ({ratio:.2f}x)."})
    out.confidence = min(out.confidence, 0.95)
    return out


# --- ranking ---------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class Taste:
    artist_plays: dict[str, int] = field(default_factory=dict)  # folded artist -> plays
    genres: set[str] = field(default_factory=set)  # folded genres they play most
    more: set[str] = field(default_factory=set)
    less: set[str] = field(default_factory=set)
    hidden: set[str] = field(default_factory=set)
    dismissed: set[str] = field(default_factory=set)  # external recording ids


def taste(db: Session, user: User) -> Taste:
    """What the person plays and told Discover, from local data only."""
    out = Taste()
    for fb in db.scalars(select(DiscoveryFeedback).where(DiscoveryFeedback.user_id == user.id)):
        if fb.subject == "recording" and fb.action in engine.DISMISSING:
            out.dismissed.add(fb.subject_key)
        elif fb.subject == "artist" and fb.action in ("hide", "dislike"):
            out.hidden.add(fb.subject_key)
        elif fb.subject == "artist" and fb.action in ("more", "like"):
            out.more.add(fb.subject_key)
        elif fb.subject == "artist" and fb.action == "less":
            out.less.add(fb.subject_key)
    plays = func.sum(UserTrackStatistics.play_count)
    for name, count in db.execute(
        select(Artist.name, plays).select_from(UserTrackStatistics)
        .join(TrackArtist, TrackArtist.track_id == UserTrackStatistics.track_id)
        .join(Artist, Artist.id == TrackArtist.artist_id)
        .where(UserTrackStatistics.user_id == user.id, UserTrackStatistics.play_count > 0)
        .group_by(Artist.name).order_by(plays.desc()).limit(100)
    ):  # fmt: skip
        out.artist_plays[fold(name)] = int(count or 0)
    out.genres = {fold(n) for n, _ in db.execute(
        select(Genre.name, plays).select_from(UserTrackStatistics)
        .join(TrackGenre, TrackGenre.track_id == UserTrackStatistics.track_id)
        .join(Genre, Genre.id == TrackGenre.genre_id)
        .where(UserTrackStatistics.user_id == user.id, UserTrackStatistics.play_count > 0)
        .group_by(Genre.name).order_by(plays.desc()).limit(20))}  # fmt: skip
    return out


def score(
    a: Assessment, rec: ExternalRecording, seed: Seed, slug_rank: int, t: Taste
) -> tuple[float, list[dict[str, str]]]:
    """Rank a version: the match, how much the original is played, the person's artists, genres and feedback."""
    artist = fold(rec.artists[0]) if rec.artists else ""
    reasons: list[dict[str, str]] = []
    value = 0.55 * a.confidence + 0.25 * seed.weight - 0.02 * slug_rank
    if artist and artist in t.artist_plays:
        value += 0.1
        reasons.append({"code": "artist_played", "text": f"You play {rec.artists[0]}."})
    if {fold(g) for g in rec.genres or []} & t.genres:
        value += 0.05
        reasons.append({"code": "genre", "text": "In a genre you play."})
    value += 0.1 if artist in t.more else 0.0
    value -= 0.3 if artist in t.less else 0.0
    return round(value, 4), reasons


# --- searching -------------------------------------------------------------------------------------------------


def _seed(db: Session, track: Track, weight: float = 0.5) -> Seed:
    """What to look for: the song itself, or for a version, its original."""
    from sonara.services.external_discovery import originals

    info = originals.original_info(db, track)
    if info["is_version"]:
        original = info["original"]
        artist = info["artist"] or (
            original.primary_artists[0].name if original is not None and original.primary_artists else None
        )
        return Seed(track, info["title"], artist, weight)
    return Seed(track, detect.parse(track.title).base_title or track.title,
                track.primary_artists[0].name if track.primary_artists else None, weight)  # fmt: skip


def _search(db: Session, user: User, seed: Seed, slugs: list[str], p: Policy, t: Taste,
            srcs: list[sources.Source], *, limit: int) -> list[DiscoveryCandidate]:  # fmt: skip
    from sonara.services.versions.service import types_map

    assert seed.track is not None  # a person's candidates are about one of their tracks
    types = types_map(db)
    found: dict[uuid.UUID, DiscoveryCandidate] = {}
    for rank, slug in enumerate(slugs):
        word = keyword(slug, types)
        if word is None or len(found) >= limit:
            continue
        for source in srcs:
            for ext in source.search(f"{seed.title} {word}", limit=8):
                if len(found) >= limit:
                    break
                a = assess(ext, seed, slug, word)
                if a is None or a.slugs & p.excluded:
                    continue
                rec = engine.upsert_recording(db, ext)
                current = found.get(rec.id)
                if current is not None:
                    if ext.provider not in current.providers:
                        current.providers = [*current.providers, ext.provider]
                        current.confidence = round(min(0.98, (current.confidence or 0) + 0.04), 3)
                    continue
                if str(rec.id) in t.dismissed or (rec.artists and fold(rec.artists[0]) in t.hidden):
                    continue
                if engine.match_local(db, rec) is not None:
                    continue  # in the library already
                value, why = score(a, rec, seed, rank, t)
                found[rec.id] = DiscoveryCandidate(user_id=user.id, recording_id=rec.id, section="alternative_versions",
                                                   related_track_id=seed.track.id, score=value,
                                                   confidence=round(a.confidence, 3), providers=[ext.provider],
                                                   seed=slug[:300], reasons=[*a.reasons, *why][:4])  # fmt: skip
    wishlisted = set(db.scalars(select(WishlistItem.recording_id).where(
        WishlistItem.user_id == user.id, WishlistItem.recording_id.in_(list(found)), WishlistItem.status != "dismissed"))) if found else set()  # fmt: skip
    for row in found.values():
        row.status = "wishlisted" if row.recording_id in wishlisted else "new"
        db.add(row)
    db.flush()
    return sorted(found.values(), key=lambda c: -c.score)


# --- shared searches (Sonara Watch, Phase 37) ------------------------------------------------------------------------
# A composition target (services/watch/compositions.py) watches one song for its versions whatever the library holds.
# The search runs once per composition however many people watch it: no person's preferences, feedback or Discover
# candidates are involved here; each person's filters (types, confidence, limits) apply when Watch records matches.

SEARCH_CACHE_S = (
    86_400  # a provider's answer to one query is reused for a day (shared by every composition target)
)
_CACHE_KEY = "watch:versions:{provider}:{query}"


@dataclass(slots=True)
class Version:
    """A version found for a seed, before anyone's preferences: the recording, how sure the match is, the version type
    searched for (``slug``, its position in the search order ``rank``), the providers that listed it, and the owned
    track that *is* this version (the same version, never its original: related versions aren't duplicates)."""

    recording: ExternalRecording
    assessment: Assessment
    slug: str
    rank: int
    providers: list[str] = field(default_factory=list)
    owned_track_id: uuid.UUID | None = None


def _cached_search(
    source: sources.Source, query: str, spend: Callable[[str], bool] | None
) -> list[ExternalTrack] | None:
    """A provider's results for ``query`` (cached for :data:`SEARCH_CACHE_S`); None when ``spend`` refused the request."""
    import hashlib
    import json

    from sonara.core.redis import get_redis

    assert source.provider is not None
    provider = source.provider.id
    key = _CACHE_KEY.format(provider=provider, query=hashlib.sha256(fold(query).encode()).hexdigest()[:32])
    try:
        hit = get_redis().get(key)
    except Exception:
        hit = None
    if hit:
        try:
            return [ExternalTrack(**t) for t in json.loads(hit)]
        except (TypeError, ValueError):
            pass
    if spend is not None and not spend(provider):
        return None
    found = source.search(query, limit=8)
    try:
        get_redis().setex(key, SEARCH_CACHE_S, json.dumps([t.to_json() for t in found]))
    except Exception:
        logger.debug("version search cache unavailable", exc_info=True)
    return found


def owned_version(db: Session, rec: ExternalRecording, slugs: set[str]) -> uuid.UUID | None:
    """The library track that is this version: a match that is itself a version of one of ``slugs``. A match with
    the original (a plain title) is not this recording, so the version is never treated as a duplicate of it."""
    track_id = engine.match_local(db, rec)
    if track_id is None:
        return None
    track = db.get(Track, track_id)
    if track is None:
        return None
    return track_id if detect.parse(track.title).slugs & slugs else None


def search_versions(db: Session, seed: Seed, wanted: list[tuple[str, str]], srcs: list[sources.Source], *,
                    limit: int, spend: Callable[[str], bool] | None = None) -> tuple[list[Version], bool]:  # fmt: skip
    """Search ``srcs`` for versions of the seed's song, one query per version type in ``wanted`` (``(slug, search
    word)`` pairs) and provider, validated like every reverse discovery result (:func:`assess`: the same song, says
    it is that kind of version, names the original artist, a length that fits a speed change). Shared: no person's
    preferences apply. ``spend(provider)`` is asked before each request that isn't cached (False: stop there).
    Returns the versions, best first, and whether the search was cut short by ``spend``."""
    found: dict[uuid.UUID, Version] = {}
    short = False
    for rank, (slug, word) in enumerate(wanted):
        if len(found) >= limit or short:
            break
        for source in srcs:
            if source.provider is None:
                continue
            results = _cached_search(source, f"{seed.title} {word}", spend)
            if results is None:
                short = True
                break
            for ext in results:
                if len(found) >= limit:
                    break
                a = assess(ext, seed, slug, word)
                if a is None:
                    continue
                rec = engine.upsert_recording(db, ext)
                current = found.get(rec.id)
                if current is not None:
                    if ext.provider not in current.providers:
                        current.providers.append(ext.provider)
                        current.assessment.confidence = round(
                            min(0.98, current.assessment.confidence + 0.04), 3
                        )
                    continue
                found[rec.id] = Version(rec, a, slug, rank, [ext.provider], owned_version(db, rec, a.slugs))
    db.flush()
    return sorted(found.values(), key=lambda v: (-v.assessment.confidence, v.rank)), short


def _previous(db: Session, user: User, track_ids: Iterable[uuid.UUID]) -> set[uuid.UUID]:
    ids = list(track_ids)
    return set(db.scalars(select(DiscoveryCandidate.recording_id).where(
        DiscoveryCandidate.user_id == user.id, DiscoveryCandidate.section == "alternative_versions",
        DiscoveryCandidate.related_track_id.in_(ids)))) if ids else set()  # fmt: skip


def _clear(db: Session, user: User, track_ids: Iterable[uuid.UUID]) -> None:
    ids = list(track_ids)
    if ids:
        db.execute(delete(DiscoveryCandidate).where(DiscoveryCandidate.user_id == user.id,
                                                    DiscoveryCandidate.section == "alternative_versions",
                                                    DiscoveryCandidate.related_track_id.in_(ids)))  # fmt: skip


def _announce(db: Session, user: User, rows: list[DiscoveryCandidate], before: set[uuid.UUID]) -> None:
    """``track.alternative_version_discovered`` for versions found for the first time."""
    from sonara.models import ExternalRecordingIdentifier
    from sonara.services import hooks

    for row in rows:
        if row.recording_id in before:
            continue
        rec = db.get(ExternalRecording, row.recording_id)
        if rec is None:
            continue
        ident = db.scalar(select(ExternalRecordingIdentifier).where(ExternalRecordingIdentifier.recording_id == rec.id,
                                                                    ExternalRecordingIdentifier.provider == row.providers[0]).limit(1))  # fmt: skip
        hooks.emit(db, "track.alternative_version_discovered", {
            "track_id": str(row.related_track_id), "confidence": row.confidence,
            "version_types": sorted(detect.parse(rec.title).slugs - PLAIN) or ([row.seed] if row.seed else []),
            "candidate": {"title": rec.title, "artist": rec.artists[0] if rec.artists else None,
                          "provider": row.providers[0] if row.providers else None,
                          "external_id": ident.external_id if ident else None, "recording_id": str(rec.id)},
        }, user_id=user.id)  # fmt: skip


def wanted_types(p: Policy, types: list[str] | None, db: Session) -> list[str]:
    from sonara.services.versions.service import types_map

    known = types_map(db)
    chosen = [s for s in dict.fromkeys(types or p.reverse_types or DEFAULT_TYPES) if s in known]
    return [s for s in chosen if s not in p.excluded and keyword(s, known) is not None]


def find_versions(db: Session, track: Track, *, user: User, limit: int = 20,
                  types: list[str] | None = None) -> list[DiscoveryCandidate]:  # fmt: skip
    """Search the enabled services now for other versions of one track's song, for this person (their reverse
    discovery types, else common ones; never types they excluded). Replaces their earlier list for the track.
    Returns the candidates, best first (empty when the original artist isn't known: nothing could be checked)."""
    p = policy(db, user)
    slugs = wanted_types(p, types, db)[:MAX_TYPES]
    seed = _seed(db, track)
    before = _previous(db, user, [track.id])
    _clear(db, user, [track.id])
    if seed.artist is None or not slugs:
        db.flush()
        return []
    rows = _search(db, user, seed, slugs, p, taste(db, user), [s for s in sources.available(db) if s.provider is not None],
                   limit=max(1, min(limit, 50)))  # fmt: skip
    _announce(db, user, rows, before)
    return rows


def run_for_user(db: Session, user: User, *, originals: int = 15) -> int:
    """Suggest versions of the originals someone plays most, in the version types they chose (and acquire the best
    when they allow it). Returns how many were suggested."""
    from sonara.services.versions.service import active_types

    p = policy(db, user)
    if not p.reverse_enabled or not p.reverse_types:
        return 0
    slugs = wanted_types(p, p.reverse_types, db)
    if not slugs:
        return 0
    loved = list(db.execute(select(UserTrackStatistics.track_id, UserTrackStatistics.play_count)
                            .where(UserTrackStatistics.user_id == user.id, UserTrackStatistics.play_count > 0)
                            .order_by(UserTrackStatistics.play_count.desc()).limit(originals * 3)))  # fmt: skip
    skip = automatic_tracks(db)  # nothing Sonara acquired by itself seeds reverse discovery
    kinds = active_types(db, [t for t, _ in loved])
    picked = [(t, n) for t, n in loved if t not in skip and not (set(kinds.get(t, [])) - PLAIN)][:originals]
    if not picked:
        return 0
    top = max(n for _, n in picked) or 1
    before = _previous(db, user, [t for t, _ in picked])
    _clear(db, user, [t for t, _ in picked])
    t = taste(db, user)
    srcs = [s for s in sources.available(db) if s.provider is not None]
    made: list[DiscoveryCandidate] = []
    for track_id, plays in picked:
        track = db.get(Track, track_id)
        if track is None:
            continue
        seed = _seed(db, track, weight=plays / top)
        if seed.artist is None:
            continue
        made += _search(db, user, seed, slugs, p, t, srcs, limit=p.reverse_max_per_composition)
    _announce(db, user, made, before)
    if p.reverse_acquire and p.can_acquire:
        _acquire(db, user, p, [r for r in made if r.recording_id not in before])
    return len(made)


def _acquire(db: Session, user: User, p: Policy, rows: list[DiscoveryCandidate]) -> int:
    """Acquire the best new versions, within the limits; each becomes a wishlist entry of origin ``reverse``."""
    from sonara.services.external_discovery import quota, wishlist

    budget = min(ACQUIRE_PER_RUN, room(db, user, p))
    done = tries = 0
    for row in sorted(rows, key=lambda r: -r.score):
        if done >= budget or tries >= 2 * ACQUIRE_PER_RUN:
            break
        if (row.confidence or 0) < p.min_confidence or row.status != "new":
            continue
        if quota.problem(db):
            break
        if db.scalar(
            select(WishlistItem.id).where(
                WishlistItem.user_id == user.id, WishlistItem.recording_id == row.recording_id
            )
        ):
            continue
        item = wishlist.add(
            db, user, recording_id=row.recording_id, origin="reverse", related_track_id=row.related_track_id
        )
        if item.status == "added":
            continue
        tries += 1
        try:
            wishlist.acquire(db, user, item, automatic=True)
            done += 1
        except Exception as exc:
            item.message = str(exc)[:500]
    return done
