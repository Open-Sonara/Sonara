"""Choosing the tracks (decisions §7.1 to §7.5): whoever is furthest behind their share gets the next pick, from the source
the mode wants most at that point, as long as the limits allow it.

In this order: what must stay (pins; at most ``turnover.max`` percent may change), then the new playlist. Limits per artist and
album, one version of a song and one release of a recording hold for everything that is generated; what people added
counts toward them but always stays. When the sources run out the playlist is shorter: limits are never loosened to fill
it. The one exception is ``turnover.min``: without enough other tracks more of the current ones stay.
"""

from __future__ import annotations

import math
import uuid
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from sonara.services.blend.config import Rules
from sonara.services.blend.generate_facts import Facts
from sonara.services.blend.generate_fairness import Tally
from sonara.services.blend.generate_modes import FAMILIAR, Strategy
from sonara.services.blend.generate_pools import Candidate

__all__ = ["TYPICAL_MS", "Limits", "Pick", "Picker", "Room"]

TYPICAL_MS = 210_000  # a track whose length nobody knows
ENOUGH = 0.1  # below this nobody here would care for a track
ALONE = ("own_favorites", "recent", "forgotten")  # the pools of what one person likes

Versions = Callable[[Candidate, str | None], list[Candidate]]


@dataclass
class Room:
    """How much the playlist still takes. ``most``: the server's limit in tracks, whatever the length counts."""

    unit: str
    value: int
    most: int = 500
    tracks: int = 0
    ms: int = 0

    def add(self, facts: Facts | None) -> None:
        self.tracks += 1
        self.ms += (facts.duration_ms if facts is not None else None) or TYPICAL_MS

    @property
    def full(self) -> bool:
        if self.tracks >= self.most:
            return True
        if self.unit == "tracks":
            return self.tracks >= self.value
        return self.ms >= self.value * 60_000 - TYPICAL_MS // 2

    @property
    def wanted(self) -> int:
        """About how many tracks the whole playlist has."""
        tracks = self.value if self.unit == "tracks" else round(self.value * 60_000 / TYPICAL_MS)
        return max(1, min(self.most, tracks))

    @property
    def left(self) -> int:
        """About how many it still takes."""
        left = self.value - self.tracks
        if self.unit != "tracks":
            left = math.ceil((self.value * 60_000 - self.ms) / TYPICAL_MS)
        return max(0, min(self.most - self.tracks, left))


@dataclass
class Limits:
    """Per artist, album, song and recording."""

    rules: Rules
    artists: Counter[str] = field(default_factory=Counter)
    albums: Counter[str] = field(default_factory=Counter)
    works: Counter[str] = field(default_factory=Counter)
    same: set[str] = field(default_factory=set)
    keys: set[str] = field(default_factory=set)

    def allow(self, facts: Facts, *, versions: int = 1) -> bool:
        """``versions``: how many recordings of one song may be in the playlist."""
        if facts.key in self.keys or self.same.intersection(facts.same):
            return False
        if self.rules.versions.one_per_work and any(self.works[w] >= versions for w in facts.works):
            return False
        if any(self.artists[a] >= self.rules.artist_max for a in facts.by):
            return False
        return facts.album_id is None or self.albums[facts.album_id] < self.rules.album_max

    def add(self, facts: Facts) -> None:
        self.keys.add(facts.key)
        self.same.update(facts.same)
        self.works.update(facts.works)
        self.artists.update(facts.by)
        if facts.album_id is not None:
            self.albums[facts.album_id] += 1


@dataclass(frozen=True)
class Pick:
    """``pool``: where it came from (None: it stayed). ``instead_of``: the recording somebody likes of which this is the
    version that suits everyone."""

    candidate: Candidate
    pool: str | None = None
    pinned: bool = False
    instead_of: Candidate | None = None


