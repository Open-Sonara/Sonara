"""The order of the generated part (decisions §7.2 ``order``): ``smooth`` (neighbors fit in tempo, key, energy, genre and
years), ``shuffle``, ``alternate`` (one participant's track after the other's) and ``best_first``. In every order two
tracks of one artist and two versions of one song stay apart where the playlist allows it. The same picks and seed
give the same order."""

from __future__ import annotations

import random
from collections import deque
from collections.abc import Callable, Sequence
from typing import Any, cast

from sonara.services.blend import registry
from sonara.services.blend.generate_facts import Facts
from sonara.services.blend.generate_pick import Pick
from sonara.services.discovery import library_index
from sonara.services.timemachine.strategies import rng

__all__ = ["arrange"]

ARTIST_GAP = 2  # this many other tracks between two of one artist
WORK_GAP = 8  # and between two versions of one song (like the players' shuffle)
LOOK = 400  # candidates compared for the next place in a smooth order


def arrange(picks: Sequence[Pick], order: str, *, seed: int) -> list[Pick]:
    """The picks in their order (``config.Rules.order``)."""
    if len(picks) < 3:
        return _best(picks) if order == "best_first" else list(picks)
    return ORDERS[order](picks, rng(seed))


def _best(picks: Sequence[Pick]) -> list[Pick]:
    return sorted(picks, key=lambda p: (-p.candidate.value, p.candidate.key))


class _Apart:
    """What was placed last, to keep the same artist and song apart."""

    def __init__(self) -> None:
        self.artists: deque[tuple[str, ...]] = deque(maxlen=ARTIST_GAP)
        self.works: deque[tuple[str, ...]] = deque(maxlen=WORK_GAP)

    def add(self, facts: Facts) -> None:
        self.artists.append(facts.by)
        self.works.append(facts.works)

    def fits(self, facts: Facts) -> bool:
        return not (
            any(a in last for last in self.artists for a in facts.by)
            or any(w in last for last in self.works for w in facts.works)
        )


def _spread(picks: Sequence[Pick]) -> list[Pick]:
    """The same order, but whatever would stand too close to its own kind waits for the next place that suits it."""
    waiting, out, apart = list(picks), [], _Apart()
    while waiting:
        at = next((i for i, p in enumerate(waiting) if apart.fits(p.candidate.facts)), 0)
        pick = waiting.pop(at)
        apart.add(pick.candidate.facts)
        out.append(pick)
    return out


def _best_first(picks: Sequence[Pick], random_: random.Random) -> list[Pick]:
    del random_
    return _spread(_best(picks))


def _shuffle(picks: Sequence[Pick], random_: random.Random) -> list[Pick]:
    out = sorted(picks, key=lambda p: p.candidate.key)
    random_.shuffle(out)
    return _spread(out)


def _alternate(picks: Sequence[Pick], random_: random.Random) -> list[Pick]:
    """Each track goes to the participant it counts most for; then everyone takes turns, whoever has most first."""
    del random_
    groups: dict[Any, deque[Pick]] = {}
    for pick in _best(picks):
        parts = pick.candidate.parts
        whose = max(parts, key=lambda i: (parts[i], str(i))) if parts else None
        groups.setdefault(whose, deque()).append(pick)
    ranked = sorted(groups.values(), key=lambda g: (-len(g), g[0].candidate.key))
    out: list[Pick] = []
    while any(ranked):
        out += [g.popleft() for g in ranked if g]
    return _spread(out)


def _smooth(picks: Sequence[Pick], random_: random.Random) -> list[Pick]:
    """From a seeded first track always on to the nearest one that isn't by the same artist."""
    waiting = sorted(picks, key=lambda p: p.candidate.key)
    random_.shuffle(waiting)
    apart, out = _Apart(), [waiting.pop(0)]
    apart.add(out[0].candidate.facts)
    while waiting:
        last = out[-1].candidate.facts
        near = [i for i, p in enumerate(waiting[:LOOK]) if apart.fits(p.candidate.facts)] or range(
            len(waiting[:LOOK])
        )
        at = max(near, key=lambda i: (_likeness(last, waiting[i].candidate.facts), -i))
        pick = waiting.pop(at)
        apart.add(pick.candidate.facts)
        out.append(pick)
    return out


def _likeness(a: Facts, b: Facts) -> float:
    return library_index.similarity(cast(library_index.TrackInfo, a), cast(library_index.TrackInfo, b))


ORDERS: dict[str, Callable[[Sequence[Pick], random.Random], list[Pick]]] = {
    "smooth": _smooth,
    "shuffle": _shuffle,
    "alternate": _alternate,
    "best_first": _best_first,
}
assert set(ORDERS) == set(registry.ORDERS)
