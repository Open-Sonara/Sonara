"""Sonara Storage (Phase 31): storage providers, locations, copies, routing, jobs, usage, health and the cache.

The services live in :mod:`sonara.services.storage` (its docstring is the developer guide). Every table is created
by migration 0049; ``docs/DATABASE.md`` ("Storage") describes them.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    Float,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from sonara.db.base import Base, CreatedAt, Timestamps, UUIDPrimaryKey

# Vocabularies shared by the CHECK constraints below, the services and the API (keep them in step with 0049).
PROVIDER_KINDS = ("local", "s3", "module")
ADDRESSING_STYLES = ("auto", "path", "virtual")
# "gateway": the secret a location shares with its cloud gateway (Phase 34), never a provider's own credential.
CREDENTIAL_KINDS = ("static", "env", "file", "none", "module", "gateway")
CREDENTIAL_STATES = ("pending", "active", "retired")
CAPABILITY_SOURCES = ("declared", "detected", "override")
LOCATION_PURPOSES = ("library", "general")
LOCATION_MODES = ("read_write", "read_only")
TIERS = ("hot", "warm", "cold", "archive")
STREAMING_MODES = ("proxied", "direct", "auto", "gateway")
# Phase 34: how a location's copies rank for clients on a local network and for remote clients.
ROUTE_PREFERENCES = ("prefer", "allow", "avoid")
CACHE_PREFERENCES = ("default", "always", "never")
HEALTH_STATUSES = ("unknown", "healthy", "degraded", "unavailable")
# "variant" (Phase 34, migration 0055): a stored streaming variant's copy (asset_id = audio_variants.id).
ASSET_TYPES = ("audio", "video", "artwork", "backup", "archive", "variant")
# Stored copies and job items: every asset type (replication copies variants too).
COPY_ASSET_TYPES = ASSET_TYPES
COPY_ROLES = ("secondary", "backup", "replica", "archive")
COPY_STATES = ("copying", "present", "missing", "archived", "restoring", "failed", "deleted")
# Content types a routing rule can target (contract §10). lyrics, analysis, waveform and module_assets aren't
# routable: lyrics follow their audio, the others are stored in the database.
ROUTABLE_CONTENT_TYPES = (
    "audio",
    "lossless",
    "archived",
    "video",
    "album_artwork",
    "artist_artwork",
    "backups",
    "acquisition_temp",
    "transcode_cache",
    "audio_backups",  # Phase 36: protected backups of replaced audio assets (Sonara Quality)
)
CONTENT_TYPES = (*ROUTABLE_CONTENT_TYPES, "lyrics", "analysis", "waveform", "module_assets")
RULE_ACTIONS = ("place", "replicate", "migrate")
REPLICA_ROLES = ("secondary", "backup", "replica")
RULE_SCHEDULES = ("on_import", "hourly", "daily", "weekly")
JOB_STATES = (
    "estimating",
    "ready",
    "scheduled",
    "running",
    "pausing",
    "paused",
    "completed",
    "completed_with_errors",
    "failed",
    "cancelled",
    "rolling_back",
    "rolled_back",
)
REPLICATION_STATES = tuple(s for s in JOB_STATES if s not in ("rolling_back", "rolled_back"))
JOB_TRIGGERS = ("manual", "rule", "flow", "on_import")
VERIFY_MODES = ("checksum", "size")
JOB_ITEM_STATES = ("pending", "copying", "verifying", "switching", "done", "skipped", "failed", "rolled_back")
INTEGRITY_METHODS = ("sha256", "provider_checksum", "content_md5", "size")
INTEGRITY_RESULTS = ("ok", "mismatch", "missing", "error", "skipped")
CACHE_STATES = ("downloading", "ready", "failed")
CACHE_POLICY_KINDS = ("frequent", "favorites", "playlist", "artist", "album", "recent")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class StorageProvider(UUIDPrimaryKey, Timestamps, Base):
    """An account or endpoint plus its credentials: the server's filesystem, an S3-compatible service or a
    module's adapter. One built-in provider, "This server" (local/disk), always exists."""

    __tablename__ = "storage_providers"

    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    flavor: Mapped[str] = mapped_column(String(64), nullable=False)
    module_id: Mapped[str | None] = mapped_column(ForeignKey("modules.id", ondelete="RESTRICT"))
    builtin: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    endpoint_url: Mapped[str | None] = mapped_column(Text)
    region: Mapped[str | None] = mapped_column(String(64))
    addressing_style: Mapped[str] = mapped_column(String(16), nullable=False, server_default="auto")
    allow_private_network: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    ca_certificate: Mapped[str | None] = mapped_column(Text)
    connect_timeout_s: Mapped[int] = mapped_column(Integer, nullable=False, server_default="5")
    read_timeout_s: Mapped[int] = mapped_column(Integer, nullable=False, server_default="30")
    max_attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="3")
    backoff_base_ms: Mapped[int] = mapped_column(Integer, nullable=False, server_default="200")
    options: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    # Phase 34 (migration 0056): the provider's pricing profile (locations' ``pricing`` overrides it key by key)
    pricing: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    credential_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_credentials.id", ondelete="SET NULL", use_alter=True)
    )
    last_test_at: Mapped[datetime | None]
    last_test_ok: Mapped[bool | None]
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    __table_args__ = (
        CheckConstraint(_in("kind", PROVIDER_KINDS), name="kind"),
        CheckConstraint(_in("addressing_style", ADDRESSING_STYLES), name="addressing_style"),
        CheckConstraint("connect_timeout_s BETWEEN 1 AND 120", name="connect_timeout"),
        CheckConstraint("read_timeout_s BETWEEN 1 AND 600", name="read_timeout"),
        CheckConstraint("max_attempts BETWEEN 1 AND 10", name="max_attempts"),
        CheckConstraint("backoff_base_ms BETWEEN 0 AND 60000", name="backoff_base"),
        CheckConstraint("(kind = 'module') = (module_id IS NOT NULL)", name="module_kind"),
        Index("uq_storage_providers_builtin", "builtin", unique=True, postgresql_where=text("builtin")),
    )


