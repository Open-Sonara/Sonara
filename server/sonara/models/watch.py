"""Sonara Watch (Phase 37, spec §53): shared catalog facts and per-person monitoring intent that had no home yet.

Watch extends Sonara Collections rather than duplicating it: monitored artists stay ``followed_artists``, monitored
releases stay ``collections``, the shared catalog stays ``release_groups``/``release_editions``/
``release_edition_tracks`` + ``external_catalog_references``, playlists stay ``source_subscriptions`` and the activity
log stays ``collection_history``. The tables here hold what nothing held before:

* shared facts (one row however many people monitor): ``release_date_history``, ``catalog_change_events``,
  ``release_availability``, ``monitoring_provider_usage``;
* per-person intent: ``monitoring_targets`` (labels, compositions, credit roles, channels, feeds, discovery searches,
  module target types), ``release_reminders``, ``watch_notification_ledger``, ``watch_inbox_state``,
  ``watch_calendar_feeds``.

Nothing here owns media: removing any of it never deletes audio, playlists, likes or history. Foreign keys into
``artists``, ``tracks`` and ``compositions`` are ``SET NULL`` or ``CASCADE`` and the merges re-key them
(``services/collections/merges.py``). Vocabularies are frozen copies in migration 0069.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, CreatedAt, Timestamps, UUIDPrimaryKey
from sonara.models.collections import ACQUISITION_MODES, COLLECTION_ORIGINS, MONITORING_MODES, _in

# --- vocabularies (migration 0069 keeps frozen copies; services import these) -----------------------------------

# release_groups.lifecycle: catalog level only. "Authorized acquisition available", "acquired" and "completed" are per
# person and derived from missing_recordings and requirements, never stored on the shared row.
LIFECYCLES = ("unconfirmed", "announced", "scheduled", "pre_release", "partially_released", "released", "available",
              "delayed", "cancelled", "withdrawn", "unavailable", "archived")  # fmt: skip
# lifecycles that are still "to come" (the calendar's upcoming set)
LIFECYCLES_UPCOMING = (
    "unconfirmed",
    "announced",
    "scheduled",
    "pre_release",
    "partially_released",
    "delayed",
)
DATE_PRECISIONS = ("day", "month", "year", "window", "unknown")
DATE_CONFIDENCES = ("official", "catalog", "unconfirmed", "conflicting")
CHANGE_TYPES = ("addition", "update", "removal", "correction", "lifecycle", "announcement", "collaboration", "video",
                "version")  # fmt: skip
CHANGE_SUBJECTS = ("artist", "release_group", "edition", "track", "recording", "video", "feed_item")
AVAILABILITY_STATES = ("available", "unavailable", "preorder", "scheduled")
TARGET_KINDS = ("label", "composition", "credit_role", "channel", "feed", "search", "module")
TARGET_STATES = ("active", "paused", "archived")
# "imported": created paused by a migration (Phase 38, migration 0077) until the person activates it
PAUSE_REASONS = ("person", "cap", "imported")
REMINDER_STATES = ("pending", "sent", "cancelled", "skipped")
REMINDER_ORIGINS = ("auto", "user", "flow")
INBOX_STATES = ("dismissed", "snoozed", "ignored", "done")


class ReleaseDateHistory(UUIDPrimaryKey, Base):
    """A release date as a provider (or a person's override, provider ``user``) gave it, written before any date of a
    release group or edition is overwritten (§53.8, §53.16). Both sides of a conflict stay visible here."""

    __tablename__ = "release_date_history"

    release_group_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("release_groups.id", ondelete="CASCADE"), nullable=False
    )
    edition_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("release_editions.id", ondelete="CASCADE")
    )
    provider: Mapped[str | None] = mapped_column(String(24))
    old_value: Mapped[str | None] = mapped_column(String(10))  # YYYY, YYYY-MM or YYYY-MM-DD
    new_value: Mapped[str | None] = mapped_column(String(10))
    old_precision: Mapped[str | None] = mapped_column(String(8))
    new_precision: Mapped[str | None] = mapped_column(String(8))
    confidence: Mapped[str | None] = mapped_column(String(12))
    observed_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint(
            f"old_precision IS NULL OR {_in('old_precision', DATE_PRECISIONS)}", name="old_precision"
        ),
        CheckConstraint(
            f"new_precision IS NULL OR {_in('new_precision', DATE_PRECISIONS)}", name="new_precision"
        ),
        CheckConstraint(f"confidence IS NULL OR {_in('confidence', DATE_CONFIDENCES)}", name="confidence"),
        Index("ix_release_date_history_group", "release_group_id", "observed_at"),
        Index("ix_release_date_history_edition", "edition_id"),
    )


class CatalogChangeEvent(UUIDPrimaryKey, Base):
    """One observed change in the shared catalog (§53.16): an addition, update, removal, correction, lifecycle
    transition, unconfirmed announcement (feeds), collaboration, music video or alternative version. One row however
    many people monitor (``dedupe_key`` is unique); per-person views join it against what each person monitors.
    Retention by age (``watch.change_events_days``)."""

    __tablename__ = "catalog_change_events"

    subject_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    artist_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("artists.id", ondelete="SET NULL"))
    musicbrainz_artist_id: Mapped[uuid.UUID | None]
    release_group_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("release_groups.id", ondelete="SET NULL")
    )
    edition_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("release_editions.id", ondelete="SET NULL")
    )
    track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    external_recording_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("external_recordings.id", ondelete="SET NULL")
    )
    music_video_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("music_videos.id", ondelete="SET NULL")
    )
    change_type: Mapped[str] = mapped_column(String(16), nullable=False)
    field: Mapped[str | None] = mapped_column(String(48))
    old_value: Mapped[Any | None] = mapped_column(JSONB)
    new_value: Mapped[Any | None] = mapped_column(JSONB)
    title: Mapped[str | None] = mapped_column(String(500))  # plain text (core/text.plain_text) for display
    provider: Mapped[str | None] = mapped_column(String(24))
    source_kind: Mapped[str | None] = mapped_column(String(16))  # the reference kind it came from
    source_id: Mapped[str | None] = mapped_column(String(200))  # the reference's external id
    confidence: Mapped[str | None] = mapped_column(String(12))
    is_new_release: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    observed_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    dedupe_key: Mapped[str] = mapped_column(String(200), nullable=False)

    __table_args__ = (
        CheckConstraint(_in("subject_kind", CHANGE_SUBJECTS), name="subject_kind"),
        CheckConstraint(_in("change_type", CHANGE_TYPES), name="change_type"),
        CheckConstraint(f"confidence IS NULL OR {_in('confidence', DATE_CONFIDENCES)}", name="confidence"),
        Index("uq_catalog_change_events_dedupe", "dedupe_key", unique=True),
        Index("ix_catalog_change_events_observed", "observed_at"),
        Index("ix_catalog_change_events_artist", "artist_id", "observed_at"),
        Index("ix_catalog_change_events_mb_artist", "musicbrainz_artist_id", "observed_at"),
        Index("ix_catalog_change_events_group", "release_group_id", "observed_at"),
        Index("ix_catalog_change_events_type", "change_type", "observed_at"),
        Index("ix_catalog_change_events_edition", "edition_id"),
        Index("ix_catalog_change_events_track", "track_id"),
        Index("ix_catalog_change_events_recording", "external_recording_id"),
        Index("ix_catalog_change_events_video", "music_video_id"),
        Index(
            "ix_catalog_change_events_source", "source_kind", "source_id", "observed_at"
        ),  # WS, migration 0072
    )


class ReleaseAvailability(UUIDPrimaryKey, Base):
    """Where a provider says an edition (or a whole release group) is available (§53.15): MusicBrainz release events
    become rows. Unknown is the default and is never stored as a row."""

    __tablename__ = "release_availability"

    edition_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("release_editions.id", ondelete="CASCADE")
    )
    release_group_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("release_groups.id", ondelete="CASCADE")
    )
    provider: Mapped[str] = mapped_column(String(24), nullable=False)
    region: Mapped[str] = mapped_column(
        String(8), nullable=False
    )  # ISO 3166-1 alpha-2, MusicBrainz's XW/XE, or *
    state: Mapped[str] = mapped_column(String(12), nullable=False)
    available_from: Mapped[str | None] = mapped_column(
        String(10)
    )  # a catalog date (YYYY, YYYY-MM, YYYY-MM-DD)
    checked_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint(_in("state", AVAILABILITY_STATES), name="state"),
        CheckConstraint("edition_id IS NOT NULL OR release_group_id IS NOT NULL", name="subject"),
        Index("uq_release_availability_edition", "edition_id", "provider", "region", unique=True,
              postgresql_where=text("edition_id IS NOT NULL")),
        Index("uq_release_availability_group", "release_group_id", "provider", "region", unique=True,
              postgresql_where=text("edition_id IS NULL")),
        Index("ix_release_availability_group", "release_group_id"),
    )  # fmt: skip


class MonitoringProviderUsage(Base):
    """A provider's monitoring requests per UTC day (§53.31, §53.32): the durable rollup of the Redis hot counters and
    the per-provider block after rate limiting. Kept ``watch.usage_days``."""

    __tablename__ = "monitoring_provider_usage"

    provider: Mapped[str] = mapped_column(String(24), primary_key=True)
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    requests: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    errors: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    throttled: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    blocked_until: Mapped[datetime | None]
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )


class MonitoringTarget(UUIDPrimaryKey, Timestamps, Base):
    """Something one person monitors that has no other home (§53.2): a label, a composition (its alternative
    versions), an artist's credit roles (collaborations), a video channel, an announcement feed, a discovery search or
    a module's target type. Artists stay in ``followed_artists``, releases in ``collections``, playlists in
    ``source_subscriptions``. The shared work (one fetch however many people watch) is the
    ``external_catalog_references`` row named by ``ref_provider``/``ref_kind``/``ref_external_id`` (no foreign key:
    module data removal deletes references, and a person's target must survive that)."""

    __tablename__ = "monitoring_targets"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    ref_provider: Mapped[str] = mapped_column(String(24), nullable=False)
    ref_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    ref_external_id: Mapped[str] = mapped_column(String(200), nullable=False)
    name: Mapped[str] = mapped_column(String(300), nullable=False)  # plain text, for display
    module_type: Mapped[str | None] = mapped_column(String(200))  # kind "module": "<module id>:<type key>"
    artist_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("artists.id", ondelete="SET NULL"))
    composition_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("compositions.id", ondelete="SET NULL")
    )
    filters: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    profile_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("collection_profiles.id", ondelete="SET NULL")
    )
    overrides: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    monitoring: Mapped[str] = mapped_column(String(16), nullable=False, server_default="future")
    acquisition_mode: Mapped[str] = mapped_column(String(16), nullable=False, server_default="disabled")
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active")
    paused_reason: Mapped[str | None] = mapped_column(String(8))
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="user")
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    paused_at: Mapped[datetime | None]
    archived_at: Mapped[datetime | None]
    last_matched_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("kind", TARGET_KINDS), name="kind"),
        CheckConstraint(_in("state", TARGET_STATES), name="state"),
        CheckConstraint(f"paused_reason IS NULL OR {_in('paused_reason', PAUSE_REASONS)}", name="paused_reason"),
        CheckConstraint(_in("monitoring", MONITORING_MODES), name="monitoring"),
        CheckConstraint(_in("acquisition_mode", ACQUISITION_MODES), name="acquisition_mode"),
        CheckConstraint(_in("origin", COLLECTION_ORIGINS), name="origin"),
        CheckConstraint("(kind = 'module') = (module_type IS NOT NULL)", name="module_type"),
        Index("uq_monitoring_targets_reference", "user_id", "kind", "ref_provider", "ref_kind", "ref_external_id",
              unique=True),
        Index("ix_monitoring_targets_user", "user_id", "state"),
        Index("ix_monitoring_targets_reference", "ref_provider", "ref_kind", "ref_external_id"),
        Index("ix_monitoring_targets_artist", "artist_id"),
        Index("ix_monitoring_targets_composition", "composition_id"),
        Index("ix_monitoring_targets_profile", "profile_id"),
    )  # fmt: skip


