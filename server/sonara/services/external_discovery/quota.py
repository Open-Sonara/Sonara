"""The storage quota for automatic discovery acquisitions (rules and automatic originals).

Usage is what those acquisitions really put in the library: the present audio files of tracks that downloads
requested automatically (wishlist entries marked ``automatic``) completed. The administrator's
``auto_acquire_quota_gb`` (settings group ``discovery``) caps it; 0 turns automatic acquisition off. The rules
runner stops when the quota is full, and the acquisition engine refuses an automatic download that would go over it
(checked again with the real file size before the file is imported).
"""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import AudioFile, DownloadJob, WishlistItem

GB = 1024**3


def limit_bytes(db: Session) -> int:
    from sonara.services.external_discovery import engine

    return int(engine.config(db).auto_acquire_quota_gb) * GB


def used_bytes(db: Session) -> int:
    tracks = (
        select(DownloadJob.result_track_id)
        .join(WishlistItem, WishlistItem.download_job_id == DownloadJob.id)
        .where(WishlistItem.automatic.is_(True), DownloadJob.state == "completed",
               DownloadJob.result_track_id.is_not(None))
    )  # fmt: skip
    total = db.scalar(
        select(func.coalesce(func.sum(AudioFile.size_bytes), 0)).where(
            AudioFile.track_id.in_(tracks), AudioFile.status == "present"
        )
    )
    return int(total or 0)


def problem(db: Session, extra_bytes: int = 0) -> str | None:
    """Why an automatic acquisition (of ``extra_bytes`` more, if known) can't go ahead, or None."""
    limit = limit_bytes(db)
    if limit <= 0:
        return "Automatic acquisition is off: its storage quota is 0 GB."
    if used_bytes(db) + max(0, extra_bytes) > limit:
        return f"The storage quota for automatic discovery acquisitions ({limit // GB} GB) is full."
    return None


def is_automatic(db: Session, job_id: uuid.UUID) -> bool:
    return (
        db.scalar(
            select(WishlistItem.id)
            .where(WishlistItem.download_job_id == job_id, WishlistItem.automatic.is_(True))
            .limit(1)
        )
        is not None
    )


def job_problem(db: Session, job_id: uuid.UUID, extra_bytes: int = 0) -> str | None:
    """For a download an automatic rule requested: whether it would go over the quota (None otherwise)."""
    return problem(db, extra_bytes) if is_automatic(db, job_id) else None