class StorageCredential(UUIDPrimaryKey, Base):
    """A provider's credential. Values are encrypted (``core.crypto``); env and file credentials hold only the
    names of variables or files, read when used. Rotation: pending → active → retired."""

    __tablename__ = "storage_credentials"

    provider_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("storage_providers.id", ondelete="CASCADE"), nullable=False
    )
    label: Mapped[str] = mapped_column(String(100), nullable=False, server_default="")
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    access_key_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    secret_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    extra_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    reference: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    key_hint: Mapped[str | None] = mapped_column(String(16))
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    activated_at: Mapped[datetime | None]
    retired_at: Mapped[datetime | None]
    last_used_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("kind", CREDENTIAL_KINDS), name="kind"),
        CheckConstraint(_in("state", CREDENTIAL_STATES), name="state"),
        Index("ix_storage_credentials_provider", "provider_id", "state"),
        Index(
            "uq_storage_credentials_active",
            "provider_id",
            unique=True,
            postgresql_where=text("state = 'active' AND kind <> 'gateway'"),
        ),
    )


class StorageCapability(UUIDPrimaryKey, Base):
    """A capability a provider (or one of its locations) was detected to have or not, or an override.

    Declared capabilities come from the flavor table and aren't stored; rows here change them."""

    __tablename__ = "storage_capabilities"

    provider_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("storage_providers.id", ondelete="CASCADE"), nullable=False
    )
    location_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_locations.id", ondelete="CASCADE")
    )
    capability: Mapped[str] = mapped_column(String(32), nullable=False)
    supported: Mapped[bool] = mapped_column(Boolean, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text)
    checked_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint(_in("source", CAPABILITY_SOURCES), name="source"),
        UniqueConstraint(
            "provider_id",
            "location_id",
            "capability",
            name="uq_storage_capabilities_scope",
            postgresql_nulls_not_distinct=True,
        ),
    )


