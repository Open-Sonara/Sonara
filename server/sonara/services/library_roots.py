"""Library root configuration and the restricted directory browser.

Phase 31 (Sonara Storage): every root has a storage location (``storage_location_id``). Creating a local root
creates its local location on the built-in provider "This server" (same name, mode from ``read_only``, enabled);
``read_only`` stays authoritative and the location's mode follows it; deleting the root drops that location when
nothing else uses it. Roots on remote locations (``path`` = ``storage://<location id>``) are created by
``create_remote_root``, which the scan builder adds next to :func:`create_root`; nothing here treats such a path as
a folder.
"""

from __future__ import annotations

import os
import uuid
from dataclasses import dataclass
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import Conflict, NotFound, PathNotAllowed, ValidationFailed
from sonara.core.paths import (
    DirectoryHealth,
    directory_health,
    is_within,
    paths_overlap,
    resolve_within_bases,
)
from sonara.models import LibraryRoot, User
from sonara.services import audit

MAX_BROWSE_ENTRIES = 1000


def allowed_bases() -> list[Path]:
    return list(get_settings().library_bases)


def list_roots(db: Session) -> list[LibraryRoot]:
    return list(db.scalars(select(LibraryRoot).order_by(LibraryRoot.name, LibraryRoot.id)))


def get_root(db: Session, root_id: uuid.UUID) -> LibraryRoot:
    root = db.get(LibraryRoot, root_id)
    if root is None:
        raise NotFound("Library root not found.")
    return root


def health(root: LibraryRoot) -> DirectoryHealth:
    return directory_health(Path(root.path))


def _validate_name(name: str) -> str:
    value = name.strip()
    if not value or len(value) > 100:
        raise ValidationFailed({"name": ["must be 1-100 characters"]})
    return value


def _validate_patterns(patterns: list[str]) -> list[str]:
    cleaned = []
    if len(patterns) > 100:
        raise ValidationFailed({"excluded_patterns": ["at most 100 patterns"]})
    for pattern in patterns:
        value = pattern.strip()
        if not value or len(value) > 200 or "\x00" in value:
            raise ValidationFailed({"excluded_patterns": ["patterns must be 1-200 characters"]})
        cleaned.append(value)
    return cleaned


def create_root(
    db: Session,
    *,
    actor: User,
    name: str,
    path: str,
    read_only: bool,
    managed: bool,
    enabled: bool,
    excluded_patterns: list[str],
    create: bool,
    ip_address: str | None,
) -> LibraryRoot:
    name = _validate_name(name)
    patterns = _validate_patterns(excluded_patterns)
    if read_only and managed:
        raise ValidationFailed({"managed": ["a read-only library cannot be managed"]})

    bases = allowed_bases()
    resolved, _base = resolve_within_bases(path, bases)
    if create and not resolved.exists():
        if read_only:
            raise ValidationFailed({"create": ["cannot create a read-only library"]})
        # resolve_within_bases already proved the target is inside a base; create only missing levels.
        try:
            resolved.mkdir(parents=True, exist_ok=True)
        except PermissionError:
            message = (
                "Sonara isn't allowed to create folders here. Make the music folder writable by the user "
                "Sonara runs as (PUID/PGID), or create the folder yourself."
            )
            raise ValidationFailed({"path": [message]}) from None
        except OSError as exc:
            raise ValidationFailed({"path": [f"the folder couldn't be created ({exc.strerror})"]}) from None
        resolved, _base = resolve_within_bases(str(resolved), bases)
    if not resolved.is_dir():
        raise ValidationFailed({"path": ["directory does not exist"]})
    state = directory_health(resolved)
    if not state.readable:
        raise ValidationFailed({"path": ["directory is not readable by the Sonara process"]})
    if managed and not state.writable:
        raise ValidationFailed(
            {"managed": ["a managed library must be writable by the Sonara process (check PUID/PGID)"]}
        )

    # Sonara Storage: the cache (remote music kept on this server) and staging folders are never a library
    cache_dir = Path(os.path.realpath(get_settings().resolved_cache_dir))
    if paths_overlap(resolved, cache_dir):
        raise ValidationFailed(
            {"path": ["this folder holds Sonara's caches; choose a folder with your music instead"]}
        )

    for existing in list_roots(db):
        if paths_overlap(resolved, Path(existing.path)):
            raise Conflict(
                f"This folder overlaps the existing library '{existing.name}' ({existing.path}).",
                details={"fields": {"path": ["overlaps an existing library root"]}},
            )

    from sonara.services.storage import locations as storage_locations

    location = storage_locations.create_local_root_location(db, name=name, path=str(resolved), read_only=read_only,
                                                             actor=actor)  # fmt: skip
    root = LibraryRoot(
        name=name,
        path=str(resolved),
        read_only=read_only,
        managed=managed,
        enabled=enabled,
        excluded_patterns=patterns,
        storage_location_id=location.id,
    )
    db.add(root)
    db.flush()
    audit.record(
        db,
        "library_root.create",
        actor=actor,
        target_type="library_root",
        target_id=root.id,
        ip_address=ip_address,
        details={"path": root.path, "read_only": read_only, "managed": managed, "created_dir": create},
    )
    return root


