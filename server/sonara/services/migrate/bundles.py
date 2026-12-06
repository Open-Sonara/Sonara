"""Sonara migration bundles (builder MP; decisions §14, spec §54.44): ``*.sonara-migration.zip`` exports (an async
``export_bundle`` job, streamed, JSONL members, ``manifest.json`` with sha256 per member) and their import through the
``sonara_bundle`` adapter (validated with the archive caps, checksums verified, records handed to the category
handlers, Flow workflows imported turned off).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import MigrationJob, User
from sonara.services.migrate.base import not_built

BUNDLE_FORMAT = "sonara-migration-bundle"
FORMAT_VERSION = 1
SUFFIX = ".sonara-migration.zip"


@dataclass(slots=True)
class BundleManifest:
    format: str
    format_version: int
    sonara_version: str
    instance_id: str
    exported_at: str
    scope: str
    categories: list[str] = field(default_factory=list)
    counts: dict[str, int] = field(default_factory=dict)
    members: dict[str, str] = field(default_factory=dict)  # member name -> sha256
    media: list[dict[str, Any]] = field(default_factory=list)


def read_manifest(path: Path) -> BundleManifest:
    """Validate a bundle (format, version, caps, checksums) and return its manifest."""
    not_built("Reading migration bundles")


def request_export(db: Session, user: User, *, categories: list[str], scope: str = "personal",
                   options: dict[str, Any] | None = None) -> MigrationJob:  # fmt: skip
    """Queue an ``export_bundle`` job (``engine.create_kind_job``) of the person's own data (``personal``) or, with
    ``migration.manage``, server data; its ``migration_exports`` row carries the download."""
    not_built("Exporting migration bundles")


def run_export_job(db: Session, job: MigrationJob) -> str:
    """The ``export_bundle`` job runner (``engine.KIND_RUNNERS``): "done" or "stopped" (``engine.keep_going``)."""
    not_built("Exporting migration bundles")


__all__ = ["BUNDLE_FORMAT", "FORMAT_VERSION", "SUFFIX", "BundleManifest", "read_manifest", "request_export",
           "run_export_job"]  # fmt: skip