class StorageLocation(UUIDPrimaryKey, Timestamps, Base):
    """A place inside a provider: a bucket and prefix, an absolute local folder, or a module's prefix.

    Library locations back exactly one library root; general locations hold copies, backups, artwork…"""

    __tablename__ = "storage_locations"

    provider_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("storage_providers.id", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    purpose: Mapped[str] = mapped_column(String(16), nullable=False, server_default="general")
    bucket: Mapped[str | None] = mapped_column(String(255))
    prefix: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    base_path: Mapped[str | None] = mapped_column(Text)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, server_default="read_write")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    quota_bytes: Mapped[int | None] = mapped_column(BigInteger)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, server_default="100")
    tier: Mapped[str] = mapped_column(String(16), nullable=False, server_default="hot")
    media_types: Mapped[list[str]] = mapped_column(
        ARRAY(String(32)), nullable=False, server_default=text("'{}'::varchar[]")
    )
    storage_class: Mapped[str | None] = mapped_column(String(64))
    streaming_mode: Mapped[str] = mapped_column(String(16), nullable=False, server_default="proxied")
    url_expiry_s: Mapped[int] = mapped_column(Integer, nullable=False, server_default="300")
    max_concurrency: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="4")
    requests_per_second: Mapped[float | None] = mapped_column(Float)
    cache_policy: Mapped[str] = mapped_column(String(16), nullable=False, server_default="default")
    # Phase 34 (network-aware routing): "prefer" puts this location's copies first for such clients, "avoid" last
    # (still used when nothing else can be read); "allow" keeps the usual order.
    route_local: Mapped[str] = mapped_column(String(8), nullable=False, server_default="allow")
    route_remote: Mapped[str] = mapped_column(String(8), nullable=False, server_default="allow")
    fetch_for_analysis: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    # Phase 34: options that aren't columns; "gateway" = {"url", "credential_id", "previous_credential_id",
    # "max_streams_per_user"} (services/storage/gateway.py; the secret itself is a "gateway" credential).
    options: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    pricing: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    thresholds: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    background_restricted: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    restricted_reason: Mapped[str | None] = mapped_column(Text)
    # Phase 34: an exhausted allowance may switch playback to this location ("may serve as a paid fallback").
    # Outage failover never needs it.
    paid_fallback: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    # Phase 36: false for backup-only locations; their copies are never streamed unless explicitly authorized.
    playback_allowed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    event_token_hash: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    events_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    health_status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="unknown")
    health_checked_at: Mapped[datetime | None]
    health_error: Mapped[str | None] = mapped_column(Text)
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    unavailable_since: Mapped[datetime | None]
    next_probe_at: Mapped[datetime | None]
    used_bytes: Mapped[int | None] = mapped_column(BigInteger)
    object_count: Mapped[int | None] = mapped_column(BigInteger)
    usage_checked_at: Mapped[datetime | None]
    last_test_at: Mapped[datetime | None]
    last_test_ok: Mapped[bool | None]
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    provider: Mapped[StorageProvider] = relationship(lazy="select")

    __table_args__ = (
        CheckConstraint(_in("purpose", LOCATION_PURPOSES), name="purpose"),
        CheckConstraint(_in("mode", LOCATION_MODES), name="mode"),
        CheckConstraint(_in("tier", TIERS), name="tier"),
        CheckConstraint(_in("streaming_mode", STREAMING_MODES), name="streaming_mode"),
        CheckConstraint(_in("cache_policy", CACHE_PREFERENCES), name="cache_policy"),
        CheckConstraint(_in("route_local", ROUTE_PREFERENCES), name="route_local"),
        CheckConstraint(_in("route_remote", ROUTE_PREFERENCES), name="route_remote"),
        CheckConstraint(_in("health_status", HEALTH_STATUSES), name="health_status"),
        CheckConstraint("url_expiry_s BETWEEN 30 AND 604800", name="url_expiry"),
        CheckConstraint("max_concurrency BETWEEN 1 AND 64", name="max_concurrency"),
        CheckConstraint("requests_per_second IS NULL OR requests_per_second > 0", name="requests_per_second"),
        CheckConstraint("quota_bytes IS NULL OR quota_bytes > 0", name="quota"),
        Index("ix_storage_locations_provider", "provider_id"),
        Index("ix_storage_locations_probe", "next_probe_at", postgresql_where=text("enabled")),
    )


