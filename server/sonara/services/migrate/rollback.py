"""Rollback (builder MP; decisions §11, spec §54.39): a preview first, then a ``kind='rollback'`` job that walks the
journal backwards calling each category's registered ``rollback`` (``engine.CategoryHandler.rollback``), deletes only
journal-created rows, keeps what changed after the import or is used elsewhere (reported), restores ``before`` values
unless changed since, removes listening events by ``migration_job_id``, rolls back storage copies through storage job
rollback, never touches source files, and resumes from the journal after an interruption.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import MigrationJob, User
from sonara.services.migrate.base import not_built


def rollback_preview(db: Session, job: MigrationJob, by: User) -> dict[str, Any]:
    """What rolling ``job`` back would remove, restore, keep (and why) and leave for review."""
    not_built("Rolling back migrations")


def request_rollback(db: Session, job: MigrationJob, by: User) -> MigrationJob:
    """Create the rollback job (``engine.create_kind_job``); the owner for personal jobs, ``migration.manage``
    otherwise."""
    not_built("Rolling back migrations")


def run_job(db: Session, job: MigrationJob) -> str:
    """The rollback job runner (``engine.KIND_RUNNERS``): "done" or "stopped" (``engine.keep_going``)."""
    not_built("Rolling back migrations")


__all__ = ["request_rollback", "rollback_preview", "run_job"]
