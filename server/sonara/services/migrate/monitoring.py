"""Monitoring translation and activation (builder MC; decisions §9, §12, spec §54.28, §54.30).

Contract: :func:`write_monitors` turns ``MonitorRecord`` s (Lidarr, bundles, streaming follows) into follows and
monitoring paused ``imported``, release monitors and Watch targets paused, subscriptions disabled without their first
sync, Collections paused with acquisition off; over-cap rows become review items. :func:`activation_preview` and
:func:`activate` are the "Review imported monitoring" step (request usage, staggered activation). MC registers
``monitoring`` and ``collections``.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import MigrationJob, User
from sonara.services.migrate.base import not_built
from sonara.services.migrate.engine import BatchResult, StageContext


def write_monitors(ctx: StageContext, records: list[Any]) -> BatchResult:
    not_built("Migrating monitoring")


def activation_preview(db: Session, job: MigrationJob, by: User) -> dict[str, Any]:
    """What activating the job's imported monitoring would do: targets, expected requests, acquisition effects."""
    not_built("Activating imported monitoring")


def activate(db: Session, job: MigrationJob, by: User, selection: dict[str, Any]) -> dict[str, Any]:
    """Resume the selected imported monitoring, staggered over the refresh intervals."""
    not_built("Activating imported monitoring")


__all__ = ["activate", "activation_preview", "write_monitors"]