class Picker:
    """One run. ``versions``: the recordings of a candidate's song that suit the group (``[candidate]`` when there is
    nothing to choose)."""

    def __init__(
        self,
        candidates: Sequence[Candidate],
        *,
        strategy: Strategy,
        rules: Rules,
        target: Mapping[uuid.UUID, float],
        room: Room,
        limits: Limits,
        versions: Versions | None = None,
    ) -> None:
        self.strategy, self.rules, self.room, self.limits = strategy, rules, room, limits
        self.tally = Tally(dict(target))
        self.picks: list[Pick] = []
        self.pools: Counter[str] = Counter()
        self.versions: Versions = versions or (lambda c, pool: [c])
        self._turns: Counter[uuid.UUID | None] = Counter()  # picks made on each person's turn
        self._known: Counter[uuid.UUID | None] = Counter()  # of them music somebody knows
        self._kept = 0
        self._candidates = list(candidates)
        self._turn = 0

    # --- taking one ---------------------------------------------------------------------------------------------------

    def pin(self, candidate: Candidate) -> None:
        """It stays whatever the limits say."""
        self._take(Pick(candidate, pinned=True))

    def _take(self, pick: Pick) -> None:
        facts = pick.candidate.facts
        self.limits.add(facts)
        self.room.add(facts)
        self.tally.add(pick.candidate.parts)
        self.picks.append(pick)
        self._kept += pick.candidate.current
        if pick.pool is not None:
            self.pools[pick.pool] += 1

    def _accept(self, candidate: Candidate, pool: str | None) -> bool:
        if not self.limits.allow(candidate.facts):
            return False
        one = self.rules.versions.one_per_work and bool(candidate.facts.works)
        chosen = self.versions(candidate, pool) if one else [candidate]
        taken = 0
        for version in chosen or [candidate]:
            if self.room.full or not self.limits.allow(version.facts, versions=len(chosen) or 1):
                continue
            instead = candidate if version.key != candidate.key else None
            self._take(Pick(version, pool, instead_of=instead))
            taken += 1
        if taken:
            return True
        self._take(Pick(candidate, pool))  # the better version doesn't fit the limits
        return True

    # --- the rounds ---------------------------------------------------------------------------------------------------

    def run(self, *, current: int) -> None:
        """Fill the playlist. ``current``: how many tracks that aren't pinned are in it now and could stay."""
        turnover = self.rules.turnover
        size = min(self.room.left, len(self._candidates))
        stay = [c for c in self._candidates if c.current]
        if stay and turnover.max < 100:
            keep = math.ceil(min(current, size) * (100 - turnover.max) / 100)
            self._fill(stay, until=len(self.picks) + keep, allowed=None)
        allowed = math.floor(size * (100 - turnover.min) / 100) if turnover.min else None
        self._fill(self._candidates, until=None, allowed=allowed)
        if allowed is not None and not self.room.full:
            self._fill(self._candidates, until=None, allowed=None)

    def _fill(self, candidates: Sequence[Candidate], *, until: int | None, allowed: int | None) -> None:
        """Pick from ``candidates`` until the playlist is full (or has ``until`` tracks). ``allowed``: how many tracks of
        the current playlist may be in the new one."""
        people = list(self.tally.target)
        queues = _Queues(candidates, people, self.strategy)
        waiting: list[uuid.UUID | None] = [i for i in people if self.tally.target[i] > 0]
        waiting = waiting or [None]
        while not self.room.full and (until is None or len(self.picks) < until):
            for member_id in self._order(waiting):
                if self._one(queues, member_id, allowed):
                    break
                waiting = [i for i in waiting if i != member_id]  # nothing more for them
            else:
                return
            if not waiting:
                return

    def _order(self, waiting: Iterable[uuid.UUID | None]) -> list[uuid.UUID | None]:
        people = [i for i in waiting if i is not None]
        if not people:
            return list(waiting)
        if self.strategy.turns:  # one after the other, whoever got nothing is skipped
            everyone = list(self.tally.target)
            start = self._turn % len(everyone)
            self._turn += 1
            order = [i for i in everyone[start:] + everyone[:start] if i in people]
            return list(order)
        return list(self.tally.behind(among=people))

    def _one(self, queues: _Queues, member_id: uuid.UUID | None, allowed: int | None) -> bool:
        """One pick for this person. False: there is nothing left for them."""
        for familiar in self._classes(member_id):
            for pool in self._pools(queues, familiar):
                while (candidate := queues.next(member_id, pool, familiar)) is not None:
                    if candidate.current and allowed is not None and self._kept >= allowed:
                        continue  # (a later round may take it)
                    if self._accept(candidate, pool):
                        self._turns[member_id] += 1
                        self._known[member_id] += candidate.known
                        return True
        return False

    def _classes(self, member_id: uuid.UUID | None) -> tuple[bool, ...]:
        """Music somebody knows or not, whichever is further behind first in this person's picks (counted over the whole
        playlist, a person whose turns came at the wrong moments got only one kind), rounded to the nearest track so
        the parts add up to the playlist's; at 0 and 100 percent only one."""
        part = self.strategy.familiarity
        if part >= 1:
            return (True,)
        if part <= 0:
            return (False,)
        behind = self._known[member_id] + 0.5 <= part * (self._turns[member_id] + 1)
        return (True, False) if behind else (False, True)

    def _pools(self, queues: _Queues, familiar: bool) -> list[str]:
        """The pools of one kind, the one furthest behind its part first."""
        weights = {p: w for p, w in self.strategy.pools.items() if queues.has(p, familiar)}
        total = sum(weights.values())
        if total <= 0:
            return []
        picked = sum(self.pools[p] for p in weights)
        owed = {p: w / total * (picked + 1) - self.pools[p] for p, w in weights.items()}
        return sorted(owed, key=lambda p: (-owed[p], p))