class MediaAssetLocation(UUIDPrimaryKey, Timestamps, Base):
    """An additional physical copy of an asset (the primary copy is the asset's own root and path).

    Never another AudioFile or Track: replicas don't show up as songs."""

    __tablename__ = "media_asset_locations"

    asset_type: Mapped[str] = mapped_column(String(16), nullable=False)
    asset_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    location_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("storage_locations.id", ondelete="RESTRICT"), nullable=False
    )
    object_key: Mapped[str] = mapped_column(Text, nullable=False)
    object_version: Mapped[str | None] = mapped_column(String(200))
    etag: Mapped[str | None] = mapped_column(String(200))
    checksum_sha256: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    role: Mapped[str] = mapped_column(String(16), nullable=False)
    preferred_for_streaming: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="present")
    storage_class: Mapped[str | None] = mapped_column(String(64))
    restore_requested_at: Mapped[datetime | None]
    restore_expires_at: Mapped[datetime | None]
    verified_at: Mapped[datetime | None]
    verify_ok: Mapped[bool | None]
    last_seen_at: Mapped[datetime | None]
    job_item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_job_items.id", ondelete="SET NULL")
    )
    # Phase 36: a protected copy (a Sonara Quality backup) is never removed by cleanup, migration or replication
    # pruning until ``retain_until`` passes (null: indefinitely). Enforced by Sonara, not by a provider lock.
    protected: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    retain_until: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("asset_type", COPY_ASSET_TYPES), name="asset_type"),
        CheckConstraint(_in("role", COPY_ROLES), name="role"),
        CheckConstraint(_in("state", COPY_STATES), name="state"),
        Index("uq_media_asset_locations_asset", "asset_type", "asset_id", "location_id", unique=True),
        Index(
            "uq_media_asset_locations_key",
            "location_id",
            "object_key",
            unique=True,
            postgresql_where=text("state <> 'deleted'"),
        ),
    )


class StorageRoutingRule(UUIDPrimaryKey, Timestamps, Base):
    """When the conditions match content of a type: place it on, replicate it to, or migrate it to a location."""

    __tablename__ = "storage_routing_rules"

    name: Mapped[str] = mapped_column(String(200), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    priority: Mapped[int] = mapped_column(Integer, nullable=False, server_default="100")
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    content_type: Mapped[str] = mapped_column(String(32), nullable=False)
    conditions: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    location_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("storage_locations.id", ondelete="RESTRICT"), nullable=False
    )
    role: Mapped[str | None] = mapped_column(String(16))
    schedule: Mapped[str | None] = mapped_column(String(16))
    options: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    last_run_at: Mapped[datetime | None]
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    __table_args__ = (
        CheckConstraint(_in("action", RULE_ACTIONS), name="action"),
        CheckConstraint(_in("content_type", ROUTABLE_CONTENT_TYPES), name="content_type"),
        CheckConstraint(f"role IS NULL OR {_in('role', REPLICA_ROLES)}", name="role"),
        CheckConstraint(f"schedule IS NULL OR {_in('schedule', RULE_SCHEDULES)}", name="schedule"),
        Index("ix_storage_routing_rules_order", "action", "enabled", "priority"),
    )


