"""WD: relevance with reasons (§53.27). A scorer over the factors in ``preferences.RELEVANCE_FACTORS`` with the
person's ``relevance_weights`` over :data:`DEFAULT_WEIGHTS` (the ``CollectionPriorityWeights`` shape). There is no
popularity input: explicitly monitored artists never lose to popularity. With ``preferences.watch.personalization``
off, listening-based factors (``LISTENING_FACTORS``) are ignored and no reason cites listening. Reasons are shown only
to their owner (WX37).

**The rule.** An item about something the person chose explicitly (an artist they follow or monitor, a release they
monitor, one of their monitoring targets) always ranks above a speculative one: its score is ``1 +`` the weighted
factors, a speculative item's at most ``0.99`` (the weighted factors are a weighted mean, 0-1). Setting
``monitoring_priority`` to 0 turns that rule off with the factor. Within each tier the weighted mean decides; ties go
to the newer item (the Inbox sorts on).

Each factor is a value 0-1 read in a few set-based queries for the whole batch (never per item): the person's plays
of the artist (``artist_affinity``) and their counted plays of it in the last 30 days (``listening_frequency``);
their liked artists and tracks (``favourites``); their most played genres against the item's (``genres``); their
preferred recording versions against the item's version (``version_preferences``); how recent it is (``recency``,
halving every 14 days); explicit monitoring (``monitoring_priority``); the match confidence a source gave
(``match_confidence``); whether a collection needs it (``collection_requirements``); the provider it came from
(``source_reliability``); a lossless or high-bitrate source (``audio_quality``); whether storage has room for it
(``storage_availability``). Sources pass what they know in ``InboxItem.details`` (``confidence``, ``provider``,
``genres``, ``version_type``, ``lossless``, ``bitrate_kbps``, ``artist_name``); what an item doesn't say counts as
neutral or zero, never as a guess.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import (
    Artist,
    Collection,
    Favorite,
    FollowedArtist,
    Genre,
    ListeningEvent,
    MonitoringTarget,
    ReleaseGroup,
    TrackArtist,
    TrackGenre,
    User,
    UserTrackStatistics,
)
from sonara.services import imported_history
from sonara.services.library.text import fold
from sonara.services.watch import clock, preferences
from sonara.services.watch.types import InboxItem, InboxReason

DEFAULT_WEIGHTS: dict[str, float] = {
    "artist_affinity": 1.0, "listening_frequency": 1.0, "favourites": 1.0, "genres": 0.5,
    "version_preferences": 0.5, "recency": 1.0, "monitoring_priority": 2.0, "match_confidence": 1.0,
    "collection_requirements": 1.0, "source_reliability": 0.5, "audio_quality": 0.5, "storage_availability": 0.25,
}  # fmt: skip
EXPLICIT_TIER = 1.0
SPECULATIVE_CAP = 0.99
RECENT_HALF_LIFE_DAYS = 14
FREQUENCY_DAYS = 30
TOP_GENRES = 10
MAX_REASONS = 5
# Reason codes that cite listening (plays, likes, preferred versions): never shown with personalization off
LISTENING_REASONS = frozenset({"listens_often", "plays_recently", "likes_artist", "likes_track", "favourite_genre",
                               "prefers_version", "related_artist", "played", "liked_here", "hearted", "recent_artist",
                               "liked_tracks", "sounds_like", "similar_artist", "similar_track", "mood", "era"})  # fmt: skip
# How much a provider's word counts (catalog first; unknown in the middle)
RELIABILITY: dict[str, float] = {
    "musicbrainz": 1.0, "official": 0.95, "label": 0.9, "discogs": 0.85, "deezer": 0.8, "tidal": 0.8, "apple": 0.8,
    "spotify": 0.8, "qobuz": 0.8, "bandcamp": 0.8, "lastfm": 0.6, "youtube": 0.5, "feed": 0.5, "module": 0.5,
}  # fmt: skip
CONFIDENCE_WORDS = {"official": 1.0, "high": 1.0, "exact": 1.0, "catalog": 0.8, "medium": 0.6, "unconfirmed": 0.4,
                    "low": 0.3, "conflicting": 0.2}  # fmt: skip
GIB = 1024**3


def weights(db: Session, user: User) -> dict[str, float]:
    """The person's effective weights (listening factors 0 while personalization is off)."""
    prefs = preferences.get(db, user)
    out = dict(DEFAULT_WEIGHTS)
    out.update({k: float(v) for k, v in prefs.relevance_weights.items() if k in out})
    if not prefs.personalization:
        for factor in preferences.LISTENING_FACTORS:
            out[factor] = 0.0
    return out


