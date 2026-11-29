"""The Sonara Inbox: watched folders, processing runs and the per-file journal (which doubles as the import report)."""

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
FOLDER_MODES = ("continuous", "every_5_minutes", "hourly", "daily", "manual")
FOLDER_OPERATIONS = ("move", "copy", "hardlink", "reflink")


class WatchedFolder(UUIDPrimaryKey, Timestamps, Base):
    """An extra inbox folder with its own processing mode, file operation and default library.

    The main inbox (``SONARA_INBOX_DIR``) isn't a row: its settings are the ``inbox`` settings group. The path is
    validated through :mod:`sonara.core.paths` and never overlaps a library, the quarantine or another inbox.
    """

    __tablename__ = "watched_folders"

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    path: Mapped[str] = mapped_column(Text, nullable=False)  # resolved absolute path
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    mode: Mapped[str] = mapped_column(String(16), nullable=False, server_default="every_5_minutes")
    operation: Mapped[str] = mapped_column(String(16), nullable=False, server_default="move")
    # None: the inbox settings' default library
    default_root_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("library_roots.id", ondelete="SET NULL")
    )
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    __table_args__ = (
        Index("uq_watched_folders_path", "path", unique=True),
        CheckConstraint("mode IN " + str(FOLDER_MODES), name="mode"),
        CheckConstraint("operation IN " + str(FOLDER_OPERATIONS), name="operation"),
    )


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
    # all (every folder) | main (the main inbox) | folder (``folder_id``)
    scope: Mapped[str] = mapped_column(String(8), nullable=False, server_default="all")
    folder_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("watched_folders.id", ondelete="SET NULL"))

    __table_args__ = (
        Index("ix_inbox_runs_created", "created_at"),
        CheckConstraint("scope IN ('all', 'main', 'folder')", name="scope"),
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
    # the watched folder (None: the main inbox); ``folder_path`` keeps its location for restore and rollback
    folder_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("watched_folders.id", ondelete="SET NULL"))
    folder_path: Mapped[str | None] = mapped_column(Text)
    source_path: Mapped[str] = mapped_column(Text, nullable=False)  # relative to the inbox folder
    kind: Mapped[str] = mapped_column(
        String(8), nullable=False, server_default="audio"
    )  # audio | video | other
    batch: Mapped[str] = mapped_column(
        Text, nullable=False, server_default=""
    )  # top-level folder, "" for loose files
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    mtime: Mapped[datetime] = mapped_column(nullable=False)
    sha256: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="planned")
    # unknown_recording | corrupt | unsupported | uncertain_metadata | duplicate | conflict | permissions | no_library
    # (no_library items stay "failed": the file waits in the inbox for a library that can receive it)
    reason: Mapped[str | None] = mapped_column(String(32))
    operation: Mapped[str | None] = mapped_column(String(16))  # move | copy | hardlink | reflink
    destination_root_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("library_roots.id", ondelete="SET NULL")
    )
    destination_path: Mapped[str | None] = mapped_column(
        Text
    )  # in the library, or the videos folder (videos)
    quarantine_path: Mapped[str | None] = mapped_column(Text)  # relative to the quarantine folder
    # the metadata used for the destination, its source (tags | recognition | person) and changes from the tags
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    score: Mapped[float | None] = mapped_column(Float)
    duplicate_of_track_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tracks.id", ondelete="SET NULL")
    )
    track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    audio_file_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("audio_files.id", ondelete="SET NULL"))
    video_file_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("video_files.id", ondelete="SET NULL"))
    error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_inbox_items_run", "run_id"),
        Index("ix_inbox_items_status", "status"),
        Index("ix_inbox_items_source", "source_path"),
        Index("ix_inbox_items_folder", "folder_id"),
        CheckConstraint("status IN " + str(ITEM_STATUSES), name="status"),
        CheckConstraint("kind IN ('audio', 'video', 'other')", name="kind"),
    )
