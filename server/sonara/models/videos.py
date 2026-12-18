"""Music videos: videos (embedded or local), their links to tracks with sync offsets, local files, captions and
preferences."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    Uuid,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, Timestamps, UUIDPrimaryKey

VIDEO_KINDS = ("official", "lyric", "live", "acoustic", "visualizer", "user", "alternate")
SOURCE_KINDS = ("youtube", "vimeo", "dailymotion", "local", "upload")
CAPTION_SOURCES = ("sidecar", "embedded", "upload")


class MusicVideo(UUIDPrimaryKey, Timestamps, Base):
    """One video. ``source_kind`` says how it plays: an embedded YouTube, Vimeo or Dailymotion player, or a
    local/uploaded file."""

    __tablename__ = "music_videos"

    title: Mapped[str] = mapped_column(String(500), nullable=False)
    artist: Mapped[str | None] = mapped_column(String(500))
    kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="official")
    source_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    source_ref: Mapped[str] = mapped_column(
        String(500), nullable=False
    )  # the service's video id, or the file's id
    channel: Mapped[str | None] = mapped_column(String(200))
    channel_id: Mapped[str | None] = mapped_column(String(64))
    official: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    thumbnail_artwork_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("artwork.id", ondelete="SET NULL")
    )
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    __table_args__ = (
        Index("uq_music_videos_source", "source_kind", "source_ref", unique=True),
        CheckConstraint("kind IN " + str(VIDEO_KINDS), name="kind"),
        CheckConstraint("source_kind IN " + str(SOURCE_KINDS), name="source_kind"),
    )


class TrackVideoLink(Base):
    """A video of a track. ``sync_offset_ms``: video time = audio time + offset (only when ``same_recording``)."""

    __tablename__ = "track_video_links"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    video_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("music_videos.id", ondelete="CASCADE"), primary_key=True
    )
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="suggested")
    confidence: Mapped[float] = mapped_column(Float, nullable=False, server_default=text("1"))
    same_recording: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    sync_offset_ms: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"), nullable=False)
    decided_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime | None]

    __table_args__ = (
        Index("ix_track_video_links_video", "video_id"),
        CheckConstraint("status IN ('suggested', 'confirmed', 'rejected')", name="status"),
    )


class VideoFile(UUIDPrimaryKey, Base):
    """A local video file (in the videos folder) with its technical details."""

    __tablename__ = "video_files"

    video_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("music_videos.id", ondelete="SET NULL"))
    relative_path: Mapped[str] = mapped_column(Text, nullable=False)  # inside the videos folder
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False)
    mtime: Mapped[datetime] = mapped_column(nullable=False)
    container: Mapped[str | None] = mapped_column(String(24))
    video_codec: Mapped[str | None] = mapped_column(String(24))
    audio_codec: Mapped[str | None] = mapped_column(String(24))
    width: Mapped[int | None] = mapped_column(Integer)
    height: Mapped[int | None] = mapped_column(Integer)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    bitrate_kbps: Mapped[int | None] = mapped_column(Integer)
    source_key: Mapped[str | None] = mapped_column(String(200))  # e.g. youtube:video:<id> for acquired videos
    uploaded_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="present")
    created_at: Mapped[datetime] = mapped_column(server_default=text("now()"), nullable=False)
    # Phase 31: NULL means the videos folder; otherwise the storage location holding the file, and its ETag.
    storage_location_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_locations.id", ondelete="RESTRICT")
    )
    object_etag: Mapped[str | None] = mapped_column(String(200))

    __table_args__ = (
        Index("uq_video_files_path", "relative_path", unique=True),
        Index("ix_video_files_video", "video_id"),
        CheckConstraint("status IN ('present', 'missing', 'unreadable')", name="status"),
    )


class VideoCaption(UUIDPrimaryKey, Timestamps, Base):
    """Captions of a local or uploaded video, stored as WebVTT.

    ``source``: a ``sidecar`` file next to the video (``origin`` = its path in the videos folder), a text subtitle
    stream ``embedded`` in the file (``origin`` = ``stream:<n>``), or an ``upload``."""

    __tablename__ = "video_captions"

    video_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("music_videos.id", ondelete="CASCADE"), nullable=False
    )
    language: Mapped[str | None] = mapped_column(String(16))
    label: Mapped[str] = mapped_column(String(100), nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    origin: Mapped[str | None] = mapped_column(Text)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    __table_args__ = (
        Index("ix_video_captions_video", "video_id"),
        Index(
            "uq_video_captions_origin",
            "video_id",
            "source",
            "origin",
            unique=True,
            postgresql_where=text("origin IS NOT NULL"),
        ),
        CheckConstraint("source IN " + str(CAPTION_SOURCES), name="source"),
    )


class VideoPreferences(Base):
    __tablename__ = "video_preferences"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    prefer_video: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    # never | requested | liked | playlists | artists
    auto_acquire: Mapped[str] = mapped_column(String(16), nullable=False, server_default="requested")
    playlist_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(Uuid()), nullable=False, server_default=text("'{}'")
    )
    artist_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(Uuid()), nullable=False, server_default=text("'{}'")
    )
    quality: Mapped[str] = mapped_column(String(16), nullable=False, server_default="auto")
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"), nullable=False)

    __table_args__ = (
        CheckConstraint(
            "auto_acquire IN ('never', 'requested', 'liked', 'playlists', 'artists')", name="auto_acquire"
        ),
    )


class VideoPlay(Base):
    """How often a person watched a video and when last (Phase 43), counted once per time it's really watched, also when
    the video stands in for the song. The song's own play stays in ``listening_events``."""

    __tablename__ = "video_plays"

    video_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("music_videos.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    plays: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    last_at: Mapped[datetime] = mapped_column(server_default=text("now()"), nullable=False)

    __table_args__ = (Index("ix_video_plays_user", "user_id", "last_at"),)
