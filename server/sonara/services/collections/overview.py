"""B5 (experience): the Collections dashboard (§51.25) and the matrix view (§51.27). Overview counts come from stored
statistics (per viewer where content restrictions apply), with widgets configured in ``user_panel_preferences``
(panel ``collections_dashboard``); library-wide numbers (missing originals) say so. The matrix pages releases as rows
and requirements as cells with accessible states, with list and table alternatives.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Collection, User
from sonara.services.collections.base import not_built


def overview(db: Session, user: User) -> dict[str, Any]:
    """``GET /collections/overview``: totals, monitored artists and releases, complete and incomplete albums, missing
    recordings, missing originals and videos, pending jobs, review counts, temporarily unavailable media, recently
    completed collections and recently discovered releases."""
    not_built("Collections overview")


def matrix(db: Session, user: User, collection: Collection, *, release_type: str | None = None,
           status: str | None = None, limit: int = 20, cursor: str | None = None) -> dict[str, Any]:  # fmt: skip
    """``GET /collections/{id}/matrix``: rows (releases) with their cells (requirements) and states (owned,
    missing, awaiting_acquisition, review, excluded, temporarily_unavailable, upgrade_available)."""
    not_built("Collection matrix")
