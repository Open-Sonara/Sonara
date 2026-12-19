"""Personal collections, radio and related artists — only ever from tracks that are in the library.

Collections are rebuilt once a day per listener (and when they ask for it): Daily Mixes, Discover, On Repeat,
Repeat Rewind, New in Your Library, a mix for the current time of day, and mood mixes. Every list skips hidden
tracks and artists and recent skips, limits tracks per artist (the listener's diversity setting) and is
ordered with a seed so it stays put for the day.
"""

from __future__ import annotations

import contextlib
import json
import random
import uuid
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass, field
from datetime import date, timedelta

from sqlalchemy import delete, func, select, union_all
from sqlalchemy.orm import Session

from sonara.core.errors import NotFound
from sonara.core.redis import get_redis
from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import (
    Artist,
    Genre,
    ListeningEvent,
    Mood,
    RecommendationHide,
    User,
    UserRating,
    UserTrackStatistics,
)
from sonara.services import imported_history, preference_changes
from sonara.services.discovery import library_index
from sonara.services.discovery import profile as profiles
from sonara.services.discovery.library_index import LibraryIndex, TrackInfo, similarity
from sonara.services.timemachine import sealing
from sonara.services.versions.prefs import collapse as collapse_versions

MIX_SIZE = 40
CACHE_TTL = 26 * 3600
DAYPARTS = (("night", range(0, 6)), ("morning", range(6, 12)), ("afternoon", range(12, 18)),
            ("evening", range(18, 24)))  # fmt: skip


@dataclass(slots=True)
class Mix:
    id: str
    kind: str
    title: str
    subtitle: str
    track_ids: list[str] = field(default_factory=list)


def _diversify(ranked: list[uuid.UUID], index: LibraryIndex, *, per_artist: int, per_album: int = 3,
               limit: int = MIX_SIZE, profile: profiles.Profile | None = None) -> list[uuid.UUID]:  # fmt: skip
    if profile is not None:
        # One version of a song per list, the listener's preferred one (original, nightcore, clean…).
        works: dict[uuid.UUID, uuid.UUID] = {}
        for t in ranked:
            comp = index.tracks[t].composition
            if comp is not None:
                works[t] = comp
        if works:
            ranked = collapse_versions(ranked, works, {t: list(index.tracks[t].versions) for t in works},
                                       profile.versions)  # fmt: skip
    artists: Counter[uuid.UUID] = Counter()
    albums: Counter[uuid.UUID] = Counter()
    out: list[uuid.UUID] = []
    for track_id in ranked:
        info = index.tracks[track_id]
        lead = info.artists[0] if info.artists else None
        if lead is not None and artists[lead] >= per_artist:
            continue
        if info.album_id is not None and albums[info.album_id] >= per_album:
            continue
        out.append(track_id)
        if lead is not None:
            artists[lead] += 1
        if info.album_id is not None:
            albums[info.album_id] += 1
        if len(out) >= limit:
            break
    return out


def _jitter(seed: str) -> random.Random:
    return random.Random(seed)  # noqa: S311 - variety, not security


def _candidates(index: LibraryIndex, profile: profiles.Profile) -> list[TrackInfo]:
    return [t for t in index.tracks.values() if profile.allowed(t.id, t.artists)]


# Scoring is pure Python, so very large pools are thinned to a reproducible random sample first: in a library of
# 300 000 tracks, 20 000 well-mixed candidates give the same quality of mix at a fraction of the cost.
POOL_CAP = 20_000


def _thin(pool: list[TrackInfo], rng: random.Random, cap: int = POOL_CAP) -> list[TrackInfo]:
    return pool if len(pool) <= cap else rng.sample(pool, cap)


