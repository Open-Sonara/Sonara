"""Incremental runs and one-way sync (builder MP; decisions §15, spec §54.33, §54.35): ``kind='sync'`` jobs from a
plan (``engine.create_job(..., kind="sync")``) with checkpoints and mappings, scheduled through ``scheduled_tasks``;
removals at the source marked on mappings, never deleting Sonara data; Sonara → external and two-way sync not built.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import MigrationJob, MigrationPlan, User
from sonara.services.migrate.base import not_built


def request(db: Session, plan: MigrationPlan, by: User) -> MigrationJob:
    """Start an incremental sync of a plan now."""
    not_built("Migration sync")


def schedule(db: Session, plan: MigrationPlan, by: User, sync: dict[str, Any]) -> MigrationPlan:
    """Save the plan's sync schedule (``manual`` or ``scheduled`` every ``interval_hours``) as a scheduled task."""
    not_built("Scheduled migration sync")


__all__ = ["request", "schedule"]
