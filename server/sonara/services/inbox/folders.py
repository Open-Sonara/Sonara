"""Watched folders: extra inbox folders with their own processing mode, file operation and default library.

Paths go through :mod:`sonara.core.paths`: they must lie inside the library locations (``SONARA_LIBRARY_BASES``),
Sonara's data folder or its downloads folder, and never overlap a library, the quarantine, Sonara's own folders,
the main inbox or another watched folder. Each folder has its own durable schedule (``scheduled_tasks`` row
``inbox.run`` with the folder's id). Removing a folder never touches its files; its journal stays.
"""

from __future__ import annotations

import os
import random
import uuid
from datetime import timedelta
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.paths import directory_health, is_within, paths_overlap, resolve_within_bases
from sonara.core.timeutil import utcnow
from sonara.models import LibraryRoot, ScheduledTask, User, WatchedFolder
from sonara.services import audit
from sonara.services.inbox import service

MAX_FOLDERS = 50


def allowed_bases() -> list[Path]:
    s = get_settings()
    out: list[Path] = []
    for base in [*s.library_bases, s.data_dir, s.resolved_downloads_dir]:
        if base not in out:
            out.append(base)
    return out


def list_folders(db: Session) -> list[WatchedFolder]:
    return list(db.scalars(select(WatchedFolder).order_by(WatchedFolder.name, WatchedFolder.id)))


def get_folder(db: Session, folder_id: uuid.UUID) -> WatchedFolder:
    row = db.get(WatchedFolder, folder_id)
    if row is None:
        raise NotFound("Watched folder not found.")
    return row


def _name(value: str) -> str:
    value = " ".join(value.split())
    if not value or len(value) > 100:
        raise ValidationFailed({"name": ["must be 1-100 characters"]})
    return value


def _real(path: Path) -> Path:
    return Path(os.path.realpath(path))


def validate_path(db: Session, raw: str, *, create: bool, exclude: uuid.UUID | None = None) -> Path:
    """The resolved folder, or a 400/409/422 saying why it can't be watched."""
    bases = allowed_bases()
    resolved, _base = resolve_within_bases(raw, bases)
    if create and not resolved.exists():
        try:
            resolved.mkdir(parents=True, exist_ok=True)
        except PermissionError:
            raise ValidationFailed(
                {"path": ["Sonara isn't allowed to create this folder (check PUID/PGID)"]}
            ) from None
        except OSError as exc:
            raise ValidationFailed({"path": [f"the folder couldn't be created ({exc.strerror})"]}) from None
        resolved, _base = resolve_within_bases(str(resolved), bases)
    if not resolved.is_dir():
        raise ValidationFailed({"path": ["directory does not exist"]})
    if not directory_health(resolved).readable:
        raise ValidationFailed({"path": ["directory is not readable by the Sonara process"]})
    s = get_settings()
    data = _real(s.data_dir)
    if is_within(data, resolved):
        raise ValidationFailed(
            {"path": ["choose a folder inside Sonara's data folder, not the data folder or above it"]}
        )

    def clash(message: str) -> Conflict:
        return Conflict(message, details={"fields": {"path": [message]}})

    for library in db.scalars(select(LibraryRoot)):
        if library.path.startswith("storage://"):  # a remote library has no folder to overlap
            continue
        if paths_overlap(resolved, _real(Path(library.path))):
            raise clash(f"This folder overlaps the library '{library.name}' ({library.path}).")
    for name, path in service._internal_dirs():
        if paths_overlap(resolved, _real(path)):
            raise clash(f"This folder overlaps {name} ({path}).")
    if paths_overlap(resolved, _real(s.resolved_inbox_dir)):
        raise clash(f"This folder overlaps the main inbox ({s.resolved_inbox_dir}).")
    for other in list_folders(db):
        if other.id != exclude and paths_overlap(resolved, _real(Path(other.path))):
            raise clash(f"This folder overlaps the watched folder '{other.name}' ({other.path}).")
    return resolved