class ReleaseReminder(UUIDPrimaryKey, Timestamps, Base):
    """A person's reminder ``offset_days`` before a release (§53.11). ``due_on`` is a day in the person's time zone,
    null when the date isn't day-precise (month and year dates never produce "1 day before")."""

    __tablename__ = "release_reminders"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    release_group_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("release_groups.id", ondelete="CASCADE"), nullable=False
    )
    offset_days: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    due_on: Mapped[date | None] = mapped_column(Date)
    precision: Mapped[str] = mapped_column(String(8), nullable=False, server_default="unknown")
    state: Mapped[str] = mapped_column(String(12), nullable=False, server_default="pending")
    origin: Mapped[str] = mapped_column(String(8), nullable=False, server_default="auto")
    date_seen: Mapped[str | None] = mapped_column(String(10))  # the release date when it was (re)scheduled
    sent_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint("offset_days BETWEEN 0 AND 365", name="offset_days"),
        CheckConstraint(_in("precision", DATE_PRECISIONS), name="precision"),
        CheckConstraint(_in("state", REMINDER_STATES), name="state"),
        CheckConstraint(_in("origin", REMINDER_ORIGINS), name="origin"),
        Index("uq_release_reminders_offset", "user_id", "release_group_id", "offset_days", unique=True),
        Index("ix_release_reminders_due", "state", "due_on"),
        Index("ix_release_reminders_group", "release_group_id"),
    )


