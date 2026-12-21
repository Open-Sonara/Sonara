"""Sonara Vault (Phase 40, spec §55): backup destinations and encryption keys, backup policies and their assignments,
Vault jobs, recovery points with their per-destination copies, the content objects stored in each destination's
repository, the latest protected version of every asset, verifications, restores and restore tests, protected
operations, rowgraph snapshots, revisions, the recycle bin, deletion records, alerts, usage and reports.

The database rows are an index of what the destinations hold: every destination carries a self-describing repository
(``sonara-vault`` v1: header, keys, point manifests, objects, deletion records) that the command-line recovery reads
without this database. A recovery point exists only once its manifest is written; ``sync_from_destination`` registers
points found on a destination but missing here.

Foreign keys into Vault's own history are ``SET NULL`` so records outlive what they describe; a destination can't be
removed while copies or objects reference it (``RESTRICT``), and a recovery point can't be removed while a later point
of its chain needs it (``parent_id``/``base_id`` ``RESTRICT``). Three pairs of tables refer to each other (jobs ↔
restores, jobs ↔ restore tests, operations ↔ recovery points): the job's and the operation's side is created after
both tables exist (``use_alter``). The vocabularies below are the source of truth for services; migration 0083 keeps
frozen copies. ``docs/DATABASE.md`` ("Vault") describes every table.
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
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, CreatedAt, Timestamps, UUIDPrimaryKey

# --- vocabularies (migration 0083 keeps frozen copies; services import these through services/vault/registry.py) ---

DESTINATION_KINDS = ("builtin", "location")
ENCRYPTION_SCHEMES = ("none", "age")
DESTINATION_ROLES = ("auto", "local_rollback", "independent")
DESTINATION_HEALTH = ("ok", "degraded", "unavailable", "unknown")
KEY_STATUSES = ("active", "retired")

POLICY_ORIGINS = ("user", "official", "template", "legacy")
BACKUP_TYPES = ("full", "incremental", "differential", "metadata", "media", "configuration")
COMPRESSIONS = ("auto", "none", "gzip")
POLICY_PRIORITIES = ("essential", "normal", "low")
PROTECTION_TARGETS = ("none", "3-2-1", "3-2-1-1-0")  # migration 0084
ASSIGNMENT_TARGETS = ("global", "library", "collection", "operation")

JOB_KINDS = ("backup", "verify", "restore", "restore_test", "retention", "gc", "protect", "purge", "trash", "reindex",
             "sync", "rotate_key", "report", "rollback")  # fmt: skip
JOB_STATUSES = ("queued", "running", "waiting", "paused", "completed", "failed", "cancelled")
JOB_ACTIVE = ("queued", "running", "waiting", "paused")
JOB_ORIGINS = ("manual", "schedule", "flow", "operation", "cli", "system")

POINT_KINDS = ("full", "incremental", "differential", "metadata", "media", "configuration", "operation", "upgrade",
               "legacy")  # fmt: skip
POINT_STATUSES = ("creating", "complete", "partial", "failed", "expired", "deleted")
VERIFICATION_STATES = ("none", "uploaded", "integrity_verified", "sample_restore_passed", "full_restore_tested",
                       "failed")  # fmt: skip
COPY_STATES = ("uploading", "stored", "verified", "failed", "missing", "deleted")
OBJECT_KINDS = ("audio", "video", "artwork", "file", "database", "manifest", "catalog", "config", "snapshot", "key",
                "deletion")  # fmt: skip
OBJECT_STATES = ("present", "missing", "damaged", "deleted")
ASSET_TYPES = ("audio", "video", "artwork", "file")

VERIFICATION_LEVELS = ("manifest", "existence", "size", "checksum", "decrypt", "database", "chain", "sample_restore",
                       "full_restore")  # fmt: skip
VERIFICATION_RESULTS = ("running", "passed", "failed", "error")

RESTORE_KINDS = ("selective", "instance")
RESTORE_STATES = ("preview", "ready", "running", "completed", "partial", "failed", "cancelled", "expired")
RESTORE_SOURCES = ("point", "revision", "recycle_bin")
CONFLICT_POLICIES = ("missing_only", "merge", "keep_current", "use_backup", "copy", "ask")
RESTORE_TEST_SCOPES = ("metadata", "sample_media", "full")
RESTORE_TEST_STATUSES = ("queued", "running", "passed", "failed", "not_available", "cancelled")

OPERATION_KINDS = ("library_root.remove", "tracks.purge", "audio_file.purge", "duplicates.merge", "inbox.rollback",
                   "inbox.delete_file", "compilations.remove_original", "quality.replace", "storage.delete_source",
                   "library.rewrite_tags", "library.organize", "metadata.merge", "metadata.bulk_edit",
                   "playlist.replace", "migration.import", "user.delete", "flow.replace", "settings.change",
                   "db.upgrade", "collections.cleanup", "privacy.delete", "flow.checkpoint")  # fmt: skip
OPERATION_STATUSES = ("protecting", "protected", "blocked", "overridden", "running", "completed", "failed",
                      "rolled_back")  # fmt: skip
REQUIREMENTS = ("required", "best_effort", "off")
OPERATION_ORIGINS = ("request", "task", "flow", "migration", "cli", "system")

SNAPSHOT_OWNERS = ("operation", "recycle_bin", "revision", "restore_safety")
REVISION_ENTITIES = ("playlist", "smart_playlist", "playlist_folder", "flow_workflow", "settings",
                     "collection_profile", "quality_profile", "storage_rule", "module_config", "theme", "collection",
                     "visualizer_preset", "visualizer_collection")  # fmt: skip
REVISION_SOURCES = ("user", "system", "flow", "migration", "restore", "import")
BIN_ENTITIES = ("track", "album", "artist", "audio_file", "playlist", "playlist_folder", "collection",
                "collection_profile", "quality_profile", "flow_workflow", "tag", "genre", "followed_artist",
                "source_subscription", "blend", "insights_dashboard", "insights_report", "visualizer_preset",
                "visualizer_collection")  # fmt: skip
BIN_STATES = ("trashed", "restored", "purged", "expired")
DELETION_KINDS = ("user", "listening_history", "watch_data", "entity_purge", "track_purge", "file_purge",
                  "timemachine_data", "blend_membership", "blend_data", "insights_data",
                  "listening_selection")  # fmt: skip

ALERT_KINDS = ("backup_failed", "backup_overdue", "verification_failed", "verification_overdue", "restore_test_failed",
               "restore_test_overdue", "rpo_violated", "rto_violated", "destination_unavailable", "quota_reached",
               "chain_invalid", "key_not_exported", "unprotected_assets", "point_expiring", "protection_blocked")  # fmt: skip
ALERT_SEVERITIES = ("info", "warning", "critical")
REPORT_KINDS = ("backup_summary", "protection", "restore_test", "usage")
REPORT_ORIGINS = ("manual", "schedule", "flow", "system")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _null_or_in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IS NULL OR {_in(column, values)}"


def _uuid_fk(target: str, ondelete: str, *, use_alter: bool = False) -> Any:
    return mapped_column(ForeignKey(target, ondelete=ondelete, use_alter=use_alter))


def _jsonb(default: str = "'{}'::jsonb") -> Any:
    return mapped_column(JSONB, nullable=False, server_default=text(default))


def _false() -> Any:
    return mapped_column(Boolean, nullable=False, server_default=text("false"))


def _zero() -> Any:
    return mapped_column(BigInteger, nullable=False, server_default="0")


# --- destinations and keys ----------------------------------------------------------------------------------------


class VaultKey(UUIDPrimaryKey, Base):
    """An encryption key of this installation (age X25519). ``identity_encrypted`` is the ``AGE-SECRET-KEY-1…``
    string encrypted with the instance secret (Fernet); only workers and the command line decrypt it. A key has an
    independent recovery path when an offline recipient was added, a recovery passphrase was set (the key file is
    stored on destinations as ``keys/<key_id>.pass.age``; the passphrase is never stored) or the recovery kit was
    downloaded. Retired keys stay so older objects remain readable."""

    __tablename__ = "vault_keys"

    key_id: Mapped[str] = mapped_column(String(16), unique=True, nullable=False)  # vk_<10 hex>, public
    label: Mapped[str] = mapped_column(String(100), nullable=False)
    recipient: Mapped[str] = mapped_column(Text, nullable=False)  # age1…
    identity_encrypted: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active")
    offline_recipients: Mapped[list[dict[str, Any]]] = _jsonb("'[]'::jsonb")  # [{label, recipient, added_at}]
    kit_exported_at: Mapped[datetime | None]
    passphrase_set_at: Mapped[datetime | None]
    # the key file (identity, no naming key) wrapped with the recovery passphrase (age scrypt): copied as
    # keys/<key_id>.pass.age to destinations that start using the key later. The passphrase itself is never stored.
    passphrase_wrapped: Mapped[bytes | None] = mapped_column(LargeBinary)
    created_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    retired_at: Mapped[datetime | None]

    __table_args__ = (CheckConstraint(_in("status", KEY_STATUSES), name="status"),)


class VaultDestination(UUIDPrimaryKey, Timestamps, Base):
    """Where recovery points are stored: the built-in local repository (``<SONARA_BACKUP_DIR>/vault/repo/``, one row)
    or a repository under ``<prefix>`` on a Storage location. ``naming_key_encrypted`` is the Fernet-encrypted 32-byte
    HMAC key that names objects in an encrypted repository. ``capabilities`` are detected (versioning, object lock,
    lifecycle, checksums); ``role_declared`` and ``failure_domain`` are what the admin says about it."""

    __tablename__ = "vault_destinations"

    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    storage_location_id: Mapped[uuid.UUID | None] = _uuid_fk("storage_locations.id", "RESTRICT")
    prefix: Mapped[str] = mapped_column(Text, nullable=False, server_default="sonara-vault")
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    repository_id: Mapped[uuid.UUID] = mapped_column(nullable=False, default=uuid.uuid4)
    encryption: Mapped[str] = mapped_column(String(8), nullable=False, server_default="none")
    key_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_keys.id", "SET NULL")
    naming_key_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    role_declared: Mapped[str] = mapped_column(String(16), nullable=False, server_default="auto")
    failure_domain: Mapped[dict[str, Any]] = _jsonb()
    capabilities: Mapped[dict[str, Any]] = _jsonb()
    immutable_days: Mapped[int | None] = mapped_column(Integer)
    quota_bytes: Mapped[int | None] = mapped_column(BigInteger)
    health: Mapped[str] = mapped_column(String(16), nullable=False, server_default="unknown")
    last_check_at: Mapped[datetime | None]
    last_error: Mapped[str | None] = mapped_column(Text)
    stored_bytes: Mapped[int] = _zero()
    object_count: Mapped[int] = _zero()
    created_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")

    __table_args__ = (
        CheckConstraint(_in("kind", DESTINATION_KINDS), name="kind"),
        CheckConstraint(_in("encryption", ENCRYPTION_SCHEMES), name="encryption"),
        CheckConstraint(_in("role_declared", DESTINATION_ROLES), name="role_declared"),
        CheckConstraint(_in("health", DESTINATION_HEALTH), name="health"),
        CheckConstraint(
            "(kind = 'builtin' AND storage_location_id IS NULL) OR (kind = 'location' AND storage_location_id IS NOT "
            "NULL)",
            name="location",
        ),
        CheckConstraint("encryption = 'none' OR naming_key_encrypted IS NOT NULL", name="naming_key"),
        Index(
            "uq_vault_destinations_builtin", "kind", unique=True, postgresql_where=text("kind = 'builtin'")
        ),
        Index("ix_vault_destinations_location", "storage_location_id"),
    )


# --- policies -------------------------------------------------------------------------------------------------------


class VaultPolicy(UUIDPrimaryKey, Timestamps, Base):
    """A backup policy: what (``categories``, ``library_root_ids``), where (``destination_ids``), when
    (``schedule``), how long (``retention``) and the checks (``verification``, ``restore_test``), limits and
    objectives. ``state`` is the run bookkeeping (last run, success, failure, point, missed, skipped, next run)."""

    __tablename__ = "vault_policies"

    name: Mapped[str] = mapped_column(String(100), unique=True, nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    profile_key: Mapped[str | None] = mapped_column(String(64))
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="user")
    needs_review: Mapped[bool] = _false()
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    backup_type: Mapped[str] = mapped_column(String(16), nullable=False, server_default="full")
    categories: Mapped[list[str]] = mapped_column(
        ARRAY(String(24)), nullable=False, server_default=text("'{}'::varchar[]")
    )
    library_root_ids: Mapped[list[uuid.UUID] | None] = mapped_column(
        ARRAY(UUID(as_uuid=True))
    )  # null: every root
    destination_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, server_default=text("'{}'::uuid[]")
    )
    schedule: Mapped[dict[str, Any]] = _jsonb()
    full_every: Mapped[dict[str, Any]] = _jsonb()
    encryption_required: Mapped[bool] = _false()
    compression: Mapped[str] = mapped_column(String(8), nullable=False, server_default="auto")
    retention: Mapped[dict[str, Any]] = _jsonb()
    verification: Mapped[dict[str, Any]] = _jsonb()
    restore_test: Mapped[dict[str, Any]] = _jsonb()
    limits: Mapped[dict[str, Any]] = _jsonb()
    priority: Mapped[str] = mapped_column(String(16), nullable=False, server_default="normal")
    failure: Mapped[dict[str, Any]] = _jsonb()
    notify: Mapped[dict[str, Any]] = _jsonb()
    rpo_minutes: Mapped[int | None] = mapped_column(Integer)
    rto_minutes: Mapped[int | None] = mapped_column(Integer)
    # migration 0084: the protection the destinations are assessed against (3-2-1, 3-2-1-1-0 or none)
    protection_target: Mapped[str] = mapped_column(String(16), nullable=False, server_default="none")
    state: Mapped[dict[str, Any]] = _jsonb()
    created_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")

    __table_args__ = (
        CheckConstraint(_in("origin", POLICY_ORIGINS), name="origin"),
        CheckConstraint(_in("backup_type", BACKUP_TYPES), name="backup_type"),
        CheckConstraint(_in("compression", COMPRESSIONS), name="compression"),
        CheckConstraint(_in("priority", POLICY_PRIORITIES), name="priority"),
        CheckConstraint(_in("protection_target", PROTECTION_TARGETS), name="protection_target"),
    )


class VaultPolicyAssignment(UUIDPrimaryKey, CreatedAt, Base):
    """Where a policy applies: everything (``global``), a library root, a collection, or an operation kind (then
    ``required`` makes protection mandatory for that operation)."""

    __tablename__ = "vault_policy_assignments"

    policy_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vault_policies.id", ondelete="CASCADE"), nullable=False
    )
    target_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    target_id: Mapped[str | None] = mapped_column(String(200))
    required: Mapped[bool] = _false()

    __table_args__ = (
        CheckConstraint(_in("target_kind", ASSIGNMENT_TARGETS), name="target_kind"),
        UniqueConstraint(
            "policy_id",
            "target_kind",
            "target_id",
            name="uq_vault_policy_assignments_target",
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_vault_policy_assignments_target", "target_kind", "target_id"),
    )


# --- operations (created before recovery points: they reference each other) ------------------------------------


class VaultOperation(UUIDPrimaryKey, Base):
    """A protected operation (§55.20): what was about to change, the requirement in force, how it was protected
    (``point_id``, ``snapshot_ids``, ``protected_objects`` = asset key → ``vault_objects`` id) and how it ended."""

    __tablename__ = "vault_operations"

    kind: Mapped[str] = mapped_column(String(48), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="protecting")
    requirement: Mapped[str] = mapped_column(String(16), nullable=False)
    actor_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    origin: Mapped[str] = mapped_column(String(16), nullable=False)
    summary: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    affected: Mapped[dict[str, Any]] = _jsonb()
    point_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_recovery_points.id", "SET NULL", use_alter=True)
    snapshot_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, server_default=text("'{}'::uuid[]")
    )
    protected_objects: Mapped[dict[str, Any]] = _jsonb()  # asset key → vault_objects id (text)
    override: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    finished_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("kind", OPERATION_KINDS), name="kind"),
        CheckConstraint(_in("status", OPERATION_STATUSES), name="status"),
        CheckConstraint(_in("requirement", REQUIREMENTS), name="requirement"),
        CheckConstraint(_in("origin", OPERATION_ORIGINS), name="origin"),
        Index("ix_vault_operations_created", "created_at"),
        Index("ix_vault_operations_kind", "kind", "created_at"),
    )

    @property
    def objects(self) -> dict[str, uuid.UUID]:
        """The media this operation protected: asset key (``audio:<id>``, ``video:<id>``, ``artwork:<id>``,
        ``file:<data-dir path>``) → ``vault_objects`` id."""
        return {key: uuid.UUID(str(value)) for key, value in (self.protected_objects or {}).items()}


# --- recovery points, copies, objects ---------------------------------------------------------------------------


class VaultRecoveryPoint(UUIDPrimaryKey, Base):
    """A recovery point: one consistent capture written to one or more destinations (``vault_point_copies``). Its
    id is the manifest name (``points/<id>.json``). ``status`` is ``complete`` only when every listed part is stored
    on every destination; ``verification`` is the strongest level that passed."""

    __tablename__ = "vault_recovery_points"

    policy_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_policies.id", "SET NULL")
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    parent_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_recovery_points.id", "RESTRICT")
    base_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_recovery_points.id", "RESTRICT")
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="creating")
    categories: Mapped[list[str]] = mapped_column(
        ARRAY(String(24)), nullable=False, server_default=text("'{}'::varchar[]")
    )
    coverage: Mapped[dict[str, Any]] = _jsonb()
    instance_complete: Mapped[bool] = _false()
    boundary: Mapped[dict[str, Any]] = _jsonb()
    counts: Mapped[dict[str, Any]] = _jsonb()
    pinned: Mapped[bool] = _false()
    protected_until: Mapped[datetime | None]
    operation_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_operations.id", "SET NULL")
    verification: Mapped[str] = mapped_column(String(24), nullable=False, server_default="none")
    verified_at: Mapped[datetime | None]
    restore_tested_at: Mapped[datetime | None]
    legacy_backup_id: Mapped[uuid.UUID | None] = _uuid_fk("backup_records.id", "SET NULL")
    note: Mapped[str | None] = mapped_column(Text)
    error: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    completed_at: Mapped[datetime | None]
    expires_at: Mapped[datetime | None]
    # migration 0084: the deleted policy's id, name, retention and time zone (null while the policy exists)
    retention_snapshot: Mapped[dict[str, Any] | None] = mapped_column(JSONB)

    __table_args__ = (
        CheckConstraint(_in("kind", POINT_KINDS), name="kind"),
        CheckConstraint(_in("status", POINT_STATUSES), name="status"),
        CheckConstraint(_in("verification", VERIFICATION_STATES), name="verification"),
        Index("ix_vault_recovery_points_policy", "policy_id", "created_at"),
        Index("ix_vault_recovery_points_status", "status", "created_at"),
        Index("ix_vault_recovery_points_created", "created_at"),
        Index("ix_vault_recovery_points_parent", "parent_id"),
        Index("ix_vault_recovery_points_base", "base_id"),
        Index(
            "uq_vault_recovery_points_legacy",
            "legacy_backup_id",
            unique=True,
            postgresql_where=text("legacy_backup_id IS NOT NULL"),
        ),
    )


class VaultPointCopy(UUIDPrimaryKey, CreatedAt, Base):
    """A recovery point's copy on one destination: its manifest, what it added and how far it was verified."""

    __tablename__ = "vault_point_copies"

    point_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vault_recovery_points.id", ondelete="CASCADE"), nullable=False
    )
    destination_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vault_destinations.id", ondelete="RESTRICT"), nullable=False
    )
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="uploading")
    manifest_name: Mapped[str | None] = mapped_column(Text)
    manifest_sha256: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    bytes_new: Mapped[int] = _zero()
    objects_new: Mapped[int] = _zero()
    verified_at: Mapped[datetime | None]
    verify_level: Mapped[str | None] = mapped_column(String(16))
    retain_until: Mapped[datetime | None]
    error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint(_in("state", COPY_STATES), name="state"),
        CheckConstraint(_null_or_in("verify_level", VERIFICATION_LEVELS), name="verify_level"),
        UniqueConstraint("point_id", "destination_id", name="uq_vault_point_copies_point_destination"),
        Index("ix_vault_point_copies_destination", "destination_id", "state"),
    )


