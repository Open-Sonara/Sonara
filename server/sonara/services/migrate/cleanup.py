"""``migrate.cleanup`` (hourly system schedule): Sonara Migration's housekeeping. Expired uploads (unless a job in
progress reads them), credentials past their ``expires_at``, temporary files older than
``migration.temp_retention_hours`` under ``<data>/migration/tmp``, expired exports (MP's ``exports.expire_due``;
skipped while not built) and the preview documents of jobs that were cancelled or failed before running (they can be
large; the fingerprint stays). Durable jobs themselves are reconciled by the scheduler tick (``engine.reconcile``).

While nothing was ever migrated the pass is one indexed lookup (:func:`anything_to_clean`). Never touches audio, the
library or anything outside ``<data>/migration``.
"""

from __future__ import annotations

import contextlib
import logging
import shutil
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import exists, select, update
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.timeutil import utcnow
from sonara.models import MigrationExport, MigrationJob, MigrationSourceCredential, MigrationUpload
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


def anything_to_clean(db: Session) -> bool:
    """Cheap guard: any upload, credential, export or job at all, or a temporary folder."""
    if temp_dir().is_dir():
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


def run(db: Session, now: datetime | None = None) -> dict[str, Any]:
    now = now or utcnow()
    current = settings(db)
    result: dict[str, Any] = {
        "uploads_expired": uploads.expire_due(db, now),
        "credentials_removed": credentials.expire_due(db, now),
        "temp_removed": remove_temp(now, current.temp_retention_hours),
        "previews_dropped": drop_old_previews(db, now),
    }
    try:
        from sonara.services.migrate import exports

        with db.begin_nested():
            result["exports_expired"] = exports.expire_due(db)
    except NotSupported:
        result["exports_expired"] = "not_built"
    return result


__all__ = ["PREVIEW_DROP_AFTER", "anything_to_clean", "drop_old_previews", "job_temp_dir", "remove_temp", "run",
           "temp_dir"]  # fmt: skip
