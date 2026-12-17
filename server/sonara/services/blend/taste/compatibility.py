"""Musical compatibility (decisions §6.5; builder BT): job kind ``compatibility`` (key ``compatibility:<blend id>``),
points in ``blend_compatibility``, signals ``compatibility_updated`` (``compatibility_reached`` is sent from it by
``events``)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Blend, User


@dataclass(frozen=True)
class Score:
    """One pair's (or with both members None the Blend's) latest point. ``score``: 0 to 100, None when there isn't enough
    to say. ``categories``: ``{code: {"score", "basis", "reason", …}}`` (``registry.COMPATIBILITY_CATEGORIES``)."""

    member_a: uuid.UUID | None
    member_b: uuid.UUID | None
    score: float | None
    day: date
    categories: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Latest:
    """What one viewer may see: the Blend's score with the lowest and highest pair, and the pairs of people who allow
    it now."""

    overall: Score | None
    lowest: float | None = None
    highest: float | None = None
    pairs: tuple[Score, ...] = ()


def latest(db: Session, blend: Blend, viewer: User) -> Latest:
    """The latest stored scores, without anyone whose ``compatibility`` switch is off now."""
    raise NotImplementedError("BT (taste) builds blend.taste.compatibility.latest")
