"""QC: quality notifications and digests (§52.40). Category ``quality`` (permission ``quality.use``, digest-capable;
its own frequency key ``quality.digest_frequency``, "off" by default so nothing is held before this is built, QD14).
Digests are built from ``quality_history`` so a digest never holds a notification it doesn't summarize; the weekly
quality report.

Job kind registered here: ``report`` (a quality report for a person or the server).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built


def run(db: Session) -> dict[str, Any]:
    """The ``quality.digest`` schedule (enabled when ``digest_frequency`` isn't "off"): send due digests."""
    not_built("Quality digests")


def build(db: Session, user_id: uuid.UUID, *, since: datetime) -> dict[str, Any] | None:
    """One person's digest since ``since`` (None: nothing to say)."""
    not_built("Quality digests")


__all__ = ["build", "run"]
