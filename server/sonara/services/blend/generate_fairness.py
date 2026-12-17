"""Who a playlist is for, and in which parts (decisions §7.3, spec 57.8).

Each contributing participant gets a **target share** of the generated tracks. The Blend's weighting sets it, and unless
it is ``host_priority`` or ``custom`` (which say what they do) nobody gets less than half of an equal share. A track counts
for the people who like it, in parts (:func:`credit`): a shared favorite counts for each of them, and the picker always
serves whoever is furthest behind (:class:`Tally`). The share each person got is measured the same way afterwards and
kept with the snapshot.

Numbers from a person's listening are used only where their switches allow it: plays come from the taste document, which
has none without ``statistics``, and compatibility counts only for people who share ``compatibility``.
"""

from __future__ import annotations

import math
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import Blend, BlendCompatibility, BlendSnapshot
from sonara.services.blend.generate_scoring import Fit, Voice

__all__ = ["UNGUARDED", "Tally", "credit", "overlap", "shares", "weigh"]

UNGUARDED = ("host_priority", "custom")  # weightings without a guaranteed share
GUARANTEED = 0.5  # of an equal share
HISTORY_MAX = 2.0  # listening a lot counts at most twice as much as listening the least
LAST_SNAPSHOTS = 5  # what "least represented" looks back at

Parts = dict[uuid.UUID, float]


def credit(fits: Mapping[uuid.UUID, Fit]) -> Parts:
    """For whom a track counts, in parts that add up to 1: by how much each person likes it (squared, so a favorite
    of one person is mostly theirs). A track nobody's taste says anything about counts for everyone alike."""
    squares = {i: f.score * f.score for i, f in fits.items()}
    total = sum(squares.values())
    if total <= 0:
        return {i: 1 / len(fits) for i in fits} if fits else {}
    return {i: value / total for i, value in squares.items()}


def shares(weights: Mapping[uuid.UUID, float], *, guaranteed: bool) -> Parts:
    """Weights as parts of 1. ``guaranteed``: raise whoever is below half of an equal share to it and take that from the
    others in proportion."""
    if not weights:
        return {}
    total = sum(max(0.0, w) for w in weights.values())
    out = {i: max(0.0, w) / total if total > 0 else 1 / len(weights) for i, w in weights.items()}
    if not guaranteed:
        return out
    floor = GUARANTEED / len(out)
    raised: set[uuid.UUID] = set()
    while low := {i for i, v in out.items() if i not in raised and v < floor - 1e-12}:
        raised |= low
        rest = {i: v for i, v in out.items() if i not in raised}
        left, have = 1 - floor * len(raised), sum(rest.values())
        out = {i: floor if i in raised else out[i] * left / have for i in out}
    return out


# --- the weightings ---------------------------------------------------------------------------------------------------


def weigh(
    db: Session, blend: Blend, weighting: str, people: Sequence[Voice], *, equal: bool = False
) -> dict[uuid.UUID, float]:
    """How much each contributing participant counts, before the guarantee (:func:`shares`). ``equal``: the mode gives
    everyone the same, whatever the weighting."""
    same = dict.fromkeys((v.id for v in people), 1.0)
    if equal or len(people) < 2 or weighting in ("equal", "round_robin"):
        return same
    if weighting == "host_priority":  # as much as everyone else together, at least twice one other person
        others = max(2.0, float(len(people) - 1))
        return {v.id: others if v.taste.role == "owner" else 1.0 for v in people}
    if weighting == "custom":
        return {v.id: 1.0 if v.taste.weight is None else max(0.0, v.taste.weight) for v in people}
    if weighting == "listening_history":
        return _by_history(people)
    if weighting == "compatibility_first":
        return _by_closeness(db, blend, people)
    if weighting == "least_represented":
        return _by_representation(db, blend, people)
    return same


def _by_history(people: Sequence[Voice]) -> dict[uuid.UUID, float]:
    """The square root of everyone's counted plays, at most twice the smallest. Someone who keeps their numbers to
    themselves counts like the person with the fewest."""
    plays = {v.id: v.taste.profile.basis.plays for v in people}
    known = {i: math.sqrt(max(1, n)) for i, n in plays.items() if n is not None}
    least = min(known.values(), default=1.0)
    return {v.id: min(HISTORY_MAX, known.get(v.id, least) / least) for v in people}