class VaultObject(UUIDPrimaryKey, Base):
    """A content object in a destination's repository (``objects/<2 hex>/<64 hex>``, manifests and key files are
    objects too). The plaintext SHA-256 identifies the content; in an encrypted repository the name is an HMAC of it
    so the provider can't test for known content. Objects are written once under exact names and never renamed."""

    __tablename__ = "vault_objects"

    destination_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vault_destinations.id", ondelete="RESTRICT"), nullable=False
    )
    name: Mapped[str] = mapped_column(Text, nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    plaintext_sha256: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    plaintext_size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    stored_sha256: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    stored_size: Mapped[int | None] = mapped_column(BigInteger)
    key_id: Mapped[str | None] = mapped_column(String(16))  # vault_keys.key_id; null when unencrypted
    version_id: Mapped[str | None] = mapped_column(Text)
    retain_until: Mapped[datetime | None]
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="present")
    verified_at: Mapped[datetime | None]
    verify_ok: Mapped[bool | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    last_seen_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("kind", OBJECT_KINDS), name="kind"),
        CheckConstraint(_in("state", OBJECT_STATES), name="state"),
        UniqueConstraint("destination_id", "name", name="uq_vault_objects_name"),
        Index("ix_vault_objects_plaintext", "destination_id", "plaintext_sha256"),
        Index("ix_vault_objects_verified", "destination_id", "verified_at"),
    )


