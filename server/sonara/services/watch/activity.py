"""WX: the Watch activity feed (§53.33): the person's own ``collection_history`` rows (Watch and Collections
actions) merged with ``catalog_change_events`` about what they follow or monitor (WR's ``changes.for_user``), newest
first; filters by kind, artist and date; restrictions applied explicitly; never another person's history.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.watch.base import Page, not_built


@dataclass(slots=True)
class ActivityFilters:
    kinds: list[str] = field(default_factory=list)  # history actions and change types
    artist_id: uuid.UUID | None = None
    release_group_id: uuid.UUID | None = None
    since: datetime | None = None
    until: datetime | None = None


@dataclass(slots=True)
class ActivityEntry:
    id: uuid.UUID
    source: str  # history, change
    kind: str  # the history action or the change type
    at: datetime
    title: str
    release_group_id: uuid.UUID | None = None
    artist_id: uuid.UUID | None = None
    collection_id: uuid.UUID | None = None
    details: dict[str, Any] = field(default_factory=dict)


def feed(db: Session, user: User, filters: ActivityFilters, *, limit: int = 50,
         cursor: str | None = None) -> Page[ActivityEntry]:  # fmt: skip
    """``GET /watch/activity``."""
    not_built("Watch activity")


__all__ = ["ActivityEntry", "ActivityFilters", "feed"]
