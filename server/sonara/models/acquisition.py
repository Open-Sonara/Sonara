from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, UUIDPrimaryKey

ACTIVE_JOB_STATES = (
    "queued", "awaiting_approval", "resolving", "downloading", "paused", "verifying", "importing",
)  # fmt: skip
TERMINAL_JOB_STATES = ("completed", "failed", "cancelled", "skipped")


class AcquisitionSource(UUIDPrimaryKey, Base):
    """An administrator's explicit authorization to acquire media from a source."""

    __tablename__ = "acquisition_sources"

    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    scope_type: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_value: Mapped[str] = mapped_column(String(200), nullable=False)
    label: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    notes: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    granted_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    revoked_at: Mapped[datetime | None]

    __table_args__ = (
        Index(
            "uq_acquisition_sources_active",
            "provider",
            "scope_type",
            "scope_value",
            unique=True,
            postgresql_where=text("revoked_at IS NULL"),
        ),
        CheckConstraint(
            "scope_type IN ('video', 'track', 'playlist', 'channel', 'provider')", name="scope_type"
        ),
    )


class DownloadJob(UUIDPrimaryKey, Base):
    """A durable acquisition job. Celery carries only its id; this row is the source of truth."""

    __tablename__ = "download_jobs"

    job_key: Mapped[str] = mapped_column(String(200), nullable=False)
    state: Mapped[str] = mapped_column(String(24), nullable=False, server_default="queued")
    failure_kind: Mapped[str | None] = mapped_column(String(16))
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    source_id: Mapped[str] = mapped_column(String(200), nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    title: Mapped[str | None] = mapped_column(String(500))
    artist: Mapped[str | None] = mapped_column(String(500))
    uploader: Mapped[str | None] = mapped_column(String(500))
    duration_s: Mapped[int | None] = mapped_column(Integer)
    via_playlist_id: Mapped[str | None] = mapped_column(String(64))  # authorizing provider playlist, if any
    requested_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    import_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("import_entries.id", ondelete="SET NULL")
    )
    target_playlist_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("playlists.id", ondelete="SET NULL")
    )
    subscription_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("subscription_entries.id", ondelete="SET NULL", use_alter=True)
    )
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    # requested by an automation (Sonara Flow): never skips the authorized sources, whoever owns the workflow
    automatic: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    progress: Mapped[float | None] = mapped_column(Float)
    bytes_done: Mapped[int | None] = mapped_column(BigInteger)
    bytes_total: Mapped[int | None] = mapped_column(BigInteger)
    speed_bps: Mapped[float | None] = mapped_column(Float)
    eta_s: Mapped[int | None] = mapped_column(Integer)
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    max_attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="4")
    next_attempt_at: Mapped[datetime | None]
    worker_id: Mapped[str | None] = mapped_column(String(128))
    heartbeat_at: Mapped[datetime | None]
    message: Mapped[str | None] = mapped_column(Text)
    result_track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    result_path: Mapped[str | None] = mapped_column(Text)
    media: Mapped[str] = mapped_column(String(8), nullable=False, server_default="audio")  # audio | video
    result_video_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("music_videos.id", ondelete="SET NULL")
    )
    # Phase 35 (migration 0060): who asked, beyond the person: {"kind": "collection" | "flow" | …, "collection_id",
    # "missing_recording_id"} and, for Sonara Flow, the step's origin (execution_id, workflow_id, correlation_id,
    # depth, ancestry, test), so completion events run inside it and Flow's chain limits apply.
    origin: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # Phase 35 (migration 0066): "it's a whole album or mix", split into tracks once it's in the library (the
    # compilation importer, services/compilations/downloads.py): {"state": waiting | processing | review | done |
    # failed | cancelled | skipped, "replace_in_playlist", "same_artist", "import_id", "message"} and, until the import
    # is made, what the source said ("chapters", "description", "artist"). Null: a plain download.
    split: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index(
            "uq_download_jobs_active_key",
            "job_key",
            unique=True,
            postgresql_where=text("state NOT IN ('completed', 'failed', 'cancelled', 'skipped')"),
        ),
        Index("ix_download_jobs_state_priority", "state", "priority", "created_at"),
        Index("ix_download_jobs_created", "created_at"),
        Index(
            "ix_download_jobs_split_waiting",
            "finished_at",
            postgresql_where=text("(split ->> 'state') = 'waiting'"),
        ),
        CheckConstraint(
            "state IN ('queued', 'awaiting_approval', 'resolving', 'downloading', 'paused', 'verifying', "
            "'importing', 'completed', 'failed', 'cancelled', 'skipped')",
            name="state",
        ),
        CheckConstraint(
            "failure_kind IS NULL OR failure_kind IN "
            "('transient', 'unavailable', 'policy', 'invalid', 'disk_full', 'internal', 'cancelled')",
            name="failure_kind",
        ),
    )
