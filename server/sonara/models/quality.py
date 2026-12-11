"""Sonara Quality (Phase 36, spec §52): quality profiles and their assignments, the per-recording quality status, the
upgrade watchlist and candidates, the durable quality history, technical analysis and integrity results of audio
files, protected backups of replaced assets and the quality job table.

Quality is a decision and lifecycle layer on the existing catalog: ``tracks`` is the recording, ``audio_files`` are
its media assets (several per track; a replaced asset stays a row with ``status = 'retired'``), ``audio_variants`` are
encodings and ``media_asset_locations`` are copies, including the bytes of backups (role ``backup``). Nothing here
owns media, and removing any of it never deletes files.

Foreign keys into ``tracks``, ``albums``, ``artists`` and ``audio_files`` are ``SET NULL`` or ``CASCADE`` (scans prune
orphans with raw SQL), and the duplicate and album merges re-key them (``services/quality/merges.py``). History rows
outlive what they describe (their references are set null or carry no foreign key). The vocabularies below are the
source of truth for services; migration 0067 keeps frozen copies.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, CreatedAt, Timestamps, UUIDPrimaryKey
from sonara.models.library import AUDIO_FILE_STATUSES as AUDIO_FILE_STATUSES
from sonara.models.library import BITRATE_MODES as BITRATE_MODES
from sonara.models.library import INTEGRITY_LEVELS as INTEGRITY_LEVELS
from sonara.models.library import INTEGRITY_STATUSES as INTEGRITY_STATUSES
from sonara.models.library import LOSSLESS_BASES as LOSSLESS_BASES

# --- vocabularies (the migration keeps frozen copies; services import these) ------------------------------------

# audio_files additions (AUDIO_FILE_STATUSES, LOSSLESS_BASES, INTEGRITY_STATUSES, INTEGRITY_LEVELS, BITRATE_MODES)
# are defined next to the model in sonara.models.library and re-exported above.

# profiles
PROFILE_SCOPES = ("personal", "system")
PROFILE_ORIGINS = ("user", "official", "template", "import", "registry", "migration")
ASSIGNMENT_TARGETS = ("server", "library_root", "genre", "artist", "album", "track", "collection")
TIER_KINDS = ("preferred", "acceptable", "temporary", "emergency", "rejected")
PROFILE_SOURCES = ("track", "album", "artist", "genre", "library_root", "server", "collection", "personal")

# recording_quality_status
COMPLIANCE = (
    "preferred",
    "acceptable",
    "temporary",
    "below_minimum",
    "not_assessable",
    "unavailable",
    "no_profile",
)
MONITORING = ("off", "manual", "auto")

# collection_requirements.quality_state (Collections' compliance of an owned recording; null: not computed yet)
REQUIREMENT_QUALITY_STATES = ("preferred", "acceptable", "temporary", "below_quality", "not_assessable",
                              "not_applicable")  # fmt: skip

# watchlist and candidates
WATCH_STATUSES = ("active", "paused", "satisfied", "stopped", "exhausted")
WATCH_ACTIVE = ("active", "paused")
WATCH_REASONS = ("temporary_fallback", "below_target", "mastering", "requested", "collection", "flow")
# the table's CHECK (migration 0067) also allows "integrity" and "suspected_transcode", which nothing produces: a
# damaged or suspected file joins the watchlist through its profile (``integrity_min``, ``authenticity_min`` put it
# below the desired tier), never on a heuristic of its own
_WATCH_REASONS_ALLOWED = (*WATCH_REASONS, "integrity", "suspected_transcode")
CANDIDATE_SOURCES = ("provider", "inbox", "library", "duplicate", "module")
CANDIDATE_STATES = ("found", "excluded", "requested", "staged", "verified", "review", "approved", "promoting",
                    "promoted", "rejected", "failed", "expired")  # fmt: skip
CANDIDATE_OPEN = ("found", "requested", "staged", "verified", "review", "approved", "promoting")

# history
HISTORY_OUTCOMES = ("ok", "failed", "cancelled", "skipped", "pending")

# analysis and authenticity
ANALYSIS_STATUSES = ("ok", "failed", "deferred")
AUTHENTICITY_VERDICTS = ("no_indicators", "possible_lossy_origin", "likely_lossy_origin", "confirmed_by_source",
                         "not_assessable")  # fmt: skip

# integrity checks
INTEGRITY_RESULTS = ("ok", "warnings", "failed", "unavailable", "skipped")
INTEGRITY_FAILURES = ("unreadable_header", "no_audio_stream", "decode_errors", "truncated", "duration_mismatch",
                      "checksum_mismatch", "audio_md5_mismatch", "unsupported", "empty")  # fmt: skip
INTEGRITY_TRIGGERS = ("acquisition", "upgrade", "scan", "manual", "flow", "backup")

# backups
BACKUP_STATES = ("creating", "verified", "failed", "restoring", "restored", "expired", "deleted")
BACKUP_LIVE = ("creating", "verified", "restoring")
BACKUP_PROTECTIONS = ("protected", "standard")
BACKUP_REASONS = ("upgrade", "manual", "rollback_safety", "corruption_recovery")

# jobs
JOB_KINDS = ("analyze", "analyze_scan", "verify", "verify_scan", "spectrogram", "classify", "search", "upgrade",
             "rollback", "backup", "backup_verify", "backup_cleanup", "variant_refresh", "optimize_preview",
             "report")  # fmt: skip
JOB_STATES = (
    "queued",
    "running",
    "pausing",
    "paused",
    "waiting",
    "ready",
    "completed",
    "failed",
    "cancelled",
)
JOB_ACTIVE = ("queued", "running", "pausing", "paused", "waiting", "ready")
JOB_STEPS = ("validating", "acquiring", "staged", "verifying", "analyzing", "matching", "comparing",
             "awaiting_approval", "backing_up", "registering", "switching", "confirming", "refreshing", "restoring",
             "finishing", "undoing")  # fmt: skip
JOB_WAITING_FOR = (
    "approval",
    "backup_location",
    "backup_capacity",
    "storage",
    "window",
    "budget",
    "acquisition",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _null_or_in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IS NULL OR {_in(column, values)}"


def _uuid_fk(target: str, ondelete: str) -> Any:
    return mapped_column(ForeignKey(target, ondelete=ondelete))


def _jsonb(default: str = "'{}'::jsonb") -> Any:
    return mapped_column(JSONB, nullable=False, server_default=text(default))


# --- profiles and assignments -----------------------------------------------------------------------------------


class QualityProfile(UUIDPrimaryKey, Timestamps, Base):
    """A quality profile (§52.10-52.14): ordered tiers with per-codec rules, the fallback mode, monitoring and
    improvement rules, mastering preference, integrity and authenticity minimums, the replacement strategy and backup
    references. ``settings`` is validated by ``services/quality/profiles.py`` and never holds credentials. System
    profiles (``owner_id`` null) are shared; official ones carry an ``official_key`` and are read-only. ``version`` is
    bumped on every change, and status rows remember the version they were assessed with."""

    __tablename__ = "quality_profiles"

    owner_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "CASCADE")
    created_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    scope: Mapped[str] = mapped_column(String(16), nullable=False, server_default="system")
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    settings: Mapped[dict[str, Any]] = _jsonb()
    version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    official_key: Mapped[str | None] = mapped_column(String(64))
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="user")
    needs_review: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    reviewed_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("scope", PROFILE_SCOPES), name="scope"),
        CheckConstraint("(scope = 'system') = (owner_id IS NULL)", name="owner_scope"),
        CheckConstraint(_in("origin", PROFILE_ORIGINS), name="origin"),
        CheckConstraint("version >= 1", name="version"),
        Index("ix_quality_profiles_owner", "owner_id"),
        Index("uq_quality_profiles_official", "official_key", unique=True,
              postgresql_where=text("official_key IS NOT NULL")),
    )  # fmt: skip


class QualityProfileAssignment(UUIDPrimaryKey, CreatedAt, Base):
    """Which profile applies at a shared level (decisions 2, 3): the server default, a library root, a genre, an
    artist, an album, a track or a system collection. ``target_id`` carries no foreign key (it names rows of several
    tables); the ``quality.reconcile`` pass prunes assignments whose target is gone and the merges re-key them.
    ``priority`` orders genre assignments (higher first)."""

    __tablename__ = "quality_profile_assignments"

    profile_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("quality_profiles.id", ondelete="CASCADE"), nullable=False
    )
    target_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    target_id: Mapped[uuid.UUID | None]
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    assigned_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")

    __table_args__ = (
        CheckConstraint(_in("target_kind", ASSIGNMENT_TARGETS), name="target_kind"),
        CheckConstraint("(target_kind = 'server') = (target_id IS NULL)", name="target"),
        Index("uq_quality_profile_assignments_target", "target_kind", "target_id", unique=True,
              postgresql_where=text("target_id IS NOT NULL")),
        Index("uq_quality_profile_assignments_server", "target_kind", unique=True,
              postgresql_where=text("target_kind = 'server'")),
        Index("ix_quality_profile_assignments_profile", "profile_id"),
    )  # fmt: skip


# --- per-recording status ---------------------------------------------------------------------------------------


class RecordingQualityStatus(Base):
    """The quality assessment of a recording (§52.9, one row per track), kept by ``services/quality/status.py``:
    which asset was assessed, under which effective profile (and where it came from, at which version), the tier it
    reached, the compliance, the per-dimension results with their reasons and provenance (measured, claimed or
    estimated), and the per-recording flags (accepted permanently, pinned mastering, monitoring). ``dirty`` marks rows
    the batched refresher must assess again."""

    __tablename__ = "recording_quality_status"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    assessed_audio_file_id: Mapped[uuid.UUID | None] = _uuid_fk("audio_files.id", "SET NULL")
    profile_id: Mapped[uuid.UUID | None] = _uuid_fk("quality_profiles.id", "SET NULL")
    profile_source: Mapped[str | None] = mapped_column(String(16))
    profile_version: Mapped[int | None] = mapped_column(Integer)
    tier_key: Mapped[str | None] = mapped_column(String(32))
    tier_rank: Mapped[int | None] = mapped_column(SmallInteger)  # 0 = the first (best) tier
    tier_kind: Mapped[str | None] = mapped_column(String(12))
    desired_tier_rank: Mapped[int | None] = mapped_column(SmallInteger)
    compliance: Mapped[str] = mapped_column(String(16), nullable=False, server_default="not_assessable")
    dimensions: Mapped[dict[str, Any]] = _jsonb()
    temporary: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    accepted_permanently: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    accepted_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    accepted_at: Mapped[datetime | None]
    pinned_mastering: Mapped[str | None] = mapped_column(String(64))
    monitoring: Mapped[str] = mapped_column(String(12), nullable=False, server_default="off")
    upgrade_available: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    dirty: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    assessed_at: Mapped[datetime | None]
    analysis_version: Mapped[str | None] = mapped_column(String(16))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint(_in("compliance", COMPLIANCE), name="compliance"),
        CheckConstraint(_null_or_in("tier_kind", TIER_KINDS), name="tier_kind"),
        CheckConstraint(_null_or_in("profile_source", PROFILE_SOURCES), name="profile_source"),
        CheckConstraint(_in("monitoring", MONITORING), name="monitoring"),
        Index("ix_recording_quality_status_compliance", "compliance"),
        Index("ix_recording_quality_status_tier_kind", "tier_kind"),
        Index("ix_recording_quality_status_profile", "profile_id"),
        Index("ix_recording_quality_status_file", "assessed_audio_file_id"),
        Index("ix_recording_quality_status_upgrades", "track_id", postgresql_where=text("upgrade_available")),
        Index("ix_recording_quality_status_dirty", "track_id", postgresql_where=text("dirty")),
    )  # fmt: skip


# --- upgrades ---------------------------------------------------------------------------------------------------


class QualityWatch(UUIDPrimaryKey, Timestamps, Base):
    """The one upgrade queue (§52.15-52.16): a recording Sonara looks for a better asset of. One active or paused
    entry per track. Collections and Flow hand their upgrade requests here. ``origin`` is the Flow step that asked."""

    __tablename__ = "quality_watchlist"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active")
    reason: Mapped[str] = mapped_column(String(24), nullable=False, server_default="requested")
    target_tier_rank: Mapped[int | None] = mapped_column(SmallInteger)
    requested_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    requested_profile_id: Mapped[uuid.UUID | None] = _uuid_fk("quality_profiles.id", "SET NULL")
    collection_id: Mapped[uuid.UUID | None] = _uuid_fk("collections.id", "SET NULL")
    # a request that is only a request: the person lacks acquisition.request (decisions 8)
    request_only: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    empty_searches: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    last_searched_at: Mapped[datetime | None]
    next_search_at: Mapped[datetime | None]
    failure: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    deferred_reason: Mapped[str | None] = mapped_column(String(48))
    stopped_reason: Mapped[str | None] = mapped_column(String(48))
    origin: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    __table_args__ = (
        CheckConstraint(_in("status", WATCH_STATUSES), name="status"),
        CheckConstraint(_in("reason", _WATCH_REASONS_ALLOWED), name="reason"),
        Index("uq_quality_watchlist_track", "track_id", unique=True,
              postgresql_where=text("status IN ('active', 'paused')")),
        Index("ix_quality_watchlist_due", "status", "next_search_at"),
        Index("ix_quality_watchlist_track", "track_id"),
        Index("ix_quality_watchlist_collection", "collection_id"),
    )  # fmt: skip


class QualityUpgradeCandidate(UUIDPrimaryKey, Timestamps, Base):
    """A possible better asset for a recording: a provider result, an Inbox file, another file of the track or a
    file of a duplicate. ``claimed`` holds provider metadata only (labelled claimed), ``match`` the identity and
    mastering verification, ``measured`` the staged file's analysis, ``improvement`` the comparison with the current
    asset. A permanent rejection is kept forever so the same source is never acquired again (§52.23)."""

    __tablename__ = "quality_upgrade_candidates"

    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), nullable=False)
    watch_id: Mapped[uuid.UUID | None] = _uuid_fk("quality_watchlist.id", "SET NULL")
    source: Mapped[str] = mapped_column(String(12), nullable=False)
    provider: Mapped[str | None] = mapped_column(String(32))
    # stable identity of the candidate per track: "youtube:video:<id>", "inbox:<item id>", "file:<audio file id>"
    source_key: Mapped[str] = mapped_column(String(200), nullable=False)
    url: Mapped[str | None] = mapped_column(Text)  # a provider page, never a signed URL
    title: Mapped[str | None] = mapped_column(String(500))
    claimed: Mapped[dict[str, Any]] = _jsonb()
    match: Mapped[dict[str, Any]] = _jsonb()
    measured: Mapped[dict[str, Any]] = _jsonb()
    improvement: Mapped[dict[str, Any]] = _jsonb()
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="found")
    reason: Mapped[str | None] = mapped_column(Text)
    rejected_permanently: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    decided_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    decided_at: Mapped[datetime | None]
    audio_file_id: Mapped[uuid.UUID | None] = _uuid_fk("audio_files.id", "SET NULL")
    related_track_id: Mapped[uuid.UUID | None] = _uuid_fk("tracks.id", "SET NULL")
    download_job_id: Mapped[uuid.UUID | None] = _uuid_fk("download_jobs.id", "SET NULL")
    inbox_item_id: Mapped[uuid.UUID | None] = _uuid_fk("inbox_items.id", "SET NULL")
    expires_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("source", CANDIDATE_SOURCES), name="source"),
        CheckConstraint(_in("state", CANDIDATE_STATES), name="state"),
        Index("uq_quality_upgrade_candidates_source", "track_id", "source_key", unique=True),
        Index("ix_quality_upgrade_candidates_state", "state", "updated_at"),
        Index("ix_quality_upgrade_candidates_watch", "watch_id"),
        Index("ix_quality_upgrade_candidates_file", "audio_file_id"),
        Index("ix_quality_upgrade_candidates_related", "related_track_id"),
        Index("ix_quality_upgrade_candidates_download", "download_job_id"),
    )  # fmt: skip


class QualityHistory(UUIDPrimaryKey, CreatedAt, Base):
    """The durable quality audit record (§52.33): analysis, classification, integrity, fallback, discovery,
    approvals and rejections, replacement, backups, rollback, preference and profile changes, variant regeneration.
    Rows survive deletions (``track_id`` set null; ``audio_file_id`` carries no foreign key) and storage changes (no
    paths). ``before``/``after`` hold quality characteristics (codec, bitrate, sample rate, bit depth, lossless, tier,
    profile); ``details`` ids, names and counts only. Written by ``services/quality/history.py`` only."""

    __tablename__ = "quality_history"

    track_id: Mapped[uuid.UUID | None] = _uuid_fk("tracks.id", "SET NULL")
    audio_file_id: Mapped[uuid.UUID | None]
    track_title: Mapped[str | None] = mapped_column(String(500))  # kept so the row reads well after deletion
    artist_name: Mapped[str | None] = mapped_column(String(500))
    action: Mapped[str] = mapped_column(String(48), nullable=False)
    actor_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")  # who did it; null: Sonara
    origin: Mapped[dict[str, Any] | None] = mapped_column(JSONB)  # the Flow step, schedule or module
    before: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    after: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    outcome: Mapped[str] = mapped_column(String(16), nullable=False, server_default="ok")
    verified: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    details: Mapped[dict[str, Any]] = _jsonb()

    __table_args__ = (
        CheckConstraint(_in("outcome", HISTORY_OUTCOMES), name="outcome"),
        Index("ix_quality_history_track", "track_id", "created_at"),
        Index("ix_quality_history_action", "action", "created_at"),
        Index("ix_quality_history_created", "created_at"),
        Index("ix_quality_history_actor", "actor_id", "created_at"),
    )  # fmt: skip


# --- analysis and integrity -------------------------------------------------------------------------------------


class AudioAnalysisResult(Base):
    """The technical analysis of one audio file (§52.4, 52.6-52.8) from one native-rate FFmpeg pass, under Quality's
    own ``algorithm_version`` (feature analysis in ``audio_features`` is separate). ``content_version`` is the file's
    ``media_version`` when analysed; a different one makes the row stale. A manager's authenticity override is kept
    across re-analysis and counts as evidence."""

    __tablename__ = "audio_analysis_results"

    audio_file_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("audio_files.id", ondelete="CASCADE"), primary_key=True
    )
    algorithm_version: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    content_version: Mapped[str | None] = mapped_column(String(16))
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="ok")
    error: Mapped[str | None] = mapped_column(Text)
    # decoded duration and samples, sample and true peak, integrated loudness and range at the native rate, DC
    # offset per channel, clipping runs, effective bit depth, channel correlation, silence spans
    measured: Mapped[dict[str, Any]] = _jsonb()
    spectral: Mapped[dict[str, Any]] = (
        _jsonb()
    )  # band energies, cutoff estimate (Hz), energy above 16/19/20/22 kHz
    claims: Mapped[dict[str, Any]] = _jsonb()  # what headers and tags say (encoder, mode, MD5 present …)
    diagnostics: Mapped[list[dict[str, Any]]] = _jsonb(
        "'[]'::jsonb"
    )  # [{code, severity, confidence, value …}]
    authenticity: Mapped[str | None] = mapped_column(String(24))
    authenticity_confidence: Mapped[float | None] = mapped_column(Float)
    authenticity_signals: Mapped[list[dict[str, Any]]] = _jsonb("'[]'::jsonb")
    authenticity_override: Mapped[str | None] = mapped_column(String(24))
    authenticity_override_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    authenticity_override_at: Mapped[datetime | None]
    authenticity_override_note: Mapped[str | None] = mapped_column(Text)
    source_location_id: Mapped[uuid.UUID | None] = _uuid_fk(
        "storage_locations.id", "SET NULL"
    )  # the copy that was read; null: the file's own root
    elapsed_ms: Mapped[int | None] = mapped_column(Integer)
    analyzed_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint(_in("status", ANALYSIS_STATUSES), name="status"),
        CheckConstraint(_null_or_in("authenticity", AUTHENTICITY_VERDICTS), name="authenticity"),
        CheckConstraint(_null_or_in("authenticity_override", AUTHENTICITY_VERDICTS), name="authenticity_override"),
        Index("ix_audio_analysis_results_status", "status", "algorithm_version"),
        Index("ix_audio_analysis_results_authenticity", "authenticity"),
    )  # fmt: skip


class AudioIntegrityCheck(UUIDPrimaryKey, Base):
    """One content integrity verification of an audio file at a level (§52.5). Byte checksums of copies stay in
    ``storage_integrity_checks`` (``storage_check_id`` links the one this check used). ``unavailable`` means the
    file couldn't be read right now (an outage, a local ``OSError``): never corruption. Rows survive the file
    (``audio_file_id`` and ``track_id`` set null)."""

    __tablename__ = "audio_integrity_checks"

    audio_file_id: Mapped[uuid.UUID | None] = _uuid_fk("audio_files.id", "SET NULL")
    track_id: Mapped[uuid.UUID | None] = _uuid_fk("tracks.id", "SET NULL")
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    result: Mapped[str] = mapped_column(String(16), nullable=False)
    failure: Mapped[str | None] = mapped_column(String(24))
    trigger: Mapped[str] = mapped_column(String(16), nullable=False, server_default="manual")
    detail: Mapped[str | None] = mapped_column(Text)
    decoder_messages: Mapped[int | None] = mapped_column(Integer)
    measured_duration_ms: Mapped[int | None] = mapped_column(Integer)
    header_duration_ms: Mapped[int | None] = mapped_column(Integer)
    content_version: Mapped[str | None] = mapped_column(String(16))
    storage_check_id: Mapped[uuid.UUID | None] = _uuid_fk("storage_integrity_checks.id", "SET NULL")
    job_id: Mapped[uuid.UUID | None] = _uuid_fk("quality_jobs.id", "SET NULL")
    checked_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint(_in("level", INTEGRITY_LEVELS), name="level"),
        CheckConstraint(_in("result", INTEGRITY_RESULTS), name="result"),
        CheckConstraint(_null_or_in("failure", INTEGRITY_FAILURES), name="failure"),
        CheckConstraint(_in("trigger", INTEGRITY_TRIGGERS), name="trigger"),
        Index("ix_audio_integrity_checks_file", "audio_file_id", "checked_at"),
        Index("ix_audio_integrity_checks_result", "result", "checked_at"),
        Index("ix_audio_integrity_checks_track", "track_id"),
    )  # fmt: skip


# --- backups ----------------------------------------------------------------------------------------------------


class AudioBackup(UUIDPrimaryKey, Timestamps, Base):
    """A protected backup of an audio asset (§52.21): the metadata. The bytes are a ``media_asset_locations`` copy
    with role ``backup`` (``copy_id``), made with Storage's ``objects.copy`` and verified with checksums in
    ``storage_integrity_checks``. Snapshots (location name, original path, original quality) keep the row readable
    when the location or the asset changes. "Protected" is enforced by Sonara, not by a provider object lock. One live
    backup per asset."""

    __tablename__ = "audio_backups"

    audio_file_id: Mapped[uuid.UUID | None] = _uuid_fk("audio_files.id", "SET NULL")
    track_id: Mapped[uuid.UUID | None] = _uuid_fk("tracks.id", "SET NULL")
    replacement_audio_file_id: Mapped[uuid.UUID | None] = _uuid_fk("audio_files.id", "SET NULL")
    copy_id: Mapped[uuid.UUID | None] = _uuid_fk("media_asset_locations.id", "SET NULL")
    location_id: Mapped[uuid.UUID | None] = _uuid_fk("storage_locations.id", "SET NULL")
    location_name: Mapped[str | None] = mapped_column(String(100))
    object_key: Mapped[str | None] = mapped_column(Text)
    original_root_id: Mapped[uuid.UUID | None] = _uuid_fk("library_roots.id", "SET NULL")
    original_relative_path: Mapped[str | None] = mapped_column(Text)
    original_tier: Mapped[str | None] = mapped_column(String(32))
    original_quality: Mapped[dict[str, Any]] = (
        _jsonb()
    )  # codec, bitrate, sample rate, bit depth, size, lossless
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    source_sha256: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    backup_sha256: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    verified_at: Mapped[datetime | None]
    verify_ok: Mapped[bool | None]
    same_device: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="creating")
    protection: Mapped[str] = mapped_column(String(16), nullable=False, server_default="protected")
    retain_until: Mapped[datetime | None]  # null: indefinitely
    policy: Mapped[dict[str, Any]] = _jsonb()  # the retention policy in force when the backup was made
    reason: Mapped[str] = mapped_column(String(32), nullable=False, server_default="upgrade")
    created_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    job_id: Mapped[uuid.UUID | None] = _uuid_fk("quality_jobs.id", "SET NULL")
    restored_at: Mapped[datetime | None]
    deleted_at: Mapped[datetime | None]
    # Phase 40 (Sonara Vault): a vault-backed backup refers to a verified Vault object instead of its own copy.
    vault_object_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_objects.id", "SET NULL")

    __table_args__ = (
        CheckConstraint(_in("state", BACKUP_STATES), name="state"),
        CheckConstraint(_in("protection", BACKUP_PROTECTIONS), name="protection"),
        CheckConstraint(_in("reason", BACKUP_REASONS), name="reason"),
        Index("uq_audio_backups_live", "audio_file_id", unique=True,
              postgresql_where=text("state IN ('creating', 'verified', 'restoring')")),
        Index("ix_audio_backups_retention", "state", "retain_until"),
        Index("ix_audio_backups_track", "track_id"),
        Index("ix_audio_backups_location", "location_id"),
        Index("ix_audio_backups_copy", "copy_id"),
    )  # fmt: skip


# --- jobs -------------------------------------------------------------------------------------------------------


class QualityJob(UUIDPrimaryKey, Base):
    """A durable Quality job (analysis and verification passes, spectrograms, classification, upgrade searches,
    upgrades, rollbacks, backups, variant refreshes, previews, reports). Celery carries its id; this row is the source
    of truth. ``job_key`` deduplicates active jobs (``quality:track:<id>`` serializes per-track mutations); ``step``
    is the upgrade and rollback state machine and ``intent`` what reconcile needs to resume or undo it after a crash;
    ``origin`` is the Sonara Flow step that started it. References are ``SET NULL`` so history survives prunes."""

    __tablename__ = "quality_jobs"

    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    step: Mapped[str | None] = mapped_column(String(24))
    waiting_for: Mapped[str | None] = mapped_column(String(24))
    job_key: Mapped[str | None] = mapped_column(String(200))
    track_id: Mapped[uuid.UUID | None] = _uuid_fk("tracks.id", "SET NULL")
    audio_file_id: Mapped[uuid.UUID | None] = _uuid_fk("audio_files.id", "SET NULL")
    candidate_id: Mapped[uuid.UUID | None] = _uuid_fk("quality_upgrade_candidates.id", "SET NULL")
    created_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    progress: Mapped[float | None] = mapped_column(Float)
    params: Mapped[dict[str, Any]] = _jsonb()
    intent: Mapped[dict[str, Any]] = _jsonb()
    result: Mapped[dict[str, Any]] = _jsonb()
    origin: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    next_attempt_at: Mapped[datetime | None]
    worker_id: Mapped[str | None] = mapped_column(String(128))
    heartbeat_at: Mapped[datetime | None]
    error: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint(_in("kind", JOB_KINDS), name="kind"),
        CheckConstraint(_in("state", JOB_STATES), name="state"),
        CheckConstraint(_null_or_in("step", JOB_STEPS), name="step"),
        CheckConstraint(_null_or_in("waiting_for", JOB_WAITING_FOR), name="waiting_for"),
        Index("uq_quality_jobs_active_key", "job_key", unique=True,
              postgresql_where=text("job_key IS NOT NULL AND state IN ('queued', 'running', 'pausing', 'paused', "
                                    "'waiting', 'ready')")),
        Index("ix_quality_jobs_state", "state", "next_attempt_at"),
        Index("ix_quality_jobs_track", "track_id", "created_at"),
        Index("ix_quality_jobs_kind", "kind", "created_at"),
        Index("ix_quality_jobs_candidate", "candidate_id"),
    )  # fmt: skip
