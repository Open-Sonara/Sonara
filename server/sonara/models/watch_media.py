"""Sonara Watch (Phase 37), music videos (§53.20): what one person was told about a discovered music video.

``music_videos`` stays the one catalog of videos and ``track_video_links`` the one association with recordings; a
``watch_video_discoveries`` row only says that a video reached this person (through a channel they watch, or an artist
they monitor), which policy applied and where it stands (notified, playable externally, saved for later, being
acquired …). Videos have no reliable release dates: ``discovered_at`` is when Sonara found it. Removing a row never
removes the video, a link or a downloaded copy.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, String, Text, func
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, Timestamps, UUIDPrimaryKey
from sonara.models.collections import _in

VIDEO_DISCOVERY_KINDS = ("official", "lyric", "acoustic", "live", "visualizer", "alternate")
VIDEO_POLICIES = ("notify", "external", "wishlist", "acquire", "replicate")
VIDEO_DISCOVERY_STATES = ("new", "notified", "external", "wishlisted", "acquiring", "acquired", "deferred",
                          "dismissed")  # fmt: skip
VIDEO_DISCOVERY_SOURCES = ("channel", "artist")


class WatchVideoDiscovery(UUIDPrimaryKey, Timestamps, Base):
    """One music video one person was shown (one row per person and video)."""

    __tablename__ = "watch_video_discoveries"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    music_video_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("music_videos.id", ondelete="CASCADE"), nullable=False
    )
    target_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("monitoring_targets.id", ondelete="SET NULL")
    )
    artist_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("artists.id", ondelete="SET NULL"))
    track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    kind: Mapped[str | None] = mapped_column(String(16))
    policy: Mapped[str] = mapped_column(String(16), nullable=False, server_default="notify")
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="new")
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    message: Mapped[str | None] = mapped_column(Text)
    download_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("download_jobs.id", ondelete="SET NULL")
    )
    discovered_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    decided_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(f"kind IS NULL OR {_in('kind', VIDEO_DISCOVERY_KINDS)}", name="kind"),
        CheckConstraint(_in("policy", VIDEO_POLICIES), name="policy"),
        CheckConstraint(_in("state", VIDEO_DISCOVERY_STATES), name="state"),
        CheckConstraint(_in("source", VIDEO_DISCOVERY_SOURCES), name="source"),
        Index("uq_watch_video_discoveries_video", "user_id", "music_video_id", unique=True),
        Index("ix_watch_video_discoveries_user", "user_id", "discovered_at"),
        Index("ix_watch_video_discoveries_music_video", "music_video_id"),
        Index("ix_watch_video_discoveries_target", "target_id"),
        Index("ix_watch_video_discoveries_artist", "artist_id"),
        Index("ix_watch_video_discoveries_track", "track_id"),
        Index("ix_watch_video_discoveries_job", "download_job_id"),
    )