def _by_closeness(db: Session, blend: Blend, people: Sequence[Voice]) -> dict[uuid.UUID, float]:
    """How close each person's taste is to the others', from the Blend's stored comparisons (else from what their
    artists and genres have in common). People who don't share compatibility count in the middle."""
    allowed = [v for v in people if v.taste.allows("compatibility")]
    ids = {v.id for v in allowed}
    stored: dict[frozenset[uuid.UUID], float] = {}
    if len(ids) > 1:
        rows = db.execute(
            select(BlendCompatibility.member_a, BlendCompatibility.member_b, BlendCompatibility.score)
            .where(BlendCompatibility.blend_id == blend.id, BlendCompatibility.member_a.in_(ids),
                   BlendCompatibility.member_b.in_(ids), BlendCompatibility.score.is_not(None))
            .order_by(BlendCompatibility.day)
        )  # fmt: skip
        stored = {
            frozenset((a, b)): score / 100 for a, b, score in rows if a and b and score is not None
        }  # the latest day wins
    out: dict[uuid.UUID, float] = {}
    for v in allowed:
        values = [
            stored.get(frozenset((v.id, other.id)), overlap(v, other))
            for other in allowed
            if other.id != v.id
        ]
        if values:
            out[v.id] = 0.25 + sum(values) / len(values)
    middle = sum(out.values()) / len(out) if out else 1.0
    return {v.id: out.get(v.id, middle) for v in people}


def overlap(a: Voice, b: Voice) -> float:
    """How much two people have in common in artists and genres, 0 to 1 (0.5: nothing to compare)."""
    parts = []
    for name in ("artists", "genres"):
        mine, theirs = getattr(a, name), getattr(b, name)
        if mine and theirs:
            both = sum(min(value, theirs[i]) for i, value in mine.items() if i in theirs)
            parts.append(2 * both / (sum(mine.values()) + sum(theirs.values())))
    return sum(parts) / len(parts) if parts else 0.5


def _by_representation(db: Session, blend: Blend, people: Sequence[Voice]) -> dict[uuid.UUID, float]:
    """The inverse of what each person got in the last playlists. Someone new hasn't had anything yet."""
    last = db.scalars(
        select(BlendSnapshot.participants)
        .where(BlendSnapshot.blend_id == blend.id, BlendSnapshot.kind == "generated")
        .order_by(BlendSnapshot.number.desc())
        .limit(LAST_SNAPSHOTS)
    ).all()
    if not last:
        return dict.fromkeys((v.id for v in people), 1.0)
    got: dict[uuid.UUID, float] = {}
    for v in people:
        found = [
            float(p.get("share") or 0.0) for row in last for p in row or [] if p.get("member_id") == str(v.id)
        ]
        got[v.id] = sum(found) / len(last)
    equal = 1 / len(people)
    return {i: min(2.0, equal / (value + 0.25 * equal)) for i, value in got.items()}


# --- while picking ------------------------------------------------------------------------------------------------------


@dataclass
class Tally:
    """What everyone has got so far."""

    target: Parts
    got: Parts = field(default_factory=dict)
    picks: int = 0

    def add(self, parts: Mapping[uuid.UUID, float]) -> None:
        self.picks += 1
        for member_id, part in parts.items():
            if member_id in self.target:
                self.got[member_id] = self.got.get(member_id, 0.0) + part

    def behind(self, *, among: Iterable[uuid.UUID]) -> list[uuid.UUID]:
        """Whoever is furthest behind their share first (equal: the order of the target)."""
        order = {i: n for n, i in enumerate(self.target)}
        owed = {
            i: self.target[i] * (self.picks + 1) - self.got.get(i, 0.0) for i in among if self.target.get(i)
        }
        return sorted(owed, key=lambda i: (-owed[i], order[i]))

    def shares(self) -> Parts:
        """What each person got, as parts of 1 (nothing picked: nobody got anything)."""
        total = sum(self.got.values())
        return {i: self.got.get(i, 0.0) / total if total > 0 else 0.0 for i in self.target}