class WatchNotificationLedger(UUIDPrimaryKey, Base):
    """What Watch already told a person (§53.35, WX2): a release announced by three providers or two workflows
    notifies once, and unchanged catalog information never notifies again. Kept ``watch.ledger_days``."""

    __tablename__ = "watch_notification_ledger"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    subject_key: Mapped[str] = mapped_column(String(200), nullable=False)  # e.g. rg:<release group id>
    event: Mapped[str] = mapped_column(String(64), nullable=False)  # e.g. watch.release_date_changed
    variant: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")  # e.g. the new date
    sent_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("uq_watch_notification_ledger_key", "user_id", "subject_key", "event", "variant", unique=True),
        Index("ix_watch_notification_ledger_sent", "sent_at"),
    )


class WatchInboxState(UUIDPrimaryKey, Timestamps, Base):
    """A person's decision about one Discovery Inbox item (§53.26). ``item_key`` is stable across regenerations
    (``rg:<id>``, ``ext:<id>``, ``video:<id>``, ``artist:<mbid>``, …); an item without a row is open."""

    __tablename__ = "watch_inbox_state"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    item_key: Mapped[str] = mapped_column(String(200), nullable=False)
    state: Mapped[str] = mapped_column(String(12), nullable=False)
    snooze_until: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("state", INBOX_STATES), name="state"),
        CheckConstraint("state <> 'snoozed' OR snooze_until IS NOT NULL", name="snooze"),
        Index("uq_watch_inbox_state_item", "user_id", "item_key", unique=True),
        Index("ix_watch_inbox_state_user", "user_id", "state"),
    )


