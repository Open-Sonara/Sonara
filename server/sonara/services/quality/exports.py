"""QX: quality history listing and exports (§52.33) over ``quality_history`` (written by everyone through
``history.record``). Filtered by permission (``quality.use`` sees history of recordings they can see; actor names only
for ``quality.manage``), streamed, no paths or signed URLs (``history.record`` refuses them at write time).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built

if TYPE_CHECKING:
    from sonara.models import QualityHistory, User

# Filters of GET /quality/history and its exports.
FILTERS = ("track_id", "action", "actor_id", "outcome", "verified", "since", "until")


def history_page(db: Session, user: User, *, filters: dict[str, Any] | None = None,
                 before: tuple[datetime, uuid.UUID] | None = None, limit: int = 50) -> list[QualityHistory]:  # fmt: skip
    """History entries, newest first (keyset on ``(created_at, id)``)."""
    not_built("Quality history")


def export_csv(db: Session, user: User, *, filters: dict[str, Any] | None = None) -> Iterator[str]:
    """CSV lines (header first), formula-safe escaping."""
    not_built("Quality history exports")


def export_json(db: Session, user: User, *, filters: dict[str, Any] | None = None) -> Iterator[str]:
    """A JSON array, streamed in chunks."""
    not_built("Quality history exports")


__all__ = ["FILTERS", "export_csv", "export_json", "history_page"]
