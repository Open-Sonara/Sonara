"""Quality profile translation (builder MC; decisions §12, spec §54.29): ``QualityProfileRecord`` s → Sonara Quality
profiles via the portable importer (system scope for ``migration.manage``), ``needs_review``, safe replacement and
verified backups on, destructive replacement never inferred; incompatible rules → review items. Quality analysis of
imported media requested in bounded batches after the job. MC registers ``quality_profiles``.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import MigrationJob, User
from sonara.services.migrate.base import not_built
from sonara.services.migrate.engine import BatchResult, StageContext


def write_profiles(ctx: StageContext, records: list[Any]) -> BatchResult:
    not_built("Migrating quality profiles")


def request_analysis(db: Session, job: MigrationJob, by: User, *, batch: int = 500) -> int:
    """Queue Quality analysis of the job's imported media in bounded batches; returns how many were requested."""
    not_built("Quality analysis of migrated media")


__all__ = ["request_analysis", "write_profiles"]