class _Queues:
    """For each person, pool and kind (known or not) the candidates from best to worst; a candidate once looked at isn't
    looked at again: limits only get tighter."""

    def __init__(
        self, candidates: Sequence[Candidate], people: Sequence[uuid.UUID], strategy: Strategy
    ) -> None:
        self._by_pool: dict[tuple[str, bool], list[Candidate]] = {}
        shared = "shared_favorites" in strategy.pools
        for c in candidates:
            for pool in c.origins:
                if shared and pool in ALONE and "shared_favorites" in c.origins:
                    continue  # it counts as a shared one, so people's own music keeps its part of the playlist
                if pool in strategy.pools:
                    self._by_pool.setdefault((pool, _familiar(c, pool)), []).append(c)
        self._people = people
        self._queues: dict[tuple[uuid.UUID | None, str, bool], list[Candidate]] = {}

    def has(self, pool: str, familiar: bool) -> bool:
        return (pool, familiar) in self._by_pool

    def next(self, member_id: uuid.UUID | None, pool: str, familiar: bool) -> Candidate | None:
        key = (member_id, pool, familiar)
        if key not in self._queues:
            self._queues[key] = self._sorted(member_id, pool, familiar)
        queue = self._queues[key]
        return queue.pop() if queue else None

    def _sorted(self, member_id: uuid.UUID | None, pool: str, familiar: bool) -> list[Candidate]:
        """Worst first (``pop`` takes the best)."""
        rows: list[tuple[float, str, Candidate]] = []
        for c in self._by_pool.get((pool, familiar), []):
            origin = c.origins[pool]
            own = c.fits[member_id].score if member_id in c.fits else 0.0
            theirs = member_id in origin.members or not origin.members
            if member_id is not None and own < ENOUGH and not theirs:
                continue
            rows.append((0.45 * c.value + 0.35 * own + 0.2 * origin.strength, c.key, c))
        rows.sort(key=lambda row: (row[0], _backwards(row[1])))
        return [c for _, _, c in rows]


def _familiar(candidate: Candidate, pool: str) -> bool:
    return pool in FAMILIAR if pool != "bridges" else candidate.known


def _backwards(key: str) -> tuple[int, ...]:
    """Sorts keys from last to first, so equal candidates come in the order of their keys."""
    return tuple(-ord(ch) for ch in key)
