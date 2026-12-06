"""Personal and server exports (builder MP; decisions §14, spec §54.43): ``migration_exports`` rows run as async jobs
with expiring downloads (playlists M3U8/XSPF/JSON/CSV, favorites, ratings, follows, history with provenance,
statistics, collections, profiles, tags, lyrics only when user-entered or LRCLIB); no credentials, no restricted
third-party content. ``GET /me/export`` stays the synchronous personal JSON.
"""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import MigrationExport, User
from sonara.services.migrate.base import not_built

FORMATS = ("json", "csv", "m3u8", "xspf", "bundle")


def create_export(db: Session, user: User, *, scope: str, format: str, categories: list[str],
                  options: dict[str, Any] | None = None) -> MigrationExport:  # fmt: skip
    """Queue an export of the person's own data (``personal``) or, with ``migration.manage``, server data."""
    not_built("Exports")


def list_exports(
    db: Session, user: User, *, everyone: bool = False, limit: int = 50
) -> list[MigrationExport]:
    """The person's exports, newest first (``everyone`` with ``migration.manage``)."""
    not_built("Exports")


def get_for(db: Session, user: User, export_id: uuid.UUID) -> MigrationExport:
    """An export the person may see (their own; any with ``migration.manage``), else 404."""
    not_built("Exports")


def out(export: MigrationExport) -> dict[str, Any]:
    """An export as the API shows it (no stored path)."""
    not_built("Exports")


def delete(db: Session, user: User, export: MigrationExport) -> None:
    """Delete an export's file now (the row stays, ``deleted``)."""
    not_built("Exports")


def download_path(db: Session, user: User, export: MigrationExport) -> Path:
    """The ready export's file (404 when expired or someone else's)."""
    not_built("Exports")


def expire_due(db: Session) -> int:
    """Delete expired export files (``migrate.cleanup``)."""
    not_built("Exports")


__all__ = [
    "FORMATS",
    "create_export",
    "delete",
    "download_path",
    "expire_due",
    "get_for",
    "list_exports",
    "out",
]