def _root_id(db: Session, value: uuid.UUID | None) -> uuid.UUID | None:
    if value is None:
        return None
    root = db.get(LibraryRoot, value)
    if root is None or not root.managed or root.read_only or not root.enabled:
        raise ValidationFailed({"default_root_id": ["choose an enabled, writable managed library"]})
    return root.id


def sync_schedule(db: Session, folder: WatchedFolder | None, folder_id: uuid.UUID) -> None:
    """The folder's durable schedule follows its mode (none for manual or disabled folders)."""
    row = db.scalar(select(ScheduledTask).where(ScheduledTask.task_name == "inbox.run",
                                                ScheduledTask.entity_id == folder_id))  # fmt: skip
    if folder is None:
        if row is not None:
            db.delete(row)
        db.flush()
        return
    interval = service.schedule_interval(folder.mode)
    enabled = folder.enabled and folder.mode != "manual"
    now = utcnow()
    if row is None:
        db.add(ScheduledTask(task_name="inbox.run", entity_id=folder_id, interval_seconds=interval, enabled=enabled,
                             next_run_at=now + timedelta(seconds=random.randint(5, 30))))  # noqa: S311  # fmt: skip
    elif row.interval_seconds != interval or row.enabled != enabled:
        row.interval_seconds, row.enabled = interval, enabled
        row.next_run_at = min(row.next_run_at, now + timedelta(seconds=interval))
    db.flush()


def create_folder(db: Session, *, actor: User, name: str, path: str, enabled: bool, mode: str, operation: str,
                  default_root_id: uuid.UUID | None, create: bool, ip_address: str | None) -> WatchedFolder:  # fmt: skip
    if len(list_folders(db)) >= MAX_FOLDERS:
        raise Conflict(f"Sonara watches at most {MAX_FOLDERS} extra folders.")
    folder = WatchedFolder(name=_name(name), path=str(validate_path(db, path, create=create)), enabled=enabled,
                           mode=mode, operation=operation, default_root_id=_root_id(db, default_root_id),
                           created_by_id=actor.id)  # fmt: skip
    db.add(folder)
    db.flush()
    sync_schedule(db, folder, folder.id)
    audit.record(db, "inbox.folder_create", actor=actor, target_type="watched_folder", target_id=folder.id,
                 ip_address=ip_address, details={"path": folder.path, "mode": mode, "operation": operation})  # fmt: skip
    return folder


def update_folder(db: Session, folder: WatchedFolder, *, actor: User, fields: dict[str, object],
                  ip_address: str | None) -> WatchedFolder:  # fmt: skip
    """Change the given fields (``name``, ``path``, ``enabled``, ``mode``, ``operation``, ``default_root_id``)."""
    changes: dict[str, object] = {}
    if "name" in fields:
        folder.name = _name(str(fields["name"]))
        changes["name"] = folder.name
    if "path" in fields:
        new = str(
            validate_path(db, str(fields["path"]), create=bool(fields.get("create")), exclude=folder.id)
        )
        if new != folder.path:
            folder.path = new
            changes["path"] = new
    for key in ("enabled", "mode", "operation"):
        if key in fields and fields[key] is not None:
            setattr(folder, key, fields[key])
            changes[key] = fields[key]
    if "default_root_id" in fields:
        value = fields["default_root_id"]
        folder.default_root_id = _root_id(db, value if isinstance(value, uuid.UUID) else None)
        changes["default_root_id"] = str(folder.default_root_id) if folder.default_root_id else None
    db.flush()
    sync_schedule(db, folder, folder.id)
    audit.record(db, "inbox.folder_update", actor=actor, target_type="watched_folder", target_id=folder.id,
                 ip_address=ip_address, details=changes)  # fmt: skip
    return folder


def delete_folder(db: Session, folder: WatchedFolder, *, actor: User, ip_address: str | None) -> None:
    """Stop watching a folder. Its files stay where they are; its journal (and quarantine) keeps its location."""
    audit.record(db, "inbox.folder_delete", actor=actor, target_type="watched_folder", target_id=folder.id,
                 ip_address=ip_address, details={"path": folder.path})  # fmt: skip
    folder_id = folder.id
    db.delete(folder)
    db.flush()
    sync_schedule(db, None, folder_id)
