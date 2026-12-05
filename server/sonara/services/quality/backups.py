"""QL: protected audio backups (§52.21) and their retention and cleanup (§52.22).

A backup is an ``audio_backups`` row plus a ``media_asset_locations`` copy with role ``backup`` (``asset_type``
"audio_file", ``protected``, ``retain_until``) made with the existing ``objects.copy`` and verified with checksums
(``storage_integrity_checks``; ``source_sha256``/``backup_sha256``). The destination is Storage's routing for content
type ``audio_backups`` (``storage.manage`` configures it); none configured → "replace with backup" defers (job
``waiting``, ``waiting_for`` "backup_location") and offers keep both. A local general location may be the target
(``same_device`` true, with the spec's warning). Backup-only locations have ``playback_allowed`` false. "Protected" is
enforced by Sonara (no provider object lock): say so. Backups never appear in the library or search and never stream
unless explicitly authorized. ``uq_media_asset_locations_asset`` allows one copy per (asset, location): a backup
can't share a location with a replica of the same asset (QM19). ``duplicate_backups`` and Collections' cleanup stay
separate (QM18).

Job kinds registered here: ``backup`` (one asset), ``backup_verify`` (one backup or a scheduled batch) and
``backup_cleanup`` (a preview that waits ``ready`` with the list, confirmed by :func:`cleanup_confirm`).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.services.quality.base import not_built

if TYPE_CHECKING:
    from sonara.models import AudioBackup, AudioFile, QualityJob, StorageLocation, User


def destination(db: Session, audio: AudioFile) -> StorageLocation | None:
    """Where a backup of ``audio`` goes (routing content type ``audio_backups``), or None when not configured."""
    not_built("Quality backups")


def capacity_ok(db: Session, location: StorageLocation, size_bytes: int) -> bool:
    """Whether the location has room (free space and ``quality.backup_quota_gb``)."""
    not_built("Quality backups")


def create(db: Session, audio: AudioFile, *, reason: str = "upgrade", user: User | None = None,
           job: QualityJob | None = None, replacement_audio_file_id: uuid.UUID | None = None) -> AudioBackup:  # fmt: skip
    """Copy and verify a backup (``creating`` → ``verified`` or ``failed``); ``quality.backup_created`` /
    ``quality.backup_failed``; history ``backup_created``/``backup_failed``. Raises ``QualityConflict`` with reason
    ``no_backup_location`` or ``no_capacity`` (callers wait or offer keep both)."""
    not_built("Quality backups")


def verify(db: Session, backup: AudioBackup, *, job: QualityJob | None = None) -> AudioBackup:
    """Check a backup's checksum (``verify_ok``, ``verified_at``); a damaged backup is ``failed`` and reported."""
    not_built("Quality backups")


def list_backups(db: Session, user: User, *, state: str | None = None, track_id: uuid.UUID | None = None,
                 before: tuple[datetime, uuid.UUID] | None = None, limit: int = 50) -> list[AudioBackup]:  # fmt: skip
    """Backups, newest first (keyset on ``(created_at, id)``)."""
    not_built("Quality backups")


def get(db: Session, user: User, backup_id: uuid.UUID) -> AudioBackup:
    """A backup (``quality.use`` sees backups of recordings they can see); 404 otherwise."""
    not_built("Quality backups")


def request_verify(db: Session, user: User, backup: AudioBackup) -> QualityJob:
    """Queue a ``backup_verify`` job for one backup (``POST /quality/backups/{id}/verify``, 202)."""
    not_built("Quality backups")


def delete(db: Session, user: User, backup: AudioBackup) -> None:
    """Delete one backup's copy and mark it ``deleted`` (``quality.manage``; a protected backup within retention needs
    the administrator's ``automatic_cleanup``-level confirmation per the route); history ``backup_deleted``."""
    not_built("Quality backups")


def cleanup_preview(db: Session, user: User, *, filters: dict[str, Any] | None = None) -> QualityJob:
    """A ``backup_cleanup`` job computing what would go (state ``ready``, ``result``: ``{"backup_ids", "count",
    "bytes"}``, expiring after ``jobs.PREVIEW_TTL``)."""
    not_built("Quality backup cleanup")


def cleanup_confirm(db: Session, user: User, job: QualityJob) -> QualityJob:
    """Carry out a ready preview (``quality.manage`` and the administrator setting; more than
    ``cleanup_confirm_over`` backups needs the route's explicit confirmation)."""
    not_built("Quality backup cleanup")


def run(db: Session) -> dict[str, Any]:
    """The ``quality.backups`` schedule (off by default): verification due (``backup_verify_interval_days``), expiry
    (``quality.backup_expiring``/``quality.backup_expired``), quota warnings (``quality.backup_quota_reached``) and,
    only when ``automatic_cleanup``, deletion of expired backups. Returns a summary."""
    not_built("Quality backup maintenance")


__all__ = ["capacity_ok", "cleanup_confirm", "cleanup_preview", "create", "delete", "destination", "get",
           "list_backups", "request_verify", "run", "verify"]  # fmt: skip
