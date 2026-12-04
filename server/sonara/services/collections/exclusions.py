"""B2 (monitoring): exclusion rules (§51.12). Rules live in a collection's definition or profile (version type slugs,
release status, country, language, type, year, duration, particular artists, releases, genres, tags) and are evaluated
with the Flow/storage condition tree; per-person version exclusions (``user_version_preferences``) combine with them,
the stricter winning for automatic actions. Excluded and ignored requirements keep their rows (``state``) and leave
the completeness denominator; ignored ones can be restored.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import Collection, User
from sonara.services.collections.base import not_built

ACTIONS = ("exclude", "ignore", "restore")


def apply(db: Session, user: User, collection: Collection, requirement_ids: list[uuid.UUID], action: str, *,
          reason: str | None = None) -> dict[str, Any]:  # fmt: skip
    """``POST /collections/{id}/requirements/actions``: exclude, ignore or restore requirements by hand
    (``exclusion_reason`` ``user`` or ``reason``). Returns ``{items: [{requirement_id, ok, state, message}]}``."""
    not_built("Exclusions")


def evaluate(db: Session, collection: Collection) -> int:
    """Apply the collection's exclusion rules to its requirements (after a rebuild); returns how many changed state.
    Requirements excluded or restored by a person keep that decision."""
    not_built("Exclusion rules")
