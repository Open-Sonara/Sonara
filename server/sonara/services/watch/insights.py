"""WP: Watch insights (§53.42): Rewind's ``watch_insights`` cards and monitoring reports (``watch_report`` jobs).
Only verified timestamps and listening records; discovery, acquisition and playback kept separate; day precision only
for "time between release and first listen"; share cards off by default; privacy respected.
"""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import CollectionJob
from sonara.services.watch.base import not_built


def rewind_cards(db: Session, user_id: uuid.UUID, start: date, end: date) -> dict[str, Any] | None:
    """The ``watch_insights`` section of a Rewind report (None when the person has no Watch activity)."""
    not_built("Watch insights")


def run_report_job(db: Session, job: CollectionJob) -> dict[str, Any]:
    """The ``watch_report`` job (``params.user_id``, ``params.period``): a monitoring report as the job's result."""
    not_built("Monitoring reports")


__all__ = ["rewind_cards", "run_report_job"]