class WatchCalendarFeed(UUIDPrimaryKey, CreatedAt, Base):
    """A person's private release calendar feed (ICS, §53.10): only a hash of the token is stored and looked up (the
    address is shown once, when the feed is created). Revocation is immediate."""

    __tablename__ = "watch_calendar_feeds"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    filters: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    last_used_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]

    __table_args__ = (
        Index("uq_watch_calendar_feeds_hash", "token_hash", unique=True),
        Index("ix_watch_calendar_feeds_user", "user_id"),
    )


__all__ = [
    "AVAILABILITY_STATES",
    "CHANGE_SUBJECTS",
    "CHANGE_TYPES",
    "DATE_CONFIDENCES",
    "DATE_PRECISIONS",
    "INBOX_STATES",
    "LIFECYCLES",
    "LIFECYCLES_UPCOMING",
    "PAUSE_REASONS",
    "REMINDER_ORIGINS",
    "REMINDER_STATES",
    "TARGET_KINDS",
    "TARGET_STATES",
    "CatalogChangeEvent",
    "MonitoringProviderUsage",
    "MonitoringTarget",
    "ReleaseAvailability",
    "ReleaseDateHistory",
    "ReleaseReminder",
    "WatchCalendarFeed",
    "WatchInboxState",
    "WatchNotificationLedger",
]
