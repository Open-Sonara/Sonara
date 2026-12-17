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
from sqlalchemy.orm import Mapped, mapped_column, relationship

from sonara.db.base import Base, Timestamps, UUIDPrimaryKey
from sonara.models.accounts import User
from sonara.models.library import Track

# Fractional order keys compare byte-wise; the column must not use a locale collation.
OrderKey = String(64, collation="C")


class PlaylistFolder(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "playlist_folders"

    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    parent_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("playlist_folders.id", ondelete="CASCADE"))
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    position: Mapped[str] = mapped_column(OrderKey, nullable=False)
    depth: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")

    __table_args__ = (
        Index("ix_playlist_folders_owner", "owner_id", "parent_id", "position"),
        CheckConstraint("depth >= 0 AND depth < 8", name="depth"),
    )


class Playlist(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "playlists"

    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="custom")
    folder_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("playlist_folders.id", ondelete="SET NULL")
    )
    position: Mapped[str] = mapped_column(OrderKey, nullable=False)
    visibility: Mapped[str] = mapped_column(String(16), nullable=False, server_default="private")
    collaborative: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    artwork_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("artwork.id", ondelete="SET NULL"))
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    entry_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    duration_ms: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    owner: Mapped[User] = relationship(lazy="joined")

    __table_args__ = (
        Index("ix_playlists_owner", "owner_id", "folder_id", "position"),
        Index("ix_playlists_visibility", "visibility"),
        # snapshot (Phase 37): a dated copy of a generated playlist (the Release Radar archive); blend (Phase 42): a
        # participant's own kept copy of a Blend's playlist, rewritten when the Blend refreshes
        CheckConstraint(
            "kind IN ('custom', 'smart', 'imported', 'source_managed', 'snapshot', 'blend')", name="kind"
        ),
        CheckConstraint("visibility IN ('private', 'shared', 'authenticated')", name="visibility"),
    )


class PlaylistEntry(UUIDPrimaryKey, Base):
    """One slot in a playlist. The same track may appear several times intentionally."""

    __tablename__ = "playlist_entries"

    playlist_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("playlists.id", ondelete="CASCADE"), nullable=False
    )
    track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    position: Mapped[str] = mapped_column(OrderKey, nullable=False)
    added_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    added_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    # Snapshot used when the track disappears (or for unmatched imported entries in Phase 4).
    title_snapshot: Mapped[str | None] = mapped_column(String(500))
    artist_snapshot: Mapped[str | None] = mapped_column(String(500))
    # Phase 27: a recording found outside the library (Discover); the slot fills in when it is imported.
    external_recording_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("external_recordings.id", ondelete="SET NULL")
    )

    track: Mapped[Track | None] = relationship(lazy="joined")

    __table_args__ = (
        Index("uq_playlist_entries_position", "playlist_id", "position", unique=True),
        Index("ix_playlist_entries_track", "track_id"),
        Index(
            "ix_playlist_entries_external_recording",
            "external_recording_id",
            postgresql_where=text("external_recording_id IS NOT NULL"),
        ),
    )


class PlaylistMember(Base):
    """A user a playlist is shared with: a viewer, or a collaborator who can add (and optionally remove or
    reorder) tracks. Members only have access while the playlist's visibility is not ``private``."""

    __tablename__ = "playlist_members"

    playlist_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("playlists.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role: Mapped[str] = mapped_column(String(16), nullable=False, server_default="viewer")
    can_remove: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    can_reorder: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    added_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    user: Mapped[User] = relationship(foreign_keys=[user_id], lazy="joined")

    __table_args__ = (
        Index("ix_playlist_members_user", "user_id"),
        CheckConstraint("role IN ('viewer', 'collaborator')", name="role"),
    )


class PlaylistActivity(UUIDPrimaryKey, Timestamps, Base):
    """What happened to a playlist and who did it. Bursts of the same change by one person are merged."""

    __tablename__ = "playlist_activity"

    playlist_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("playlists.id", ondelete="CASCADE"), nullable=False
    )
    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))

    actor: Mapped[User | None] = relationship(lazy="joined")

    __table_args__ = (Index("ix_playlist_activity_playlist", "playlist_id", "updated_at"),)


class Favorite(Base):
    __tablename__ = "favorites"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    entity_type: Mapped[str] = mapped_column(String(16), primary_key=True)
    entity_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    # Phase 41: false when ``created_at`` is only when an import added it (the source gave no date), so Time Machine
    # never shows it as the day the person favorited it.
    date_known: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))

    __table_args__ = (
        Index("ix_favorites_user_type_created", "user_id", "entity_type", "created_at"),
        CheckConstraint("entity_type IN ('track', 'album', 'artist', 'playlist')", name="entity_type"),
    )


class UserRating(Base):
    __tablename__ = "user_ratings"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    rating: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (CheckConstraint("rating BETWEEN 1 AND 5", name="rating"),)
