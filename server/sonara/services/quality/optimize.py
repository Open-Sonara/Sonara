"""QS: storage optimization (§52.26): a report of estimated savings (labelled estimated; Storage's estimates and
``collections/preview`` costs) and actions only through existing safe paths (variant generation, replication rules),
never deleting originals.

Job kind registered here: ``optimize_preview`` (a report computed in the background; state ``ready``).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built

if TYPE_CHECKING:
    from sonara.models import QualityJob, User


def report(db: Session, user: User, *, filters: dict[str, Any] | None = None) -> dict[str, Any]:
    """``{"estimated": true, "savings_bytes", "items": [{"kind", "label", "bytes", "count", "action"}], …}``."""
    not_built("Quality storage optimization")


def estimate(db: Session) -> int | None:
    """Estimated savings in bytes for the overview metric (None: not computed yet)."""
    not_built("Quality storage optimization")


def preview(db: Session, user: User, *, action: str, filters: dict[str, Any] | None = None) -> QualityJob:
    """An ``optimize_preview`` job for one action of the report (state ``ready`` with what would change)."""
    not_built("Quality storage optimization")


__all__ = ["estimate", "preview", "report"]
