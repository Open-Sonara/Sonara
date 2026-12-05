"""WE: batched detection (decisions 3). Once a day (``watch.detect``, setting ``watch.batch_detection``), ListenBrainz
``explore/fresh-releases`` (past and future, ``watch.batch_detection_days`` ≤ 90) is intersected in SQL with the
MusicBrainz artists automatically monitored, and their artist references are marked due with high priority; full
discography walks then run on a long, priority-weighted cycle. It only runs while an automatic monitor with a
MusicBrainz artist exists (:func:`wanted`), so a server that never monitors makes no request. If the endpoint needs a
token, the feature is labelled unavailable and the setting defaults off (WE verifies and records it in contracts).
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from sonara.services.watch.base import not_built
from sonara.services.watch.types import RequestBudget


@dataclass(slots=True, frozen=True)
class FreshRelease:
    """One entry of ListenBrainz's fresh releases (only what's used)."""

    release_group_mbid: uuid.UUID | None
    release_mbid: uuid.UUID | None
    artist_mbids: tuple[uuid.UUID, ...]
    title: str
    release_date: str | None  # YYYY-MM-DD


def wanted(db: Session) -> bool:
    """Whether batched detection has anything to look for (an automatic, unpaused monitor with a MusicBrainz artist).
    One indexed lookup."""
    not_built("Batched release detection")


def fetch_fresh_releases(budget: RequestBudget, *, days: int) -> list[FreshRelease]:
    """ListenBrainz's fresh releases within ``days`` before and after today (one budgeted request)."""
    not_built("Batched release detection")


def run(db: Session) -> dict[str, Any]:
    """``watch.detect``: fetch, intersect with monitored MusicBrainz artists, mark their references due (priority
    raised). Returns counts (``fetched``, ``matched``, ``marked``)."""
    not_built("Batched release detection")


__all__ = ["FreshRelease", "fetch_fresh_releases", "run", "wanted"]
