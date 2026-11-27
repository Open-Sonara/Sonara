"""Genres, metadata provenance, field locks, change history and catalog aliases (Phase 6)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, Float, ForeignKey, Index, Integer, SmallInteger, String, Text, func, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, Timestamps, UUIDPrimaryKey


class Genre(UUIDPrimaryKey, Timestamps, Base):
    """A node of the genre taxonomy. System genres come from the seed; others are created by people or
    from genre tags found in files (``auto_created``, flagged for review)."""

    __tablename__ = "genres"

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    slug: Mapped[str] = mapped_column(String(120), unique=True, nullable=False)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("genres.id", ondelete="RESTRICT"))
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    auto_created: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    needs_review: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    description: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (Index("ix_genres_parent_id", "parent_id"),)


class GenreAlias(Base):
    """Maps a normalized genre spelling to a genre. ``genre_id`` NULL means "ignore this tag"."""

    __tablename__ = "genre_aliases"

    alias: Mapped[str] = mapped_column(String(120), primary_key=True)
    genre_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("genres.id", ondelete="CASCADE"))
    source: Mapped[str] = mapped_column(String(16), nullable=False, server_default="user")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_genre_aliases_genre_id", "genre_id"),)


class TrackGenre(Base):
    __tablename__ = "track_genres"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    genre_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("genres.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(String(24), primary_key=True)
    confidence: Mapped[float] = mapped_column(Float, nullable=False, server_default=text("1"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_track_genres_genre_id", "genre_id"),)


class TrackSource(Base):
    """Metadata one source reported for a track (embedded tags, filename, providers), kept so the
    effective values can be re-resolved when precedence, locks or providers change."""

    __tablename__ = "track_sources"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    source: Mapped[str] = mapped_column(String(32), primary_key=True)
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    values: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    genre_keys: Mapped[list[str]] = mapped_column(
        ARRAY(String(120)), nullable=False, server_default=text("'{}'")
    )
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_track_sources_genre_keys", "genre_keys", postgresql_using="gin"),)


class MetadataLock(Base):
    """A field a person set by hand. Scans and enrichment never overwrite locked fields."""

    __tablename__ = "metadata_locks"

    entity_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    entity_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    field: Mapped[str] = mapped_column(String(32), primary_key=True)
    locked_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    locked_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)


class MetadataChangeSet(UUIDPrimaryKey, Base):
    """One edit (single, bulk, merge, undo…) grouping the field changes it made."""

    __tablename__ = "metadata_change_sets"

    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    source: Mapped[str] = mapped_column(String(32), nullable=False, server_default="user")
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(16), nullable=False)
    entity_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    summary: Mapped[str] = mapped_column(String(300), nullable=False, server_default="")
    undoable: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    reverts_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("metadata_change_sets.id", ondelete="SET NULL")
    )
    undone_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_metadata_change_sets_created_at", "created_at"),)


class MetadataHistory(UUIDPrimaryKey, Base):
    __tablename__ = "metadata_history"

    change_set_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("metadata_change_sets.id", ondelete="CASCADE"), nullable=False
    )
    entity_type: Mapped[str] = mapped_column(String(16), nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    field: Mapped[str] = mapped_column(String(32), nullable=False)
    old_value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    new_value: Mapped[Any] = mapped_column(JSONB, nullable=True)
    old_locked: Mapped[bool | None]
    new_locked: Mapped[bool | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("ix_metadata_history_change_set_id", "change_set_id"),
        Index("ix_metadata_history_entity", "entity_type", "entity_id", "created_at"),
    )


class ArtistAlias(Base):
    """Another spelling of an artist (an old name after a rename or merge). Scans link it to the artist."""

    __tablename__ = "artist_aliases"

    name_normalized: Mapped[str] = mapped_column(String(500), primary_key=True)
    artist_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("artists.id", ondelete="CASCADE"), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False, server_default="user")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_artist_aliases_artist_id", "artist_id"),)


class AlbumAlias(Base):
    """An old (album artist, title) identity of an album after a rename or merge."""

    __tablename__ = "album_aliases"

    album_artist_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("artists.id", ondelete="CASCADE"), primary_key=True
    )
    title_normalized: Mapped[str] = mapped_column(String(500), primary_key=True)
    album_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("albums.id", ondelete="CASCADE"), nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_album_aliases_album_id", "album_id"),)


class TrackEnrichment(Base):
    """Where a track stands with a metadata provider (MusicBrainz): matched, waiting for review, not found…"""

    __tablename__ = "track_enrichment"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    method: Mapped[str | None] = mapped_column(String(16))
    score: Mapped[int | None] = mapped_column(SmallInteger)
    recording_id: Mapped[uuid.UUID | None]
    release_id: Mapped[uuid.UUID | None]
    candidates: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)
    attempted_at: Mapped[datetime | None]
    next_attempt_at: Mapped[datetime | None]
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index("ix_track_enrichment_status", "provider", "status"),
        Index("ix_track_enrichment_next_attempt", "next_attempt_at"),
    )