class VaultProtectedAsset(UUIDPrimaryKey, Base):
    """The latest protected version of an asset on a destination (history lives in the point manifests). ``file``
    assets have no id and use ``path_key`` (a stable data-dir-relative path)."""

    __tablename__ = "vault_protected_assets"

    asset_type: Mapped[str] = mapped_column(String(16), nullable=False)
    asset_id: Mapped[uuid.UUID | None]
    path_key: Mapped[str | None] = mapped_column(Text)
    destination_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vault_destinations.id", ondelete="CASCADE"), nullable=False
    )
    object_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vault_objects.id", ondelete="CASCADE"), nullable=False
    )
    plaintext_sha256: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    size: Mapped[int] = mapped_column(BigInteger, nullable=False)
    point_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_recovery_points.id", "SET NULL")
    backed_up_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        CheckConstraint(_in("asset_type", ASSET_TYPES), name="asset_type"),
        CheckConstraint(
            "(asset_type = 'file') = (asset_id IS NULL AND path_key IS NOT NULL)", name="identity"
        ),
        UniqueConstraint(
            "asset_type",
            "asset_id",
            "path_key",
            "destination_id",
            name="uq_vault_protected_assets_asset",
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_vault_protected_assets_object", "object_id"),
        Index("ix_vault_protected_assets_sha", "plaintext_sha256"),
    )


