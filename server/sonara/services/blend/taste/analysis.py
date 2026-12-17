"""What tastes have in common and where they meet (decisions §6.6; builder BT). Nothing here uses other people's
listening than the participants' own, and that only as ``taste.for_blend`` gave it."""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Blend, User
from sonara.services.blend.taste.document import MemberTaste


@dataclass(frozen=True)
class Bridge:
    """Something that connects two tastes: ``kind`` (``genre``, ``artist``, ``cover``, ``remix``, ``collaboration``,
    ``sound``), recordings (keys) that show it, and the member ids on each side."""

    kind: str
    keys: tuple[str, ...]
    side_a: tuple[uuid.UUID, ...]
    side_b: tuple[uuid.UUID, ...]
    ref_id: uuid.UUID | None = None  # the genre or artist
    strength: float = 0.0
    evidence: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class VersionChoice:
    """Which recording of a song suits the group. ``other``: a second one, when groups clearly differ. ``ranks``: the
    cost per member id (lower is better)."""

    track_id: uuid.UUID
    other: uuid.UUID | None = None
    ranks: dict[uuid.UUID, float] = field(default_factory=dict)


def shared(db: Session, blend: Blend, viewer: User) -> dict[str, Any]:
    """The answer of ``GET /blends/{id}/analysis`` for one viewer (tracks they may see, names the switches allow)."""
    raise NotImplementedError("BT (taste) builds blend.taste.analysis.shared")


def bridges(db: Session, tastes: Mapping[uuid.UUID, MemberTaste], *, limit: int = 50) -> list[Bridge]:
    """What connects the participants' tastes, strongest first (for generation, mode ``experimental``)."""
    raise NotImplementedError("BT (taste) builds blend.taste.analysis.bridges")


def similar_artists(
    db: Session, artist_ids: Iterable[uuid.UUID], *, limit: int = 50
) -> dict[uuid.UUID, float]:
    """Artists of the library like these, 0 to 1, from genres, moods and credits (never from anyone's listening)."""
    raise NotImplementedError("BT (taste) builds blend.taste.analysis.similar_artists")


def group_version(
    db: Session, tastes: Mapping[uuid.UUID, MemberTaste], work_id: uuid.UUID, *, allow_two: bool = False
) -> VersionChoice | None:
    """The recording of a composition the group would like best (None: none of them fits anyone)."""
    raise NotImplementedError("BT (taste) builds blend.taste.analysis.group_version")
