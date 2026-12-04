"""B5 (experience): milestones (§51.37), derived only from verified history rows (``collection_history.verified``),
stored once per person and code (``collection_milestones``): first completed album, first completed discography,
tenth completed album, hundredth acquired missing recording, first completed soundtrack collection, largest completed
collection, longest monitored artist, first fully replicated collection. Wording says "completed collecting", never
listening (Rewind's "completed albums" are about listening).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import CollectionHistory, User
from sonara.services.collections.base import not_built


def list_for(db: Session, user: User) -> list[dict[str, Any]]:
    """``GET /collections/milestones``: the user's milestones, newest first."""
    not_built("Collection milestones")


def evaluate(db: Session, row: CollectionHistory) -> list[str]:
    """Record the milestones a verified history row reaches; returns their codes."""
    not_built("Collection milestones")