def _neighbourhood(index: LibraryIndex, profile: profiles.Profile, seeds: list[TrackInfo], skip: set[uuid.UUID],
                   rng: random.Random) -> list[TrackInfo]:  # fmt: skip
    """Candidates for radio: tracks sharing an artist, genre or mood with the seeds (thinned when huge), topped
    up with a sample of the rest of the library so sparse metadata still gives a station."""
    near: set[uuid.UUID] = set()
    for seed in seeds:
        for artist in seed.artists:
            near.update(index.by_artist.get(artist, ()))
        for genre in seed.genres:
            near.update(index.by_genre.get(genre, ()))
        for mood in seed.moods:
            near.update(index.by_mood.get(mood, ()))
    near -= skip
    pool = [
        index.tracks[t]
        for t in sorted(near)
        if t in index.tracks and profile.allowed(t, index.tracks[t].artists)
    ]
    pool = _thin(pool, rng)
    if len(pool) < 2_000:
        rest = [t for t in _candidates(index, profile) if t.id not in skip and t.id not in near]
        pool += _thin(rest, rng, POOL_CAP - len(pool))
    return pool


def _names(
    db: Session, model: type[Genre] | type[Mood] | type[Artist], ids: list[uuid.UUID]
) -> dict[uuid.UUID, str]:
    if not ids:
        return {}
    return dict(db.execute(select(model.id, model.name).where(in_values(model.id, ids))).all())


# --- the collections --------------------------------------------------------------------------------------------


