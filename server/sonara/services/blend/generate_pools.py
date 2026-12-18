"""Where a playlist's tracks come from (decisions §7.1, spec 57.7): one function per pool, registered under its code.
Each yields recording keys with their :class:`Origin`: why the track is here, whose taste that is and what it is like. That
becomes the entry's reason, so it only says what is true, and names every participant it is true for.

Pools of known music (favorites, recent, forgotten) hold what at least one participant knows, the others only what nobody
here does, as far as they share it. Nothing here reads anyone's listening: everything personal comes from the
:class:`~sonara.services.blend.generate_scoring.Voice` of people who agreed to it.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import Blend, BlendDiscovery
from sonara.services.blend import registry
from sonara.services.blend.generate_facts import Catalog, Facts
from sonara.services.blend.generate_scoring import Fit, Voice
from sonara.services.blend.taste import MemberTaste, analysis
from sonara.services.blend.taste.document import split_key
from sonara.services.timemachine.strategies import seed_for

__all__ = [
    "POOLS",
    "Candidate",
    "Origin",
    "Sources",
    "collect",
    "gather",
    "ids_of",
    "reason_for",
    "seed_artists",
]

LIKES = 0.25  # a known track this far up someone's scale is something they like
RECENT = 0.2  # ``TrackAffinity.now`` from which a track counts as played a lot lately
SEED_ARTISTS = 60  # artists asked for similar ones per run, over all participants
SIMILAR_EACH = 12
TRACKS_EACH = 6  # of one artist, per run
TEASE = (0.03, 0.6)  # how near "something different" may be to someone's taste


@dataclass(frozen=True)
class Origin:
    """Why a pool offers a track. ``members``: everyone this is true for. ``seed``: what it is like (``{kind, id,
    label}``). ``strength``: 0 to 1, within the pool."""

    pool: str
    reason: str
    members: tuple[uuid.UUID, ...] = ()
    seed: Mapping[str, str] | None = None
    year: int | None = None
    strength: float = 0.5

    def merged(self, other: Origin) -> Origin:
        """Two people's reasons for the same track in one pool: the stronger one tells the story, with everyone it
        holds for."""
        first, second = (self, other) if self.strength >= other.strength else (other, self)
        if (first.reason, first.seed, first.year) != (second.reason, second.seed, second.year):
            same = first.reason == second.reason and first.reason not in (
                "similar_artist",
                "related_recording",
                "bridge",
            )
            if not same:
                return first
        members = tuple(dict.fromkeys((*first.members, *second.members)))
        return Origin(first.pool, first.reason, members, first.seed, first.year, first.strength)


@dataclass
class Candidate:
    facts: Facts
    origins: dict[str, Origin]
    fits: dict[uuid.UUID, Fit] = field(default_factory=dict)
    value: float = 0.0  # what the mode makes of everyone's opinion, with votes and variety
    parts: dict[uuid.UUID, float] = field(default_factory=dict)  # for whom it counts (``fairness.credit``)
    current: bool = False  # in the playlist now

    @property
    def key(self) -> str:
        return self.facts.key

    @property
    def known(self) -> bool:
        return any(f.known for f in self.fits.values()) or "own_favorites" in self.origins


@dataclass
class Sources:
    """What the pools work from. ``want``: how many tracks the playlist takes; ``waiting``: discoveries people have to
    approve first."""

    db: Session
    blend: Blend
    catalog: Catalog
    voices: list[Voice]
    tastes: Mapping[uuid.UUID, MemberTaste]
    want: int
    seed: int
    nostalgic: bool = False
    waiting: frozenset[str] = frozenset()

    @property
    def each(self) -> int:
        """Candidates per person and pool: several times their share, so limits and votes leave enough."""
        people = max(1, len(self.voices))
        return max(40, min(400, math.ceil(4 * self.want / people) + 20))

    def nobody_knows(self, key: str) -> bool:
        key = self.catalog.canonical(key)
        return not any(key in v.tracks or key in v.no_tracks for v in self.voices)

    def liked_by(self, key: str) -> tuple[uuid.UUID, ...]:
        return tuple(v.id for v in self.voices if v.tracks.get(key, 0.0) >= LIKES and key not in v.no_tracks)


Pool = Callable[[Sources], Iterator[tuple[str, Origin]]]
POOLS: dict[str, Pool] = {}


def pool(name: str) -> Callable[[Pool], Pool]:
    def decorate(fn: Pool) -> Pool:
        POOLS[name] = fn
        return fn

    return decorate


def collect(sources: Sources, names: Mapping[str, float]) -> dict[str, dict[str, Origin]]:
    """Everything the named pools offer: ``{recording key: {pool: origin}}``, with facts loaded into the catalog."""
    found: dict[str, dict[str, Origin]] = {}
    for name in names:
        offers = list(POOLS[name](sources))
        sources.catalog.load(key for key, _ in offers)
        for key, origin in offers:
            mine = found.setdefault(sources.catalog.canonical(key), {})
            mine[name] = mine[name].merged(origin) if name in mine else origin
    return found


def gather(sources: Sources, names: Mapping[str, float]) -> list[Candidate]:
    """:func:`collect` as candidates (recordings nothing is known about are left out), in a fixed order."""
    out = []
    for key, origins in sorted(collect(sources, names).items()):
        facts = sources.catalog.get(key)
        if facts is not None:
            out.append(Candidate(facts, origins))
    return out


def reason_for(candidate: Candidate, pool_name: str | None, sources: Sources) -> Origin:
    """The reason a picked track is stored with: the pool's, unless several people's favorite says more."""
    liked = sources.liked_by(candidate.key)
    if len(liked) > 1:
        return Origin("shared_favorites", "shared_favorite", liked)
    origin = candidate.origins.get(pool_name or "") or max(
        candidate.origins.values(), key=lambda o: (o.strength, o.pool), default=None
    )
    return origin if origin is not None else Origin("exploration", "exploration")


# --- music somebody knows ---------------------------------------------------------------------------------------------


@pool("shared_favorites")
def _shared_favorites(sources: Sources) -> Iterator[tuple[str, Origin]]:
    """What at least two participants like."""
    scores: dict[str, list[float]] = {}
    for voice in sources.voices:
        for key, score in voice.tracks.items():
            if score >= LIKES and key not in voice.no_tracks:
                scores.setdefault(key, []).append(score)
    people = len(sources.voices)
    shared = {k: sum(v) / people for k, v in scores.items() if len(v) > 1}
    for key in sorted(shared, key=lambda k: (-shared[k], k))[: 6 * sources.want]:
        yield (
            key,
            Origin(
                "shared_favorites", "shared_favorite", sources.liked_by(key), strength=min(1.0, shared[key])
            ),
        )


@pool("own_favorites")
def _own_favorites(sources: Sources) -> Iterator[tuple[str, Origin]]:
    """Each person's favorites. Someone who shares no tracks (only artists, or a guest who named some) is represented by
    music of their artists."""
    by_artist: list[Voice] = []
    for voice in sources.voices:
        mine = sorted(voice.tracks.items(), key=lambda row: (-row[1], row[0]))
        for key, score in mine[: sources.each]:
            if key not in voice.no_tracks and score >= LIKES / 2:
                yield key, Origin("own_favorites", "member_favorite", (voice.id,), strength=score)
        if not mine:
            by_artist.append(voice)
    if by_artist:
        yield from _their_artists(sources, by_artist, "own_favorites")


@pool("recent")
def _recent(sources: Sources) -> Iterator[tuple[str, Origin]]:
    """What someone played a lot in the last weeks, or found lately and kept playing."""
    for voice in sources.voices:
        lately: dict[str, float] = {}
        for a in voice.taste.profile.affinities:
            if a.now >= RECENT:
                key = sources.catalog.canonical(a.key)
                lately[key] = max(lately.get(key, 0.0), a.now)
        for d in voice.taste.profile.discovered:
            key = sources.catalog.canonical(d.key)
            lately[key] = max(lately.get(key, 0.0), d.strength)
        for key, strength in sorted(lately.items(), key=lambda row: (-row[1], row[0]))[: sources.each]:
            if key not in voice.no_tracks:
                yield key, Origin("recent", "recently_enjoyed", (voice.id,), strength=min(1.0, strength))


@pool("forgotten")
def _forgotten(sources: Sources) -> Iterator[tuple[str, Origin]]:
    """What someone used to play a lot and hasn't for a long time."""
    reason = "nostalgia" if sources.nostalgic else "forgotten_favorite"
    for voice in sources.voices:
        for f in voice.taste.profile.forgotten[: sources.each]:
            key = sources.catalog.canonical(f.key)
            if key not in voice.no_tracks:
                yield (
                    key,
                    Origin("forgotten", reason, (voice.id,), year=f.year, strength=min(1.0, f.strength)),
                )


