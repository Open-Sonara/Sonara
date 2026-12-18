"""Where different tastes meet (decisions §6.6, spec 57.10), and which artists are like others.

A **bridge** is something in the library that connects people whose music differs: a genre that belongs to two, an artist
who works in both, a song of one genre covered in another, a remix or collaboration between artists of two people, or
recordings of one person's music that sound like another's. What tells is the library (genres, credits, versions, moods and
sound) and the participants' own profiles as ``taste.for_blend`` gave them. Nobody else's listening is ever read, also
not as "popular" or "played together" (BT9).

Two genres are **opposites** when some participants play much of the first and hardly any of the second, and others the
other way round. A genre belongs to two families when its name says so (industrial metal, electronic rock) or when it is
below one and named after the other.

**Artists like others** come from the library alone (genres, moods, credits). A playlist asks about many artists at once
(:func:`similar_to_each`): every query is made once for all of them, and the answers are kept in the worker's memory for
an hour at most, by artist, until the library changes (spec 57.38). Nothing about who asked is kept.

Everything here is about the whole library: call it from a job, or inside ``analysis.whole_library``, never in someone's
restricted session (BT1). Callers filter for the person asking.
"""

from __future__ import annotations

import re
import threading
import time
import uuid
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from itertools import combinations
from math import log, sqrt
from statistics import fmean
from typing import Any

from sqlalchemy import Text, and_, case, cast, func, select
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.models import (
    Artist,
    CompositionGenre,
    Genre,
    MetadataLock,
    RecordingArtistCredit,
    RecordingRelationship,
    RecordingVersionAssignment,
    Track,
    TrackArtist,
    TrackGenre,
    TrackMood,
)
from sonara.services import restrictions, statistics
from sonara.services.blend import config
from sonara.services.blend.taste.build import Catalog, Known
from sonara.services.blend.taste.document import MemberTaste
from sonara.services.blend.taste.fit import Fit, alike
from sonara.services.metadata import categories
from sonara.services.metadata.genres import genre_key

__all__ = [
    "ENJOYED",
    "MIN_CONFIDENCE",
    "Bridge",
    "bridges",
    "library_stamp",
    "similar_artists",
    "similar_to_each",
]

MIN_CONFIDENCE = 0.5  # 50 plays or 10 likes: below that nobody's taste is "different"
ENJOYED = 0.25  # an affinity from here on counts as liking it
MUCH = 0.12  # a genre is someone's from this part of their music on
HARDLY = 0.04
PAIRS = 6  # pairs of opposite genres looked at
CANDIDATES = 400  # recordings looked at per pair
SHOWN = 10  # recordings per bridge
OWN = 150  # of each person's strongest recordings
LIKES_ARTIST = 0.3  # against the artist someone plays most (``Fit.artists``)
NAMED_ARTISTS = 100
NEAR = 0.75  # how alike recordings must sound
NOT_ARTISTS = ("various artists", "various", "va", "unknown artist")

_WORDS = re.compile(r"[^\W_]+")


@dataclass(frozen=True)
class Bridge:
    """Something that connects two tastes: ``kind`` (``genre``, ``artist``, ``cover``, ``remix``, ``collaboration``,
    ``sound``), recordings (keys) that show it, and the member ids on each side.

    ``evidence``: ``genres`` (the two it connects, as ids, side a's first), and by kind ``artists`` (collaboration: one of
    each side), ``work_id`` (cover), ``moods`` (slugs) and ``features`` (sound: what is alike)."""

    kind: str
    keys: tuple[str, ...]
    side_a: tuple[uuid.UUID, ...]
    side_b: tuple[uuid.UUID, ...]
    ref_id: uuid.UUID | None = None  # the genre or artist
    strength: float = 0.0
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Opposites:
    """Two top-level genres and who plays much of one and hardly any of the other."""

    a: uuid.UUID
    b: uuid.UUID
    side_a: tuple[uuid.UUID, ...]
    side_b: tuple[uuid.UUID, ...]
    weight: float


def opposites(tastes: Mapping[uuid.UUID, MemberTaste]) -> list[Opposites]:
    """Pairs of genres that divide these people, the clearest first."""
    shares = {i: t.profile.blended("genres") for i, t in tastes.items()}
    shares = {i: s for i, s in shares.items() if s}
    liked = sorted({g for s in shares.values() for g, v in s.items() if v >= MUCH})
    out = []
    for a, b in combinations(liked, 2):
        one = [i for i, s in shares.items() if s.get(a, 0.0) >= MUCH and s.get(b, 0.0) <= HARDLY]
        other = [i for i, s in shares.items() if s.get(b, 0.0) >= MUCH and s.get(a, 0.0) <= HARDLY]
        if one and other:
            weight = sqrt(fmean(shares[i][a] for i in one) * fmean(shares[i][b] for i in other))
            out.append(
                Opposites(
                    uuid.UUID(a), uuid.UUID(b), tuple(sorted(one)), tuple(sorted(other)), round(weight, 4)
                )
            )
    return sorted(out, key=lambda o: (-o.weight, str(o.a), str(o.b)))[:PAIRS]