class _StorageJob(UUIDPrimaryKey, Timestamps):
    """Columns shared by migration and replication jobs (durable; workers claim them with a heartbeat)."""

    name: Mapped[str | None] = mapped_column(String(200))
    state: Mapped[str] = mapped_column(String(24), nullable=False, server_default="estimating")
    selection: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    # Nullable so job history survives a location being deleted (SET NULL); a location in use by an active job
    # can't be deleted (locations.references).
    destination_location_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_locations.id", ondelete="SET NULL")
    )
    verify: Mapped[str] = mapped_column(String(16), nullable=False, server_default="checksum")
    schedule_at: Mapped[datetime | None]
    rule_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_routing_rules.id", ondelete="SET NULL")
    )
    trigger: Mapped[str] = mapped_column(String(16), nullable=False, server_default="manual")
    items_total: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    items_done: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    items_failed: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    items_skipped: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    bytes_total: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    bytes_done: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    estimate: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    # the Sonara Flow step that started the job (trigger "flow"): its completion event carries this origin
    origin: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    worker_id: Mapped[str | None] = mapped_column(String(128))
    heartbeat_at: Mapped[datetime | None]
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]


class StorageMigrationJob(_StorageJob, Base):
    """Moves files to another location; the reference switches only after the copy is verified."""

    __tablename__ = "storage_migration_jobs"

    delete_source: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))

    __table_args__ = (
        CheckConstraint(_in("state", JOB_STATES), name="state"),
        CheckConstraint(_in("verify", VERIFY_MODES), name="verify"),
        CheckConstraint(_in("trigger", JOB_TRIGGERS), name="trigger"),
        Index("ix_storage_migration_jobs_state", "state", "schedule_at"),
        Index("ix_storage_migration_jobs_created", "created_at"),
    )


class StorageReplicationJob(_StorageJob, Base):
    """Copies files to another location as extra copies (``media_asset_locations``); no reference switch."""

    __tablename__ = "storage_replication_jobs"

    role: Mapped[str] = mapped_column(String(16), nullable=False, server_default="replica")

    __table_args__ = (
        CheckConstraint(_in("state", REPLICATION_STATES), name="state"),
        CheckConstraint(_in("verify", VERIFY_MODES), name="verify"),
        CheckConstraint(_in("trigger", JOB_TRIGGERS), name="trigger"),
        CheckConstraint(_in("role", REPLICA_ROLES), name="role"),
        Index("ix_storage_replication_jobs_state", "state", "schedule_at"),
        Index("ix_storage_replication_jobs_created", "created_at"),
    )


class StorageJobItem(UUIDPrimaryKey, Base):
    """One asset of a migration or replication job."""

    __tablename__ = "storage_job_items"

    migration_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_migration_jobs.id", ondelete="CASCADE")
    )
    replication_job_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_replication_jobs.id", ondelete="CASCADE")
    )
    asset_type: Mapped[str] = mapped_column(String(16), nullable=False)
    asset_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    source_location_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_locations.id", ondelete="SET NULL")
    )
    source_key: Mapped[str] = mapped_column(Text, nullable=False)
    dest_location_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_locations.id", ondelete="SET NULL")
    )
    dest_key: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    checksum_sha256: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("asset_type", COPY_ASSET_TYPES), name="asset_type"),
        CheckConstraint(_in("state", JOB_ITEM_STATES), name="state"),
        CheckConstraint("(migration_job_id IS NULL) <> (replication_job_id IS NULL)", name="one_job"),
        Index("ix_storage_job_items_migration", "migration_job_id", "state"),
        Index("ix_storage_job_items_replication", "replication_job_id", "state"),
    )