# --- jobs ---------------------------------------------------------------------------------------------------------


class VaultJob(UUIDPrimaryKey, Base):
    """A durable Vault job. Celery (task ``vault.job``, queue ``vault``) carries its id; this row is the source of
    truth. ``job_key`` deduplicates active jobs; ``progress`` holds counts, bytes and the resume cursor; ``waiting_for``
    and ``next_attempt_at`` park a job until a destination, budget or window allows it again."""

    __tablename__ = "vault_jobs"

    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    job_key: Mapped[str | None] = mapped_column(String(200))
    policy_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_policies.id", "SET NULL")
    point_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_recovery_points.id", "SET NULL")
    destination_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_destinations.id", "SET NULL")
    restore_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_restores.id", "SET NULL", use_alter=True)
    test_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_restore_tests.id", "SET NULL", use_alter=True)
    operation_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_operations.id", "SET NULL")
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="manual")
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    step: Mapped[str | None] = mapped_column(String(32))
    progress: Mapped[dict[str, Any]] = _jsonb()
    params: Mapped[dict[str, Any]] = _jsonb()
    result: Mapped[dict[str, Any]] = _jsonb()
    waiting_for: Mapped[str | None] = mapped_column(String(32))
    next_attempt_at: Mapped[datetime | None]
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    error: Mapped[str | None] = mapped_column(Text)
    worker_id: Mapped[str | None] = mapped_column(String(128))
    heartbeat_at: Mapped[datetime | None]
    cancel_requested: Mapped[bool] = _false()
    pause_requested: Mapped[bool] = _false()
    created_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("kind", JOB_KINDS), name="kind"),
        CheckConstraint(_in("status", JOB_STATUSES), name="status"),
        CheckConstraint(_in("origin", JOB_ORIGINS), name="origin"),
        Index(
            "uq_vault_jobs_active_key",
            "job_key",
            unique=True,
            postgresql_where=text(
                "job_key IS NOT NULL AND status IN ('queued', 'running', 'waiting', 'paused')"
            ),
        ),
        Index("ix_vault_jobs_status", "status", "next_attempt_at"),
        Index("ix_vault_jobs_policy", "policy_id", "created_at"),
        Index("ix_vault_jobs_created", "created_at"),
        Index("ix_vault_jobs_point", "point_id"),
    )


