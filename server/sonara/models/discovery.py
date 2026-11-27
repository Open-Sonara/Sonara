"""Smart playlists, custom tags and (Phase 7) discovery state."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, ForeignKey, Index, Integer, String, Text, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, UUIDPrimaryKey


class SmartPlaylist(Base):
    """The rules behind a ``kind='smart'`` playlist. Matching tracks are materialized as its entries."""

    __tablename__ = "smart_playlists"

    playlist_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("playlists.id", ondelete="CASCADE"), primary_key=True
    )
    rules: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    sort: Mapped[str] = mapped_column(String(24), nullable=False, server_default="added")
    sort_direction: Mapped[str] = mapped_column(String(4), nullable=False, server_default="desc")
    limit_tracks: Mapped[int | None] = mapped_column(Integer)
    limit_minutes: Mapped[int | None] = mapped_column(Integer)
    random_seed: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    dirty: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    matched: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    refreshed_at: Mapped[datetime | None]
    error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (Index("ix_smart_playlists_dirty", "dirty"),)


class Tag(UUIDPrimaryKey, Base):
    """A custom label people put on tracks ("road trip", "wedding", "needs a better copy")."""

    __tablename__ = "tags"

    name: Mapped[str] = mapped_column(String(60), nullable=False)
    slug: Mapped[str] = mapped_column(String(80), unique=True, nullable=False)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)


class TrackTag(Base):
    __tablename__ = "track_tags"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    tag_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tags.id", ondelete="CASCADE"), primary_key=True)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_track_tags_tag_id", "tag_id"),)


class RecommendationHide(Base):
    """A track or artist someone asked not to be recommended (it stays in the library)."""

    __tablename__ = "recommendation_hides"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    entity_type: Mapped[str] = mapped_column(String(16), primary_key=True)  # track | artist
    entity_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)


class TrackLyrics(Base):
    """The lyrics kept for a track (stored locally so they work offline), and where they came from."""

    __tablename__ = "track_lyrics"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # found | none | instrumental | error
    source: Mapped[str | None] = mapped_column(String(16))  # user | embedded | sidecar | lrclib
    synced_lrc: Mapped[str | None] = mapped_column(Text)
    plain_text: Mapped[str | None] = mapped_column(Text)
    provider_id: Mapped[str | None] = mapped_column(String(64))
    language: Mapped[str | None] = mapped_column(String(16))
    offset_ms: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    locked: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    error: Mapped[str | None] = mapped_column(Text)
    fetched_at: Mapped[datetime | None]
    next_retry_at: Mapped[datetime | None]
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_track_lyrics_retry", "status", "next_retry_at"),)