class StorageIntegrityCheck(UUIDPrimaryKey, Base):
    """The result of verifying one copy of an asset."""

    __tablename__ = "storage_integrity_checks"

    asset_type: Mapped[str] = mapped_column(String(16), nullable=False)
    asset_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    location_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_locations.id", ondelete="SET NULL")
    )
    object_key: Mapped[str] = mapped_column(Text, nullable=False)
    method: Mapped[str] = mapped_column(String(24), nullable=False)
    expected: Mapped[str | None] = mapped_column(Text)
    actual: Mapped[str | None] = mapped_column(Text)
    result: Mapped[str] = mapped_column(String(16), nullable=False)
    detail: Mapped[str | None] = mapped_column(Text)
    job_item_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_job_items.id", ondelete="SET NULL")
    )
    checked_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint(_in("asset_type", ASSET_TYPES), name="asset_type"),
        CheckConstraint(_in("method", INTEGRITY_METHODS), name="method"),
        CheckConstraint(_in("result", INTEGRITY_RESULTS), name="result"),
        Index("ix_storage_integrity_checks_location", "location_id", "checked_at"),
        Index("ix_storage_integrity_checks_result", "result", "checked_at"),
        Index("ix_storage_integrity_checks_asset", "asset_type", "asset_id"),
    )


class StorageUsageRecord(UUIDPrimaryKey, Base):
    """One location's counted traffic and stored volume for one day (flushed from Redis counters)."""

    __tablename__ = "storage_usage_records"

    location_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("storage_locations.id", ondelete="CASCADE"), nullable=False
    )
    day: Mapped[date] = mapped_column(Date, nullable=False)
    stored_bytes: Mapped[int | None] = mapped_column(BigInteger)
    object_count: Mapped[int | None] = mapped_column(BigInteger)
    uploaded_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    downloaded_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    requests_class_a: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    requests_class_b: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    cache_hits: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    cache_misses: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    replication_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    migration_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    # Phase 34 (migration 0056): list requests (part of class A), archive restore requests, requests made by
    # background work (any class), and bytes * days left of the minimum storage duration of objects deleted early
    requests_list: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    requests_restore: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    requests_background: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    early_delete_byte_days: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")

    __table_args__ = (Index("uq_storage_usage_records_day", "location_id", "day", unique=True),)


# Phase 34 (migration 0056): transfer accounting with dimensions, billed charges and budget state.
TRANSFER_MEDIA_TYPES = ("audio", "video", "artwork", "other")
TRAFFIC_CLASSES = ("interactive", "prefetch", "offline", "sync", "background")
DELIVERIES = ("local", "cached", "proxied", "direct", "gateway", "transcoded")
NETWORKS = ("local", "remote")


class TransferUsageRecord(UUIDPrimaryKey, Base):
    """Bytes delivered to listeners per day and dimension (flushed from Redis by ``storage.usage_flush``).

    ``exact_bytes`` were counted as they were sent (through Sonara, from the cache, or reported by a gateway);
    ``estimated_bytes`` are what a signed link was expected to transfer when it was issued (direct streaming:
    Sonara never sees those bytes). ``user_id`` and ``device_id`` have no foreign key, so totals stay right after
    an account or device is deleted. ``location_id`` is null for media in the server's own folders that have no
    storage location (the videos folder)."""

    __tablename__ = "transfer_usage_records"

    day: Mapped[date] = mapped_column(Date, nullable=False)
    location_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_locations.id", ondelete="CASCADE")
    )
    user_id: Mapped[uuid.UUID | None]
    device_id: Mapped[uuid.UUID | None]
    media_type: Mapped[str] = mapped_column(String(16), nullable=False)
    traffic_class: Mapped[str] = mapped_column(String(16), nullable=False)
    delivery: Mapped[str] = mapped_column(String(16), nullable=False)
    network: Mapped[str | None] = mapped_column(String(8))
    exact_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    estimated_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    requests: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    presigns: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")

    __table_args__ = (
        CheckConstraint(_in("media_type", TRANSFER_MEDIA_TYPES), name="media_type"),
        CheckConstraint(_in("traffic_class", TRAFFIC_CLASSES), name="traffic_class"),
        CheckConstraint(_in("delivery", DELIVERIES), name="delivery"),
        CheckConstraint(f"network IS NULL OR {_in('network', NETWORKS)}", name="network"),
        UniqueConstraint(
            *(
                "day",
                "location_id",
                "user_id",
                "device_id",
                "media_type",
                "traffic_class",
                "delivery",
                "network",
            ),
            name="uq_transfer_usage_records_dims",
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_transfer_usage_records_day", "day"),
        Index("ix_transfer_usage_records_user", "user_id", "day"),
    )


class StorageBilledCharge(UUIDPrimaryKey, CreatedAt, Base):
    """A charge from a provider's bill, entered by an administrator, to compare with Sonara's estimate.
    ``period_end`` is exclusive (the next period's start)."""

    __tablename__ = "storage_billed_charges"

    provider_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("storage_providers.id", ondelete="CASCADE"), nullable=False
    )
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 4), nullable=False)
    currency: Mapped[str] = mapped_column(String(3), nullable=False)
    note: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    __table_args__ = (
        CheckConstraint("amount >= 0", name="amount"),
        CheckConstraint("period_end > period_start", name="period"),
        Index("ix_storage_billed_charges_provider", "provider_id", "period_start"),
    )