def update_root(
    db: Session,
    root: LibraryRoot,
    *,
    actor: User,
    name: str | None = None,
    read_only: bool | None = None,
    managed: bool | None = None,
    enabled: bool | None = None,
    excluded_patterns: list[str] | None = None,
    ip_address: str | None = None,
) -> LibraryRoot:
    changes: dict[str, object] = {}
    if name is not None:
        root.name = _validate_name(name)
        changes["name"] = root.name
    new_read_only = root.read_only if read_only is None else read_only
    new_managed = root.managed if managed is None else managed
    if new_read_only and new_managed:
        raise ValidationFailed({"managed": ["a read-only library cannot be managed"]})
    if new_managed and not root.managed and not health(root).writable:
        raise ValidationFailed({"managed": ["a managed library must be writable by the Sonara process"]})
    if read_only is not None:
        root.read_only = read_only
        changes["read_only"] = read_only
    if managed is not None:
        root.managed = managed
        changes["managed"] = managed
    if enabled is not None:
        root.enabled = enabled
        changes["enabled"] = enabled
    if excluded_patterns is not None:
        root.excluded_patterns = _validate_patterns(excluded_patterns)
        changes["excluded_patterns"] = root.excluded_patterns
    from sonara.services.storage import locations as storage_locations

    storage_locations.sync_root(db, root)
    db.flush()
    audit.record(
        db,
        "library_root.update",
        actor=actor,
        target_type="library_root",
        target_id=root.id,
        ip_address=ip_address,
        details=changes,
    )
    return root


def delete_root(db: Session, root: LibraryRoot, *, actor: User, ip_address: str | None) -> None:
    """Remove the root from Sonara. Files on disk are never touched."""
    audit.record(
        db,
        "library_root.delete",
        actor=actor,
        target_type="library_root",
        target_id=root.id,
        ip_address=ip_address,
        details={"path": root.path},
    )
    from sqlalchemy import delete as sql_delete

    from sonara.models import AudioFile, StorageLocation
    from sonara.services.library.catalog import prune_orphans, refresh_availability
    from sonara.services.storage import locations as storage_locations

    track_ids = [
        t for t in db.scalars(select(AudioFile.track_id).where(AudioFile.library_root_id == root.id)) if t
    ]
    location = db.get(StorageLocation, root.storage_location_id)
    db.execute(sql_delete(AudioFile).where(AudioFile.library_root_id == root.id))
    db.delete(root)
    db.flush()
    if location is not None:
        storage_locations.release_root_location(db, location)
    refresh_availability(db, track_ids)
    prune_orphans(db)


@dataclass(frozen=True, slots=True)
class BrowseEntry:
    name: str
    path: str
    readable: bool
    writable: bool


@dataclass(frozen=True, slots=True)
class BrowseResult:
    path: str | None
    parent: str | None
    bases: list[str]
    entries: list[BrowseEntry]


def browse(path: str | None) -> BrowseResult:
    bases = allowed_bases()
    base_strings = [str(b) for b in bases]
    if not path:
        roots = [
            BrowseEntry(
                name=str(b),
                path=str(b),
                readable=os.access(b, os.R_OK | os.X_OK),
                writable=os.access(b, os.W_OK | os.X_OK),
            )
            for b in bases
            if b.is_dir()
        ]
        return BrowseResult(path=None, parent=None, bases=base_strings, entries=roots)

    resolved, base = resolve_within_bases(path, bases)
    if not resolved.is_dir():
        raise NotFound("Directory not found.")
    entries: list[BrowseEntry] = []
    try:
        with os.scandir(resolved) as it:
            for entry in it:
                if entry.name.startswith(".") or not entry.is_dir(follow_symlinks=True):
                    continue
                real = Path(os.path.realpath(entry.path))
                if not is_within(real, base):
                    continue  # symlink escaping the base
                entries.append(
                    BrowseEntry(
                        name=entry.name,
                        path=str(resolved / entry.name),
                        readable=os.access(real, os.R_OK | os.X_OK),
                        writable=os.access(real, os.W_OK | os.X_OK),
                    )
                )
                if len(entries) >= MAX_BROWSE_ENTRIES:
                    break
    except PermissionError as exc:
        raise PathNotAllowed("This directory cannot be read by the Sonara process.") from exc
    entries.sort(key=lambda e: e.name.casefold())
    parent = None if resolved == base else str(resolved.parent)
    return BrowseResult(path=str(resolved), parent=parent, bases=base_strings, entries=entries)
