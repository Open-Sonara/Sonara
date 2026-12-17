"""Noticing that someone's taste has changed since the last playlist (decisions §7.7) without keeping a copy of it.

A :func:`mark` is 256 bits computed from a person's shares of artists, genres and decades, as the Blend may see them:
each bit says on which side of a random plane the taste lies (locality-sensitive hashing). The marks of two tastes
differ in the more bits the less alike the tastes are (:func:`distance`), but a mark names no artist. It is kept only
with the membership (``blend_members.taste_mark``), never sent to anyone, replaced with the next playlist, and goes when
the person leaves or changes what they share (``refresh_triggers``).
"""

from __future__ import annotations

import functools
import hashlib
import math

from sonara.services.blend.taste.document import MemberTaste

__all__ = ["BITS", "distance", "mark"]

BITS = 256
PARTS = {"artists": 0.5, "genres": 0.2, "subgenres": 0.2, "decades": 0.1}


@functools.lru_cache(maxsize=20_000)
def _planes(feature: str) -> int:
    return int.from_bytes(hashlib.sha256(feature.encode()).digest(), "big")


def mark(taste: MemberTaste) -> str:
    """The mark of a taste as 64 hex digits ("" when nothing in it can be compared)."""
    weights: dict[str, float] = {}
    for dimension, part in PARTS.items():
        shares = taste.profile.blended(dimension)
        length = math.sqrt(sum(v * v for v in shares.values()))
        if length > 0:
            weights |= {f"{dimension}:{value}": math.sqrt(part) * v / length for value, v in shares.items()}
    if not weights:
        return ""
    sums = [0.0] * BITS
    for feature, weight in weights.items():
        planes = _planes(feature)
        for bit in range(BITS):
            sums[bit] += weight if planes >> bit & 1 else -weight
    return f"{sum(1 << bit for bit, value in enumerate(sums) if value > 0):064x}"


def distance(before: str, after: str) -> float:
    """How far apart two marked tastes are: 0 the same, 1 nothing in common (about 1 minus their likeness)."""
    if before == after:
        return 0.0
    if not before or not after:
        return 1.0
    different = (int(before, 16) ^ int(after, 16)).bit_count() / BITS
    return min(1.0, 1 - math.cos(math.pi * different))