class Families:
    """The top-level genres each genre belongs to: the one above it, and those its name is made of."""

    def __init__(self, db: Session, catalog: Catalog) -> None:
        keys = catalog.index.keys
        self.of: dict[uuid.UUID, frozenset[uuid.UUID]] = {}
        for genre_id, name in db.execute(select(Genre.id, Genre.name)).all():
            found = {catalog.root(genre_id)}
            words = _WORDS.findall(name.casefold())
            for size in range(1, len(words)):
                for start in range(len(words) - size + 1):
                    part = keys.get(genre_key(" ".join(words[start : start + size])))
                    if part is not None:
                        found.add(catalog.root(part))
            self.of[genre_id] = frozenset(found)

    def members(self, family: uuid.UUID) -> set[uuid.UUID]:
        return {g for g, of in self.of.items() if family in of}

    def widened(self, known: Known) -> Known:
        """A recording with every family of its genres as a top-level genre."""
        found = {f for g in (*known.genres, *known.subgenres) for f in self.of.get(uuid.UUID(g), ())}
        return replace(known, genres=sorted({*known.genres, *map(str, found)}))


def _sql_sides(first: set[uuid.UUID], second: set[uuid.UUID], *, only: Iterable[uuid.UUID] = ()) -> Any:
    """``(track_id, a, b)``: the available library tracks with a genre of either family, and which of the two they have."""
    t, tg = Track.__table__, TrackGenre.__table__
    wanted = first | second
    scope = (
        select(tg.c.track_id)
        .join(t, t.c.id == tg.c.track_id)
        .where(in_values(tg.c.genre_id, list(wanted)), t.c.available.is_(True), t.c.deleted_at.is_(None))
    )
    mine = list(only)
    if mine:
        scope = scope.where(in_values(t.c.id, mine))
    pairs = statistics.effective_genres(scope)
    return (
        select(
            pairs.c.track_id.label("track_id"),
            func.bool_or(in_values(pairs.c.genre_id, list(first))).label("a"),
            func.bool_or(in_values(pairs.c.genre_id, list(second))).label("b"),
        )
        .where(in_values(pairs.c.genre_id, list(wanted)))
        .group_by(pairs.c.track_id)
        .cte("sides", nesting=False)
    )


