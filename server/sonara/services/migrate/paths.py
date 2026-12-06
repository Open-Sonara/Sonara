"""Path mapping (builder MA; decisions §6, spec §54.10): translate the paths a source reports into files inside
Sonara's library roots, over ``migration_path_mappings`` (rows managed by ``sources.set_path_mappings``).

Contract: POSIX, Windows drive paths, UNC shares, ``file://`` URLs (percent-decoded),
S3 keys, paths relative to a playlist file's folder, Unicode NFC/NFD, case-insensitive sources; longest prefix first;
traversal-safe (no ``..``, no escape through links: ``core.paths``); an in-memory index per root for bulk lookups.
Never rewrites anything at the source. Used by MI (exact matches by path), ML (playlist files) and MS (server paths).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import MigrationSource
from sonara.services.migrate.base import not_built


@dataclass(slots=True)
class MappedPath:
    """A source path inside a library root: ``relative_path`` (POSIX, inside the root) and ``absolute``."""

    library_root_id: uuid.UUID
    relative_path: str
    absolute: Path
    mapping_id: uuid.UUID | None = None


@dataclass(slots=True)
class PathValidation:
    """A sample of a source's paths checked against the mappings (§54.10 "validate mapped files")."""

    sampled: int = 0
    mapped: int = 0
    unmapped: int = 0
    missing: int = 0
    examples: list[dict[str, Any]] = field(default_factory=list)


def map(
    db: Session, source: MigrationSource, path: str, *, relative_to: str | None = None
) -> MappedPath | None:
    """The library file a source path names (None when no mapping covers it or it would leave its root)."""
    not_built("Path mapping")


def map_many(db: Session, source: MigrationSource, paths: Iterable[str]) -> dict[str, MappedPath | None]:
    """Bulk :func:`map` through an in-memory index (hundreds of thousands of paths, no query per path)."""
    not_built("Path mapping")


def validate(db: Session, source: MigrationSource, *, sample: int = 500) -> PathValidation:
    """Mapped, unmapped and missing counts on a sample of the source's paths, before import."""
    not_built("Path mapping validation")


def suggest(db: Session, source: MigrationSource, discovered: list[str]) -> list[dict[str, Any]]:
    """Mapping suggestions from discovered source roots (Plex ``Part.file``, Jellyfin ``Path``, Lidarr root folders,
    iTunes ``Music Folder``): ``[{source_prefix, style, library_root_id?, dest_prefix?}]``."""
    not_built("Path mapping suggestions")


__all__ = ["MappedPath", "PathValidation", "map", "map_many", "suggest", "validate"]
