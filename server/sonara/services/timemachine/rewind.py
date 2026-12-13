"""Historical Rewind (decisions §8.3). **Owned by BV (vault); stubs until then.**"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import RewindReport, TimeMachineJob, User
from sonara.services.timemachine.periods import Period

__all__ = ["generate", "save"]


def generate(db: Session, user: User, period: Period) -> dict[str, Any] | TimeMachineJob:
    """A Rewind report for any period (at most 3,660 days) built live through ``rewind.report.build(db, user,
    "custom", ...)`` with a coverage block, imported-source provenance and a Time Machine milestones card; large
    ranges return the queued ``rewind`` job instead."""
    raise NotImplementedError("timemachine.rewind.generate is built by BV (vault)")


def save(
    db: Session,
    user: User,
    period: Period,
    label: str,
    *,
    replace_id: uuid.UUID | None = None,
    confirm_replace: bool = False,
) -> RewindReport:
    """Store a generated report as a new ``rewind_reports`` row (``kind="custom"``, ``period_key="saved:" + 12
    hex``, ``label``); never overwrites unless ``replace_id`` names the person's own saved report and
    ``confirm_replace`` is true."""
    raise NotImplementedError("timemachine.rewind.save is built by BV (vault)")
