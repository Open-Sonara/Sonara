from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    REAL,
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, UUIDPrimaryKey


class PlaybackQueue(Base):
    """The remembered queue of a user (restored after refresh and across devices)."""

    __tablename__ = "playback_queues"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    current_index: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    position_ms: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    shuffle: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    repeat_mode: Mapped[str] = mapped_column(String(8), nullable=False, server_default="off")
    context_type: Mapped[str | None] = mapped_column(String(16))
    context_id: Mapped[uuid.UUID | None]
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )
    # Phase 39: the Subsonic app that last saved the queue (its ``c`` parameter); null means Sonara's own players.
    changed_by: Mapped[str | None] = mapped_column(String(64))

    __table_args__ = (
        CheckConstraint("repeat_mode IN ('off', 'all', 'one')", name="repeat_mode"),
        CheckConstraint("current_index >= 0 AND position_ms >= 0", name="non_negative"),
    )


class PlaybackQueueEntry(UUIDPrimaryKey, Base):
    __tablename__ = "playback_queue_entries"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("playback_queues.user_id", ondelete="CASCADE"), nullable=False
    )
    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False)
    position: Mapped[int] = mapped_column(Integer, nullable=False)
    # what put it there: context, user or (Phase 43) what started it, "mix:daily-1" (services.playback.entry_source)
    source: Mapped[str] = mapped_column(String(128), nullable=False, server_default="context")

    __table_args__ = (Index("uq_playback_queue_entries_position", "user_id", "position", unique=True),)


class ListeningEvent(UUIDPrimaryKey, Base):
    __tablename__ = "listening_events"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    client_event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    started_at: Mapped[datetime] = mapped_column(nullable=False)
    ended_at: Mapped[datetime | None]
    played_ms: Mapped[int] = mapped_column(Integer, nullable=False)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    counted: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    completed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    skipped: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    context_type: Mapped[str | None] = mapped_column(String(16))
    context_id: Mapped[uuid.UUID | None]
    # Phase 36 (from 1.8.0 on): what was actually delivered, {"audio_file_id", "codec", "lossless", "bit_depth",
    # "sample_rate_hz", "transcoded", "quality", "network": "local"|"remote"}; null for earlier plays.
    delivered: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    # Phase 38 (Sonara Migration, migration 0077): imported history. Every column is null on native events, so they
    # cost nothing. ``origin`` 'migration' marks an imported event; ``time_precision`` null = to the second;
    # ``duration_source`` null = measured natively, 'unknown' = the source gave no duration (``played_ms`` 0, never
    # fabricated); the snapshots and ``external_recording_id`` keep an unmatched event resolvable later.
    origin: Mapped[str | None] = mapped_column(String(16))
    migration_source_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("migration_sources.id", ondelete="SET NULL")
    )
    migration_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("migration_jobs.id", ondelete="SET NULL")
    )
    time_precision: Mapped[str | None] = mapped_column(String(8))
    duration_source: Mapped[str | None] = mapped_column(String(8))
    device_label: Mapped[str | None] = mapped_column(String(120))
    title_snapshot: Mapped[str | None] = mapped_column(String(500))
    artist_snapshot: Mapped[str | None] = mapped_column(String(500))
    album_snapshot: Mapped[str | None] = mapped_column(String(500))
    external_recording_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("external_recordings.id", ondelete="SET NULL")
    )
    # Phase 43 (migration 0102): null means it wasn't recorded (earlier plays, imports, apps that can't tell).
    # ``client`` "web", "desktop" or "subsonic:<app>"; ``source_kind``/``source_ref`` what started this track
    # ("mix", "daily-1"), apart from the list it was queued from (``context_*``); ``wall_ms`` time at the clock without
    # pauses (``played_ms`` is media time: they differ at other speeds); ``covered_ms`` distinct parts heard;
    # ``continued_by`` the client event id that went on with this play on another device or after a reload;
    # ``reported_at`` the last report; ``detail`` pauses, seeks, crossfade_ms, skew_ms, continues and before (the parts
    # this play goes on with), closed, assumed (see DATABASE.md).
    device_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("devices.id", ondelete="SET NULL"))
    client: Mapped[str | None] = mapped_column(String(48))
    source_kind: Mapped[str | None] = mapped_column(String(24))
    source_ref: Mapped[str | None] = mapped_column(String(96))
    wall_ms: Mapped[int | None] = mapped_column(Integer)
    covered_ms: Mapped[int | None] = mapped_column(Integer)
    start_position_ms: Mapped[int | None] = mapped_column(Integer)
    end_position_ms: Mapped[int | None] = mapped_column(Integer)
    speed: Mapped[float | None] = mapped_column(REAL)
    offline: Mapped[bool | None] = mapped_column(Boolean)
    shuffle: Mapped[bool | None] = mapped_column(Boolean)
    repeat_mode: Mapped[str | None] = mapped_column(String(8))
    continued_by: Mapped[str | None] = mapped_column(String(64))
    schema_version: Mapped[int | None] = mapped_column(SmallInteger)
    reported_at: Mapped[datetime | None]
    detail: Mapped[dict[str, Any] | None] = mapped_column(JSONB(none_as_null=True))

    __table_args__ = (
        Index("uq_listening_events_client", "user_id", "client_event_id", unique=True),
        Index("ix_listening_events_user_started", "user_id", "started_at"),
        Index("ix_listening_events_user_track_started", "user_id", "track_id", "started_at"),
        Index("ix_listening_events_device", "device_id", postgresql_where=text("device_id IS NOT NULL")),
        Index("ix_listening_events_track", "track_id"),
        # Phase 42: plays started from a Blend (context type "blend", its id)
        Index("ix_listening_events_blend", "context_id", "started_at",
              postgresql_where=text("context_type = 'blend'")),
        # Phase 42 (migration 0099): plays started from a playlist, so those from a Blend's kept playlist are found
        Index("ix_listening_events_playlist", "context_id", "started_at",
              postgresql_where=text("context_type = 'playlist'")),
        Index("ix_listening_events_migration_job", "migration_job_id",
              postgresql_where=text("migration_job_id IS NOT NULL")),
        Index("ix_listening_events_migration_source", "migration_source_id",
              postgresql_where=text("migration_source_id IS NOT NULL")),
        Index("ix_listening_events_external_recording", "external_recording_id",
              postgresql_where=text("external_recording_id IS NOT NULL")),
        CheckConstraint("origin IS NULL OR origin IN ('migration')", name="origin"),
        CheckConstraint("time_precision IS NULL OR time_precision IN ('second', 'minute', 'day')",
                        name="time_precision"),
        CheckConstraint("duration_source IS NULL OR duration_source IN ('source', 'unknown')",
                        name="duration_source"),
    )  # fmt: skip


