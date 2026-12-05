"""QU: the review queue (``/quality/reviews``): candidates in state ``review`` — low-confidence or conflicting
matches, unknown or different masterings, ask-before-fallback decisions and profiles that require manual approval —
and the decisions on them. Approving calls QL's ``upgrade.start``; "keep both" attaches the asset without replacing
(QL ``upgrade.start`` with ``strategy="keep_both"``); "use for collection" re-points a collection's requirement (QC's
``collections.repoint``).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built

if TYPE_CHECKING:
    from sonara.models import QualityJob, QualityUpgradeCandidate, User

DECISIONS = ("approve", "reject", "reject_permanently", "keep_both", "use_for_collection")


def queue(db: Session, user: User, *, reason: str | None = None, before: tuple[datetime, uuid.UUID] | None = None,
          limit: int = 50) -> list[QualityUpgradeCandidate]:  # fmt: skip
    """Candidates waiting for a person, oldest first."""
    not_built("Quality review")


def decide(db: Session, user: User, candidate: QualityUpgradeCandidate, decision: str, *,
           collection_id: uuid.UUID | None = None, note: str | None = None) -> QualityJob | None:  # fmt: skip
    """Apply a decision of :data:`DECISIONS`; returns the upgrade job when one started. Emits
    ``quality.review_changed``."""
    not_built("Quality review")


__all__ = ["DECISIONS", "decide", "queue"]