class StorageBudgetState(UUIDPrimaryKey, Base):
    """The last budget evaluation of the installation (``provider_id`` null) or of one provider: its billing period,
    the estimate against the allowance, and the flags it set. ``suspended`` is the emergency suspension the quota
    enforcement reads (``costs.suspended``); ``background_paused`` and ``replication_paused`` pause background work
    (``costs.background_allowed``). A new billing period clears them."""

    __tablename__ = "storage_budget_states"

    provider_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_providers.id", ondelete="CASCADE")
    )
    period_start: Mapped[date] = mapped_column(Date, nullable=False)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    estimated_cost: Mapped[float | None] = mapped_column(Float)
    allowance: Mapped[float | None] = mapped_column(Float)
    currency: Mapped[str | None] = mapped_column(String(3))
    percent: Mapped[float | None] = mapped_column(Float)
    suspended: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    suspended_at: Mapped[datetime | None]
    background_paused: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    replication_paused: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    reasons: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    checked_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        UniqueConstraint(
            "provider_id", name="uq_storage_budget_states_provider", postgresql_nulls_not_distinct=True
        ),
    )


class StorageHealthRecord(UUIDPrimaryKey, Base):
    """A health probe, connection test or circuit transition of a location (kept 30 days)."""

    __tablename__ = "storage_health_records"

    location_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("storage_locations.id", ondelete="CASCADE"), nullable=False
    )
    checked_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    ok: Mapped[bool] = mapped_column(Boolean, nullable=False)
    latency_ms: Mapped[int | None] = mapped_column(Integer)
    error_kind: Mapped[str | None] = mapped_column(String(32))
    message: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_storage_health_records_location", "location_id", "checked_at"),
        Index("ix_storage_health_records_checked", "checked_at"),
    )


class CachePolicy(UUIDPrimaryKey, Timestamps, Base):
    """What the local cache keeps ahead of time: frequently played, favorites, a playlist, artist or album…"""

    __tablename__ = "cache_policies"

    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    target_id: Mapped[uuid.UUID | None]
    params: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    location_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_locations.id", ondelete="CASCADE")
    )
    priority: Mapped[int] = mapped_column(Integer, nullable=False, server_default="100")
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    __table_args__ = (CheckConstraint(_in("kind", CACHE_POLICY_KINDS), name="kind"),)