def strip_listening(reasons: list[InboxReason]) -> list[InboxReason]:
    """``reasons`` without the ones that cite listening (personalization off)."""
    return [r for r in reasons if r.code not in LISTENING_REASONS]


@dataclass(slots=True)
class _Context:
    """What one batch needs, read set-based."""

    personal: bool
    followed: dict[uuid.UUID, str] = field(default_factory=dict)  # artist id -> name
    monitored: dict[uuid.UUID, str] = field(default_factory=dict)
    followed_mb: dict[uuid.UUID, str] = field(default_factory=dict)  # MusicBrainz artist id -> name
    monitored_mb: dict[uuid.UUID, str] = field(default_factory=dict)
    targets: dict[uuid.UUID, tuple[str, int]] = field(default_factory=dict)  # id -> (name, priority)
    monitored_releases: set[uuid.UUID] = field(default_factory=set)
    group_artists: dict[uuid.UUID, tuple[uuid.UUID | None, uuid.UUID | None, list[str]]] = field(
        default_factory=dict
    )
    track_artists: dict[uuid.UUID, list[uuid.UUID]] = field(default_factory=dict)
    mb_artists: dict[uuid.UUID, list[uuid.UUID]] = field(
        default_factory=dict
    )  # MusicBrainz id -> library artists
    names: dict[uuid.UUID, str] = field(default_factory=dict)
    plays: dict[uuid.UUID, int] = field(default_factory=dict)  # library artist -> the person's plays
    recent_plays: dict[uuid.UUID, int] = field(default_factory=dict)
    liked_artists: set[uuid.UUID] = field(default_factory=set)
    liked_tracks: set[uuid.UUID] = field(default_factory=set)
    top_genres: dict[str, str] = field(default_factory=dict)  # folded -> shown name
    track_genres: dict[uuid.UUID, set[str]] = field(default_factory=dict)
    preferred_versions: list[str] = field(default_factory=list)
    free_bytes: int | None = None
    free_known: bool = False


def _artists_of(ctx: _Context, it: InboxItem) -> list[uuid.UUID]:
    """The library artists an item is about (its artist, its release group's, its track's, by MusicBrainz id)."""
    out: list[uuid.UUID] = []
    if it.artist_id is not None:
        out.append(it.artist_id)
    if it.release_group_id is not None and it.release_group_id in ctx.group_artists:
        artist_id, _, _ = ctx.group_artists[it.release_group_id]
        if artist_id is not None:
            out.append(artist_id)
    if it.track_id is not None:
        out += ctx.track_artists.get(it.track_id, [])
    for mbid in _mbids_of(ctx, it):
        out += ctx.mb_artists.get(mbid, [])
    return list(dict.fromkeys(out))


def _mbids_of(ctx: _Context, it: InboxItem) -> list[uuid.UUID]:
    out = [it.musicbrainz_artist_id] if it.musicbrainz_artist_id is not None else []
    if it.release_group_id is not None and it.release_group_id in ctx.group_artists:
        _, mbid, _ = ctx.group_artists[it.release_group_id]
        if mbid is not None:
            out.append(mbid)
    return out


