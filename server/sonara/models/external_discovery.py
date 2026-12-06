"""External discovery (Phase 21): new music from outside the library, a wishlist, followed artists, feedback,
rule-based acquisition, and original-recording discovery.

Candidates are recordings found through enabled discovery providers (catalog services and modules), matched
against the library and merged across providers by **external recordings** (one row per real-world recording,
with every provider id that names it). Feedback stays in Sonara unless someone explicitly synchronizes it.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, Timestamps, UUIDPrimaryKey


class ExternalRecording(UUIDPrimaryKey, Timestamps, Base):
    """A recording known from outside the library, merged across providers (by ISRC, else title and artist)."""

    __tablename__ = "external_recordings"

    title: Mapped[str] = mapped_column(String(500), nullable=False)
    artists: Mapped[list[str]] = mapped_column(ARRAY(String(300)), nullable=False, server_default="{}")
    album: Mapped[str | None] = mapped_column(String(500))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    release_year: Mapped[int | None] = mapped_column(SmallInteger)
    release_date: Mapped[str | None] = mapped_column(String(10))
    isrc: Mapped[str | None] = mapped_column(String(15))
    explicit: Mapped[bool | None]
    title_key: Mapped[str] = mapped_column(String(500), nullable=False)
    artist_key: Mapped[str] = mapped_column(String(300), nullable=False)
    artwork_url: Mapped[str | None] = mapped_column(Text)
    preview_url: Mapped[str | None] = mapped_column(Text)
    genres: Mapped[list[str]] = mapped_column(ARRAY(String(100)), nullable=False, server_default="{}")
    local_track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    matched_at: Mapped[datetime | None]
    # Phase 35 (migration 0060): the MusicBrainz recording, when known (catalog tracklists give it).
    musicbrainz_recording_id: Mapped[uuid.UUID | None]

    __table_args__ = (
        Index("ix_external_recordings_isrc", "isrc"),
        Index("ix_external_recordings_key", "artist_key", "title_key"),
        Index("ix_external_recordings_mb_recording", "musicbrainz_recording_id"),
    )


class ExternalRecordingIdentifier(Base):
    __tablename__ = "external_recording_identifiers"

    provider: Mapped[str] = mapped_column(String(24), primary_key=True)
    external_id: Mapped[str] = mapped_column(String(200), primary_key=True)
    recording_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("external_recordings.id", ondelete="CASCADE"), nullable=False
    )
    url: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_external_recording_identifiers_recording", "recording_id"),)


class DiscoveryCandidate(UUIDPrimaryKey, Base):
    """A recommendation for one person in one section, with the reasons and providers behind it."""

    __tablename__ = "discovery_candidates"

    # The person it is for; none for library-wide suggestions (originals of versions in the library).
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    recording_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("external_recordings.id", ondelete="CASCADE"), nullable=False
    )
    section: Mapped[str] = mapped_column(String(32), nullable=False)
    score: Mapped[float] = mapped_column(Float, nullable=False, server_default=text("0"))
    reasons: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    providers: Mapped[list[str]] = mapped_column(ARRAY(String(24)), nullable=False, server_default="{}")
    seed: Mapped[str | None] = mapped_column(String(300))  # the artist/genre/track a section is about
    related_track_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tracks.id", ondelete="CASCADE")
    )  # originals
    confidence: Mapped[float | None] = mapped_column(Float)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="new"
    )  # new|dismissed|wishlisted|owned
    generated_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        Index(
            "uq_discovery_candidates",
            "user_id",
            "section",
            "recording_id",
            "related_track_id",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_discovery_candidates_user", "user_id", "section", "score"),
    )


class DiscoveryFeedback(UUIDPrimaryKey, Base):
    """What someone said about a recommendation, an artist or a genre (kept in Sonara only)."""

    __tablename__ = "discovery_feedback"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    subject: Mapped[str] = mapped_column(String(16), nullable=False)  # recording | artist | genre
    subject_key: Mapped[str] = mapped_column(
        String(300), nullable=False
    )  # recording id, folded artist name, genre
    label: Mapped[str | None] = mapped_column(String(300))
    # like | dislike | heard | own | not_interested | hide | more | less
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("uq_discovery_feedback", "user_id", "subject", "subject_key", "action", unique=True),
        CheckConstraint("subject IN ('recording', 'artist', 'genre')", name="subject"),
    )


class WishlistItem(UUIDPrimaryKey, Timestamps, Base):
    """Music someone wants in their library, followed until it arrives (or turns out unavailable)."""

    __tablename__ = "discovery_wishlist"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    recording_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("external_recordings.id", ondelete="SET NULL")
    )
    title: Mapped[str] = mapped_column(String(500), nullable=False)
    artists: Mapped[list[str]] = mapped_column(ARRAY(String(300)), nullable=False, server_default="{}")
    album: Mapped[str | None] = mapped_column(String(500))
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    isrc: Mapped[str | None] = mapped_column(String(15))
    # interested | searching | source_available | awaiting_approval | queued | processing | added | unavailable | dismissed
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="interested")
    origin: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="discovery"
    )  # discovery|original|manual|rule
    source_url: Mapped[str | None] = mapped_column(Text)  # an authorized source found for it
    download_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("download_jobs.id", ondelete="SET NULL")
    )
    track_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("tracks.id", ondelete="SET NULL")
    )  # once it arrived
    related_track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    note: Mapped[str | None] = mapped_column(Text)
    message: Mapped[str | None] = mapped_column(Text)
    resolved_at: Mapped[datetime | None]
    # Every source the last search found: [{url, provider, title, artist, channel, duration_s, score, authorized}]
    source_candidates: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    searched_at: Mapped[datetime | None]
    automatic: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )  # requested by a rule or automatic originals (counts toward the storage quota)
    # Phase 35: the shared missing recording this entry asks for (Sonara Collections)
    missing_recording_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("missing_recordings.id", ondelete="SET NULL")
    )
    # Phase 38: the title's key whatever its version (as ``external_recordings.title_key``), how entries without a
    # recording are found when music arrives; filled on creation and, for older entries, by the resolver
    title_key: Mapped[str | None] = mapped_column(String(500))

    __table_args__ = (
        Index("ix_discovery_wishlist_user", "user_id", "status"),
        Index("ix_discovery_wishlist_missing", "missing_recording_id"),
        Index(
            "uq_discovery_wishlist_recording",
            "user_id",
            "recording_id",
            unique=True,
            postgresql_where=text("recording_id IS NOT NULL"),
        ),
        # Phase 38 (MD19): the indexed resolver looks entries up from the arrived music's side
        Index(
            "ix_discovery_wishlist_recording",
            "recording_id",
            postgresql_where=text("recording_id IS NOT NULL"),
        ),
        Index("ix_discovery_wishlist_isrc", "isrc", postgresql_where=text("isrc IS NOT NULL")),
        Index("ix_discovery_wishlist_title_key", "title_key", postgresql_where=text("recording_id IS NULL")),
        Index("ix_discovery_wishlist_unkeyed", "id", postgresql_where=text("title_key IS NULL")),
    )


class FollowedArtist(UUIDPrimaryKey, Base):
    """An artist someone follows for new releases: in the library, on a service, or both."""

    __tablename__ = "followed_artists"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(300), nullable=False)
    name_key: Mapped[str] = mapped_column(String(300), nullable=False)
    artist_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("artists.id", ondelete="SET NULL"))
    provider: Mapped[str | None] = mapped_column(String(24))
    external_id: Mapped[str | None] = mapped_column(String(200))
    artwork_url: Mapped[str | None] = mapped_column(Text)
    notify: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    last_checked_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    # Phase 35 (Sonara Collections, migration 0060): following is monitoring with a mode. "disabled" (every existing
    # follow) keeps today's behaviour: new releases in Discover, nothing else. The stable identity is the MusicBrainz
    # artist when known (names collide).
    monitoring: Mapped[str] = mapped_column(String(16), nullable=False, server_default="disabled")
    profile_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("collection_profiles.id", ondelete="SET NULL")
    )
    collection_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("collections.id", ondelete="SET NULL"))
    musicbrainz_artist_id: Mapped[uuid.UUID | None]
    release_types: Mapped[list[str]] = mapped_column(
        ARRAY(String(16)), nullable=False, server_default=text("'{}'::varchar[]")
    )
    monitor_existing: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    monitor_future: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    monitor_alternatives: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    monitor_videos: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    acquisition_mode: Mapped[str] = mapped_column(String(16), nullable=False, server_default="disabled")
    monitoring_started_at: Mapped[datetime | None]
    monitoring_paused_at: Mapped[datetime | None]
    # Phase 35 (B2, migration 0062): the monitoring settings the person set for this artist (mode, release_types,
    # existing, future, alternatives, videos, acquisition_mode, notify); the columns above hold the effective values.
    overrides: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    # Phase 37 (Sonara Watch, migration 0069): following and monitoring are independent. ``followed`` false with
    # monitoring on = monitor only; a row goes away only when neither is on. ``monitoring_paused_reason``: ``person``
    # (they paused it), ``cap`` (over the server's limit) or ``imported`` (brought in by a migration, waiting for the
    # person to review and activate it; Phase 38).
    followed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    followed_at: Mapped[datetime | None]
    monitoring_paused_reason: Mapped[str | None] = mapped_column(String(8))

    __table_args__ = (
        # one follow per MusicBrainz artist; names only identify artists without one (same-name artists, WC29)
        Index("uq_followed_artists", "user_id", "name_key", unique=True,
              postgresql_where=text("musicbrainz_artist_id IS NULL")),
        Index("uq_followed_artists_mb", "user_id", "musicbrainz_artist_id", unique=True,
              postgresql_where=text("musicbrainz_artist_id IS NOT NULL")),
        Index("ix_followed_artists_followed", "user_id", postgresql_where=text("followed")),
        CheckConstraint("monitoring_paused_reason IS NULL OR monitoring_paused_reason IN ('person', 'cap', "
                        "'imported')", name="monitoring_paused_reason"),
        Index("ix_followed_artists_monitored", "artist_id", postgresql_where=text("monitoring <> 'disabled'")),
        CheckConstraint("monitoring IN ('disabled', 'manual', 'selected', 'studio', 'existing', 'future', 'full', "
                        "'completionist', 'custom')", name="monitoring"),
        CheckConstraint("acquisition_mode IN ('disabled', 'suggest', 'ask', 'wishlist', 'auto')",
                        name="acquisition_mode"),
    )  # fmt: skip


class DiscoveryAcquisitionRule(UUIDPrimaryKey, Timestamps, Base):
    """An administrator's rule for acquiring discovered music automatically (authorized sources only)."""

    __tablename__ = "discovery_acquisition_rules"

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    kind: Mapped[str] = mapped_column(
        String(24), nullable=False
    )  # recommendations | followed_releases | genres | originals | creator_catalogs
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    last_run_at: Mapped[datetime | None]
    last_result: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )

    __table_args__ = (
        CheckConstraint(
            "kind IN ('recommendations', 'followed_releases', 'genres', 'originals', 'creator_catalogs')",
            name="kind",
        ),
    )


