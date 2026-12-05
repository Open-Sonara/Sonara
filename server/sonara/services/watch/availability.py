"""WR: regional availability (§53.15). MusicBrainz release events (country + date per release) become
``release_availability`` rows per edition (provider ``musicbrainz``); providers that state availability per region add
theirs. Unknown is the default and never stored. Release views order regions by the person's
``preferences.watch.regions``.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from sonara.models import ReleaseEdition, User
from sonara.services.watch.base import not_built


@dataclass(slots=True, frozen=True)
class ReleaseEvent:
    """One region's release of an edition as a provider gives it (MusicBrainz ``release-events``)."""

    region: str  # ISO 3166-1 alpha-2, XW (worldwide), XE (Europe)
    date: str | None  # YYYY, YYYY-MM or YYYY-MM-DD


@dataclass(slots=True)
class RegionAvailability:
    """A release group's availability in one region (editions folded; the earliest date wins)."""

    region: str
    state: str  # available, unavailable, preorder, scheduled
    available_from: str | None
    providers: list[str] = field(default_factory=list)
    edition_ids: list[uuid.UUID] = field(default_factory=list)
    preferred: bool = False  # one of the person's regions


def store_release_events(db: Session, edition: ReleaseEdition, events: list[ReleaseEvent], *,
                         provider: str) -> int:  # fmt: skip
    """Replace one provider's rows for ``edition`` with ``events`` (state from the date through the clock seam).
    Returns the rows written."""
    not_built("Regional availability")


def for_release(db: Session, user: User, release_group_id: uuid.UUID) -> list[RegionAvailability]:
    """A release group's availability by region, the person's regions first."""
    not_built("Regional availability")


__all__ = ["RegionAvailability", "ReleaseEvent", "for_release", "store_release_events"]