# --- verification, restores, restore tests ----------------------------------------------------------------------


class VaultVerification(UUIDPrimaryKey, Base):
    """One verification run of a point on a destination at a level (§55.17); ``details`` is a bounded failure list."""

    __tablename__ = "vault_verifications"

    point_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vault_recovery_points.id", ondelete="CASCADE"), nullable=False
    )
    destination_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_destinations.id", "SET NULL")
    level: Mapped[str] = mapped_column(String(16), nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="running")
    checked: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    failed: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    details: Mapped[dict[str, Any]] = _jsonb()
    job_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_jobs.id", "SET NULL")
    started_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    finished_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("level", VERIFICATION_LEVELS), name="level"),
        CheckConstraint(_in("status", VERIFICATION_RESULTS), name="status"),
        Index("ix_vault_verifications_point", "point_id", "started_at"),
        Index("ix_vault_verifications_job", "job_id"),
    )


class VaultRestore(UUIDPrimaryKey, Base):
    """A restore request: a ``preview`` (expires after an hour) that becomes ``ready`` with the person's decisions
    and runs as a job. Instance restores are recorded here by the command line."""

    __tablename__ = "vault_restores"

    kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="selective")
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="preview")
    point_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_recovery_points.id", "SET NULL")
    source: Mapped[str] = mapped_column(String(16), nullable=False, server_default="point")
    selection: Mapped[dict[str, Any]] = _jsonb()
    conflict_policy: Mapped[str] = mapped_column(String(16), nullable=False, server_default="missing_only")
    decisions: Mapped[dict[str, Any]] = _jsonb()
    target: Mapped[dict[str, Any]] = _jsonb()
    preview: Mapped[dict[str, Any]] = _jsonb()
    results: Mapped[dict[str, Any]] = _jsonb()
    estimate: Mapped[dict[str, Any]] = _jsonb()
    requested_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    job_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_jobs.id", "SET NULL")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    expires_at: Mapped[datetime | None]
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    duration_s: Mapped[float | None] = mapped_column(Float)

    __table_args__ = (
        CheckConstraint(_in("kind", RESTORE_KINDS), name="kind"),
        CheckConstraint(_in("state", RESTORE_STATES), name="state"),
        CheckConstraint(_in("source", RESTORE_SOURCES), name="source"),
        CheckConstraint(_in("conflict_policy", CONFLICT_POLICIES), name="conflict_policy"),
        Index("ix_vault_restores_created", "created_at"),
        Index("ix_vault_restores_point", "point_id"),
        Index("ix_vault_restores_requested_by", "requested_by_id", "created_at"),
    )


