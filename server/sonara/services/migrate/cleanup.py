"""``migrate.cleanup`` (hourly system schedule): Sonara Migration's housekeeping. Expired uploads (unless a job in
progress reads them), credentials past their ``expires_at``, temporary files older than
``migration.temp_retention_hours`` under ``<data>/migration/tmp``, expired exports (``exports.expire_due``), files in
``<data>/migration/uploads`` and ``exports`` whose row is gone or no longer keeps a file (:func:`remove_orphans`: a
deleted account's raw exports must not stay on disk) and the preview documents of jobs that were cancelled or failed
before running (they can be large; the fingerprint stays). Durable jobs themselves are reconciled by the scheduler
tick (``engine.reconcile``).

:func:`on_user_deleted` runs before an account is deleted (``accounts.delete_user``): server sources the person
connected, and the plans, jobs and library-level review items of server sources, pass to another administrator, so
everyone else's provenance, mappings and imported counts from those servers survive; the person's own uploads and
exports are deleted with their files once the deletion commits.

While nothing was ever migrated the pass is one indexed lookup (:func:`anything_to_clean`). Never touches audio, the
library or anything outside ``<data>/migration``.
"""

from __future__ import annotations

import contextlib
import logging
import shutil
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import exists, select, update
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.timeutil import utcnow
from sonara.models import (
    MigrationExport,
    MigrationJob,
    MigrationPlan,
    MigrationReviewItem,
    MigrationSource,
    MigrationSourceCredential,
    MigrationUpload,
    User,
)
from sonara.models.migrate import JOB_ACTIVE
from sonara.services.migrate import credentials, uploads
from sonara.services.migrate.base import NotSupported, settings

logger = logging.getLogger("sonara.migrate.cleanup")

PREVIEW_DROP_AFTER = timedelta(days=30)


def temp_dir() -> Path:
    """Where builders put temporary files (``<data>/migration/tmp``; one subfolder per job: ``tmp/<job id>``).
    Anything here older than ``migration.temp_retention_hours`` is deleted by this pass."""
    return get_settings().data_dir / "migration" / "tmp"


def job_temp_dir(job_id: object) -> Path:
    """A job's own temporary folder (created on demand)."""
    folder = temp_dir() / str(job_id)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def _exports_dir() -> Path:
    return get_settings().data_dir / "migration" / "exports"


def _has_entries(folder: Path) -> bool:
    try:
        return folder.is_dir() and any(True for _ in folder.iterdir())
    except OSError:
        return False


def anything_to_clean(db: Session) -> bool:
    """Cheap guard: any upload, credential, export or job at all, a temporary folder, or files in the uploads or
    exports folders (orphans a deleted account left)."""
    if temp_dir().is_dir() or _has_entries(uploads.uploads_dir()) or _has_entries(_exports_dir()):
        return True
    return bool(db.scalar(select(
        exists().where(MigrationUpload.state.in_(("ready", "uploading")))
        | exists().where(MigrationSourceCredential.expires_at.isnot(None))
        | exists().where(MigrationExport.state == "ready")
        | exists().where(MigrationJob.preview.isnot(None), MigrationJob.state.in_(("cancelled", "failed")))
    )))  # fmt: skip


def remove_temp(now: datetime, retention_hours: int) -> int:
    """Delete entries of the temporary folder older than the retention (files and job folders)."""
    folder = temp_dir()
    if not folder.is_dir():
        return 0
    cutoff = (now - timedelta(hours=retention_hours)).timestamp()
    removed = 0
    for entry in folder.iterdir():
        with contextlib.suppress(OSError):
            if entry.is_symlink():
                entry.unlink()
                removed += 1
            elif entry.stat().st_mtime < cutoff:
                if entry.is_dir():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
                removed += 1
    return removed


def drop_old_previews(db: Session, now: datetime) -> int:
    """Clear preview documents of jobs cancelled or failed more than :data:`PREVIEW_DROP_AFTER` ago."""
    rows = db.execute(update(MigrationJob).where(
        MigrationJob.state.in_(("cancelled", "failed")), MigrationJob.preview.isnot(None),
        MigrationJob.finished_at < now - PREVIEW_DROP_AFTER,
    ).values(preview=None).returning(MigrationJob.id)).all()  # fmt: skip
    return len(rows)


def _keep(db: Session, model: Any, ids: list[uuid.UUID], states: tuple[str, ...]) -> set[uuid.UUID]:
    found: set[uuid.UUID] = set()
    for start in range(0, len(ids), 1000):
        chunk = ids[start : start + 1000]
        found.update(db.scalars(select(model.id).where(model.id.in_(chunk), model.state.in_(states))))
    return found


def _entry_id(name: str) -> uuid.UUID | None:
    try:
        return uuid.UUID(name)
    except ValueError:
        return None


def remove_orphans(db: Session, now: datetime) -> int:
    """Delete files under ``<data>/migration/uploads`` and ``exports`` that no row keeps any more: the row is gone
    (cascaded with a deleted account) or expired, deleted or failed. Uploads keep their file while ``ready`` or
    ``uploading``; exports while ``queued``, ``running`` or ``ready``. Entries younger than an hour stay (a row may be
    about to commit), and so do ``.part`` files (``uploads.expire_due`` removes those after a day)."""
    cutoff = (now - timedelta(hours=1)).timestamp()
    removed = 0
    for folder, model, states in ((uploads.uploads_dir(), MigrationUpload, ("ready", "uploading")),
                                  (_exports_dir(), MigrationExport, ("queued", "running", "ready"))):  # fmt: skip
        if not folder.is_dir():
            continue
        entries: dict[uuid.UUID, Path] = {}
        for entry in folder.iterdir():
            entry_id = _entry_id(entry.name)
            if entry_id is None:
                continue  # .part files (uploads.expire_due) or nothing Sonara wrote
            with contextlib.suppress(OSError):
                if not entry.is_symlink() and entry.stat().st_mtime < cutoff:
                    entries[entry_id] = entry
        kept = _keep(db, model, list(entries), states)
        for entry_id, entry in entries.items():
            if entry_id in kept:
                continue
            with contextlib.suppress(OSError):
                if entry.is_dir():
                    shutil.rmtree(entry)
                else:
                    entry.unlink()
                removed += 1
    return removed