class _Search:
    """One call of :func:`bridges`."""

    def __init__(self, db: Session, tastes: Mapping[uuid.UUID, MemberTaste], catalog: Catalog | None) -> None:
        self.db = db
        self.catalog = catalog if catalog is not None else Catalog(db)
        self.families = Families(db, self.catalog)
        self.tastes = tastes
        self.fits = {i: Fit(t.profile) for i, t in tastes.items()}
        self.mine = {
            i: {a.key: a.score for a in t.profile.affinities[:OWN] if a.score >= ENJOYED and a.track_id}
            for i, t in tastes.items()
        }
        self.known_tracks = list({uuid.UUID(k[2:]) for keys in self.mine.values() for k in keys})
        self.found: list[Bridge] = []

    # --- helpers ---

    def facts(self, ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Known]:
        """What is known about these recordings, without those someone here doesn't want."""
        found = self.catalog.tracks(ids)
        return {
            i: self.families.widened(k)
            for i, k in found.items()
            if not any(f.disliked(f"t:{i}", k) for f in self.fits.values())
        }

    def fit(self, side: Sequence[uuid.UUID], known: Known) -> float:
        scores = [found.score for i in side if (found := self.fits[i].of(known)) is not None]
        return fmean(scores) if scores else 0.0

    def both(self, o: Opposites, known: Known) -> float:
        return sqrt(self.fit(o.side_a, known) * self.fit(o.side_b, known))

    def add(
        self,
        kind: str,
        ids: Iterable[uuid.UUID],
        sides: tuple[Sequence[uuid.UUID], Sequence[uuid.UUID]],
        strength: float,
        *,
        ref_id: uuid.UUID | None = None,
        **evidence: Any,
    ) -> None:
        keys = tuple(f"t:{i}" for i in ids)
        if keys and strength > 0:
            self.found.append(
                Bridge(
                    kind,
                    keys,
                    tuple(sides[0]),
                    tuple(sides[1]),
                    ref_id,
                    round(min(1.0, strength), 4),
                    evidence,
                )
            )

    # --- what divides them, and what has both ---

    def genres(self, o: Opposites) -> None:
        first, second = self.families.members(o.a), self.families.members(o.b)
        sides = _sql_sides(first, second)
        own = in_values(sides.c.track_id, self.known_tracks) if self.known_tracks else None
        order: list[Any] = [
            func.md5(cast(sides.c.track_id, Text))
        ]  # no favorites: neither the newest nor the first ones
        if own is not None:
            order.insert(0, case((own, 0), else_=1))
        ids = self.db.scalars(
            select(sides.c.track_id).where(sides.c.a, sides.c.b).order_by(*order).limit(CANDIDATES)
        ).all()
        hybrid = {str(g) for g in first & second}
        groups: dict[str | None, list[tuple[float, uuid.UUID]]] = defaultdict(list)
        for track_id, known in self.facts(ids).items():
            score = self.both(o, known)
            both = [g for g in known.subgenres if g in hybrid]
            for genre in both:
                groups[genre].append((score, track_id))
            if not both:
                groups[None].append((score, track_id))
        for group, rows in groups.items():
            rows.sort(key=lambda r: (-r[0], str(r[1])))
            best = rows[:SHOWN]
            self.add("genre", [t for _, t in best], (o.side_a, o.side_b), fmean(s for s, _ in best),
                     ref_id=uuid.UUID(group) if group else None, genres=[str(o.a), str(o.b)])  # fmt: skip
        self._artists(o, sides)
        self._covers(o, sides, first, second)

    def _artists(self, o: Opposites, sides: Any) -> None:
        """Artists who made music in both genres."""
        credited = statistics.credited_artists(select(sides.c.track_id))
        artist = Artist.__table__
        one = func.count().filter(and_(sides.c.a, ~sides.c.b))
        other = func.count().filter(and_(sides.c.b, ~sides.c.a))
        rows = self.db.execute(
            select(credited.c.artist_id, one, other)
            .join(sides, sides.c.track_id == credited.c.track_id)
            .join(artist, artist.c.id == credited.c.artist_id)
            .where(func.lower(artist.c.name).not_in(NOT_ARTISTS))
            .group_by(credited.c.artist_id)
            .having(one >= 1, other >= 1, one + other >= 3)
            .order_by(func.least(one, other).desc(), credited.c.artist_id)
            .limit(20)
        ).all()
        if not rows:
            return
        place = (
            func.row_number()
            .over(
                partition_by=(credited.c.artist_id, sides.c.a),
                order_by=func.md5(cast(sides.c.track_id, Text)),
            )
            .label("place")
        )
        ranked = (
            select(credited.c.artist_id, sides.c.track_id, sides.c.a, place)
            .join(sides, sides.c.track_id == credited.c.track_id)
            .where(credited.c.artist_id.in_([r[0] for r in rows]), sides.c.a != sides.c.b)
            .subquery()
        )
        tracks: dict[tuple[uuid.UUID, bool], list[uuid.UUID]] = defaultdict(list)
        for artist_id, track_id, is_a, _ in self.db.execute(select(ranked).where(ranked.c.place <= 20)):
            tracks[(artist_id, is_a)].append(track_id)
        facts = self.facts([t for ids in tracks.values() for t in ids])
        for artist_id, n, m in rows:
            halves = []
            for is_a, side in ((True, o.side_a), (False, o.side_b)):
                half = [(self.fit(side, facts[t]), t) for t in tracks[(artist_id, is_a)] if t in facts]
                halves.append(sorted(half, key=lambda r: (-r[0], str(r[1])))[: SHOWN // 2])
            if not all(halves):
                continue
            balance = 0.6 + 0.8 * min(n, m) / (
                n + m
            )  # an artist with one track on the other side is less of a bridge
            strength = sqrt(halves[0][0][0] * halves[1][0][0]) * balance
            self.add("artist", [t for half in halves for _, t in half], (o.side_a, o.side_b), strength,
                     ref_id=artist_id, genres=[str(o.a), str(o.b)])  # fmt: skip

    def _covers(self, o: Opposites, sides: Any, first: set[uuid.UUID], second: set[uuid.UUID]) -> None:
        """Songs of one genre recorded in the other: two recordings of a song (confirmed links only), or a song whose own
        genres differ from those of a recording of it."""
        r = RecordingRelationship.__table__
        confirmed = (
            select(r.c.composition_id, r.c.track_id, sides.c.a, sides.c.b)
            .join(sides, sides.c.track_id == r.c.track_id)
            .where(r.c.kind == "recording_of", r.c.status == "confirmed", sides.c.a != sides.c.b)
            .cte("performed")
        )
        x, y = confirmed.alias("x"), confirmed.alias("y")
        songs: dict[uuid.UUID, tuple[uuid.UUID | None, uuid.UUID | None]] = {}
        for song, one, other in self.db.execute(
            select(x.c.composition_id, x.c.track_id, y.c.track_id)
            .join(y, and_(y.c.composition_id == x.c.composition_id, x.c.a, y.c.b))
            .order_by(x.c.composition_id, x.c.track_id, y.c.track_id)
            .limit(CANDIDATES)
        ):
            songs.setdefault(song, (one, other))
        own = CompositionGenre.__table__
        of = (
            select(
                own.c.composition_id.label("song"),
                func.bool_or(in_values(own.c.genre_id, list(first))).label("a"),
                func.bool_or(in_values(own.c.genre_id, list(second))).label("b"),
            )
            .group_by(own.c.composition_id)
            .subquery()
        )
        for song, track_id, is_a in self.db.execute(
            select(confirmed.c.composition_id, confirmed.c.track_id, confirmed.c.a)
            .join(of, of.c.song == confirmed.c.composition_id)
            .where(of.c.a != of.c.b, of.c.a != confirmed.c.a)
            .order_by(confirmed.c.composition_id, confirmed.c.track_id)
            .limit(CANDIDATES)
        ):
            songs.setdefault(song, (track_id, None) if is_a else (None, track_id))
        facts = self.facts([t for pair in songs.values() for t in pair if t is not None])
        # where only the song itself is of the other genre, that genre speaks for the recording that isn't there
        alone = [self.fit(side, Known(genres=[str(g)])) for side, g in ((o.side_a, o.a), (o.side_b, o.b))]
        for song, pair in songs.items():
            if any(t is not None and t not in facts for t in pair):
                continue
            scores = [self.fit(side, facts[t]) if t is not None else 0.8 * alone[n]
                      for n, (side, t) in enumerate(zip((o.side_a, o.side_b), pair, strict=True))]  # fmt: skip
            self.add("cover", [t for t in pair if t is not None], (o.side_a, o.side_b), sqrt(scores[0] * scores[1]),
                     genres=[str(o.a), str(o.b)], work_id=str(song))  # fmt: skip

    def sounds(self, o: Opposites) -> None:
        """What one side likes that has the energy, tempo and mood of what the other plays."""
        for likes, sounds, genres in (
            (o.side_a, o.side_b, [o.a, o.b]),
            (o.side_b, o.side_a, [o.b, o.a]),
        ):
            average = [self.fits[i].sound for i in sounds if self.fits[i].sound]
            if not average:
                continue
            names = set.intersection(*(set(s) for s in average))
            target = {n: fmean(s[n] for s in average) for n in names}
            enjoyed: dict[str, float] = defaultdict(float)
            for i in likes:
                for key, score in self.mine[i].items():
                    enjoyed[key] = max(enjoyed[key], score)
            for i in sounds:
                for a in self.tastes[i].profile.affinities:
                    enjoyed.pop(a.key, None)  # they know it already
            rows: list[tuple[float, uuid.UUID]] = []
            moods: dict[str, int] = defaultdict(int)
            features: set[str] = set()
            for track_id, known in self.facts(uuid.UUID(k[2:]) for k in enjoyed).items():
                like = alike(known.sound, target)
                if like is None or like < NEAR or len(known.sound.keys() & target.keys()) < 2:
                    continue
                theirs = [
                    m for m in known.moods if any(self.fits[i].moods.get(m, 0) >= Fit.GOOD for i in sounds)
                ]
                if known.moods and not theirs and any(self.fits[i].moods for i in sounds):
                    continue
                for mood in theirs:
                    moods[mood] += 1
                features |= known.sound.keys() & target.keys()
                rows.append((like * sqrt(enjoyed[f"t:{track_id}"]), track_id))
            rows.sort(key=lambda r: (-r[0], str(r[1])))
            if len(rows) >= 2:
                best = rows[:SHOWN]
                self.add("sound", [t for _, t in best], (likes, sounds), 0.8 * fmean(s for s, _ in best),
                         genres=[str(g) for g in genres], features=sorted(features),
                         moods=sorted(moods, key=lambda m: (-moods[m], m))[:5])  # fmt: skip

    # --- between artists ---

    def between(self) -> None:
        """Remixes and collaborations that bring together an artist of one participant and an artist of another."""
        favorites = {
            i: {a for a, v in sorted(f.artists.items(), key=lambda r: (-r[1], r[0]))[:NAMED_ARTISTS]
                if v >= LIKES_ARTIST and a not in f.not_artists}
            for i, f in self.fits.items()
        }  # fmt: skip
        wanted = {a for found in favorites.values() for a in found}
        if len(wanted) < 2:
            return
        ids = _uuids(wanted)
        t, link, credit = Track.__table__, TrackArtist.__table__, RecordingArtistCredit.__table__
        here = (t.c.available.is_(True), t.c.deleted_at.is_(None))
        together: dict[uuid.UUID, dict[str, None]] = defaultdict(dict)
        several = (
            select(link.c.track_id)
            .where(in_values(link.c.artist_id, ids), link.c.role.in_(statistics.ARTIST_ROLES))
            .group_by(link.c.track_id)
            .having(func.count(link.c.artist_id.distinct()) > 1)
            .order_by(func.md5(cast(link.c.track_id, Text)))
            .limit(CANDIDATES * 2)
        )
        for track_id, artist_id in self.db.execute(
            select(link.c.track_id, link.c.artist_id)
            .join(t, t.c.id == link.c.track_id)
            .where(link.c.track_id.in_(several), in_values(link.c.artist_id, ids), *here,
                   link.c.role.in_(statistics.ARTIST_ROLES))
            .order_by(link.c.track_id, link.c.position)
        ):  # fmt: skip
            together[track_id][str(artist_id)] = None
        remixed: dict[uuid.UUID, uuid.UUID] = {}
        for track_id, artist_id in self.db.execute(
            select(credit.c.track_id, credit.c.artist_id)
            .join(t, t.c.id == credit.c.track_id)
            .where(credit.c.role == "remixer", in_values(credit.c.artist_id, ids), *here)
            .order_by(func.md5(cast(credit.c.track_id, Text)))
            .limit(CANDIDATES * 2)
        ):
            remixed.setdefault(track_id, artist_id)
        facts = self.facts({*together, *remixed})

        def side(of: str, without: str) -> tuple[uuid.UUID, ...]:
            return tuple(sorted(i for i, found in favorites.items() if of in found and without not in found))

        def strength(one: str, other: str, sides: tuple[Sequence[uuid.UUID], Sequence[uuid.UUID]]) -> float:
            liked = [
                fmean(self.fits[i].artists[a] for i in s) for a, s in zip((one, other), sides, strict=True)
            ]
            return 0.9 * sqrt(liked[0] * liked[1])

        pairs: dict[tuple[str, str], list[uuid.UUID]] = defaultdict(list)
        for track_id, artists in together.items():
            if track_id in facts and track_id not in remixed:
                for one, other in combinations(sorted(artists), 2):
                    pairs[(one, other)].append(track_id)
        for (one, other), track_ids in pairs.items():
            sides = side(one, other), side(other, one)
            if all(sides):
                self.add("collaboration", track_ids[:SHOWN], sides, strength(one, other, sides),
                         artists=[one, other])  # fmt: skip
        remixes: dict[tuple[str, str], list[uuid.UUID]] = defaultdict(list)
        for track_id, remixer in remixed.items():
            if track_id in facts:
                for performer in facts[track_id].artists:
                    if performer in wanted and performer != str(remixer):
                        remixes[(performer, str(remixer))].append(track_id)
        for (performer, by), track_ids in remixes.items():
            sides = side(performer, by), side(by, performer)
            if all(sides):
                self.add("remix", track_ids[:SHOWN], sides, strength(performer, by, sides), ref_id=uuid.UUID(by),
                         artists=[performer, by])  # fmt: skip


def _uuids(values: Iterable[str]) -> list[uuid.UUID]:
    out = []
    for value in values:
        try:
            out.append(uuid.UUID(value))
        except ValueError:
            continue
    return out


def bridges(
    db: Session,
    tastes: Mapping[uuid.UUID, MemberTaste],
    *,
    limit: int = 50,
    catalog: Catalog | None = None,
) -> list[Bridge]:
    """What connects the participants' tastes, strongest first (for generation, mode ``experimental``, and the analysis).
    People whose profile says too little count on no side. Empty when nobody's taste differs, or nothing connects them."""
    ready = {i: t for i, t in tastes.items() if not t.missing and t.confidence >= MIN_CONFIDENCE}
    if len(ready) < 2 or limit < 1:
        return []
    search = _Search(db, ready, catalog)
    advanced = config.settings(db).advanced_analysis  # (off: genres and artists only)
    for pair in opposites(ready):
        search.genres(pair)
        if advanced:
            search.sounds(pair)
    search.between()
    kinds: dict[str, int] = defaultdict(int)
    seen: set[tuple[Any, ...]] = set()
    out: list[Bridge] = []
    most = max(3, limit // 3)  # of one kind
    for bridge in sorted(search.found, key=lambda b: (-b.strength, b.kind, b.keys)):
        # (the same genre, artist or recordings for another pair of genres: the strongest one stays)
        same = (bridge.kind, bridge.ref_id or bridge.keys)
        if same in seen or kinds[bridge.kind] >= most:
            continue
        seen.add(same)
        kinds[bridge.kind] += 1
        out.append(bridge)
        if len(out) == limit:
            break
    return out


# --- artists like others --------------------------------------------------------------------------------------------

SEED_GENRES = 12
CLOSER = 250  # artists looked at more closely
MOOD_TRACKS = 8  # per artist
KEPT_S = 3600  # how long :func:`similar_to_each` keeps an answer, unless the library changes first
KEPT_MOST = 20_000  # answers kept per process


def similar_artists(
    db: Session, artist_ids: Iterable[uuid.UUID], *, limit: int = 50, catalog: Catalog | None = None
) -> dict[uuid.UUID, float]:
    """Artists of the library like these, 0 to 1 (strongest first), from genres, moods and credits: shared tracks, remixes
    and covers of each other. Never from anyone's listening. The artists asked about aren't in it."""
    seeds = frozenset(artist_ids)
    if not seeds or limit < 1:
        return {}
    return _Alike(db, catalog).answers([seeds], limit)[seeds]


def similar_to_each(
    db: Session, artist_ids: Iterable[uuid.UUID], *, limit: int = 50
) -> dict[uuid.UUID, dict[uuid.UUID, float]]:
    """:func:`similar_artists` of each of these artists on its own: the same answers, with every query made once for all of
    them, and kept in this process for a while (:class:`_Kept`), so a playlist's search for discoveries, its plan and the
    next jobs ask the library only once. In someone's restricted session nothing is kept or taken from what is."""
    wanted = list(dict.fromkeys(artist_ids))
    if not wanted or limit < 1:
        return {a: {} for a in wanted}
    if restrictions.current(db) is not None:
        found = _Alike(db, None).answers([frozenset((a,)) for a in wanted], limit)
        return {a: found[frozenset((a,))] for a in wanted}
    stamp = library_stamp(db)
    kept = _KEPT.get(stamp, [(a, limit) for a in wanted])
    missing = [a for a in wanted if (a, limit) not in kept]
    if missing:
        found = _Alike(db, None).answers([frozenset((a,)) for a in missing], limit)
        new = {(a, limit): found[frozenset((a,))] for a in missing}
        _KEPT.put(stamp, new)
        kept.update(new)
    return {a: dict(kept[(a, limit)]) for a in wanted}


def library_stamp(db: Session) -> tuple[Any, ...]:
    """What changes when the answer of :func:`similar_artists` may: how many rows the tables it reads have, and when the
    latest of them was written. Tracks added, removed or edited, artists and genres merged (one of them goes), renamed
    or moved, and changes to genres, moods, credits, versions and links of recordings."""
    t = Track.__table__
    parts: list[Any] = [
        select(func.count()).select_from(t).where(t.c.available.is_(True), t.c.deleted_at.is_(None)),
        select(func.max(t.c.updated_at)),
    ]
    for model, column in (
        (Artist, "updated_at"), (Genre, "updated_at"), (TrackGenre, "created_at"), (TrackArtist, None),
        (RecordingArtistCredit, "created_at"), (RecordingRelationship, "updated_at"), (TrackMood, "created_at"),
        (RecordingVersionAssignment, "updated_at"), (MetadataLock, None),
    ):  # fmt: skip
        table = model.__table__
        parts.append(select(func.count()).select_from(table))
        if column is not None:
            parts.append(select(func.max(table.c[column])))
    return tuple(db.execute(select(*(p.scalar_subquery() for p in parts))).one())


class _Kept:
    """What :func:`similar_to_each` found, in this process's memory: ``(artist, limit) → {artist like it: likeness}``. Only
    what the library says (genres, moods, credits): nothing about who asked, for which Blend, or what anyone plays.
    Everything goes when :func:`library_stamp` changes, an answer after ``KEPT_S``, the oldest beyond ``KEPT_MOST``. It
    needs no Redis: each worker process keeps its own."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._stamp: tuple[Any, ...] | None = None
        self._answers: dict[tuple[uuid.UUID, int], tuple[float, dict[uuid.UUID, float]]] = {}

    def get(
        self, stamp: tuple[Any, ...], keys: Iterable[tuple[uuid.UUID, int]]
    ) -> dict[tuple[uuid.UUID, int], dict[uuid.UUID, float]]:
        now = time.monotonic()
        with self._lock:
            if stamp != self._stamp:
                self._stamp, self._answers = stamp, {}
            out = {}
            for key in keys:
                kept = self._answers.get(key)
                if kept is not None and now - kept[0] < KEPT_S:
                    out[key] = kept[1]
            return out

    def put(
        self, stamp: tuple[Any, ...], answers: Mapping[tuple[uuid.UUID, int], dict[uuid.UUID, float]]
    ) -> None:
        now = time.monotonic()
        with self._lock:
            if stamp != self._stamp:
                self._stamp, self._answers = stamp, {}
            for key, answer in answers.items():
                self._answers.pop(key, None)
                self._answers[key] = (now, dict(answer))
            while len(self._answers) > KEPT_MOST:
                self._answers.pop(next(iter(self._answers)))

    def clear(self) -> None:
        with self._lock:
            self._stamp, self._answers = None, {}

    def __len__(self) -> int:
        return len(self._answers)


_KEPT = _Kept()


class _Alike:
    """:func:`similar_artists` for several groups of seed artists at once: each query made once for all of them, every
    group's answer the same as if it were asked alone."""

    def __init__(self, db: Session, catalog: Catalog | None) -> None:
        self.db = db
        self.catalog = catalog if catalog is not None else Catalog(db)

    def answers(
        self, groups: Sequence[frozenset[uuid.UUID]], limit: int
    ) -> dict[frozenset[uuid.UUID], dict[uuid.UUID, float]]:
        db, catalog = self.db, self.catalog
        out: dict[frozenset[uuid.UUID], dict[uuid.UUID, float]] = {g: {} for g in groups}
        t, tg, artist = Track.__table__, TrackGenre.__table__, Artist.__table__
        here = (t.c.available.is_(True), t.c.deleted_at.is_(None))

        everyone = statistics.credited_artists()
        seeds = list({a for g in out for a in g})
        of_seed: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
        for artist_id, track_id in db.execute(
            select(everyone.c.artist_id, t.c.id)
            .join(t, t.c.id == everyone.c.track_id)
            .where(in_values(everyone.c.artist_id, seeds), *here)
        ):
            of_seed[artist_id].append(track_id)
        seed_tracks = {g: {i for a in g for i in of_seed.get(a, ())} for g in out}
        groups = [g for g in out if seed_tracks[g]]
        if not groups:
            return out
        read = {g: list(seed_tracks[g])[:5000] for g in groups}
        catalog.tracks(i for g in groups for i in read[g])
        genres: dict[frozenset[uuid.UUID], dict[str, float]] = {}
        moods: dict[frozenset[uuid.UUID], dict[str, float]] = {}
        for g in groups:
            genres[g], moods[g] = defaultdict(float), defaultdict(float)
            for known in catalog.tracks(read[g]).values():
                for x in known.subgenres or known.genres:
                    genres[g][x] += 1.0 / len(known.subgenres or known.genres)
                for m in known.moods:
                    moods[g][m] += 1.0 / len(known.moods)
        linked = _credited_together(db, {g: seed_tracks[g] for g in groups})

        # a genre half the library has says little about who is like whom
        weights: dict[frozenset[uuid.UUID], dict[str, float]] = {g: {} for g in groups}
        asked = _uuids({x for g in groups for x in genres[g]})
        if asked:
            spread: dict[uuid.UUID, int] = dict(
                db.execute(
                    select(tg.c.genre_id, func.count(tg.c.track_id.distinct()))
                    .where(in_values(tg.c.genre_id, asked))
                    .group_by(tg.c.genre_id)
                ).all()
            )
            total = db.scalar(select(func.count()).select_from(t).where(*here)) or 1
            for g in groups:
                found = {
                    x: n * log(1 + total / max(1, spread.get(uuid.UUID(x), 1))) for x, n in genres[g].items()
                }
                weights[g] = dict(sorted(found.items(), key=lambda r: (-r[1], r[0]))[:SEED_GENRES])
        # how many tracks each artist has in each of those genres (a track's effective genres are among its own, so
        # for every genre counted here it is in the scope of each group that asks for that genre)
        in_genre: dict[str, list[tuple[uuid.UUID, float]]] = defaultdict(list)
        chosen = _uuids({x for g in groups for x in weights[g]})
        if chosen:
            scope = (
                select(tg.c.track_id)
                .join(t, t.c.id == tg.c.track_id)
                .where(in_values(tg.c.genre_id, chosen), *here)
            )
            effective = statistics.effective_genres(scope)
            credited = statistics.credited_artists(scope)
            tracks = func.count(effective.c.track_id.distinct())
            for artist_id, genre_id, n in db.execute(
                select(credited.c.artist_id, effective.c.genre_id, tracks)
                .join(effective, effective.c.track_id == credited.c.track_id)
                .where(in_values(effective.c.genre_id, chosen))
                .group_by(credited.c.artist_id, effective.c.genre_id)
            ):
                in_genre[str(genre_id)].append((artist_id, float(n)))
        named = set(db.scalars(select(artist.c.id).where(func.lower(artist.c.name).in_(NOT_ARTISTS))))

        shares: dict[frozenset[uuid.UUID], dict[uuid.UUID, dict[str, float]]] = {}
        closest: dict[frozenset[uuid.UUID], list[uuid.UUID]] = {}
        for g in groups:
            shares[g] = defaultdict(dict)
            for x in weights[g]:
                for artist_id, n in in_genre.get(x, ()):
                    shares[g][artist_id][x] = n
            rough = {
                a: sum(weights[g][x] * min(n, 5.0) for x, n in found.items())
                for a, found in shares[g].items()
            }
            for a, by in linked[g].items():
                rough[a] = rough.get(a, 0.0) + 100 * by
            others = [a for a in rough if a not in g and a not in named]
            closest[g] = sorted(others, key=lambda a: (-rough[a], str(a)))[: max(CLOSER, limit * 2)]
        looked_at = list({a for g in groups for a in closest[g]})
        if not looked_at:
            return out
        credited = statistics.credited_artists()
        theirs: dict[uuid.UUID, list[uuid.UUID]] = defaultdict(list)
        counts: dict[uuid.UUID, int] = {}
        place = func.row_number().over(
            partition_by=credited.c.artist_id, order_by=func.md5(cast(credited.c.track_id, Text))
        )
        many = func.count().over(partition_by=credited.c.artist_id)
        ranked = (
            select(credited.c.artist_id, credited.c.track_id, place.label("place"), many.label("many"))
            .join(t, t.c.id == credited.c.track_id)
            .where(in_values(credited.c.artist_id, looked_at), *here)
            .subquery()
        )
        for artist_id, track_id, _, n in db.execute(select(ranked).where(ranked.c.place <= MOOD_TRACKS)):
            theirs[artist_id].append(track_id)
            counts[artist_id] = int(n)
        mooded = {a for g in groups if moods[g] for a in closest[g]}
        by_track = (
            categories.effective_moods(db, [i for a in theirs if a in mooded for i in theirs[a]])
            if mooded
            else {}
        )

        for g in groups:
            out[g] = self._likeness(
                closest[g], weights[g], shares[g], counts, moods[g], theirs, by_track, linked[g], limit
            )
        return out

    def _likeness(
        self, closest: Sequence[uuid.UUID], weights: Mapping[str, float], shares: Mapping[uuid.UUID, Mapping[str, float]],
        counts: Mapping[uuid.UUID, int], moods: Mapping[str, float], theirs: Mapping[uuid.UUID, Sequence[uuid.UUID]],
        by_track: Mapping[uuid.UUID, Sequence[uuid.UUID]], linked: Mapping[uuid.UUID, float], limit: int,
    ) -> dict[uuid.UUID, float]:  # fmt: skip
        out: dict[uuid.UUID, float] = {}
        mood_total = sum(moods.values())
        for a in closest:
            parts: list[tuple[float, float]] = []
            if weights:
                n = max(counts.get(a, 0), 1)
                found = shares.get(a, {})
                # of the seeds' genres, how many this artist has, and of this artist's tracks, how many are in them
                covered = sum(weights[g] for g in found) / sum(weights.values())
                inside = min(1.0, sum(found.values()) / n)
                parts.append((0.75, sqrt(covered * inside)))
            if moods:
                mine: dict[str, float] = defaultdict(float)
                for track_id in theirs.get(a, ()):
                    slugs = [s for m in by_track.get(track_id, ()) if (s := self.catalog.mood(m)) is not None]
                    for s in slugs:
                        mine[s] += 1.0 / len(slugs)
                if mine:
                    n_mine = sum(mine.values())
                    parts.append(
                        (0.25, sum(min(mine[s] / n_mine, moods[s] / mood_total) for s in mine if s in moods))
                    )
            like = sum(w * s for w, s in parts) / sum(w for w, _ in parts) if parts else 0.0
            like = 1 - (1 - like) * (1 - linked.get(a, 0.0))
            if like >= 0.1:
                out[a] = round(like, 4)
        return dict(sorted(out.items(), key=lambda r: (-r[1], str(r[0])))[:limit])


def _credited_together(
    db: Session, tracks: Mapping[frozenset[uuid.UUID], set[uuid.UUID]]
) -> dict[frozenset[uuid.UUID], dict[uuid.UUID, float]]:
    """Who worked with each group of artists (``tracks``: their tracks): 0.5 for a track together or a remix of theirs,
    0.4 for a track they remixed or that names them as its original artist, 0.35 for another recording of one of their
    songs (confirmed links)."""
    link, credit, r = (m.__table__ for m in (TrackArtist, RecordingArtistCredit, RecordingRelationship))
    every_track = list({i for ids in tracks.values() for i in ids})
    seeds = list({a for g in tracks for a in g})
    recorded = (r.c.kind == "recording_of", r.c.status == "confirmed")

    # track → who else is credited on it, or remixed it
    together: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    for track_id, artist_id in db.execute(
        select(link.c.track_id, link.c.artist_id)
        .where(in_values(link.c.track_id, every_track), link.c.role.in_(statistics.ARTIST_ROLES))
        .union(
            select(credit.c.track_id, credit.c.artist_id).where(
                in_values(credit.c.track_id, every_track), credit.c.role == "remixer"
            )
        )
    ):
        together[track_id].add(artist_id)
    # artist → tracks they remixed or that name them as their original artist
    did: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)
    theirs = select(credit.c.artist_id, credit.c.track_id).where(
        in_values(credit.c.artist_id, seeds), credit.c.role.in_(("remixer", "original_artist"))
    )
    for artist_id, track_id in db.execute(theirs):
        did[artist_id].add(track_id)
    by: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)  # track → whose it is
    if did:
        by_them = statistics.credited_artists(select(theirs.subquery().c.track_id))
        for track_id, artist_id in db.execute(select(by_them.c.track_id, by_them.c.artist_id).distinct()):
            by[track_id].add(artist_id)
    songs: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)  # track → the songs it's a recording of
    for track_id, song in db.execute(
        select(r.c.track_id, r.c.composition_id).where(in_values(r.c.track_id, every_track), *recorded)
    ):
        songs[track_id].add(song)
    versions: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)  # song → its recordings
    performers: dict[uuid.UUID, set[uuid.UUID]] = defaultdict(set)  # recording → who it's by
    every_song = list({s for found in songs.values() for s in found})
    if every_song:
        of_songs = select(r.c.composition_id, r.c.track_id).where(
            in_values(r.c.composition_id, every_song), *recorded
        )
        for song, track_id in db.execute(of_songs):
            versions[song].add(track_id)
        others = statistics.credited_artists(select(of_songs.subquery().c.track_id))
        for track_id, artist_id in db.execute(select(others.c.track_id, others.c.artist_id).distinct()):
            performers[track_id].add(artist_id)

    out: dict[frozenset[uuid.UUID], dict[uuid.UUID, float]] = {}
    for group, mine in tracks.items():
        found: dict[uuid.UUID, float] = {}
        covered = {s for i in mine for s in songs.get(i, ())}
        for ids, value in (
            ((a for i in mine for a in together.get(i, ())), 0.5),
            ((a for s in group for i in did.get(s, ()) for a in by.get(i, ())), 0.4),
            ((a for s in covered for i in versions.get(s, ()) for a in performers.get(i, ())), 0.35),
        ):
            for a in ids:
                if a is not None and a not in group:
                    found[a] = max(found.get(a, 0.0), value)
        out[group] = found
    return out