class UserTrackStatistics(Base):
    __tablename__ = "user_track_statistics"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    play_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    complete_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    partial_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    skip_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # bigint since migration 0077 (a long imported history passes 2^31 ms, about 24.8 days)
    total_listened_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    last_played_at: Mapped[datetime | None]
    # How much of play_count / total_listened_ms imported history and imported play counts add (migration 0080;
    # privacy.rebuild_track_statistics): milestones and live counters subtract them (native plays only).
    imported_play_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    imported_listened_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")

    __table_args__ = (Index("ix_user_track_statistics_last_played", "user_id", "last_played_at"),)


PREFERENCE_CHANGE_KINDS = (
    "liked",
    "unliked",
    "rated",
    "unrated",
    "playlist_added",
    "playlist_removed",
    "hidden",
    "unhidden",
)


class PreferenceChange(UUIDPrimaryKey, Base):
    """A like, rating, playlist change or hide when it happened (Phase 43, migration 0102; append-only). The tables they
    change keep only the present: an unlike deletes the row. ``entity_id`` and ``track_id`` have no foreign key, so a
    removed track's history stays readable through its name snapshots elsewhere; merges move them. ``old``/``new`` are
    ratings; ``date_known`` false: the date is the import's."""

    __tablename__ = "preference_changes"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(20), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(16), nullable=False)
    entity_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    track_id: Mapped[uuid.UUID | None]
    playlist_id: Mapped[uuid.UUID | None]
    old: Mapped[int | None] = mapped_column(SmallInteger)
    new: Mapped[int | None] = mapped_column(SmallInteger)
    source: Mapped[str] = mapped_column(String(12), nullable=False, server_default="native")
    date_known: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    occurred_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("ix_preference_changes_user_at", "user_id", "occurred_at"),
        Index("ix_preference_changes_user_track", "user_id", "track_id",
              postgresql_where=text("track_id IS NOT NULL")),
        CheckConstraint(f"kind IN ({', '.join(repr(k) for k in PREFERENCE_CHANGE_KINDS)})", name="kind"),
        CheckConstraint("entity_type IN ('track', 'album', 'artist', 'playlist')", name="entity_type"),
        CheckConstraint("source IN ('native', 'import', 'migration', 'job')", name="source"),
    )  # fmt: skip
