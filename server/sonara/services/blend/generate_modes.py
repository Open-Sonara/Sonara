"""The recommendation modes (decisions §7.4, spec 57.9): what each one takes tracks from and how it combines several
people's opinions of a track. A mode is a function of the rules, registered under its code like Time Machine's
strategies; everything else (fairness, limits, versions, order) works the same for all of them.

========================  =============================================================================================
``maximum_compatibility``  a track counts as much as the person who likes it least does
``balanced``               the weighted mean; shared favorites and everyone's own
``discovery``              mostly music nobody here knows: at most 40 % known tracks, whatever ``familiarity`` says
``comfort``                only known music
``equal_representation``   everyone takes turns with the same share, whatever the weighting says
``experimental``           what connects different tastes first; a track one side loves and the other might like
``nostalgia``              what people played in earlier years and music from them (``rules.nostalgia``)
``custom``                 the rules decide everything: ``rules.pools`` and ``rules.familiarity``
========================  =============================================================================================
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Mapping
from dataclasses import dataclass

from sonara.services.blend import registry
from sonara.services.blend.config import Rules
from sonara.services.blend.generate_scoring import Fit

__all__ = ["FAMILIAR", "MODES", "UNFAMILIAR", "Strategy", "strategy"]

Combine = Callable[[Mapping[uuid.UUID, Fit], Mapping[uuid.UUID, float]], float]

# The pools of music somebody knows, and those that hold what nobody does (``bridges`` may be either).
FAMILIAR = ("shared_favorites", "own_favorites", "recent", "forgotten", "bridges")
UNFAMILIAR = ("similar_artists", "related_recordings", "discoveries", "exploration", "bridges")

DISCOVERY_FAMILIAR = 40
DISLIKED = 0.2  # what a track is still worth when someone in the Blend dislikes it
CONTRAST = 0.5


@dataclass(frozen=True)
class Strategy:
    """``pools``: how much each source counts. ``familiarity``: the part of the playlist somebody should know, 0 to 1.
    ``turns``: picks go round, one per person. ``equal``: everyone gets the same share. ``nostalgic``: only music from
    earlier years."""

    pools: Mapping[str, float]
    combine: Combine
    familiarity: float
    turns: bool = False
    equal: bool = False
    nostalgic: bool = False


MODES: dict[str, Callable[[Rules], Strategy]] = {}


def mode(name: str) -> Callable[[Callable[[Rules], Strategy]], Callable[[Rules], Strategy]]:
    def decorate(fn: Callable[[Rules], Strategy]) -> Callable[[Rules], Strategy]:
        MODES[name] = fn
        return fn

    return decorate


def strategy(name: str, rules: Rules, *, turns: bool = False) -> Strategy:
    """The mode ``name`` with these rules applied to it. ``turns``: the weighting is ``round_robin``."""
    found = MODES[name](rules)
    pools = {p: w for p, w in found.pools.items() if w > 0}
    if not rules.bridges:
        pools.pop("bridges", None)
    familiarity = found.familiarity if rules.allow_unfamiliar else 1.0
    return Strategy(pools=pools, combine=found.combine, familiarity=familiarity, turns=found.turns or turns,
                    equal=found.equal, nostalgic=found.nostalgic)  # fmt: skip


# --- combining opinions -----------------------------------------------------------------------------------------------


def _mean(fits: Mapping[uuid.UUID, Fit], shares: Mapping[uuid.UUID, float]) -> float:
    total = sum(shares.get(i, 0.0) for i in fits)
    if total <= 0:
        return sum(f.score for f in fits.values()) / len(fits) if fits else 0.0
    return sum(f.score * shares.get(i, 0.0) for i, f in fits.items()) / total


def _less_disliked(fits: Mapping[uuid.UUID, Fit], value: float) -> float:
    return value * DISLIKED if any(f.disliked for f in fits.values()) else value


def weighted_mean(fits: Mapping[uuid.UUID, Fit], shares: Mapping[uuid.UUID, float]) -> float:
    return _less_disliked(fits, _mean(fits, shares))


def least(fits: Mapping[uuid.UUID, Fit], shares: Mapping[uuid.UUID, float]) -> float:
    """The lowest opinion decides; the mean only sorts tracks that are equal there."""
    if any(f.disliked for f in fits.values()):
        return 0.0
    return 0.9 * min((f.score for f in fits.values()), default=0.0) + 0.1 * _mean(fits, shares)


def contrast(fits: Mapping[uuid.UUID, Fit], shares: Mapping[uuid.UUID, float]) -> float:
    """What one side loves and the others could: the highest opinion counts as much as the mean."""
    highest = max((f.score for f in fits.values()), default=0.0)
    return _less_disliked(fits, CONTRAST * highest + (1 - CONTRAST) * _mean(fits, shares))


# --- the modes --------------------------------------------------------------------------------------------------------


@mode("maximum_compatibility")
def _maximum_compatibility(rules: Rules) -> Strategy:
    pools = {"shared_favorites": 6, "own_favorites": 1, "similar_artists": 3, "discoveries": 2,
             "related_recordings": 1, "bridges": 1}  # fmt: skip
    return Strategy(pools, least, rules.familiarity / 100)


BALANCED = {"shared_favorites": 3, "own_favorites": 3, "recent": 2, "forgotten": 1, "similar_artists": 3,
            "discoveries": 2, "related_recordings": 1, "bridges": 1}  # fmt: skip


@mode("balanced")
def _balanced(rules: Rules) -> Strategy:
    return Strategy(BALANCED, weighted_mean, rules.familiarity / 100)


@mode("discovery")
def _discovery(rules: Rules) -> Strategy:
    pools = {"shared_favorites": 1, "own_favorites": 1, "recent": 1, "similar_artists": 3, "discoveries": 4,
             "related_recordings": 1, "bridges": 1, "exploration": 1}  # fmt: skip
    return Strategy(pools, weighted_mean, min(rules.familiarity, DISCOVERY_FAMILIAR) / 100)


@mode("comfort")
def _comfort(rules: Rules) -> Strategy:
    del rules
    pools = {"shared_favorites": 4, "own_favorites": 4, "recent": 2, "forgotten": 1}
    return Strategy(pools, weighted_mean, 1.0)


@mode("equal_representation")
def _equal_representation(rules: Rules) -> Strategy:
    return Strategy(BALANCED, weighted_mean, rules.familiarity / 100, turns=True, equal=True)


@mode("experimental")
def _experimental(rules: Rules) -> Strategy:
    pools = {"bridges": 6, "shared_favorites": 1, "own_favorites": 1, "similar_artists": 2, "related_recordings": 2,
             "discoveries": 1, "exploration": 1}  # fmt: skip
    return Strategy(pools, contrast, rules.familiarity / 100)


@mode("nostalgia")
def _nostalgia(rules: Rules) -> Strategy:
    pools = {"forgotten": 4, "shared_favorites": 3, "own_favorites": 3, "similar_artists": 2, "discoveries": 1,
             "related_recordings": 1}  # fmt: skip
    return Strategy(pools, weighted_mean, rules.familiarity / 100, nostalgic=True)


@mode("custom")
def _custom(rules: Rules) -> Strategy:
    return Strategy(dict(rules.pools.weights()), weighted_mean, rules.familiarity / 100)


assert tuple(MODES) == tuple(registry.MODES)
assert {*FAMILIAR, *UNFAMILIAR} == set(registry.POOLS)