class VaultRestoreTest(UUIDPrimaryKey, Base):
    """A restore test: the point restored into a temporary database (``database_name``) and sample media into a
    drill directory, then checked. ``duration_s`` is measured."""

    __tablename__ = "vault_restore_tests"

    point_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_recovery_points.id", "SET NULL")
    policy_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_policies.id", "SET NULL")
    scope: Mapped[str] = mapped_column(String(16), nullable=False, server_default="metadata")
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    database_name: Mapped[str | None] = mapped_column(String(63))
    checks: Mapped[dict[str, Any]] = _jsonb()
    media_sampled: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    media_ok: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    duration_s: Mapped[float | None] = mapped_column(Float)
    report: Mapped[dict[str, Any]] = _jsonb()
    job_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_jobs.id", "SET NULL")
    requested_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    finished_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("scope", RESTORE_TEST_SCOPES), name="scope"),
        CheckConstraint(_in("status", RESTORE_TEST_STATUSES), name="status"),
        Index("ix_vault_restore_tests_policy", "policy_id", "created_at"),
        Index("ix_vault_restore_tests_point", "point_id"),
    )


# --- snapshots, revisions, recycle bin, deletion records --------------------------------------------------------


class VaultSnapshot(UUIDPrimaryKey, CreatedAt, Base):
    """A rowgraph snapshot of database rows (gzip JSON, ``services/vault/rowgraph.py``) owned by an operation, a
    recycle bin entry, a revision or a restore's safety copy (``owner_id`` has no foreign key)."""

    __tablename__ = "vault_snapshots"

    owner_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    owner_id: Mapped[uuid.UUID | None]
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[str] = mapped_column(Text, nullable=False)
    format: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="1")
    rows: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    size: Mapped[int] = _zero()
    sha256: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    alembic_revision: Mapped[str | None] = mapped_column(String(32))

    __table_args__ = (
        CheckConstraint(_in("owner_kind", SNAPSHOT_OWNERS), name="owner_kind"),
        Index("ix_vault_snapshots_owner", "owner_kind", "owner_id"),
        Index("ix_vault_snapshots_entity", "entity_type", "entity_id"),
    )


