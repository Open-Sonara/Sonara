"""B3 (acquisition): budgets and resource limits (§51.20, §51.35). One automatic-acquisition limiter counts automatic
download jobs per server, person and collection over day and week windows (``download_jobs.automatic``,
``created_at``, ``origin``); Collections, discovery rules and Flow all check it, so workflows can't bypass collection
caps. Storage counts distinct present audio files of collection recordings (never replicas or variants). The catalog
request budget (Redis counters per day, next to the providers' throttles) caps catalog work. A limit that is reached
defers work until it allows it again (``next_retry_at``), with no retry loop. The acquisition queue's global pause is
never used for this.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy.orm import Session

from sonara.services.collections.base import not_built


@dataclass(slots=True)
class Room:
    """What a limiter check allows now: how many more automatic acquisitions, and why not when none."""

    allowed: int
    # the limit that stopped it: daily_acquisitions, weekly_acquisitions, storage_gb …
    reason: str | None = None
    retry_at: str | None = None  # ISO time when it allows more


@dataclass(slots=True)
class CatalogBudget:
    """Catalog requests left for this run and today (shared by every catalog pass)."""

    run_left: int
    day_left: int

    def take(self, n: int = 1) -> bool:
        """Spend ``n`` requests; False (spending nothing) when the budget can't cover them."""
        if n > self.run_left or n > self.day_left:
            return False
        self.run_left -= n
        self.day_left -= n
        return True


def acquisition_room(
    db: Session, *, user_id: uuid.UUID | None, collection_id: uuid.UUID | None = None
) -> Room:
    """Automatic acquisitions allowed now for this person and collection (server, person and collection limits,
    concurrent jobs, storage, free space)."""
    not_built("Collection limits")


def catalog_budget(db: Session) -> CatalogBudget:
    """The catalog request budget for one run (settings ``catalog_requests_per_run``, what's left of
    ``catalog_requests_per_day``)."""
    not_built("Catalog request budgets")


def spend_catalog(db: Session, budget: CatalogBudget, n: int = 1) -> bool:
    """Spend catalog requests from the shared daily counter as well as ``budget``."""
    not_built("Catalog request budgets")
