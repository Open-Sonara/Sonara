"""Shared basics of Sonara Quality: its errors, its settings and the cheap guards of scheduled passes."""

from __future__ import annotations

from typing import NoReturn

from sqlalchemy import exists, select
from sqlalchemy.orm import Session

from sonara.core.errors import SonaraError
from sonara.services.settings import QualitySettings, get_group


class NotSupported(SonaraError):
    """A part of Sonara Quality that isn't built on this server yet. API code ``not_supported`` (501), the same code
    Sonara Collections uses."""

    status_code, code = 501, "not_supported"


class QualityConflict(SonaraError):
    """A quality operation that can't run now: another upgrade or rollback of the same track is active, a backup is
    required but no backup location is configured, and the like. ``details.reason`` says which."""

    status_code, code = 409, "quality_conflict"


def not_built(feature: str) -> NoReturn:
    """Raise :class:`NotSupported` for a part of Quality that isn't built yet."""
    raise NotSupported(f"{feature} isn't built yet.", details={"feature": feature})


def settings(db: Session) -> QualitySettings:
    """The ``quality`` settings group (validated; defaults when nobody saved it)."""
    return get_group(db, "quality", QualitySettings)


def anything_watched(db: Session) -> bool:
    """Whether any recording is on the upgrade watchlist (active), the guard of ``quality.monitor``: one indexed
    lookup, so a server that never uses Quality pays nothing more."""
    from sonara.models import QualityWatch

    return bool(db.scalar(select(exists().where(QualityWatch.status == "active"))))


def any_quality_data(db: Session) -> bool:
    """Whether Quality has been used at all (a profile, an assignment, a status row, a watch entry, a backup, a job or
    a history entry), the guard of ``quality.reconcile`` and the digest."""
    from sonara.models import (
        AudioBackup,
        QualityHistory,
        QualityJob,
        QualityProfile,
        QualityProfileAssignment,
        QualityWatch,
        RecordingQualityStatus,
    )

    for model in (QualityProfileAssignment, RecordingQualityStatus, QualityWatch, AudioBackup, QualityJob,
                  QualityProfile, QualityHistory):  # fmt: skip
        if db.scalar(select(exists().where(model.created_at.isnot(None)))):
            return True
    return False


def any_backups(db: Session) -> bool:
    """Whether any backup that verification or retention cares about exists (the guard of ``quality.backups``)."""
    from sonara.models import AudioBackup

    return bool(db.scalar(select(exists().where(AudioBackup.state.in_(("creating", "verified", "failed"))))))


def track_key(track_id: object) -> str:
    """The job key that serializes mutations of one track's assets (upgrades, rollbacks, preferred changes):
    ``quality:track:<id>``. Only one active job may hold it (``quality_jobs.job_key``)."""
    return f"quality:track:{track_id}"
