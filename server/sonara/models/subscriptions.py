from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Index, Integer, String, Text, func, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, Timestamps, UUIDPrimaryKey


class SourceSubscription(UUIDPrimaryKey, Timestamps, Base):
    """A monitored remote playlist/channel kept in sync with a source-managed Sonara playlist."""

    __tablename__ = "source_subscriptions"

    owner_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    provider: Mapped[str] = mapped_column(String(32), nullable=False)
    source_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    source_id: Mapped[str] = mapped_column(String(200), nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, server_default="sync")
    acquisition_mode: Mapped[str] = mapped_column(String(16), nullable=False, server_default="none")
    schedule: Mapped[str] = mapped_column(String(16), nullable=False, server_default="daily")
    cron: Mapped[str | None] = mapped_column(String(128))
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    playlist_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("playlists.id", ondelete="SET NULL"))
    min_duration_s: Mapped[int | None] = mapped_column(Integer)
    max_duration_s: Mapped[int | None] = mapped_column(Integer)
    max_entries: Mapped[int] = mapped_column(Integer, nullable=False, server_default="500")
    removal_policy: Mapped[str] = mapped_column(String(16), nullable=False, server_default="unlink")
    extra_tags: Mapped[list[str]] = mapped_column(
        ARRAY(String(64)), nullable=False, server_default=text("'{}'")
    )
    last_sync_at: Mapped[datetime | None]
    last_success_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(Text)
    # Phase 37 (Sonara Watch, external playlist monitoring): tell the owner what changed (category ``watch``), and keep
    # a separate playlist of new entries not in the library yet. ``acquisition_mode`` ``wishlist`` adds eligible
    # entries to the owner's wishlist.
    notify_changes: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    discovery_playlist_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("playlists.id", ondelete="SET NULL")
    )
    # Phase 37 (Sonara Watch, migration 0073): where the acquisition behaviour was chosen. ``watch``: automatic
    # acquisitions count against the shared acquisition limiter; ``subscription`` (every subscription before Watch)
    # keeps the subscription's own behaviour.
    acquisition_origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="subscription")

    __table_args__ = (
        Index(
            "uq_source_subscriptions_owner_source",
            "owner_id",
            "provider",
            "source_kind",
            "source_id",
            unique=True,
        ),
        CheckConstraint("mode IN ('sync', 'snapshot', 'metadata_only')", name="mode"),
        CheckConstraint(
            "acquisition_mode IN ('none', 'manual_approval', 'automatic', 'wishlist')",
            name="acquisition_mode",
        ),
        CheckConstraint(
            "schedule IN ('hourly', 'every_6_hours', 'every_12_hours', 'daily', 'weekly', 'manual', 'custom')",
            name="schedule",
        ),
        CheckConstraint("removal_policy IN ('keep', 'unlink')", name="removal_policy"),
        CheckConstraint("max_entries BETWEEN 1 AND 5000", name="max_entries"),
        CheckConstraint("acquisition_origin IN ('subscription', 'watch')", name="acquisition_origin"),
    )


class SubscriptionEntry(UUIDPrimaryKey, Base):
    """One item of a monitored source, tracked across syncs."""

    __tablename__ = "subscription_entries"

    subscription_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("source_subscriptions.id", ondelete="CASCADE"), nullable=False
    )
    item_id: Mapped[str] = mapped_column(String(200), nullable=False)
    source_url: Mapped[str] = mapped_column(Text, nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    artists: Mapped[list[str]] = mapped_column(
        ARRAY(String(500)), nullable=False, server_default=text("'{}'")
    )
    album: Mapped[str | None] = mapped_column(String(500))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    status: Mapped[str] = mapped_column(String(24), nullable=False, server_default="pending")
    track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    score: Mapped[int | None] = mapped_column(Integer)
    download_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("download_jobs.id", ondelete="SET NULL")
    )
    playlist_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("playlist_entries.id", ondelete="SET NULL")
    )
    message: Mapped[str | None] = mapped_column(Text)
    isrc: Mapped[str | None] = mapped_column(String(15))
    explicit: Mapped[bool | None]
    # For sources that cannot be acquired directly (Spotify): the best match found on YouTube.
    found_url: Mapped[str | None] = mapped_column(Text)
    found_score: Mapped[int | None] = mapped_column(Integer)
    found_candidates: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    first_seen_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    removed_at: Mapped[datetime | None]
    # Phase 37 (Sonara Watch): a hash of the entry's metadata (title, artists, album, duration, ISRC) to notice edits,
    # when it last changed, the item that replaced it at its position, and when it became available
    metadata_hash: Mapped[str | None] = mapped_column(String(64))
    metadata_changed_at: Mapped[datetime | None]
    replaced_by_item_id: Mapped[str | None] = mapped_column(String(200))
    available_at: Mapped[datetime | None]
    # Phase 37 (migration 0073): the entry's slot in the subscription's separate discovery playlist, and when it was
    # added to the owner's own playlist the subscription syncs into (never added there again after that)
    discovery_entry_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("playlist_entries.id", ondelete="SET NULL")
    )
    synced_at: Mapped[datetime | None]

    __table_args__ = (
        Index("uq_subscription_entries_item", "subscription_id", "item_id", unique=True),
        Index("ix_subscription_entries_status", "subscription_id", "status"),
        CheckConstraint(
            "status IN ('pending', 'matched', 'unmatched', 'acquiring', 'awaiting_approval', 'unavailable', "
            "'filtered', 'failed', 'removed', 'wishlisted')",
            name="status",
        ),
    )


class SourceSyncRun(UUIDPrimaryKey, Base):
    __tablename__ = "source_sync_runs"

    subscription_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("source_subscriptions.id", ondelete="CASCADE"), nullable=False
    )
    trigger: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    added: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    removed: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    reordered: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    matched: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    queued: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    unavailable: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # Phase 37 (Sonara Watch): entries whose metadata changed, replaced entries, newly available ones
    metadata_changed: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    replaced: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    newly_available: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    report: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    heartbeat_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]

    __table_args__ = (
        Index("ix_source_sync_runs_subscription", "subscription_id", "created_at"),
        Index(
            "uq_source_sync_runs_active",
            "subscription_id",
            unique=True,
            postgresql_where=text("state IN ('queued', 'running')"),
        ),
        CheckConstraint("state IN ('queued', 'running', 'completed', 'failed')", name="state"),
        CheckConstraint("trigger IN ('scheduled', 'manual', 'created')", name="trigger"),
    )
