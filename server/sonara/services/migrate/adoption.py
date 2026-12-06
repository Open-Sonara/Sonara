"""Media adoption (builder MA; decisions §12, spec §54.9, §54.11): zero-copy and read-only adoption of the folders a
source reads, through library roots and the scanner.

Contract:

* :func:`adopt_folder` creates or reuses a library root for a folder under ``library_bases`` (read-only by default:
  shared mode, MD21; overlapping sources map into sub-paths, MD22) and requests a scan carrying the migration
  context (:func:`request_scan`). Never the Inbox (MD20). Never writes to the folder.
* :func:`request_scan` starts a scan of a root with ``library_scans.migration_job_id`` set (the scanner seam: during
  such scans no on-import replication or variants, no per-track hook deliveries, one migration notification instead of
  "Library scan finished", duplicate detection deferred to the job's end; ``scanner.request_scan`` must not merge it
  into an unrelated running scan, MX31).
* MA registers the ``media`` category (``engine.register_category``) with ``media``/``verify`` steps.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy.orm import Session

from sonara.models import MigrationJob
from sonara.services.migrate.base import not_built
from sonara.services.migrate.engine import StageContext


@dataclass(slots=True)
class AdoptionResult:
    library_root_id: uuid.UUID
    created_root: bool
    read_only: bool
    scan_id: uuid.UUID | None = None


def adopt_folder(ctx: StageContext, *, path: str, mode: str) -> AdoptionResult:
    """Adopt ``path`` (absolute, under ``library_bases``) as a library root in ``mode`` (``zero_copy`` or
    ``read_only``), journaled (``library_roots`` ``created``), and request its scan with the migration context."""
    not_built("Adopting folders into the library")


def request_scan(db: Session, job: MigrationJob, library_root_id: uuid.UUID) -> uuid.UUID:
    """Start a scan of one root for a migration job (``library_scans.migration_job_id``); returns the scan id."""
    not_built("Migration library scans")


__all__ = ["AdoptionResult", "adopt_folder", "request_scan"]
