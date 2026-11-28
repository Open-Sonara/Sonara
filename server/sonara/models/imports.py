from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, ForeignKey, Index, Integer, SmallInteger, String, Text, func, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, UUIDPrimaryKey


class ImportBatch(UUIDPrimaryKey, Base):
    """One imported playlist: parsed entries, matching progress and the resulting playlist."""

    __tablename__ = "import_batches"

    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    source_type: Mapped[str] = mapped_column(String(24), nullable=False)
    source_ref: Mapped[str | None] = mapped_column(Text)  # file name or URL (for display / attribution)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    playlist_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("playlists.id", ondelete="SET NULL"))
    options: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    total: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    matched: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    review: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    unmatched: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    skipped: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    duplicates_avoided: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    heartbeat_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )
    finished_at: Mapped[datetime | None]

    __table_args__ = (
        Index("ix_import_batches_owner_created", "owner_id", "created_at"),
        CheckConstraint(
            "state IN ('queued', 'matching', 'ready', 'applied', 'failed', 'cancelled')", name="state"
        ),
        CheckConstraint(
            "source_type IN ('spotify_export', 'spotify_api', 'csv', 'json', 'm3u', 'text', 'youtube', 'deezer', "
            "'apple_music', 'musicbrainz', 'jamendo', 'internet_archive', 'feed', 'tidal', 'soundcloud')",
            name="source_type",
        ),
    )


class ImportEntry(UUIDPrimaryKey, Base):
    __tablename__ = "import_entries"

    batch_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("import_batches.id", ondelete="CASCADE"), nullable=False
    )
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    artists: Mapped[list[str]] = mapped_column(
        ARRAY(String(500)), nullable=False, server_default=text("'{}'")
    )
    album: Mapped[str | None] = mapped_column(String(500))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    isrc: Mapped[str | None] = mapped_column(String(15))
    explicit: Mapped[bool | None]
    source_id: Mapped[str | None] = mapped_column(String(200))  # e.g. spotify:track:… or a video id
    source_url: Mapped[str | None] = mapped_column(Text)
    location: Mapped[str | None] = mapped_column(Text)  # file path from M3U playlists
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    score: Mapped[int | None] = mapped_column(SmallInteger)
    decision: Mapped[str | None] = mapped_column(String(16))
    factors: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    candidates: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    playlist_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("playlist_entries.id", ondelete="SET NULL")
    )
    reviewed_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # Acquisition candidates found by searching a provider (e.g. YouTube) for entries not in the library.
    found_url: Mapped[str | None] = mapped_column(Text)
    found_score: Mapped[int | None] = mapped_column(SmallInteger)
    found_candidates: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    found_at: Mapped[datetime | None]

    __table_args__ = (
        Index("uq_import_entries_position", "batch_id", "position", unique=True),
        Index("ix_import_entries_status", "batch_id", "status"),
        CheckConstraint(
            "status IN ('pending', 'matched', 'review', 'unmatched', 'rejected', 'skipped')", name="status"
        ),
        CheckConstraint(
            "decision IS NULL OR decision IN ('auto', 'review', 'manual', 'user', 'file', 'acquired')",
            name="decision",
        ),
    )