def _heir(db: Session, user: User, actor: User | None) -> uuid.UUID | None:
    """Who takes over a deleted administrator's server sources: the administrator deleting the account when they hold
    ``migration.manage``, else another active migration manager, else the person deleting it."""
    from sonara.services.migrate import events

    if (
        actor is not None
        and actor.id != user.id
        and actor.is_active
        and actor.has_permission("migration.manage")
    ):
        return actor.id
    for person in events.managers(db):
        if person != user.id:
            return person
    return actor.id if actor is not None and actor.id != user.id else None


def _remove_paths(paths: list[Path]) -> None:
    for path in paths:
        with contextlib.suppress(OSError):
            if path.is_dir():
                shutil.rmtree(path)
            elif path.exists():
                path.unlink()


def on_user_deleted(db: Session, user: User, actor: User | None = None) -> dict[str, int]:
    """Before ``user`` is deleted (``accounts.delete_user``; the rows go by cascade afterwards).

    * Server-scope sources they connected (with the uploads those sources read), their plans of server sources, the
      jobs of server sources they own and the open library-level review items of server sources pass to another
      administrator (:func:`_heir`). Without this, deleting the administrator who connected a server would cascade
      away every other person's provenance, mappings, review items and imported play counts from it.
    * Personal sources, plans and personal review items go with the person (their own data). Their other active jobs
      are cancelled (the account they write to is going away).
    * Their uploads and exports are deleted with the rows; the files are removed once the deletion commits
      (:func:`remove_orphans` catches anything left by a crash)."""
    from sonara.services.migrate.categories import INFO

    heir = _heir(db, user, actor)
    server = select(MigrationSource.id).where(MigrationSource.scope == "server").scalar_subquery()
    counts = {"sources": 0, "plans": 0, "jobs": 0, "reviews": 0, "cancelled": 0, "files": 0}
    if heir is not None:
        mine = list(db.scalars(select(MigrationSource).where(MigrationSource.owner_id == user.id,
                                                             MigrationSource.scope == "server")))  # fmt: skip
        upload_ids = sorted({u for source in mine for u in source.upload_ids or []})
        for source in mine:
            source.owner_id = heir
        if upload_ids:
            db.execute(update(MigrationUpload).where(MigrationUpload.owner_id == user.id,
                                                     MigrationUpload.id.in_(upload_ids)).values(owner_id=heir))  # fmt: skip
        counts["sources"] = len(mine)
        counts["plans"] = len(db.execute(update(MigrationPlan).where(
            MigrationPlan.owner_id == user.id, MigrationPlan.source_id.in_(server))
            .values(owner_id=heir).returning(MigrationPlan.id)).all())  # fmt: skip
        counts["jobs"] = len(db.execute(update(MigrationJob).where(
            MigrationJob.owner_id == user.id, MigrationJob.source_id.in_(server))
            .values(owner_id=heir).returning(MigrationJob.id)).all())  # fmt: skip
        library = [c for c, info in INFO.items() if not info.personal]
        counts["reviews"] = len(db.execute(update(MigrationReviewItem).where(
            MigrationReviewItem.owner_id == user.id, MigrationReviewItem.source_id.in_(server),
            MigrationReviewItem.category.is_(None) | MigrationReviewItem.category.in_(library))
            .values(owner_id=heir).returning(MigrationReviewItem.id)).all())  # fmt: skip
    now = utcnow()
    counts["cancelled"] = len(db.execute(update(MigrationJob).where(
        MigrationJob.owner_id == user.id, MigrationJob.state.in_(JOB_ACTIVE))
        .values(state="cancelled", finished_at=now, worker_id=None,
                error="The account it imports into was deleted.").returning(MigrationJob.id)).all())  # fmt: skip
    paths: list[Path] = []
    for upload in db.scalars(select(MigrationUpload).where(MigrationUpload.owner_id == user.id)):
        if upload.stored_path:
            with contextlib.suppress(Exception):
                paths.append(uploads.path_of(upload))
    for export_id in db.scalars(select(MigrationExport.id).where(MigrationExport.owner_id == user.id)):
        paths.append(_exports_dir() / str(export_id))
    counts["files"] = len(paths)
    db.flush()
    if paths:
        from sonara.worker.dispatch import after_commit

        after_commit(db, lambda: _remove_paths(paths))
    return counts


def run(db: Session, now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    current = settings(db)
    result: dict[str, Any] = {
        "uploads_expired": uploads.expire_due(db, now),
        "credentials_removed": credentials.expire_due(db, now),
        "temp_removed": remove_temp(now, current.temp_retention_hours),
        "previews_dropped": drop_old_previews(db, now),
        "orphans_removed": remove_orphans(db, now),
    }
    try:
        from sonara.services.migrate import exports

        with db.begin_nested():
            result["exports_expired"] = exports.expire_due(db)
    except NotSupported:
        result["exports_expired"] = "unavailable"
    return result


__all__ = ["PREVIEW_DROP_AFTER", "anything_to_clean", "drop_old_previews", "job_temp_dir", "on_user_deleted",
           "remove_orphans", "remove_temp", "run", "temp_dir"]  # fmt: skip