def _load(db: Session, user: User, items: list[InboxItem], w: dict[str, float], personal: bool) -> _Context:
    ctx = _Context(personal=personal)
    for f in db.scalars(select(FollowedArtist).where(FollowedArtist.user_id == user.id)):
        if f.followed:
            if f.artist_id is not None:
                ctx.followed[f.artist_id] = f.name
            if f.musicbrainz_artist_id is not None:
                ctx.followed_mb[f.musicbrainz_artist_id] = f.name
        if f.monitoring != "disabled":
            if f.artist_id is not None:
                ctx.monitored[f.artist_id] = f.name
            if f.musicbrainz_artist_id is not None:
                ctx.monitored_mb[f.musicbrainz_artist_id] = f.name
    target_ids = {it.target_id for it in items if it.target_id is not None}
    if target_ids:
        for t in db.scalars(select(MonitoringTarget).where(MonitoringTarget.id.in_(target_ids),
                                                           MonitoringTarget.user_id == user.id,
                                                           MonitoringTarget.state == "active")):  # fmt: skip
            ctx.targets[t.id] = (t.name, int(t.priority or 0))
    group_ids = {it.release_group_id for it in items if it.release_group_id is not None}
    if group_ids:
        ctx.monitored_releases = set(db.scalars(select(Collection.release_group_id).where(
            Collection.owner_id == user.id, Collection.kind == "release_group", Collection.state == "active",
            Collection.monitoring != "disabled", Collection.release_group_id.in_(group_ids))))  # fmt: skip
        for gid, artist_id, mbid, genres in db.execute(select(
                ReleaseGroup.id, ReleaseGroup.artist_id, ReleaseGroup.musicbrainz_artist_id, ReleaseGroup.genres)
                .where(ReleaseGroup.id.in_(group_ids))):  # fmt: skip
            ctx.group_artists[gid] = (artist_id, mbid, list(genres or []))
    track_ids = {it.track_id for it in items if it.track_id is not None}
    if track_ids:
        for track_id, artist_id in db.execute(select(TrackArtist.track_id, TrackArtist.artist_id).where(
                TrackArtist.track_id.in_(track_ids), TrackArtist.role == "primary")):  # fmt: skip
            ctx.track_artists.setdefault(track_id, []).append(artist_id)
    mbids = {m for it in items for m in _mbids_of(ctx, it)}
    if mbids:
        for artist_id, mbid in db.execute(
            select(Artist.id, Artist.musicbrainz_id).where(Artist.musicbrainz_id.in_(mbids))
        ):
            if mbid is not None:
                ctx.mb_artists.setdefault(mbid, []).append(artist_id)
    artist_ids = {a for it in items for a in _artists_of(ctx, it)}
    if artist_ids:
        ctx.names = dict(db.execute(select(Artist.id, Artist.name).where(Artist.id.in_(artist_ids))).all())
    if not personal:
        return ctx
    if artist_ids and (w["artist_affinity"] > 0 or w["listening_frequency"] > 0):
        ctx.plays = {a: int(n or 0) for a, n in db.execute(
            select(TrackArtist.artist_id, func.sum(UserTrackStatistics.play_count))
            .join(UserTrackStatistics, UserTrackStatistics.track_id == TrackArtist.track_id)
            .where(UserTrackStatistics.user_id == user.id, TrackArtist.artist_id.in_(artist_ids))
            .group_by(TrackArtist.artist_id))}  # fmt: skip
        since = clock.now() - timedelta(days=FREQUENCY_DAYS)
        ctx.recent_plays = {a: int(n or 0) for a, n in db.execute(
            select(TrackArtist.artist_id, func.count(ListeningEvent.id))
            .join(ListeningEvent, ListeningEvent.track_id == TrackArtist.track_id)
            .where(*imported_history.mine(db, user, "recommendations"), ListeningEvent.counted.is_(True),
                   ListeningEvent.started_at >= since, TrackArtist.artist_id.in_(artist_ids))
            .group_by(TrackArtist.artist_id))}  # fmt: skip
    if w["favourites"] > 0:
        for kind, entity_id in db.execute(select(Favorite.entity_type, Favorite.entity_id).where(
                Favorite.user_id == user.id, Favorite.entity_type.in_(("artist", "track")),
                Favorite.entity_id.in_(artist_ids | track_ids))):  # fmt: skip
            (ctx.liked_artists if kind == "artist" else ctx.liked_tracks).add(entity_id)
    if w["genres"] > 0:
        for name, _ in db.execute(
            select(Genre.name, func.sum(UserTrackStatistics.play_count).label("plays"))
            .join(TrackGenre, TrackGenre.genre_id == Genre.id)
            .join(UserTrackStatistics, UserTrackStatistics.track_id == TrackGenre.track_id)
            .where(UserTrackStatistics.user_id == user.id, UserTrackStatistics.play_count > 0)
            .group_by(Genre.name).order_by(func.sum(UserTrackStatistics.play_count).desc(), Genre.name)
            .limit(TOP_GENRES)):  # fmt: skip
            ctx.top_genres[fold(name)] = name
        if track_ids and ctx.top_genres:
            for track_id, name in db.execute(select(TrackGenre.track_id, Genre.name).join(
                    Genre, Genre.id == TrackGenre.genre_id).where(TrackGenre.track_id.in_(track_ids))):  # fmt: skip
                ctx.track_genres.setdefault(track_id, set()).add(fold(name))
    if w["version_preferences"] > 0:
        from sonara.services.versions import prefs as version_prefs

        vp = version_prefs.load(db, user.id)
        ctx.preferred_versions = list(vp.preferred_types) if vp.mode == "prefer_types" else (
            ["original"] if vp.mode == "prefer_original" else [])  # fmt: skip
    return ctx


