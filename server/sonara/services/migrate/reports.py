"""Migration reports (builder MP; decisions §11, spec §54.42): the report document assembled from stages, counters,
journal and reviews (JSON, CSV, human-readable), and a diagnostic export with credentials, tokens, signed URLs, URL
userinfo and absolute paths removed (MX56). Partial results are never reported as completed (MX62). The engine calls
:func:`build` when a job finishes and keeps its own basic report until it's built.
"""

from __future__ import annotations

from collections.abc import Iterator
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import MigrationJob
from sonara.services.migrate.base import not_built


def build(db: Session, job: MigrationJob) -> dict[str, Any]:
    """The §54.42 report document of a finished job."""
    not_built("Migration reports")


def to_csv(db: Session, job: MigrationJob) -> Iterator[str]:
    """The report's item lines as CSV (streamed)."""
    not_built("Migration reports")


def diagnostics(db: Session, job: MigrationJob) -> dict[str, Any]:
    """A redacted diagnostic document for support."""
    not_built("Migration diagnostics")


__all__ = ["build", "diagnostics", "to_csv"]