class VaultRevision(UUIDPrimaryKey, CreatedAt, Base):
    """A numbered revision of a configuration-like entity: its full state (secrets removed) captured before a
    change. Restoring applies the state through the owning service."""

    __tablename__ = "vault_revisions"

    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(200), nullable=False)
    owner_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    state: Mapped[dict[str, Any]] = _jsonb()
    summary: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(String(16), nullable=False, server_default="user")
    actor_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    operation_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_operations.id", "SET NULL")
    significant: Mapped[bool] = _false()

    __table_args__ = (
        CheckConstraint(_in("entity_type", REVISION_ENTITIES), name="entity_type"),
        CheckConstraint(_in("source", REVISION_SOURCES), name="source"),
        UniqueConstraint("entity_type", "entity_id", "number", name="uq_vault_revisions_number"),
        Index("ix_vault_revisions_owner", "owner_id", "created_at"),
        Index("ix_vault_revisions_created", "created_at"),
    )


class VaultRecycleBin(UUIDPrimaryKey, CreatedAt, Base):
    """A recycle bin entry: a soft-deleted track (album and artist entries group their tracks with ``group_id``)
    or a rowgraph snapshot of a deleted entity, with its original relationships and any held files."""

    __tablename__ = "vault_recycle_bin"

    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(200), nullable=False)
    label: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    owner_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    deleted_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    reason: Mapped[str | None] = mapped_column(Text)
    operation_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_operations.id", "SET NULL")
    snapshot_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_snapshots.id", "SET NULL")
    relationships: Mapped[dict[str, Any]] = _jsonb()
    media: Mapped[list[dict[str, Any]]] = _jsonb("'[]'::jsonb")
    group_id: Mapped[uuid.UUID | None]
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="trashed")
    restorable: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    blocker: Mapped[str | None] = mapped_column(Text)
    expires_at: Mapped[datetime | None]
    restored_at: Mapped[datetime | None]
    purged_at: Mapped[datetime | None]
    # migration 0085: when the owner (or vault.manage, for library items) was told it leaves the bin soon
    expiry_notified_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("entity_type", BIN_ENTITIES), name="entity_type"),
        CheckConstraint(_in("state", BIN_STATES), name="state"),
        Index("ix_vault_recycle_bin_state", "state", "expires_at"),
        Index("ix_vault_recycle_bin_owner", "owner_id", "created_at"),
        Index("ix_vault_recycle_bin_entity", "entity_type", "entity_id"),
        Index("ix_vault_recycle_bin_group", "group_id"),
    )


