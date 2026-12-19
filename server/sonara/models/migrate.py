"""Sonara Migration (Phase 38, spec §54): sources and their credentials, uploads, plans with their user and path
mappings, durable jobs with stages and checkpoints, persistent source mappings, the operation journal, review items,
deferred automation events, exports, listening event provenance and imported aggregate play statistics.

Migration is a layer over what exists: media is adopted through ``library_roots`` and the scanner and copied through
Sonara Storage jobs; recordings are ``tracks`` (or reference-only ``external_recordings``); playlists, favorites,
ratings, follows, listening events and statistics are the existing tables. The tables here hold only what nothing held
before: where data came from (sources, mappings, provenance), how a run went (jobs, stages, checkpoints, journal,
review items, reports) and what an operator configured (plans, user and path mappings).

Credentials live in ``migration_source_credentials`` alone, encrypted with ``core.crypto``; nothing else here holds a
secret. Source ids are scoped to their source (``source_id`` + ``source_user_id``): two installations never share a
mapping. ``migration_source_mappings.dest_id`` and ``migration_journal.target_id`` carry no foreign key on purpose:
they name rows of many tables, and the journal must outlive what it describes so rollback can tell "already gone"
from "still there". Foreign keys into ``tracks`` are ``SET NULL`` and the duplicate merge re-keys them
(``services/migrate/merges.py``). The vocabularies below are the source of truth for services; migration 0077 keeps
frozen copies.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    Numeric,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, CreatedAt, Timestamps, UUIDPrimaryKey

# --- vocabularies (migration 0077 keeps frozen copies; services import these) -----------------------------------

SOURCE_SCOPES = ("personal", "server")
SOURCE_STATES = ("active", "error", "disconnected")
CREDENTIAL_KINDS = ("api_key", "token", "password", "oauth_ref")
CREDENTIAL_REMOVAL = ("never", "completion", "timestamp")

UPLOAD_STATES = ("uploading", "ready", "expired", "deleted")
# what an upload looks like from its first bytes and name (services/migrate/uploads.py sniff)
UPLOAD_KINDS = ("zip", "tar", "gzip", "json", "jsonl", "csv", "tsv", "xml", "plist", "m3u", "pls", "xspf", "jspf",
                "nsp", "text", "unknown")  # fmt: skip

PLAN_MODES = ("simple", "advanced")
PLAN_STATES = ("draft", "ready", "archived")
# §54.9: zero-copy and read-only adoption (library roots), copy/move/cloud (Sonara Storage), metadata-only and
# reference-only (no media at all)
MEDIA_MODES = ("zero_copy", "read_only", "copy", "move", "metadata_only", "reference_only", "cloud")
PLAYLIST_CONFLICTS = ("separate", "merge", "append", "replace", "skip", "ask")
USER_MAPPING_ACTIONS = ("existing", "create", "historical", "exclude")
PATH_STYLES = ("posix", "windows", "unc", "s3")
UNICODE_FORMS = ("none", "nfc", "nfd")

JOB_KINDS = ("import", "sync", "rollback", "export_bundle")
JOB_STATES = ("queued", "running", "pausing", "paused", "waiting", "ready", "completed", "completed_with_errors",
              "failed", "cancelling", "cancelled", "rolling_back", "rolled_back")  # fmt: skip
# states a job is still alive in: job_key is unique among these (the index predicate below is literal text, MX1)
JOB_ACTIVE = ("queued", "running", "pausing", "paused", "waiting", "ready", "cancelling", "rolling_back")
JOB_FINISHED = ("completed", "completed_with_errors", "failed", "cancelled", "rolled_back")
JOB_WAITING_FOR = ("approval", "storage", "window", "budget", "quota", "source", "review", "resources")
JOB_STEPS = ("validate", "discover", "preview", "apply", "media", "verify", "finalize")

STAGES = ("fetch", "match", "apply", "media", "verify")
STAGE_STATES = ("pending", "running", "completed", "completed_with_errors", "failed", "skipped", "cancelled")

MAPPING_ENTITY_TYPES = ("track", "album", "artist", "playlist", "playlist_entry", "favorite", "rating", "follow",
                        "listen", "aggregate", "smart_playlist", "collection", "monitor", "quality_profile", "tag",
                        "user", "file")  # fmt: skip
MAPPING_STATES = ("exact", "verified", "high", "possible", "conflicting", "unmatched", "review", "skipped",
                  "rejected")  # fmt: skip
MAPPING_METHODS = (
    "path",
    "checksum",
    "mapping",
    "mbid",
    "isrc",
    "provider_id",
    "fingerprint",
    "metadata",
    "manual",
)
MAPPING_DECISIONS = ("confirmed", "rejected", "separate", "skip")

JOURNAL_OPS = ("created", "linked", "updated", "replaced", "deleted_by_move")
REVERT_STATES = ("reverted", "kept_modified", "kept_referenced", "review")

REVIEW_KINDS = ("unmatched_recording", "ambiguous_artist", "conflicting_edition", "incorrect_version",
                "metadata_conflict", "duplicate_candidate", "unsupported_smart_rule", "user_mapping_conflict",
                "unresolved_path", "unavailable_file", "ambiguous_listen", "unsupported_quality_rule",
                "unsupported_monitoring_rule", "over_limit", "playlist_conflict", "rollback_conflict")  # fmt: skip
REVIEW_STATES = ("open", "resolved", "deferred", "dismissed")
REVIEW_OPEN = ("open", "deferred")

EXPORT_SCOPES = ("personal", "server")
EXPORT_STATES = ("queued", "running", "ready", "failed", "expired", "deleted")

# listening_events additions (models/playback.py)
EVENT_ORIGINS = ("migration",)
TIME_PRECISIONS = ("second", "minute", "day")
DURATION_SOURCES = ("source", "unknown")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _null_or_in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IS NULL OR {_in(column, values)}"


def _uuid_fk(target: str, ondelete: str, *, nullable: bool = True) -> Any:
    return mapped_column(ForeignKey(target, ondelete=ondelete), nullable=nullable)


def _jsonb(default: str = "'{}'::jsonb") -> Any:
    return mapped_column(JSONB, nullable=False, server_default=text(default))


# --- sources, credentials, uploads ------------------------------------------------------------------------------


class MigrationSource(UUIDPrimaryKey, Timestamps, Base):
    """A place data comes from (§54.2, decisions §3): a server (Subsonic, Plex, Jellyfin, Lidarr, another Sonara), a
    personal account (ListenBrainz, Last.fm, Spotify, TIDAL), uploaded export files, a filesystem folder or an S3
    location, or a module adapter (``module:<module id>:<key>``). ``installation_id`` scopes every source id: the
    source's own server id when it has one, else a sha256 of the normalized base URL (files: the upload sha256).
    ``base_url`` never carries userinfo. ``settings`` is non-secret (TLS choice, selected libraries, options);
    ``capabilities`` is the last capability report (§54.7). Disconnecting keeps the row (``state='disconnected'``) and
    deletes the credential; it never contacts the source."""

    __tablename__ = "migration_sources"

    adapter: Mapped[str] = mapped_column(String(160), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    owner_id: Mapped[uuid.UUID] = _uuid_fk("users.id", "CASCADE", nullable=False)
    scope: Mapped[str] = mapped_column(String(8), nullable=False, server_default="personal")
    base_url: Mapped[str | None] = mapped_column(Text)
    account_ref: Mapped[str | None] = mapped_column(String(255))
    installation_id: Mapped[str | None] = mapped_column(String(128))
    detected_version: Mapped[str | None] = mapped_column(String(100))
    provider_account_id: Mapped[uuid.UUID | None] = _uuid_fk("provider_accounts.id", "SET NULL")
    storage_location_id: Mapped[uuid.UUID | None] = _uuid_fk("storage_locations.id", "SET NULL")
    library_root_id: Mapped[uuid.UUID | None] = _uuid_fk("library_roots.id", "SET NULL")
    upload_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, server_default=text("'{}'::uuid[]")
    )
    settings: Mapped[dict[str, Any]] = _jsonb()
    capabilities: Mapped[dict[str, Any]] = _jsonb()
    capabilities_checked_at: Mapped[datetime | None]
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="active")
    last_error: Mapped[str | None] = mapped_column(Text)
    last_tested_at: Mapped[datetime | None]
    disconnected_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("scope", SOURCE_SCOPES), name="scope"),
        CheckConstraint(_in("state", SOURCE_STATES), name="state"),
        Index("ix_migration_sources_owner", "owner_id", "state"),
        Index("ix_migration_sources_installation", "adapter", "installation_id"),
    )


class MigrationSourceCredential(UUIDPrimaryKey, Timestamps, Base):
    """A source's credential, apart from every other migration row (the ``storage_credentials`` pattern). ``secret``
    and ``extra`` are Fernet tokens (``core.crypto``); ``extra`` holds an encrypted JSON object of further secret
    fields (a Subsonic username with a password, module adapter fields declared secret). ``oauth_ref`` holds no secret:
    the source's ``provider_account_id`` is the connection. ``ca_pem`` is a public CA certificate for a self-signed
    server. Never returned, logged, exported or put in reports and templates; ``key_hint`` (last four characters) is
    all the API shows. ``remove_after``: ``completion`` deletes it when the job that used it ends, ``timestamp`` at
    ``expires_at`` (``migrate.cleanup``)."""

    __tablename__ = "migration_source_credentials"

    source_id: Mapped[uuid.UUID] = _uuid_fk("migration_sources.id", "CASCADE", nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    secret_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    extra_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    ca_pem: Mapped[str | None] = mapped_column(Text)
    key_hint: Mapped[str | None] = mapped_column(String(16))
    remove_after: Mapped[str] = mapped_column(String(16), nullable=False, server_default="never")
    expires_at: Mapped[datetime | None]
    last_used_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("kind", CREDENTIAL_KINDS), name="kind"),
        CheckConstraint(_in("remove_after", CREDENTIAL_REMOVAL), name="remove_after"),
        CheckConstraint("(remove_after = 'timestamp') = (expires_at IS NOT NULL)", name="expiry"),
        Index("uq_migration_source_credentials_source", "source_id", unique=True),
    )


class MigrationUpload(UUIDPrimaryKey, CreatedAt, Base):
    """An uploaded export file (decisions §3), streamed to ``<data>/migration/uploads/<id>`` (``stored_path`` is
    relative to the data directory). ``filename`` is plain text for display, never a path. Expired uploads are deleted
    by ``migrate.cleanup`` unless a job in progress still uses them."""

    __tablename__ = "migration_uploads"

    owner_id: Mapped[uuid.UUID] = _uuid_fk("users.id", "CASCADE", nullable=False)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    size_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    sha256: Mapped[str | None] = mapped_column(String(64))
    detected_kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="unknown")
    stored_path: Mapped[str | None] = mapped_column(Text)
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="uploading")
    expires_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("state", UPLOAD_STATES), name="state"),
        CheckConstraint(_in("detected_kind", UPLOAD_KINDS), name="detected_kind"),
        CheckConstraint("size_bytes >= 0", name="size"),
        Index("ix_migration_uploads_owner", "owner_id", "created_at"),
        Index("ix_migration_uploads_expiry", "state", "expires_at"),
    )


# --- plans and their mappings -----------------------------------------------------------------------------------


class MigrationPlan(UUIDPrimaryKey, Timestamps, Base):
    """The wizard's server-side draft and the reusable configuration (§54.5, decisions §6). ``categories``:
    ``{category: {enabled, media_mode?, conflict?, options}}``; ``matching``: policies and thresholds;
    ``metadata_policy``: ``{mode, fields, override_locks?}``; ``automation_policy``: ``{mode, workflow_ids}`` (decisions §9);
    ``sync``: ``{mode: manual|scheduled, interval_hours}`` (one-way, source to Sonara). ``wizard_step`` is the last
    completed wizard stage so a draft resumes. ``cutover_at`` records "Mark as cut over" (§54.34); it never touches the
    source. Validated by ``services/migrate/plans.py``; never holds credentials."""

    __tablename__ = "migration_plans"

    owner_id: Mapped[uuid.UUID] = _uuid_fk("users.id", "CASCADE", nullable=False)
    source_id: Mapped[uuid.UUID | None] = _uuid_fk("migration_sources.id", "CASCADE")
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    mode: Mapped[str] = mapped_column(String(16), nullable=False, server_default="simple")
    wizard_step: Mapped[str | None] = mapped_column(String(32))
    categories: Mapped[dict[str, Any]] = _jsonb()
    media_mode: Mapped[str | None] = mapped_column(String(16))
    matching: Mapped[dict[str, Any]] = _jsonb()
    metadata_policy: Mapped[dict[str, Any]] = _jsonb()
    playlist_conflict: Mapped[str] = mapped_column(String(16), nullable=False, server_default="separate")
    automation_policy: Mapped[dict[str, Any]] = _jsonb()
    sync: Mapped[dict[str, Any]] = _jsonb()
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="draft")
    template_ref: Mapped[str | None] = mapped_column(String(200))
    cutover_at: Mapped[datetime | None]
    cutover_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")

    __table_args__ = (
        CheckConstraint(_in("mode", PLAN_MODES), name="mode"),
        CheckConstraint(_in("state", PLAN_STATES), name="state"),
        CheckConstraint(_null_or_in("media_mode", MEDIA_MODES), name="media_mode"),
        CheckConstraint(_in("playlist_conflict", PLAYLIST_CONFLICTS), name="playlist_conflict"),
        Index("ix_migration_plans_owner", "owner_id", "state"),
        Index("ix_migration_plans_source", "source_id"),
    )


class MigrationUserMapping(UUIDPrimaryKey, Timestamps, Base):
    """Which Sonara account a source user's data goes to (§54.26, decisions §17). Never matched by username
    automatically: an administrator confirms every row. ``create`` makes an inactive account plus a claim invitation
    bound to it (``invite_id``); ``historical`` an inactive profile that holds the data; ``exclude`` imports nothing
    of that user."""

    __tablename__ = "migration_user_mappings"

    plan_id: Mapped[uuid.UUID] = _uuid_fk("migration_plans.id", "CASCADE", nullable=False)
    source_user_id: Mapped[str] = mapped_column(String(255), nullable=False)
    source_user_name: Mapped[str | None] = mapped_column(String(255))
    action: Mapped[str] = mapped_column(String(16), nullable=False)
    user_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    invite_id: Mapped[uuid.UUID | None] = _uuid_fk("invites.id", "SET NULL")
    confirmed_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    confirmed_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("action", USER_MAPPING_ACTIONS), name="action"),
        Index("uq_migration_user_mappings_source_user", "plan_id", "source_user_id", unique=True),
        Index("ix_migration_user_mappings_user", "user_id"),
    )


class MigrationPathMapping(UUIDPrimaryKey, Timestamps, Base):
    """How a path the source reports maps into an existing library root (§54.10). The longest matching prefix wins,
    then the earliest ``position``; ``dest_prefix`` is relative to the root and validated through ``core.paths``."""

    __tablename__ = "migration_path_mappings"

    source_id: Mapped[uuid.UUID] = _uuid_fk("migration_sources.id", "CASCADE", nullable=False)
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    source_prefix: Mapped[str] = mapped_column(Text, nullable=False)
    style: Mapped[str] = mapped_column(String(8), nullable=False, server_default="posix")
    case_insensitive: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    unicode_form: Mapped[str] = mapped_column(String(4), nullable=False, server_default="none")
    library_root_id: Mapped[uuid.UUID] = _uuid_fk("library_roots.id", "CASCADE", nullable=False)
    dest_prefix: Mapped[str] = mapped_column(Text, nullable=False, server_default="")

    __table_args__ = (
        CheckConstraint(_in("style", PATH_STYLES), name="style"),
        CheckConstraint(_in("unicode_form", UNICODE_FORMS), name="unicode_form"),
        Index("ix_migration_path_mappings_source", "source_id", "position"),
    )


# --- jobs, stages, checkpoints ----------------------------------------------------------------------------------


class MigrationJob(UUIDPrimaryKey, Base):
    """A durable migration run (§54.36, decisions §6): an import, an incremental sync, a rollback or a bundle export.
    Celery carries its id; this row is the source of truth. ``job_key`` (``migration:<source id>:<kind>``) blocks a
    second active job per source and kind. ``preview`` is the dry run (never writes), ``preview_fingerprint`` what
    approval must quote back; ``context`` the migration context restored in workers (MX2); ``counters`` the totals
    (``suppressed`` per event type included); ``report`` the durable report (§54.42); ``intent`` what reconcile needs
    before an irreversible step. ``attempts`` counts consecutive crashes (reset by a clean hand-off). A job with any
    failed record or open review never ends ``completed``."""

    __tablename__ = "migration_jobs"

    plan_id: Mapped[uuid.UUID | None] = _uuid_fk("migration_plans.id", "SET NULL")
    source_id: Mapped[uuid.UUID | None] = _uuid_fk("migration_sources.id", "SET NULL")
    owner_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="import")
    state: Mapped[str] = mapped_column(String(24), nullable=False, server_default="queued")
    waiting_for: Mapped[str | None] = mapped_column(String(16))
    step: Mapped[str | None] = mapped_column(String(16))
    job_key: Mapped[str | None] = mapped_column(String(200))
    params: Mapped[dict[str, Any]] = _jsonb()
    intent: Mapped[dict[str, Any]] = _jsonb()
    preview: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    preview_fingerprint: Mapped[str | None] = mapped_column(String(64))
    preview_at: Mapped[datetime | None]
    preview_expires_at: Mapped[datetime | None]
    approved_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    approved_at: Mapped[datetime | None]
    automation_policy: Mapped[dict[str, Any]] = _jsonb()
    context: Mapped[dict[str, Any]] = _jsonb()
    counters: Mapped[dict[str, Any]] = _jsonb()
    report: Mapped[dict[str, Any]] = _jsonb()
    error: Mapped[str | None] = mapped_column(Text)
    heartbeat_at: Mapped[datetime | None]
    worker_id: Mapped[str | None] = mapped_column(String(128))
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    next_attempt_at: Mapped[datetime | None]
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    followup_reviewed_at: Mapped[datetime | None]
    rollback_of_id: Mapped[uuid.UUID | None] = _uuid_fk("migration_jobs.id", "SET NULL")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint(_in("kind", JOB_KINDS), name="kind"),
        CheckConstraint(_in("state", JOB_STATES), name="state"),
        CheckConstraint(_null_or_in("waiting_for", JOB_WAITING_FOR), name="waiting_for"),
        CheckConstraint(_null_or_in("step", JOB_STEPS), name="step"),
        Index("uq_migration_jobs_active_key", "job_key", unique=True,
              postgresql_where=text("job_key IS NOT NULL AND state IN ('queued', 'running', 'pausing', 'paused', "
                                    "'waiting', 'ready', 'cancelling', 'rolling_back')")),
        Index("ix_migration_jobs_state", "state", "next_attempt_at"),
        Index("ix_migration_jobs_owner", "owner_id", "created_at"),
        Index("ix_migration_jobs_source", "source_id", "created_at"),
        Index("ix_migration_jobs_plan", "plan_id"),
        Index("ix_migration_jobs_rollback_of", "rollback_of_id", postgresql_where=text("rollback_of_id IS NOT NULL")),
    )  # fmt: skip


class MigrationJobStage(UUIDPrimaryKey, Base):
    """Progress of one category through one stage of a job. ``counters``: discovered, imported, matched, merged,
    skipped, rejected, review, failed, duplicates_prevented, bytes. ``cursor`` is the checkpoint the stage resumes
    from (the adapter's page cursor plus the handler's own state); ``failures`` a capped sample of item failures
    (``{source_key, reason}``)."""

    __tablename__ = "migration_job_stages"

    job_id: Mapped[uuid.UUID] = _uuid_fk("migration_jobs.id", "CASCADE", nullable=False)
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    stage: Mapped[str] = mapped_column(String(8), nullable=False)
    position: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    state: Mapped[str] = mapped_column(String(24), nullable=False, server_default="pending")
    counters: Mapped[dict[str, Any]] = _jsonb()
    cursor: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    failures: Mapped[list[dict[str, Any]]] = _jsonb("'[]'::jsonb")
    error: Mapped[str | None] = mapped_column(Text)
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint(_in("stage", STAGES), name="stage"),
        CheckConstraint(_in("state", STAGE_STATES), name="state"),
        Index("uq_migration_job_stages_key", "job_id", "category", "stage", unique=True),
    )


class MigrationCheckpoint(UUIDPrimaryKey, Base):
    """Where incremental runs and syncs resume per source, source user and category (§54.33): the adapter's cursor,
    the high-water mark and a change token. ``source_user_id`` is ``''`` for library-level categories."""

    __tablename__ = "migration_checkpoints"

    source_id: Mapped[uuid.UUID] = _uuid_fk("migration_sources.id", "CASCADE", nullable=False)
    source_user_id: Mapped[str] = mapped_column(String(255), nullable=False, server_default="")
    category: Mapped[str] = mapped_column(String(32), nullable=False)
    cursor: Mapped[dict[str, Any]] = _jsonb()
    high_water_at: Mapped[datetime | None]
    change_token: Mapped[str | None] = mapped_column(String(500))
    job_id: Mapped[uuid.UUID | None] = _uuid_fk("migration_jobs.id", "SET NULL")
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        Index("uq_migration_checkpoints_key", "source_id", "source_user_id", "category", unique=True),
    )


# --- mappings, journal, reviews ---------------------------------------------------------------------------------


class MigrationSourceMapping(UUIDPrimaryKey, Base):
    """The persistent link between a source entity and what Sonara holds for it (§54.14, decisions §7). Keyed by
    (source, source user, entity type, source id): ids are scoped to their source. ``dest_type``/``dest_id`` name the
    Sonara row without a foreign key (never cascades); ``external_recording_id`` holds a reference-only recording.
    ``decision`` is a person's call and sticks across runs: a later run never overrides ``confirmed``, ``rejected``,
    ``separate`` or ``skip``. ``source_hash`` detects source changes; ``details`` keeps small originals (a rating's
    value and scale, a snapshot). ``removed_at``: gone from the source since (Sonara data is never deleted for it)."""

    __tablename__ = "migration_source_mappings"

    source_id: Mapped[uuid.UUID] = _uuid_fk("migration_sources.id", "CASCADE", nullable=False)
    source_user_id: Mapped[str] = mapped_column(String(255), nullable=False, server_default="")
    entity_type: Mapped[str] = mapped_column(String(16), nullable=False)
    source_entity_id: Mapped[str] = mapped_column(String(512), nullable=False)
    dest_type: Mapped[str | None] = mapped_column(String(32))
    dest_id: Mapped[uuid.UUID | None]
    external_recording_id: Mapped[uuid.UUID | None] = _uuid_fk("external_recordings.id", "SET NULL")
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="unmatched")
    confidence: Mapped[Decimal | None] = mapped_column(Numeric(4, 3))
    method: Mapped[str | None] = mapped_column(String(16))
    decision: Mapped[str | None] = mapped_column(String(16))
    decided_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    decided_at: Mapped[datetime | None]
    source_hash: Mapped[str | None] = mapped_column(String(64))
    details: Mapped[dict[str, Any]] = _jsonb()
    job_id: Mapped[uuid.UUID | None] = _uuid_fk("migration_jobs.id", "SET NULL")
    first_imported_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    last_synced_at: Mapped[datetime | None]
    removed_at: Mapped[datetime | None]
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint(_in("entity_type", MAPPING_ENTITY_TYPES), name="entity_type"),
        CheckConstraint(_in("state", MAPPING_STATES), name="state"),
        CheckConstraint(_null_or_in("method", MAPPING_METHODS), name="method"),
        CheckConstraint(_null_or_in("decision", MAPPING_DECISIONS), name="decision"),
        CheckConstraint("confidence IS NULL OR (confidence >= 0 AND confidence <= 1)", name="confidence"),
        Index("uq_migration_source_mappings_key", "source_id", "source_user_id", "entity_type", "source_entity_id",
              unique=True),
        Index("ix_migration_source_mappings_dest", "dest_type", "dest_id"),
        Index("ix_migration_source_mappings_state", "source_id", "entity_type", "state"),
        Index("ix_migration_source_mappings_recording", "external_recording_id",
              postgresql_where=text("external_recording_id IS NOT NULL")),
        Index("ix_migration_source_mappings_job", "job_id"),
    )  # fmt: skip


class MigrationJournalEntry(UUIDPrimaryKey, Base):
    """One write a job made to Sonara data (§54.38, decisions §11): stable op names and ids only (MX51), so rollback
    deletes only rows a job created, restores ``before`` values unless they changed since, and resumes after an
    interruption from ``reverted_at``. ``target_id`` is text (composite keys as ``<a>:<b>``). Listening events and
    aggregates are not journaled row by row: they carry ``migration_job_id``/``job_id``. The format is documented in
    docs/DATABASE.md for future Vault integration."""

    __tablename__ = "migration_journal"

    job_id: Mapped[uuid.UUID] = _uuid_fk("migration_jobs.id", "CASCADE", nullable=False)
    category: Mapped[str | None] = mapped_column(String(32))
    stage: Mapped[str | None] = mapped_column(String(8))
    op: Mapped[str] = mapped_column(String(16), nullable=False)
    target_table: Mapped[str] = mapped_column(String(64), nullable=False)
    target_id: Mapped[str] = mapped_column(String(200), nullable=False)
    mapping_id: Mapped[uuid.UUID | None] = _uuid_fk("migration_source_mappings.id", "SET NULL")
    before: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    change_set_id: Mapped[uuid.UUID | None] = _uuid_fk("metadata_change_sets.id", "SET NULL")
    storage_job_id: Mapped[uuid.UUID | None]  # no foreign key: storage jobs are pruned on their own schedule
    # Phase 40 (Sonara Vault): the Vault object holding a source file's bytes before a move deleted it.
    vault_object_id: Mapped[uuid.UUID | None] = _uuid_fk("vault_objects.id", "SET NULL")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    reverted_at: Mapped[datetime | None]
    revert_state: Mapped[str | None] = mapped_column(String(16))

    __table_args__ = (
        CheckConstraint(_in("op", JOURNAL_OPS), name="op"),
        CheckConstraint(_null_or_in("revert_state", REVERT_STATES), name="revert_state"),
        Index("ix_migration_journal_job", "job_id", "created_at"),
        Index("ix_migration_journal_target", "target_table", "target_id"),
        Index("ix_migration_journal_mapping", "mapping_id", postgresql_where=text("mapping_id IS NOT NULL")),
        Index(
            "ix_migration_journal_change_set",
            "change_set_id",
            postgresql_where=text("change_set_id IS NOT NULL"),
        ),
    )


class MigrationReviewItem(UUIDPrimaryKey, Timestamps, Base):
    """Something a person has to decide (§54.40): an unmatched or ambiguous recording, a metadata conflict, an
    unsupported rule, an unresolved path, a follow over the limit, a rollback conflict. ``source_key`` identifies what
    it is about inside the source, so a later run updates the open item instead of adding another. ``actions`` lists
    the allowed resolutions; ``resolution`` the chosen one and ``resolution_data`` its arguments."""

    __tablename__ = "migration_review_items"

    job_id: Mapped[uuid.UUID | None] = _uuid_fk("migration_jobs.id", "SET NULL")
    source_id: Mapped[uuid.UUID] = _uuid_fk("migration_sources.id", "CASCADE", nullable=False)
    owner_id: Mapped[uuid.UUID] = _uuid_fk("users.id", "CASCADE", nullable=False)
    mapping_id: Mapped[uuid.UUID | None] = _uuid_fk("migration_source_mappings.id", "SET NULL")
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    category: Mapped[str | None] = mapped_column(String(32))
    source_key: Mapped[str] = mapped_column(String(512), nullable=False)
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="open")
    payload: Mapped[dict[str, Any]] = _jsonb()
    actions: Mapped[list[str]] = _jsonb("'[]'::jsonb")
    resolution: Mapped[str | None] = mapped_column(String(32))
    resolution_data: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    resolved_by_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "SET NULL")
    resolved_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("kind", REVIEW_KINDS), name="kind"),
        CheckConstraint(_in("state", REVIEW_STATES), name="state"),
        Index("uq_migration_review_items_open", "source_id", "kind", "source_key", unique=True,
              postgresql_where=text("state IN ('open', 'deferred')")),
        Index("ix_migration_review_items_owner", "owner_id", "state", "created_at"),
        Index("ix_migration_review_items_job", "job_id", "state"),
        Index("ix_migration_review_items_mapping", "mapping_id", postgresql_where=text("mapping_id IS NOT NULL")),
    )  # fmt: skip


class MigrationDeferredEvent(UUIDPrimaryKey, CreatedAt, Base):
    """A Flow-bound event held back by the ``defer`` automation policy (decisions §9): at most 50,000 per job (then
    only counted), offered after completion as a follow-up automation preview and replayed into Flow intake with
    origin ``migration`` once approved. Never an unprocessed ``flow_events`` row (MX3)."""

    __tablename__ = "migration_deferred_events"

    job_id: Mapped[uuid.UUID] = _uuid_fk("migration_jobs.id", "CASCADE", nullable=False)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    user_id: Mapped[uuid.UUID | None] = _uuid_fk("users.id", "CASCADE")
    payload: Mapped[dict[str, Any]] = _jsonb()
    replayed_at: Mapped[datetime | None]

    __table_args__ = (Index("ix_migration_deferred_events_job", "job_id", "event_type"),)


class MigrationExport(UUIDPrimaryKey, CreatedAt, Base):
    """An asynchronous export (§54.43, decisions §14): a person's own data or, for administrators, server catalog
    metadata and bundles, written under ``<data>/migration/exports/<id>`` with an expiring download. Never holds
    credentials or restricted third-party content."""

    __tablename__ = "migration_exports"

    owner_id: Mapped[uuid.UUID] = _uuid_fk("users.id", "CASCADE", nullable=False)
    job_id: Mapped[uuid.UUID | None] = _uuid_fk("migration_jobs.id", "SET NULL")
    scope: Mapped[str] = mapped_column(String(8), nullable=False, server_default="personal")
    format: Mapped[str] = mapped_column(String(24), nullable=False)
    categories: Mapped[list[str]] = _jsonb("'[]'::jsonb")
    options: Mapped[dict[str, Any]] = _jsonb()
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    filename: Mapped[str | None] = mapped_column(String(255))
    stored_path: Mapped[str | None] = mapped_column(Text)
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    sha256: Mapped[str | None] = mapped_column(String(64))
    counts: Mapped[dict[str, Any]] = _jsonb()
    error: Mapped[str | None] = mapped_column(Text)
    finished_at: Mapped[datetime | None]
    expires_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("scope", EXPORT_SCOPES), name="scope"),
        CheckConstraint(_in("state", EXPORT_STATES), name="state"),
        Index("ix_migration_exports_owner", "owner_id", "created_at"),
        Index("ix_migration_exports_expiry", "state", "expires_at"),
    )


# --- listening history ------------------------------------------------------------------------------------------


class ListeningEventSource(UUIDPrimaryKey, CreatedAt, Base):
    """Provenance of an imported listening event (decisions §10): which source event it came from. Unique per
    (source, source event id), so a second run inserts nothing twice; a probable duplicate from another source adds
    a row to the existing event instead of a second event."""

    __tablename__ = "listening_event_sources"

    event_id: Mapped[uuid.UUID] = _uuid_fk("listening_events.id", "CASCADE", nullable=False)
    source_id: Mapped[uuid.UUID] = _uuid_fk("migration_sources.id", "CASCADE", nullable=False)
    source_event_id: Mapped[str] = mapped_column(String(255), nullable=False)
    job_id: Mapped[uuid.UUID | None] = _uuid_fk("migration_jobs.id", "SET NULL")

    __table_args__ = (
        Index("uq_listening_event_sources_key", "source_id", "source_event_id", unique=True),
        Index("ix_listening_event_sources_event", "event_id"),
        Index("ix_listening_event_sources_job", "job_id", postgresql_where=text("job_id IS NOT NULL")),
    )


class ImportedPlayStatistic(UUIDPrimaryKey, Timestamps, Base):
    """An aggregate a source reported without events (§54.22, decisions §10): "150 plays stay 150 plays". Never
    turned into events and never touched by the event statistics rebuild; combined per user and track as
    ``max(event count, max over sources of (play_count + events after as_of))``. ``source_key`` is the source's
    recording id (scoped by ``source_id``); unmatched rows keep their snapshot and reference."""

    __tablename__ = "imported_play_statistics"

    user_id: Mapped[uuid.UUID] = _uuid_fk("users.id", "CASCADE", nullable=False)
    source_id: Mapped[uuid.UUID] = _uuid_fk("migration_sources.id", "CASCADE", nullable=False)
    source_key: Mapped[str] = mapped_column(String(512), nullable=False)
    track_id: Mapped[uuid.UUID | None] = _uuid_fk("tracks.id", "SET NULL")
    external_recording_id: Mapped[uuid.UUID | None] = _uuid_fk("external_recordings.id", "SET NULL")
    title_snapshot: Mapped[str | None] = mapped_column(String(500))
    artist_snapshot: Mapped[str | None] = mapped_column(String(500))
    album_snapshot: Mapped[str | None] = mapped_column(String(500))
    play_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    skip_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    first_played_at: Mapped[datetime | None]
    last_played_at: Mapped[datetime | None]
    listened_ms: Mapped[int | None] = mapped_column(BigInteger)
    as_of: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    events_imported: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    job_id: Mapped[uuid.UUID | None] = _uuid_fk("migration_jobs.id", "SET NULL")
    # Phase 43 (migration 0114): ``[plays, skipped, listened_ms]`` of plays on the day of ``as_of`` that came after it and
    # are no longer kept one by one (their day alone doesn't say whether they came before or after)
    sealed_after: Mapped[list[int] | None] = mapped_column(JSONB(none_as_null=True))

    __table_args__ = (
        CheckConstraint("play_count >= 0 AND skip_count >= 0", name="counts"),
        Index("uq_imported_play_statistics_key", "user_id", "source_id", "source_key", unique=True),
        Index("ix_imported_play_statistics_track", "track_id", postgresql_where=text("track_id IS NOT NULL")),
        Index("ix_imported_play_statistics_user_track", "user_id", "track_id"),
        Index("ix_imported_play_statistics_job", "job_id"),
    )


__all__ = [
    "CREDENTIAL_KINDS",
    "CREDENTIAL_REMOVAL",
    "DURATION_SOURCES",
    "EVENT_ORIGINS",
    "EXPORT_SCOPES",
    "EXPORT_STATES",
    "JOB_ACTIVE",
    "JOB_FINISHED",
    "JOB_KINDS",
    "JOB_STATES",
    "JOB_STEPS",
    "JOB_WAITING_FOR",
    "JOURNAL_OPS",
    "MAPPING_DECISIONS",
    "MAPPING_ENTITY_TYPES",
    "MAPPING_METHODS",
    "MAPPING_STATES",
    "MEDIA_MODES",
    "PATH_STYLES",
    "PLAN_MODES",
    "PLAN_STATES",
    "PLAYLIST_CONFLICTS",
    "REVERT_STATES",
    "REVIEW_KINDS",
    "REVIEW_OPEN",
    "REVIEW_STATES",
    "SOURCE_SCOPES",
    "SOURCE_STATES",
    "STAGES",
    "STAGE_STATES",
    "TIME_PRECISIONS",
    "UNICODE_FORMS",
    "UPLOAD_KINDS",
    "UPLOAD_STATES",
    "USER_MAPPING_ACTIONS",
    "ImportedPlayStatistic",
    "ListeningEventSource",
    "MigrationCheckpoint",
    "MigrationDeferredEvent",
    "MigrationExport",
    "MigrationJob",
    "MigrationJobStage",
    "MigrationJournalEntry",
    "MigrationPathMapping",
    "MigrationPlan",
    "MigrationReviewItem",
    "MigrationSource",
    "MigrationSourceCredential",
    "MigrationSourceMapping",
    "MigrationUpload",
    "MigrationUserMapping",
]