def _free(db: Session, ctx: _Context) -> int | None:
    if not ctx.free_known:
        ctx.free_known = True
        try:
            from sonara.services.storage import automation

            with db.begin_nested():
                ctx.free_bytes = automation.lowest_free_bytes(db)
        except Exception:  # storage that can't say counts as unknown
            ctx.free_bytes = None
    return ctx.free_bytes


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return float(value)


def _explicit(ctx: _Context, it: InboxItem) -> tuple[bool, list[InboxReason]]:
    """Whether the item is about something the person chose explicitly, and the reasons saying so."""
    reasons: list[InboxReason] = []
    artists = _artists_of(ctx, it)
    mbids = _mbids_of(ctx, it)
    monitored = next((ctx.monitored[a] for a in artists if a in ctx.monitored), None) or next(
        (ctx.monitored_mb[m] for m in mbids if m in ctx.monitored_mb), None)  # fmt: skip
    followed = next((ctx.followed[a] for a in artists if a in ctx.followed), None) or next(
        (ctx.followed_mb[m] for m in mbids if m in ctx.followed_mb), None)  # fmt: skip
    if it.target_id is not None and it.target_id in ctx.targets:
        reasons.append(
            InboxReason("monitors_target", f"Found by your monitoring of {ctx.targets[it.target_id][0]}.")
        )
    if it.release_group_id is not None and it.release_group_id in ctx.monitored_releases:
        reasons.append(InboxReason("monitors_release", "You monitor this release."))
    if monitored is not None:
        reasons.append(InboxReason("monitors_artist", f"You monitor {monitored}."))
    elif followed is not None:
        reasons.append(InboxReason("follows_artist", f"You follow {followed}."))
    return bool(reasons), reasons