class UserDiscoveryPreferences(Base):
    """How someone wants discovery to work: interests, providers, owned music, automatic acquisition (only with an
    administrator's rule), and what to do when an alternative version's original is missing."""

    __tablename__ = "user_discovery_preferences"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    interests: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    providers: Mapped[list[str]] = mapped_column(ARRAY(String(24)), nullable=False, server_default="{}")
    exclude_owned: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    auto_acquire: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    # disabled | suggest | ask | auto | wishlist, and overrides per version type ({"nightcore": "auto"})
    original_mode: Mapped[str] = mapped_column(String(16), nullable=False, server_default="suggest")
    original_overrides: Mapped[dict[str, str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    reverse_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    reverse_types: Mapped[list[str]] = mapped_column(ARRAY(String(32)), nullable=False, server_default="{}")
    reverse_max_per_composition: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="3")
    auto_per_day: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="5")
    min_confidence: Mapped[float] = mapped_column(Float, nullable=False, server_default=text("0.8"))
    # Phase 33 (migration 0054): a weekly limit next to the daily one, automatic acquisition of other versions
    # found by reverse discovery, and whether the person chose their original modes (otherwise the
    # administrator's defaults apply).
    auto_per_week: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="20")
    reverse_acquire: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    original_chosen: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )


MISSING_STATUSES = ("missing", "candidate", "wishlisted", "acquiring", "resolved", "ignored", "rejected")