def daily_mixes(
    db: Session, index: LibraryIndex, profile: profiles.Profile, seed: str, count: int = 6
) -> list[Mix]:
    if profile.cold:
        return []
    chosen: list[uuid.UUID] = []
    for genre_id, _ in sorted(profile.genre_affinity.items(), key=lambda kv: -kv[1]):
        if len(index.by_genre.get(genre_id, [])) < 8:
            continue
        related = {genre_id, *_ancestors(index, genre_id)}
        if any(c in related or genre_id in _ancestors(index, c) for c in chosen):
            continue  # one mix per family: "Rock" and "Hard rock" are not two mixes
        chosen.append(genre_id)
        if len(chosen) >= count:
            break
    names = _names(db, Genre, chosen)
    artist_names: dict[uuid.UUID, str] = {}
    mixes: list[Mix] = []
    for number, genre_id in enumerate(chosen, start=1):
        rng = _jitter(f"{seed}:daily:{genre_id}")
        pool = [
            index.tracks[t] for t in index.by_genre[genre_id] if profile.allowed(t, index.tracks[t].artists)
        ]
        familiar = sorted((t for t in pool if t.id in profile.track_scores),
                          key=lambda t: -profile.track_scores[t.id])[: MIX_SIZE // 2]  # fmt: skip
        anchors = familiar[:5]
        fresh = _thin(
            [t for t in pool if t.id not in profile.track_scores and t.id not in profile.recently_played], rng
        )
        fresh.sort(key=lambda t: -(profile.fit(t.genres, t.artists, t.moods)
                                   + (sum(similarity(t, a) for a in anchors) / len(anchors) if anchors else 0.0)
                                   + rng.random() * 0.15))  # fmt: skip
        ranked: list[uuid.UUID] = []
        for pair in zip(familiar, fresh, strict=False):  # alternate familiar favourites and new picks
            ranked += [pair[0].id, pair[1].id]
        ranked += [t.id for t in familiar[len(fresh) :]] + [t.id for t in fresh[len(familiar) :]]
        tracks = _diversify(
            ranked, index, per_artist=_per_artist(profile, pool), per_album=5, profile=profile
        )
        if len(tracks) < 8:
            continue
        leads = [index.tracks[t].artists[0] for t in tracks if index.tracks[t].artists]
        top = [a for a, _ in Counter(leads).most_common(3)]
        artist_names.update(_names(db, Artist, [a for a in top if a not in artist_names]))
        mixes.append(Mix(f"daily-{number}", "daily_mix", f"Daily Mix {number}",
                         f"{names.get(genre_id, 'Mixed')} · " + ", ".join(artist_names.get(a, "") for a in top),
                         [str(t) for t in tracks]))  # fmt: skip
    return mixes


def _per_artist(profile: profiles.Profile, pool: list[TrackInfo], target: int = 20) -> int:
    """Tracks per artist in a mix: the listener's diversity setting, relaxed when a genre has few artists
    (otherwise a small genre would produce no mix at all)."""
    artists = len({t.artists[0] for t in pool if t.artists}) or 1
    return max(2, profile.per_artist, min(5, -(-target // artists)))


def _ancestors(index: LibraryIndex, genre_id: uuid.UUID) -> set[uuid.UUID]:
    out: set[uuid.UUID] = set()
    cursor = index.genre_parents.get(genre_id)
    while cursor is not None and cursor not in out:
        out.add(cursor)
        cursor = index.genre_parents.get(cursor)
    return out


def _popularity(db: Session) -> dict[uuid.UUID, float]:
    """What people on this server play, like and rate (used when someone has no history yet)."""
    plays = dict(
        db.execute(
            select(UserTrackStatistics.track_id, func.sum(UserTrackStatistics.play_count)).group_by(
                UserTrackStatistics.track_id
            )
        ).all()
    )
    ratings: dict[uuid.UUID, float] = dict(
        db.execute(
            select(UserRating.track_id, func.avg(UserRating.rating)).group_by(UserRating.track_id)
        ).all()
    )
    out: dict[uuid.UUID, float] = defaultdict(float)
    for track_id, count in plays.items():
        out[track_id] += min(1.0, float(count or 0) / 20.0)
    for track_id, average in ratings.items():
        out[track_id] += (float(average) - 3.0) / 4.0
    return out


def discover(db: Session, index: LibraryIndex, profile: profiles.Profile, seed: str) -> Mix:
    rng = _jitter(f"{seed}:discover")
    pool = _thin([t for t in _candidates(index, profile) if t.id not in profile.played], rng)
    if profile.cold:
        popular = _popularity(db)
        newest = max((t.added_at for t in pool), default=utcnow())
        pool.sort(key=lambda t: -(popular.get(t.id, 0.0) + 0.3 * (1.0 if (newest - t.added_at).days < 30 else 0.0)
                                  + rng.random() * 0.5))  # fmt: skip
        tracks = _diversify([t.id for t in pool], index, per_artist=1, profile=profile)
        return Mix("discover", "discover", "Start here", "A varied first look at this library",
                   [str(t) for t in tracks])  # fmt: skip
    anchors = [index.tracks[t] for t, _ in sorted(profile.track_scores.items(), key=lambda kv: -kv[1])[:10]
               if t in index.tracks]  # fmt: skip
    pool.sort(key=lambda t: -(profile.fit(t.genres, t.artists, t.moods)
                              + 0.5 * (sum(similarity(t, a) for a in anchors) / len(anchors) if anchors else 0.0)
                              + rng.random() * 0.2))  # fmt: skip
    tracks = _diversify([t.id for t in pool], index, per_artist=min(2, profile.per_artist), profile=profile)
    return Mix("discover", "discover", "Discover Mix", "Tracks from your library you haven't played yet",
               [str(t) for t in tracks])  # fmt: skip


def on_repeat(db: Session, index: LibraryIndex, profile: profiles.Profile, user: User) -> Mix:
    since = utcnow() - timedelta(days=profile.on_repeat_days)
    rows = db.execute(
        select(ListeningEvent.track_id, func.count())
        .where(
            *imported_history.mine(db, user, "recommendations"),
            ListeningEvent.counted.is_(True),
            ListeningEvent.started_at >= since,
        )
        .group_by(ListeningEvent.track_id)
        .having(func.count() >= 2)
        .order_by(func.count().desc())
        .limit(MIX_SIZE * 2)
    ).all()
    tracks = [t for t, _ in rows if t in index.tracks and t not in profile.hidden_tracks][:MIX_SIZE]
    return Mix("on-repeat", "on_repeat", "On Repeat", f"Your most played in the last {profile.on_repeat_days} days",
               [str(t) for t in tracks])  # fmt: skip


def repeat_rewind(db: Session, index: LibraryIndex, profile: profiles.Profile, user: User) -> Mix:
    now = utcnow()
    first, last = now - timedelta(days=730), now - timedelta(days=90)
    recent = set(db.scalars(select(ListeningEvent.track_id).where(
        *imported_history.mine(db, user, "recommendations"), ListeningEvent.started_at >= now - timedelta(days=60))))  # fmt: skip
    single = select(ListeningEvent.track_id, func.count().label("plays")).where(
        *imported_history.mine(db, user, "recommendations"),
        ListeningEvent.counted.is_(True),
        ListeningEvent.started_at < last,
        ListeningEvent.started_at >= first,
    ).group_by(ListeningEvent.track_id)  # fmt: skip
    if sealing.held(db, user.id):  # a year and more ago, plays may only be left as sums of their months
        each = union_all(
            single, sealing.months(db, user, imported="recommendations", since=first.date())
        ).subquery()
        single = select(each.c.track_id, func.sum(each.c.plays).label("plays")).group_by(each.c.track_id)
    found = single.subquery()
    rows = db.execute(
        select(found.c.track_id, found.c.plays)
        .where(found.c.plays >= 3)
        .order_by(found.c.plays.desc())
        .limit(MIX_SIZE * 3)
    ).all()
    ranked = [
        t
        for t, _ in rows
        if t in index.tracks and t not in recent and profile.allowed(t, index.tracks[t].artists)
    ]
    tracks = _diversify(
        ranked, index, per_artist=_per_artist(profile, [index.tracks[t] for t in ranked]), profile=profile
    )
    return Mix("repeat-rewind", "repeat_rewind", "Repeat Rewind", "Old favourites you haven't played in a while",
               [str(t) for t in tracks])  # fmt: skip


def new_in_library(index: LibraryIndex, profile: profiles.Profile, days: int = 30) -> Mix:
    cutoff = utcnow() - timedelta(days=days)
    pool = [t for t in _candidates(index, profile) if t.added_at >= cutoff]
    if profile.cold:
        pool.sort(key=lambda t: t.added_at, reverse=True)
    else:
        pool.sort(key=lambda t: (-profile.fit(t.genres, t.artists, t.moods), -t.added_at.timestamp()))
    tracks = [t.id for t in pool][: MIX_SIZE * 2]
    return Mix("new", "new_in_library", "New in Your Library", f"Added in the last {days} days",
               [str(t) for t in tracks])  # fmt: skip


def daypart_mix(db: Session, index: LibraryIndex, profile: profiles.Profile, seed: str,
                tz_offset_minutes: int) -> Mix | None:  # fmt: skip
    local_hour = (utcnow() + timedelta(minutes=tz_offset_minutes)).hour
    name, hours = next((n, h) for n, h in DAYPARTS if local_hour in h)
    weights: dict[uuid.UUID, float] = defaultdict(float)
    for utc_hour, genres in profile.hour_counts.items():
        if (utc_hour + tz_offset_minutes // 60) % 24 in hours:
            for genre_id, weight in genres.items():
                weights[genre_id] += weight
    if sum(weights.values()) < 5.0:
        return None  # not enough listening at this time of day yet
    top = max(weights.values())
    rng = _jitter(f"{seed}:daypart:{name}")
    pool = _thin(_candidates(index, profile), rng)
    pool.sort(key=lambda t: -(max((weights.get(g, 0.0) / top for g in t.genres), default=0.0)
                              + 0.5 * profile.fit(t.genres, t.artists, t.moods) + rng.random() * 0.2))  # fmt: skip
    tracks = _diversify([t.id for t in pool], index, per_artist=profile.per_artist, profile=profile)
    return Mix(f"daypart-{name}", "daypart", f"Your {name} mix", f"What you usually play in the {name}",
               [str(t) for t in tracks])  # fmt: skip


def mood_mixes(
    db: Session, index: LibraryIndex, profile: profiles.Profile, seed: str, count: int = 8
) -> list[Mix]:
    order = sorted(index.by_mood, key=lambda m: (-profile.mood_affinity.get(m, 0.0), -len(index.by_mood[m])))
    names = (
        {m.id: (m.name, m.slug, m.kind) for m in db.scalars(select(Mood).where(Mood.id.in_(order)))}
        if order
        else {}
    )
    out: list[Mix] = []
    for mood_id in order:
        if len(index.by_mood[mood_id]) < 8 or mood_id not in names:
            continue
        rng = _jitter(f"{seed}:mood:{mood_id}")
        pool = _thin(
            [index.tracks[t] for t in index.by_mood[mood_id] if profile.allowed(t, index.tracks[t].artists)],
            rng,
        )
        pool.sort(key=lambda t: -(profile.fit(t.genres, t.artists, t.moods) + rng.random() * 0.3))
        tracks = _diversify(
            [t.id for t in pool], index, per_artist=max(2, profile.per_artist), profile=profile
        )
        name, slug, kind = names[mood_id]
        out.append(Mix(f"mood-{slug}", "mood_mix", f"{name} Mix",
                       "For " + name.lower() if kind == "activity" else f"{name} tracks for you", [str(t) for t in tracks]))  # fmt: skip
        if len(out) >= count:
            break
    return out


# --- the daily set, cached ---------------------------------------------------------------------------------------


def _cache_key(user: User, day: date, tz_offset: int, learns: bool = False) -> str:
    # turning "Use this to improve recommendations" on or off shows at once, without rebuilding for anybody else
    return f"mixes:{user.id}:{day.isoformat()}:{tz_offset}" + (":learned" if learns else "")


def _less_room(db: Session, user: User, mixes: list[Mix]) -> list[Mix]:
    """What the person never chooses from gets half the room (only when they let that steer their recommendations): half
    of the mixes of a kind there are several of, else half of the tracks."""
    from sonara.services.insights.discovery import algorithms, learning

    ignored = learning.ignored(db, user)
    if not ignored:
        return mixes
    number = Counter(m.kind for m in mixes)
    kept: list[Mix] = []
    so_far: Counter[str] = Counter()
    for mix in mixes:
        so_far[mix.kind] += 1
        if algorithms.key(mix.kind) in ignored:
            if number[mix.kind] == 1:
                mix.track_ids = mix.track_ids[: learning.room(len(mix.track_ids))]
            elif so_far[mix.kind] > learning.room(number[mix.kind]):
                continue
        kept.append(mix)
    return kept


def generate(db: Session, user: User, *, tz_offset_minutes: int = 0) -> tuple[bool, list[Mix]]:
    index = library_index.load(db)
    profile = profiles.build(db, user, index)
    seed = f"{user.id}:{(utcnow() + timedelta(minutes=tz_offset_minutes)).date().isoformat()}"
    mixes = daily_mixes(db, index, profile, seed)
    mixes.append(discover(db, index, profile, seed))
    daypart = None if profile.cold else daypart_mix(db, index, profile, seed, tz_offset_minutes)
    if daypart is not None:
        mixes.append(daypart)
    if not profile.cold:
        mixes += [on_repeat(db, index, profile, user), repeat_rewind(db, index, profile, user)]
    mixes.append(new_in_library(index, profile))
    mixes += mood_mixes(db, index, profile, seed)
    from sonara.services import hooks

    hooks.emit(db, "discovery.requested", {"mixes": len(mixes)}, user_id=user.id)
    return profile.cold, _less_room(db, user, [m for m in mixes if m.track_ids])


def collections(
    db: Session, user: User, *, tz_offset_minutes: int = 0, refresh: bool = False
) -> tuple[bool, list[Mix]]:
    from sonara.services.insights.discovery import learning

    day = (utcnow() + timedelta(minutes=tz_offset_minutes)).date()
    key = _cache_key(user, day, tz_offset_minutes, learning.on(db, user))
    redis = get_redis()
    if not refresh:
        try:
            cached = redis.get(key)
        except Exception:
            cached = None
        if cached:
            data = json.loads(cached)
            return bool(data["cold"]), [Mix(**m) for m in data["mixes"]]
    cold, mixes = generate(db, user, tz_offset_minutes=tz_offset_minutes)
    _remember(db, user, mixes)
    with contextlib.suppress(Exception):  # Redis down: serve uncached
        redis.set(key, json.dumps({"cold": cold, "mixes": [asdict(m) for m in mixes]}), ex=CACHE_TTL)
    return cold, mixes


def _remember(db: Session, user: User, mixes: list[Mix]) -> None:
    """What was recommended, for Insights (Phase 43; never fails)."""
    from sonara.services.insights.discovery import algorithms, offers

    offers.record(db, user, "mix", [offers.Offer(f"t:{track}", algorithms.key(mix.kind), mix.id)
                                    for mix in mixes for track in mix.track_ids])  # fmt: skip


def hide(db: Session, user: User, entity_type: str, entity_id: uuid.UUID) -> None:
    """ "Not for me": never recommend this track or artist to ``user`` again (their mixes are rebuilt)."""
    from sqlalchemy.dialects.postgresql import insert

    from sonara.models import Artist, RecommendationHide, Track
    from sonara.services import hooks

    model = Track if entity_type == "track" else Artist
    if db.get(model, entity_id) is None:
        raise NotFound(f"{entity_type.capitalize()} not found.")
    added = db.execute(insert(RecommendationHide).values(user_id=user.id, entity_type=entity_type,
                                                         entity_id=entity_id).on_conflict_do_nothing()
                       .returning(RecommendationHide.entity_id)).first()  # fmt: skip
    if added is not None and entity_type == "track":
        # "Not interested" / "don't recommend this" is Sonara's dislike of a track (Sonara Flow: track disliked).
        hooks.emit(db, "track.disliked", {"track_id": str(entity_id), "via": "not_recommended"},
                   user_id=user.id)  # fmt: skip
    if added is not None:
        preference_changes.log(db, user, preference_changes.Change("hidden", entity_type, entity_id))
    taste_changed(db, user)
    forget(user)


def unhide(db: Session, user: User, entity_type: str, entity_id: uuid.UUID) -> None:
    removed = db.execute(delete(RecommendationHide).where(
        RecommendationHide.user_id == user.id, RecommendationHide.entity_type == entity_type,
        RecommendationHide.entity_id == entity_id).returning(RecommendationHide.entity_id)).first()  # fmt: skip
    if removed is not None:
        preference_changes.log(db, user, preference_changes.Change("unhidden", entity_type, entity_id))
    taste_changed(db, user)
    forget(user)


def taste_changed(db: Session, user: User) -> None:
    """What the person said about music, or never wants recommended, changed: their taste profiles for Blends follow
    (Phase 42)."""
    from sonara.services.blend import taste

    taste.mark_stale(db, user.id)


def forget(user: User) -> None:
    try:
        redis = get_redis()
        for key in redis.scan_iter(match=f"mixes:{user.id}:*"):
            redis.delete(key)
    except Exception:
        return


def get_mix(db: Session, user: User, mix_id: str, *, tz_offset_minutes: int = 0) -> Mix:
    _, mixes = collections(db, user, tz_offset_minutes=tz_offset_minutes)
    for mix in mixes:
        if mix.id == mix_id:
            hidden = {str(i) for i in db.scalars(select(RecommendationHide.entity_id).where(
                RecommendationHide.user_id == user.id, RecommendationHide.entity_type == "track"))}  # fmt: skip
            mix.track_ids = [t for t in mix.track_ids if t not in hidden]
            return mix
    raise NotFound("That mix isn't available right now.")


# --- radio and related artists -----------------------------------------------------------------------------------


def track_radio(db: Session, user: User, track_id: uuid.UUID, *, limit: int = 50,
                exclude: set[uuid.UUID] | None = None) -> list[uuid.UUID]:  # fmt: skip
    index = library_index.load(db)
    seed = index.tracks.get(track_id)
    if seed is None:
        raise NotFound("Track not found.")
    profile = profiles.build(db, user, index)
    skip = set(exclude or set()) | {track_id}
    rng = _jitter(f"{user.id}:radio:{track_id}:{len(skip)}")
    pool = _neighbourhood(index, profile, [seed], skip, rng)
    scored = sorted(pool, key=lambda t: -(similarity(seed, t) + 0.15 * profile.fit(t.genres, t.artists, t.moods)
                                          + rng.random() * 0.05))  # fmt: skip
    ranked = [t.id for t in scored[: limit * 6]]
    head = [] if exclude else [track_id]
    return head + _diversify(
        ranked, index, per_artist=max(2, profile.per_artist), limit=limit - len(head), profile=profile
    )


def related_artists(
    db: Session, artist_id: uuid.UUID, *, limit: int = 12
) -> list[tuple[uuid.UUID, float, list[str]]]:
    """Artists alike in genre and mood, played by the same people, or credited together."""
    index = library_index.load(db)
    own = index.by_artist.get(artist_id)
    if not own:
        if db.get(Artist, artist_id) is None:
            raise NotFound("Artist not found.")
        return []

    def profile_of(track_ids: list[uuid.UUID]) -> Counter[uuid.UUID]:
        counts: Counter[uuid.UUID] = Counter()
        for t in track_ids:
            info = index.tracks[t]
            counts.update(info.genres)
            counts.update(info.moods)
        return counts

    mine = profile_of(own)
    mine_norm = sum(v * v for v in mine.values()) ** 0.5 or 1.0
    collaborators: Counter[uuid.UUID] = Counter()
    for t in own:
        collaborators.update(a for a in index.tracks[t].artists if a != artist_id)
    listeners = set(
        db.scalars(select(UserTrackStatistics.user_id).where(UserTrackStatistics.track_id.in_(own)))
    )
    co_listened: Counter[uuid.UUID] = Counter()
    if listeners:
        for track_id, users in db.execute(
            select(UserTrackStatistics.track_id, func.count(func.distinct(UserTrackStatistics.user_id)))
            .where(UserTrackStatistics.user_id.in_(listeners)).group_by(UserTrackStatistics.track_id)
        ).all():  # fmt: skip
            info = index.tracks.get(track_id)
            for other in info.artists if info else ():
                if other != artist_id:
                    co_listened[other] += int(users)
    scores: list[tuple[uuid.UUID, float, list[str]]] = []
    top_co = max(co_listened.values(), default=0) or 1
    for other, tracks in index.by_artist.items():
        if other == artist_id:
            continue
        theirs = profile_of(tracks)
        dot = sum(mine[k] * theirs.get(k, 0) for k in mine)
        cosine = dot / (mine_norm * (sum(v * v for v in theirs.values()) ** 0.5 or 1.0))
        reasons = []
        score = 0.6 * cosine
        if cosine >= 0.3:
            reasons.append("similar genres and moods")
        if collaborators.get(other):
            score += 0.3
            reasons.append("appears on the same tracks")
        if co_listened.get(other):
            score += 0.3 * co_listened[other] / top_co
            reasons.append("played by the same listeners")
        if score > 0.15:
            scores.append((other, round(score, 3), reasons))
    scores.sort(key=lambda s: -s[1])
    return scores[:limit]


def artist_radio(db: Session, user: User, artist_id: uuid.UUID, *, limit: int = 50,
                 exclude: set[uuid.UUID] | None = None) -> list[uuid.UUID]:  # fmt: skip
    index = library_index.load(db)
    own = index.by_artist.get(artist_id)
    if not own:
        raise NotFound("This artist has no playable tracks.")
    profile = profiles.build(db, user, index)
    skip = set(exclude or set())
    rng = _jitter(f"{user.id}:artist-radio:{artist_id}:{len(skip)}")
    related = {a for a, _, _ in related_artists(db, artist_id, limit=10)}
    anchors = [index.tracks[t] for t in own[:10]]
    pool = _neighbourhood(index, profile, anchors, skip, rng)
    related_tracks = {t for a in related for t in index.by_artist.get(a, ())} - skip - {t.id for t in pool}
    pool += [index.tracks[t] for t in sorted(related_tracks)[:2_000] if t in index.tracks
             and profile.allowed(t, index.tracks[t].artists)]  # fmt: skip
    scored = sorted(pool, key=lambda t: -(
        (0.6 if artist_id in t.artists else 0.35 if set(t.artists) & related else 0.0)
        + sum(similarity(t, a) for a in anchors) / len(anchors) + rng.random() * 0.1))  # fmt: skip
    return _diversify([t.id for t in scored[: limit * 6]], index, per_artist=3, limit=limit, profile=profile)