class CacheEntry(UUIDPrimaryKey, CreatedAt, Base):
    """A local copy of a remote asset under ``data_dir/cache/storage``. Never scanned, never a library."""

    __tablename__ = "cache_entries"

    asset_type: Mapped[str] = mapped_column(String(16), nullable=False)
    asset_id: Mapped[uuid.UUID] = mapped_column(nullable=False)
    source_location_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("storage_locations.id", ondelete="RESTRICT"), nullable=False
    )
    source_key: Mapped[str] = mapped_column(Text, nullable=False)
    source_etag: Mapped[str | None] = mapped_column(String(200))
    source_version: Mapped[str | None] = mapped_column(String(200))
    relative_path: Mapped[str] = mapped_column(Text, nullable=False)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="downloading")
    pinned: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    pinned_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    pinned_at: Mapped[datetime | None]
    policy_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("cache_policies.id", ondelete="SET NULL"))
    reason: Mapped[str | None] = mapped_column(String(64))
    hits: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_access_at: Mapped[datetime | None]
    expires_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("asset_type", ASSET_TYPES), name="asset_type"),
        CheckConstraint(_in("state", CACHE_STATES), name="state"),
        Index("uq_cache_entries_asset", "asset_type", "asset_id", unique=True),
        Index("ix_cache_entries_access", "state", "last_access_at"),
        Index("ix_cache_entries_location", "source_location_id"),
    )


GATEWAY_CALLBACK_KINDS = ("usage", "reserve")


class StorageGatewayCallback(Base):
    """A call from a location's cloud gateway (Phase 34), remembered for a week so a repeated id (a retry, or a
    replay) gets the first answer and changes nothing."""

    __tablename__ = "storage_gateway_callbacks"

    location_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("storage_locations.id", ondelete="CASCADE"), primary_key=True
    )
    callback_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    result: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    received_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint(_in("kind", GATEWAY_CALLBACK_KINDS), name="kind"),
        Index("ix_storage_gateway_callbacks_received", "received_at"),
    )


VARIANT_STATES = ("pending", "generating", "present", "failed", "outdated")
# "upgrade" (Phase 36): generated for an asset Sonara Quality promoted.
VARIANT_ORIGINS = ("import", "request", "bulk", "flow", "playback", "upgrade")
VARIANT_CODECS = ("opus", "aac", "mp3")


class AudioVariant(UUIDPrimaryKey, Timestamps, Base):
    """A stored streaming-optimized encoding of an audio file (Phase 34), e.g. Opus 128 kbps for remote playback.

    Same logical recording as its file (``audio_file_id``; never another AudioFile or Track). ``encoding_key`` names
    the codec, bitrate, sample rate, channels and a hash of the encoder version and arguments; with the source's
    checksum (or size, modification time and ETag) it tells whether the variant is still current. The bytes are a
    file under the server's variant folder (``local_path``) and/or ``media_asset_locations`` rows with
    ``asset_type = 'variant'``. Originals are never changed; cleanup only ever deletes variant objects."""

    __tablename__ = "audio_variants"

    audio_file_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("audio_files.id", ondelete="CASCADE"), nullable=False
    )
    profile_key: Mapped[str] = mapped_column(String(32), nullable=False)
    codec: Mapped[str] = mapped_column(String(16), nullable=False)
    bitrate_kbps: Mapped[int] = mapped_column(Integer, nullable=False)
    sample_rate_hz: Mapped[int | None] = mapped_column(Integer)
    channels: Mapped[int] = mapped_column(SmallInteger, nullable=False)
    encoding_key: Mapped[str] = mapped_column(String(96), nullable=False)
    source_sha256: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    source_size: Mapped[int | None] = mapped_column(BigInteger)
    source_mtime: Mapped[datetime | None]
    source_etag: Mapped[str | None] = mapped_column(String(200))
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="request")
    local_path: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    sha256: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    requested_at: Mapped[datetime | None]
    generated_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("state", VARIANT_STATES), name="state"),
        CheckConstraint(_in("origin", VARIANT_ORIGINS), name="origin"),
        CheckConstraint(_in("codec", VARIANT_CODECS), name="codec"),
        CheckConstraint("bitrate_kbps BETWEEN 32 AND 512", name="bitrate"),
        CheckConstraint("channels IN (1, 2)", name="channels"),
        Index("uq_audio_variants_profile", "audio_file_id", "profile_key", unique=True),
        Index("ix_audio_variants_state", "state", "requested_at"),
    )
