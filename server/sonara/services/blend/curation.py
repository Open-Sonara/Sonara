"""What people put into the playlist by hand (decisions §9.4; builder BV): added tracks with their order, pins, notes,
suggestions."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Blend


@dataclass(frozen=True)
class CuratedRow:
    """One track the playlist must hold: ``kind`` ``added`` (in the curated section, by ``position``) or ``pinned`` (kept
    in the generated one). ``sources`` as in ``reasons`` (the member and ``hide_name``); ``reason`` ``curated``, ``pinned``
    or ``suggested``."""

    key: str
    kind: str
    reason: str
    position: int | None = None
    sources: dict[str, Any] = field(default_factory=dict)
    title: str | None = None
    artist: str | None = None
    album: str | None = None
    duration_ms: int | None = None


def rows(db: Session, blend: Blend) -> list[CuratedRow]:
    """What a generation has to keep, in order, without what is vetoed or excluded: added tracks first, then pins."""
    raise NotImplementedError("BV (voting) builds blend.curation.rows")


def apply(db: Session, blend: Blend) -> None:
    """Bring the current snapshot in line with the curated rows at once, without a generation (the Blend's row is
    locked); a Blend without a snapshot gets one. Sends ``playlist_changed``."""
    raise NotImplementedError("BV (voting) builds blend.curation.apply")
