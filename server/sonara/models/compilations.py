"""Compilation importing (Phase 20): long recordings turned into tracks, as files or as virtual tracks.

A **source** is the long recording: a track already in the library (a two-hour mix, a concert, a file with a CUE
sheet) or an authorized link that is downloaded first through the acquisition engine. An **import** describes how
to cut it: its **chapters** (start, end, title, artist…) come from embedded chapters, CUE or JSON chapter files,
video chapters, a description or pasted tracklist, album durations, or silence detection (marked uncertain), and
are edited before processing. Processing either extracts each chapter to its own file with FFmpeg, or creates
**virtual tracks** that play a span of the original file. Originals are never deleted unless configured.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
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

from sonara.db.base import Base, Timestamps, UUIDPrimaryKey


class CompilationSource(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "compilation_sources"

    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # track | url
    track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    url: Mapped[str | None] = mapped_column(Text)
    provider: Mapped[str | None] = mapped_column(String(32))
    download_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("download_jobs.id", ondelete="SET NULL")
    )
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    description: Mapped[str | None] = mapped_column(Text)
    chapters: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    cue_sheet: Mapped[str | None] = mapped_column(Text)  # a CUE sheet found next to the file
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="ready"
    )  # downloading|ready|failed
    error: Mapped[str | None] = mapped_column(Text)
    # A link source's download was started by this import, and the file it created: only that file may be removed.
    own_download: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    downloaded_file_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("audio_files.id", ondelete="SET NULL")
    )
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    __table_args__ = (CheckConstraint("kind IN ('track', 'url')", name="kind"),)


class CompilationImport(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "compilation_imports"

    source_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("compilation_sources.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    album: Mapped[str | None] = mapped_column(String(500))  # album name given to the tracks
    album_artist: Mapped[str | None] = mapped_column(String(500))
    # chapters without an artist of their own are by the album artist (only when someone says so)
    same_artist: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    chapter_origin: Mapped[str | None] = mapped_column(String(16))  # where the current chapters came from
    mode: Mapped[str | None] = mapped_column(String(16))  # split | virtual (chosen when processing)
    # draft | processing | completed | failed | cancelled
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="draft")
    options: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    playlist_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("playlists.id", ondelete="SET NULL"))
    report: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(
            "status IN ('draft', 'processing', 'completed', 'failed', 'cancelled')", name="status"
        ),
        Index("ix_compilation_imports_user", "user_id", "created_at"),
    )


class CompilationChapter(UUIDPrimaryKey, Base):
    __tablename__ = "compilation_chapters"

    import_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("compilation_imports.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    start_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    end_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    artist: Mapped[str | None] = mapped_column(String(500))
    album: Mapped[str | None] = mapped_column(String(500))
    excluded: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )  # intros, ads, outros
    uncertain: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )  # detected, not given
    # pending | done | duplicate | failed | skipped
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint("end_ms > start_ms", name="span"),
        Index("ix_compilation_chapters_import", "import_id", "position"),
    )


class VirtualTrack(Base):
    """A track that is a span of another recording's file (no file of its own)."""

    __tablename__ = "virtual_tracks"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    source_track_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False
    )
    start_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    end_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    import_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("compilation_imports.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint("end_ms > start_ms", name="span"),
        Index("ix_virtual_tracks_source", "source_track_id"),
    )