# --- music nobody here knows ------------------------------------------------------------------------------------------


def seed_artists(voice: Voice, limit: int) -> list[str]:
    """The person's strongest artists that are in the library."""
    ranked = sorted(voice.artists.items(), key=lambda row: (-row[1], row[0]))
    return [a for a, _ in ranked if a not in voice.no_artists][:limit]


def _their_artists(sources: Sources, people: list[Voice], into: str) -> Iterator[tuple[str, Origin]]:
    """Music of the artists these people like that nobody here knows yet. Said to fit what they listen to where that's
    where the artists come from, else to be like what they like."""
    liked = {v.id: seed_artists(v, max(5, SEED_ARTISTS // max(1, len(sources.voices)))) for v in people}
    tracks = sources.catalog.by_artists(
        (a for ids in liked.values() for a in ids),
        limit_each=2 * TRACKS_EACH,
        seed=seed_for(sources.seed, into),
    )
    for voice in people:
        played = any(voice.taste.profile.window(w).of("artists") for w in ("now", "year", "earlier"))
        reason = "member_habits" if played else "similar_artist"
        for artist_id in liked[voice.id]:
            for key in tracks.get(artist_id, []):
                if sources.nobody_knows(key):
                    yield key, Origin(into, reason, (voice.id,), strength=0.9 * voice.artists[artist_id])


@pool("similar_artists")
def _similar_artists(sources: Sources) -> Iterator[tuple[str, Origin]]:
    """Unheard music of artists somebody likes, and of artists like those."""
    people = sources.voices
    yield from _their_artists(sources, people, "similar_artists")
    near = learn_similar(sources)
    if not near:
        return
    tracks = sources.catalog.by_artists(near, limit_each=TRACKS_EACH, seed=seed_for(sources.seed, "similar"))
    names = sources.catalog.artist_names(sorted({seed for _, seed in near.values()}))
    for artist_id, (likeness, seed) in sorted(near.items()):
        fans = tuple(v.id for v in people if v.artists.get(seed, 0.0) >= LIKES)
        about = {"kind": "artist", "id": seed, "label": names.get(seed, "")}
        for key in tracks.get(artist_id, []):
            if sources.nobody_knows(key):
                yield key, Origin("similar_artists", "similar_artist", fans, about, strength=likeness)


def learn_similar(sources: Sources) -> dict[str, tuple[float, str]]:
    """Ask for artists like each person's strongest ones (all in one go, and what the library said lately is kept:
    ``analysis.similar_to_each``), tell every :class:`Voice` about them (its scores use it) and return them:
    ``{artist: (likeness, the artist somebody likes)}``."""
    people = sources.voices
    if not people:
        return {}
    each = max(2, min(8, SEED_ARTISTS // len(people)))
    wanted = {v.id: [a for a in seed_artists(v, each) if _is_id(a)] for v in people}
    seeds = sorted({a for ids in wanted.values() for a in ids})
    found = analysis.similar_to_each(sources.db, [uuid.UUID(seed) for seed in seeds], limit=SIMILAR_EACH)
    likes: dict[str, dict[str, float]] = {
        seed: {str(i): float(s) for i, s in found[uuid.UUID(seed)].items() if str(i) != seed}
        for seed in seeds
    }
    out: dict[str, tuple[float, str]] = {}
    for voice in people:
        for seed in wanted[voice.id]:
            for artist_id, likeness in likes[seed].items():
                value = likeness * voice.artists.get(seed, 0.0)
                if artist_id in voice.artists or artist_id in voice.no_artists:
                    continue
                if value > voice.similar.get(artist_id, (0.0, ""))[0]:
                    voice.similar[artist_id] = (value, seed)
                if value > out.get(artist_id, (0.0, ""))[0]:
                    out[artist_id] = (value, seed)
    return out


def _is_id(value: str) -> bool:
    return not value.startswith("~")


def ids_of(key: str) -> tuple[uuid.UUID | None, uuid.UUID | None]:
    """``(track id, external recording id)`` of a recording key."""
    return split_key(key)


@pool("related_recordings")
def _related_recordings(sources: Sources) -> Iterator[tuple[str, Origin]]:
    """Other recordings of songs somebody likes: covers, live and acoustic versions, remixes (confirmed links)."""
    songs: dict[str, tuple[float, str]] = {}
    for voice in sources.voices:
        ranked = sorted(voice.works.items(), key=lambda row: (-row[1][0], row[0]))
        for work, (score, key) in ranked[: sources.each]:
            if score >= LIKES and score > songs.get(work, (0.0, ""))[0]:
                songs[work] = (score, key)
    versions = sources.catalog.versions_of(songs)
    for work, (score, known) in sorted(songs.items()):
        fans = tuple(v.id for v in sources.voices if v.works.get(work, (0.0, ""))[0] >= LIKES)
        original = sources.catalog.get(known)
        if original is None or original.track_id is None:
            continue
        about = {"kind": "track", "id": str(original.track_id), "label": original.title or ""}
        for key in versions.get(work, []):
            if key != known and sources.nobody_knows(key):
                yield (
                    key,
                    Origin("related_recordings", "related_recording", fans, about, strength=0.8 * score),
                )


@pool("discoveries")
def _discoveries(sources: Sources) -> Iterator[tuple[str, Origin]]:
    """What the Blend's discoveries found (``discover``), without what was rejected or what someone got to know since."""
    rows = sources.db.scalars(
        select(BlendDiscovery)
        .where(BlendDiscovery.blend_id == sources.blend.id, BlendDiscovery.status != "rejected")
        .order_by(BlendDiscovery.score.desc(), BlendDiscovery.recording_key)
        .limit(6 * sources.want)
    ).all()
    sources.catalog.load(r.recording_key for r in rows)
    here = {v.id for v in sources.voices}
    for row in rows:
        if row.recording_key in sources.waiting:
            continue
        if not sources.nobody_knows(row.recording_key):
            continue
        told = row.sources or {}
        members = [
            m for value in told.get("members") or [] if (m := _member(value)) in here and m is not None
        ]
        yield (
            row.recording_key,
            Origin(
                "discoveries",
                "discovery",
                tuple(members),
                told.get("seed") or None,
                strength=min(1.0, row.score),
            ),
        )


def _member(value: Any) -> uuid.UUID | None:
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


@pool("exploration")
def _exploration(sources: Sources) -> Iterator[tuple[str, Origin]]:
    """Something different: library music of artists nobody here knows, at most loosely related to anyone's taste.
    Without any taste to go by it is simply a varied pick."""
    keys = sources.catalog.sample(12 * sources.want, seed=seed_for(sources.seed, "exploration"))
    sources.catalog.load(keys)
    n = 0
    for key in keys:
        facts = sources.catalog.get(key)
        if facts is None or not sources.nobody_knows(key):
            continue
        if sources.voices:
            if any(a in v.artists or a in v.similar for a in facts.by for v in sources.voices):
                continue
            nearest = max(v.fit(facts).score for v in sources.voices)
            if any(v.genres for v in sources.voices) and not TEASE[0] <= nearest <= TEASE[1]:
                continue
        n += 1
        yield key, Origin("exploration", "exploration", strength=1 - n / (12 * sources.want + 1))


# --- both -------------------------------------------------------------------------------------------------------------


@pool("bridges")
def _bridges(sources: Sources) -> Iterator[tuple[str, Origin]]:
    """Music that connects different tastes (``taste.analysis.bridges``, decisions §6.6)."""
    if len(sources.voices) < 2:
        return
    here = {v.id for v in sources.voices}
    found = analysis.bridges(sources.db, sources.tastes, limit=50)
    artists = sources.catalog.artist_names(str(b.ref_id) for b in found if b.ref_id and b.kind != "genre")
    genres = sources.catalog.genre_names(str(b.ref_id) for b in found if b.ref_id and b.kind == "genre")
    for bridge in found:
        members = tuple(i for i in dict.fromkeys((*bridge.side_a, *bridge.side_b)) if i in here)
        seed = None
        if bridge.ref_id is not None:
            ref = str(bridge.ref_id)
            if ref in genres:
                seed = {"kind": "genre", "id": ref, "label": genres[ref]}
            elif ref in artists:
                seed = {"kind": "artist", "id": ref, "label": artists[ref]}
        for key in bridge.keys:
            yield (
                key,
                Origin("bridges", "bridge", members, seed, strength=min(1.0, max(0.0, bridge.strength))),
            )


assert set(POOLS) == set(registry.POOLS)
