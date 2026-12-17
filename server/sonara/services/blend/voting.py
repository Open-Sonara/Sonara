"""Votes and what they decide (decisions §9.2; builder BV)."""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal

from sqlalchemy.orm import Session

from sonara.models import Blend


@dataclass(frozen=True)
class Blocked:
    """What may not be in the playlist now: vetoes that count, people's exclusions and the Blend's own. Never says
    whose. Genres include everything below an excluded one."""

    recordings: frozenset[str] = frozenset()  # recording keys
    works: frozenset[uuid.UUID] = frozenset()  # compositions
    artists: frozenset[uuid.UUID] = frozenset()
    genres: frozenset[uuid.UUID] = frozenset()
    languages: frozenset[str] = frozenset()
    version_types: frozenset[str] = frozenset()
    explicit: bool = False


@dataclass(frozen=True)
class VoteState:
    """How one recording stands. ``vetoed``: the Blend's veto rule is met."""

    state: Literal["none", "open", "approved", "rejected", "vetoed"] = "none"
    likes: int = 0
    loves: int = 0
    dislikes: int = 0
    skips: int = 0
    more: int = 0
    less: int = 0
    vetoes: int = 0
    approvals: int = 0
    rejections: int = 0
    eligible: int = 0


def blocked(db: Session, blend: Blend) -> Blocked:
    """What stays out, for generation, discoveries, suggestions and curation."""
    raise NotImplementedError("BV (voting) builds blend.voting.blocked")


def state(db: Session, blend: Blend, keys: Iterable[str]) -> dict[str, VoteState]:
    """How these recordings stand, by key (a key nobody voted on has an empty state)."""
    raise NotImplementedError("BV (voting) builds blend.voting.state")