def _factors(db: Session, ctx: _Context, it: InboxItem, w: dict[str, float],
             max_plays: int, max_recent: int) -> tuple[dict[str, float], list[InboxReason]]:  # fmt: skip
    values: dict[str, float] = {}
    reasons: list[InboxReason] = []
    chosen, explicit_reasons = _explicit(ctx, it)
    reasons += explicit_reasons
    if chosen:
        best = (
            1.0 if any(r.code in ("monitors_artist", "monitors_release") for r in explicit_reasons) else 0.6
        )
        if it.target_id is not None and it.target_id in ctx.targets:
            best = max(best, min(1.0, 0.8 + 0.02 * max(0, ctx.targets[it.target_id][1])))
        values["monitoring_priority"] = best
    artists = _artists_of(ctx, it)
    lead = artists[0] if artists else None
    name = (it.details.get("artist_name") if isinstance(it.details.get("artist_name"), str) else None) or (
        ctx.names.get(lead) if lead is not None else None)  # fmt: skip
    if ctx.personal:
        plays = max((ctx.plays.get(a, 0) for a in artists), default=0)
        if plays and max_plays:
            values["artist_affinity"] = plays / max_plays
            if plays >= 10 and name:
                reasons.append(InboxReason("listens_often", f"You play {name} often."))
        recent = max((ctx.recent_plays.get(a, 0) for a in artists), default=0)
        if recent and max_recent:
            values["listening_frequency"] = recent / max_recent
            if recent >= 5 and name and not any(r.code == "listens_often" for r in reasons):
                reasons.append(InboxReason("plays_recently", f"You've been playing {name} lately."))
        liked = next((a for a in artists if a in ctx.liked_artists), None)
        if liked is not None or (it.track_id is not None and it.track_id in ctx.liked_tracks):
            values["favourites"] = 1.0
            if liked is not None:
                reasons.append(
                    InboxReason("likes_artist", f"You liked {ctx.names.get(liked) or name or 'this artist'}.")
                )
            else:
                reasons.append(InboxReason("likes_track", "You liked this recording."))
        genres = {fold(g) for g in (it.details.get("genres") or []) if isinstance(g, str)}
        if it.release_group_id is not None and it.release_group_id in ctx.group_artists:
            genres |= {fold(g) for g in ctx.group_artists[it.release_group_id][2]}
        if it.track_id is not None:
            genres |= ctx.track_genres.get(it.track_id, set())
        shared = [g for g in ctx.top_genres if g in genres]
        if shared:
            values["genres"] = min(1.0, len(shared) / 2)
            reasons.append(
                InboxReason(
                    "favourite_genre", f"{ctx.top_genres[shared[0]]} is one of your most played genres."
                )
            )
        version = it.details.get("version_type")
        if isinstance(version, str) and version in ctx.preferred_versions:
            values["version_preferences"] = 1.0
            reasons.append(
                InboxReason("prefers_version", f"A {version.replace('_', ' ')} version, which you prefer.")
            )
    age = max(0.0, (clock.now() - it.observed_at).total_seconds() / 86400) if it.observed_at else None
    if age is not None:
        values["recency"] = 0.5 ** (age / RECENT_HALF_LIFE_DAYS)
        if age <= 7:
            reasons.append(InboxReason("recent", "New this week."))
    confidence = it.details.get("confidence")
    number = _number(confidence)
    if number is not None:
        values["match_confidence"] = max(0.0, min(1.0, number / 100 if number > 1 else number))
    elif isinstance(confidence, str):
        values["match_confidence"] = CONFIDENCE_WORDS.get(confidence.lower(), 0.5)
    else:
        values["match_confidence"] = 0.5
    if values["match_confidence"] >= 0.9 and confidence is not None:
        reasons.append(InboxReason("high_confidence", "A confident match."))
    if it.missing_recording_id is not None or it.collection_id is not None:
        values["collection_requirements"] = 1.0
        collection = it.details.get("collection_name")
        reasons.append(InboxReason("collection_requirement",
                                   f"{collection} needs it." if isinstance(collection, str) and collection
                                   else "A collection of yours needs it."))  # fmt: skip
    provider = it.details.get("provider")
    values["source_reliability"] = RELIABILITY.get(str(provider).lower(), 0.5) if provider else 0.5
    if it.details.get("lossless") is True:
        values["audio_quality"] = 1.0
        reasons.append(InboxReason("lossless_source", "From a lossless source."))
    else:
        bitrate = _number(it.details.get("bitrate_kbps"))
        if bitrate is not None:
            values["audio_quality"] = 0.8 if bitrate >= 320 else 0.6 if bitrate >= 256 else 0.3
    if it.playable:
        values["storage_availability"] = 1.0
    elif w["storage_availability"] > 0 and it.actions and {"acquire", "approve"} & set(it.actions):
        free = _free(db, ctx)
        values["storage_availability"] = (
            0.5 if free is None else 0.0 if free < GIB else 0.5 if free < 10 * GIB else 1.0
        )
    return values, reasons


def score(db: Session, user: User, items: list[InboxItem]) -> list[tuple[float, list[InboxReason]]]:
    """A score and reasons for each item, in order (batched: one query per factor, not per item)."""
    if not items:
        return []
    prefs = preferences.get(db, user)
    w = weights(db, user)
    ctx = _load(db, user, items, w, prefs.personalization)
    max_plays = max(ctx.plays.values(), default=0)
    max_recent = max(ctx.recent_plays.values(), default=0)
    total = sum(w.values()) or 1.0
    out: list[tuple[float, list[InboxReason]]] = []
    for it in items:
        values, reasons = _factors(db, ctx, it, w, max_plays, max_recent)
        weighted = sum(w[f] * values.get(f, 0.0) for f in w) / total
        tier = EXPLICIT_TIER if w["monitoring_priority"] > 0 and "monitoring_priority" in values else 0.0
        if not prefs.personalization:
            reasons = strip_listening(reasons)
        out.append((round(tier + SPECULATIVE_CAP * weighted, 4), reasons[:MAX_REASONS]))
    return out


def merge_reasons(*groups: list[InboxReason]) -> list[InboxReason]:
    """Reasons from several places, first of each code kept, in order."""
    seen: set[str] = set()
    out: list[InboxReason] = []
    for group in groups:
        for reason in group:
            if reason.code not in seen:
                seen.add(reason.code)
                out.append(reason)
    return out


__all__ = ["DEFAULT_WEIGHTS", "LISTENING_REASONS", "merge_reasons", "score", "strip_listening", "weights"]