class MissingOriginalRecord(Timestamps, Base):
    """An alternative version whose original (or the recording it was made from) isn't in the library, and what
    Sonara knows and found about it (Phase 33). Keyed on the version's track: candidate rows come and go with every
    search, so the best candidate is named by its external recording, provider and provider id.

    ``status``: ``missing`` (nothing found), ``candidate`` (a validated candidate), ``wishlisted`` / ``acquiring``
    (someone's wishlist entry for it is open / downloading), ``resolved`` (the original or parent recording is in
    the library), ``ignored`` (someone stopped the search), ``rejected`` (every candidate was rejected)."""

    __tablename__ = "missing_original_records"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="missing")
    # What is known of the original: from MusicBrainz, credits, the composition or the title.
    original_title: Mapped[str | None] = mapped_column(String(500))
    original_artist: Mapped[str | None] = mapped_column(String(500))
    # musicbrainz | credit | cover_artist | performer | none (title only: the original isn't established)
    identity_source: Mapped[str | None] = mapped_column(String(16))
    musicbrainz_recording_id: Mapped[uuid.UUID | None]
    musicbrainz_work_id: Mapped[uuid.UUID | None]
    composition_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("compositions.id", ondelete="SET NULL")
    )
    candidate_recording_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("external_recordings.id", ondelete="SET NULL")
    )
    candidate_provider: Mapped[str | None] = mapped_column(String(24))
    candidate_external_id: Mapped[str | None] = mapped_column(String(200))
    confidence: Mapped[float | None] = mapped_column(Float)
    evidence: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    # Recordings of the song told apart when that is established: {recording_id, title, artists, release_year,
    # provider, external_id, why}.
    earliest: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    best_known: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    direct_source: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    original_track_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("tracks.id", ondelete="SET NULL"))
    confirmed_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    confirmed_at: Mapped[datetime | None]
    ignored_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    ignored_at: Mapped[datetime | None]
    last_searched_at: Mapped[datetime | None]
    resolved_at: Mapped[datetime | None]

    __table_args__ = (
        Index("ix_missing_original_records_search", "status", "last_searched_at"),
        CheckConstraint(
            "status IN ('missing', 'candidate', 'wishlisted', 'acquiring', 'resolved', 'ignored', 'rejected')",
            name="status",
        ),
    )


class OriginalCandidateRejection(UUIDPrimaryKey, Base):
    """A candidate that is not the original of a version: for everyone (a reviewed relationship, ``user_id`` null)
    or for one person (they dismissed it)."""

    __tablename__ = "original_candidate_rejections"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False)
    recording_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("external_recordings.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    decided_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        Index(
            "uq_original_candidate_rejections",
            "track_id",
            "recording_id",
            "user_id",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
    )
