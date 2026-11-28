"""The Sonara Inbox: processing runs and the per-file journal (which doubles as the import report)."""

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
    LargeBinary,
    String,
    Text,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, Timestamps, UUIDPrimaryKey

ITEM_STATUSES = ("planned", "importing", "imported", "quarantined", "skipped", "failed", "restored", "deleted",
                 "rolled_back")  # fmt: skip


class InboxRun(UUIDPrimaryKey, Timestamps, Base):
    """One pass over the inbox (or a preview of one)."""

    __tablename__ = "inbox_runs"

    trigger: Mapped[str] = mapped_column(String(16), nullable=False)  # schedule | manual | preview
    dry_run: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    # queued | running | completed | failed | rolled_back
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    counts: Mapped[dict[str, int]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    # bytes: planned (total size), additional (new disk space needed), free per destination library
    usage: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    __table_args__ = (
        Index("ix_inbox_runs_created", "created_at"),
        CheckConstraint(
            "status IN ('queued', 'running', 'completed', 'failed', 'rolled_back')", name="status"
        ),
    )


class InboxItem(UUIDPrimaryKey, Timestamps, Base):
    """One file of a run: what was found, what was decided, and every file operation's outcome.

    ``status`` moves planned → importing → imported (or quarantined, skipped, failed); a crash between
    "importing" and "imported" is repaired on the next run. Rollback reverses imported items.
    """

    __tablename__ = "inbox_items"

    run_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("inbox_runs.id", ondelete="CASCADE"), nullable=False)
    source_path: Mapped[str] = mapped_column(Text, nullable=False)  # relative to the inbox
    batch: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=""
    )  # top-level folder, "" for loose files
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    mtime: Mapped[datetime] = mapped_column(nullable=False)
    sha256: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="planned")
    # unknown_recording | corrupt | unsupported | uncertain_metadata | duplicate | conflict | permissions | no_library
    reason: Mapped[str | None] = mapped_column(String(32))
    operation: Mapped[str | None] = mapped_column(String(16))  # move | copy | hardlink | reflink
    destination_root_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("library_roots.id", ondelete="SET NULL")
    )
    destination_path: Mapped[str | None] = mapped_column(Text)
    quarantine_path: Mapped[str | None] = mapped_column(Text)  # relative to the quarantine folder
    # the metadata used for the destination, its source (tags | recognition | person) and changes from the tags
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    score: Mapped[float | None] = mapped_column(Float)
    duplicate_of_track_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tracks.id", ondelete="SET NULL")
    )
    track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    audio_file_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("audio_files.id", ondelete="SET NULL"))
    error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_inbox_items_run", "run_id"),
        Index("ix_inbox_items_status", "status"),
        Index("ix_inbox_items_source", "source_path"),
        CheckConstraint("status IN " + str(ITEM_STATUSES), name="status"),
    )
