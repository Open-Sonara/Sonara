"""Sonara Quality (Phase 36), QL: API shapes of a recording's assets, rollback previews and the Backup Manager. Never
paths, object keys or URLs; checksums are hex."""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import Field

from sonara.schemas.common import Schema, UTCDateTime
from sonara.schemas.quality import QualityJobOut


class AssetRootOut(Schema):
    id: uuid.UUID
    name: str
    read_only: bool


class AssetCopyOut(Schema):
    """Another stored copy of an asset (a replica, an archive or a backup). Its location's id and name only for people
    who manage Quality or Storage (else null)."""

    id: uuid.UUID
    location_id: uuid.UUID | None
    location_name: str | None
    role: str
    state: str
    verify_ok: bool | None
    verified_at: UTCDateTime | None
    protected: bool
    retain_until: UTCDateTime | None


class BackupOut(Schema):
    """A backup of a replaced (or manually backed-up) asset. ``protected``: protected right now (within its
    retention); "protected" is enforced by Sonara, not by a provider's object lock. ``same_device``: on the same disk
    as the library (rollback convenience, no protection against a disk failure). ``reachable``: its copy can be read
    now. ``location_id`` and ``location_name`` only for people who manage Quality or Storage (else null).
    ``vault_backed``: the backup is an object Sonara Vault already holds (no separate copy; read through Vault)."""

    id: uuid.UUID
    audio_file_id: uuid.UUID | None
    track_id: uuid.UUID | None
    track_title: str | None
    replacement_audio_file_id: uuid.UUID | None
    location_id: uuid.UUID | None
    location_name: str | None
    state: str
    protection: str
    protected: bool
    retain_until: UTCDateTime | None
    reason: str
    policy: dict[str, Any]
    size_bytes: int | None
    source_sha256: str | None
    backup_sha256: str | None
    verified_at: UTCDateTime | None
    verify_ok: bool | None
    same_device: bool
    original_tier: str | None
    original_quality: dict[str, Any]
    created_at: UTCDateTime
    updated_at: UTCDateTime
    restored_at: UTCDateTime | None
    deleted_at: UTCDateTime | None
    created_by_id: uuid.UUID | None
    job_id: uuid.UUID | None
    reachable: bool
    vault_backed: bool = False


class AssetOut(Schema):
    """One asset (``audio_files`` row) of a recording."""

    id: uuid.UUID
    track_id: uuid.UUID | None
    status: str
    status_detail: str | None
    preferred: bool  # pinned as the preferred file
    primary: bool  # the file playback uses now
    superseded_by_id: uuid.UUID | None
    codec: str | None
    container: str | None
    bitrate_kbps: int | None
    sample_rate_hz: int | None
    bit_depth: int | None
    channels: int | None
    duration_ms: int | None
    size_bytes: int | None
    lossless: bool | None
    integrity_status: str | None
    integrity_level: str | None
    integrity_checked_at: UTCDateTime | None
    authenticity: str | None
    source: str | None
    summary: dict[str, Any]
    library_root: AssetRootOut | None
    acquired_at: UTCDateTime | None
    created_at: UTCDateTime
    copies: list[AssetCopyOut]
    backups: list[BackupOut]


class TrackAssetsOut(Schema):
    """``GET /tracks/{id}/audio-files``: the assets and the upgrade or rollback in progress, if any."""

    track_id: uuid.UUID
    preferred_audio_file_id: uuid.UUID | None
    primary_audio_file_id: uuid.UUID | None
    items: list[AssetOut]
    active_jobs: list[QualityJobOut]


class PreferredOut(Schema):
    track_id: uuid.UUID
    preferred_audio_file_id: uuid.UUID | None
    primary_audio_file_id: uuid.UUID | None


class RollbackPreviewOut(Schema):
    track_id: uuid.UUID
    restore_audio_file_id: uuid.UUID
    current_audio_file_id: uuid.UUID | None
    backup_id: uuid.UUID | None
    backup_state: str | None
    reachable: bool
    needs_restore: bool
    already_preferred: bool
    busy_job_id: uuid.UUID | None
    before: dict[str, Any] | None
    after: dict[str, Any] | None


class BackupPage(Schema):
    items: list[BackupOut]
    next_cursor: str | None = None


class BackupSummaryOut(Schema):
    """The Backup Manager's header: counts per state, bytes held, the quota and the settings that matter."""

    states: dict[str, int]
    used_bytes: int
    quota_bytes: int | None
    configured: bool  # a routing rule sends "audio backups" somewhere
    maintenance_enabled: bool
    automatic_cleanup: bool
    cleanup_confirm_over: int


class CleanupConfirmIn(Schema):
    job_id: uuid.UUID
    confirm_large: bool = Field(
        default=False, description="Required for more than cleanup_confirm_over backups."
    )


__all__ = ["AssetCopyOut", "AssetOut", "AssetRootOut", "BackupOut", "BackupPage", "BackupSummaryOut",
           "CleanupConfirmIn", "PreferredOut", "RollbackPreviewOut", "TrackAssetsOut"]  # fmt: skip
