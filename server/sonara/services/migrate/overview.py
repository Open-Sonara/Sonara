"""The Migration center's overview and job metrics (builder MX; spec §54.41).

Contract: :func:`dashboard` counts for the overview page (personal: one's own; managers: everyone's with
``everyone``); :func:`job_metrics` per job: source platform, mode, stage, progress, processed/imported/matched,
duplicates prevented, review, failed, bytes, speed, remaining work, quota restrictions, and an ETA **only** with
enough samples (MX55).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import MigrationJob, User
from sonara.services.migrate.base import not_built


def dashboard(db: Session, user: User, *, everyone: bool = False) -> dict[str, Any]:
    not_built("The migration overview")


def job_metrics(db: Session, job: MigrationJob) -> dict[str, Any]:
    not_built("Migration job metrics")


__all__ = ["dashboard", "job_metrics"]
