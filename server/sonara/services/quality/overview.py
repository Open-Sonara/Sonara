"""QX: the Quality center overview (§52.30): the eleven metrics, each read from its owner's data, and the filters.
A metric whose owner isn't built yet says so (``{"available": false}``) rather than showing zero.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built

if TYPE_CHECKING:
    from sonara.models import User

# §52.30's metrics, as keys of the overview's ``metrics`` object.
METRICS = (
    "analyzed",
    "awaiting_analysis",
    "preferred_compliance",
    "acceptable_compliance",
    "temporary_fallbacks",
    "suspected_transcodes",
    "integrity_failures",
    "available_upgrades",
    "active_upgrades",
    "backup_bytes",
    "estimated_savings_bytes",
)
# Filters (query parameters of GET /quality/overview).
FILTERS = ("library_root_id", "artist_id", "album_id", "collection_id", "codec", "tier_kind", "location_id")


def metrics(db: Session, user: User, *, filters: dict[str, Any] | None = None) -> dict[str, Any]:
    """``{"metrics": {key: {"available": bool, "value": number|None, "estimated"?: bool}}, "filters": {...}}``."""
    not_built("the Quality overview")


__all__ = ["FILTERS", "METRICS", "metrics"]