class VaultDeletionRecord(UUIDPrimaryKey, CreatedAt, Base):
    """A record that something was deleted on purpose (an account, listening history, Watch data, a purge). Every
    restore re-applies records newer than its point. Mirrored to the config dir and to every destination."""

    __tablename__ = "vault_deletion_records"

    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    subject: Mapped[dict[str, Any]] = _jsonb()
    actor_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    reason: Mapped[str | None] = mapped_column(Text)
    mirrored_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("kind", DELETION_KINDS), name="kind"),
        Index("ix_vault_deletion_records_created", "created_at"),
        Index("ix_vault_deletion_records_kind", "kind", "created_at"),  # migration 0085
    )


# --- health, usage, reports ---------------------------------------------------------------------------------------


class VaultAlert(UUIDPrimaryKey, Base):
    """A protection health alert. One open alert per (kind, subject); ``last_seen_at`` moves while it persists."""

    __tablename__ = "vault_alerts"

    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    subject_type: Mapped[str] = mapped_column(String(32), nullable=False, server_default="")
    subject_id: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    message: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[dict[str, Any]] = _jsonb()
    opened_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    resolved_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("kind", ALERT_KINDS), name="kind"),
        CheckConstraint(_in("severity", ALERT_SEVERITIES), name="severity"),
        Index(
            "uq_vault_alerts_open",
            "kind",
            "subject_type",
            "subject_id",
            unique=True,
            postgresql_where=text("resolved_at IS NULL"),
        ),
        Index("ix_vault_alerts_opened", "opened_at"),
    )


class VaultUsageRecord(UUIDPrimaryKey, Base):
    """Monthly transfer and storage usage per policy and destination (``policy_id`` null: not attributable to a
    policy, such as restores; it has no foreign key so the history survives the policy). Costs are estimates."""

    __tablename__ = "vault_usage_records"

    month: Mapped[date] = mapped_column(Date, nullable=False)
    policy_id: Mapped[uuid.UUID | None]
    destination_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("vault_destinations.id", ondelete="CASCADE"), nullable=False
    )
    bytes_uploaded: Mapped[int] = _zero()
    bytes_downloaded: Mapped[int] = _zero()
    requests: Mapped[int] = _zero()
    stored_bytes: Mapped[int] = _zero()
    estimated_cost: Mapped[Decimal | None] = mapped_column(Numeric(14, 4))
    currency: Mapped[str | None] = mapped_column(String(3))
    notified: Mapped[dict[str, Any]] = _jsonb()  # migration 0084: thresholds already announced this month
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        UniqueConstraint(
            "month",
            "policy_id",
            "destination_id",
            name="uq_vault_usage_records_scope",
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_vault_usage_records_destination", "destination_id", "month"),
    )


class VaultReport(UUIDPrimaryKey, CreatedAt, Base):
    """A generated report (backup summary, protection, restore tests, usage) for a period."""

    __tablename__ = "vault_reports"

    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    period_start: Mapped[datetime]
    period_end: Mapped[datetime]
    data: Mapped[dict[str, Any]] = _jsonb()
    created_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="manual")

    __table_args__ = (
        CheckConstraint(_in("kind", REPORT_KINDS), name="kind"),
        CheckConstraint(_in("origin", REPORT_ORIGINS), name="origin"),
        Index("ix_vault_reports_created", "kind", "created_at"),
    )


# --- selective restore staging (Phase 40, restore builder; migration 0087) ------------------------------------------

STAGING_STATES = ("creating", "ready", "failed", "dropped")


class VaultStagingDatabase(UUIDPrimaryKey, Base):
    """A recovery point's database restored into a temporary staging database (``sonara_vault_stage_<8 hex>``) for
    selective restores: previews and restore jobs read entities there. Reused while it is fresh (an hour after its
    last use), then dropped by ``vault.maintenance`` and by the startup sweep; nothing else ever connects to it. One
    live (``creating``/``ready``) staging database per point."""

    __tablename__ = "vault_staging_databases"

    point_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_recovery_points.id", "SET NULL")
    database_name: Mapped[str] = mapped_column(String(63), unique=True, nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="creating")
    alembic_revision: Mapped[str | None] = mapped_column(String(32))
    error: Mapped[str | None] = mapped_column(Text)
    job_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_jobs.id", "SET NULL")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    ready_at: Mapped[datetime | None]
    last_used_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    expires_at: Mapped[datetime | None]
    dropped_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("state", STAGING_STATES), name="state"),
        Index(
            "uq_vault_staging_databases_point",
            "point_id",
            unique=True,
            postgresql_where=text("state IN ('creating', 'ready')"),
        ),
        Index("ix_vault_staging_databases_state", "state", "expires_at"),
    )
