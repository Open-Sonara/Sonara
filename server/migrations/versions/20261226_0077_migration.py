"""migration (Phase 38, Sonara Migration): migration sources and their credentials, uploads, plans with user and path
mappings, jobs with stages and checkpoints, source mappings, the operation journal, review items, deferred automation
events, exports, listening event provenance and imported play statistics; imported-history columns on
listening_events; library_scans.migration_job_id and the 'migration' scan trigger; invites.user_id (claim
invitations); the 'imported' pause reason on follows and watch targets; the 'migration' origin on collections,
collection profiles, collection requirements, quality profiles and watch targets; user_track_statistics
.total_listened_ms as bigint; the installation id; permissions migration.use and migration.manage

* Every new column on an existing table is nullable without a default (or, for the CHECK swaps, only widens a
  vocabulary), so existing rows are untouched: native listening events keep null in every new column.
* ``user_track_statistics.total_listened_ms`` becomes bigint (a table rewrite; values are kept).
* ``system_settings['instance']`` gets a random ``instance_id`` once (kept on downgrade: an installation keeps its
  identity, and bundles exported before a downgrade still name it). Tests truncate system_settings, so
  ``services/migrate/instance.py`` also creates it lazily the same way.
* Nothing existing is deleted or rewritten.

Revision ID: 0077
Revises: 0076
Create Date: 2026-12-26 00:00:00.000000+00:00
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0077"
down_revision: str | None = "0076"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies (sonara/services/permissions.py, sonara/models/migrate.py, playback.py, library.py, watch.py,
# collections.py and quality.py at this revision).
PERMISSIONS = (
    (
        "migration.use",
        "Bring your own playlists, likes, ratings, follows and listening history from other music apps and export "
        "your data (Sonara Migration).",
        ("admin", "library_manager", "user"),
    ),
    (
        "migration.manage",
        "Connect servers, folders and storage as migration sources, adopt or copy media, import other people's data "
        "through user mappings, approve destructive migration steps, roll back any migration and change migration "
        "settings.",
        ("admin",),
    ),
)
SOURCE_SCOPES = ("personal", "server")
SOURCE_STATES = ("active", "error", "disconnected")
CREDENTIAL_KINDS = ("api_key", "token", "password", "oauth_ref")
CREDENTIAL_REMOVAL = ("never", "completion", "timestamp")
UPLOAD_STATES = ("uploading", "ready", "expired", "deleted")
UPLOAD_KINDS = ("zip", "tar", "gzip", "json", "jsonl", "csv", "tsv", "xml", "plist", "m3u", "pls", "xspf", "jspf",
                "nsp", "text", "unknown")  # fmt: skip
PLAN_MODES = ("simple", "advanced")
PLAN_STATES = ("draft", "ready", "archived")
MEDIA_MODES = ("zero_copy", "read_only", "copy", "move", "metadata_only", "reference_only", "cloud")
PLAYLIST_CONFLICTS = ("separate", "merge", "append", "replace", "skip", "ask")
USER_MAPPING_ACTIONS = ("existing", "create", "historical", "exclude")
PATH_STYLES = ("posix", "windows", "unc", "s3")
UNICODE_FORMS = ("none", "nfc", "nfd")
JOB_KINDS = ("import", "sync", "rollback", "export_bundle")
JOB_STATES = ("queued", "running", "pausing", "paused", "waiting", "ready", "completed", "completed_with_errors",
              "failed", "cancelling", "cancelled", "rolling_back", "rolled_back")  # fmt: skip
JOB_WAITING_FOR = ("approval", "storage", "window", "budget", "quota", "source", "review", "resources")
JOB_STEPS = ("validate", "discover", "preview", "apply", "media", "verify", "finalize")
STAGES = ("fetch", "match", "apply", "media", "verify")
STAGE_STATES = ("pending", "running", "completed", "completed_with_errors", "failed", "skipped", "cancelled")
MAPPING_ENTITY_TYPES = ("track", "album", "artist", "playlist", "playlist_entry", "favorite", "rating", "follow",
                        "listen", "aggregate", "smart_playlist", "collection", "monitor", "quality_profile", "tag",
                        "user", "file")  # fmt: skip
MAPPING_STATES = ("exact", "verified", "high", "possible", "conflicting", "unmatched", "review", "skipped",
                  "rejected")  # fmt: skip
MAPPING_METHODS = ("path", "checksum", "mapping", "mbid", "isrc", "provider_id", "fingerprint", "metadata", "manual")
MAPPING_DECISIONS = ("confirmed", "rejected", "separate", "skip")
JOURNAL_OPS = ("created", "linked", "updated", "replaced", "deleted_by_move")
REVERT_STATES = ("reverted", "kept_modified", "kept_referenced", "review")
REVIEW_KINDS = ("unmatched_recording", "ambiguous_artist", "conflicting_edition", "incorrect_version",
                "metadata_conflict", "duplicate_candidate", "unsupported_smart_rule", "user_mapping_conflict",
                "unresolved_path", "unavailable_file", "ambiguous_listen", "unsupported_quality_rule",
                "unsupported_monitoring_rule", "over_limit", "playlist_conflict", "rollback_conflict")  # fmt: skip
REVIEW_STATES = ("open", "resolved", "deferred", "dismissed")
EXPORT_SCOPES = ("personal", "server")
EXPORT_STATES = ("queued", "running", "ready", "failed", "expired", "deleted")
EVENT_ORIGINS = ("migration",)
TIME_PRECISIONS = ("second", "minute", "day")
DURATION_SOURCES = ("source", "unknown")
OLD_SCAN_TRIGGERS = ("manual", "scheduled", "setup", "root_added", "watch", "automation")
SCAN_TRIGGERS = (*OLD_SCAN_TRIGGERS, "migration")
OLD_PAUSE_REASONS = ("person", "cap")
PAUSE_REASONS = (*OLD_PAUSE_REASONS, "imported")
OLD_COLLECTION_ORIGINS = ("user", "template", "import", "registry", "flow", "module", "enrollment")
COLLECTION_ORIGINS = (*OLD_COLLECTION_ORIGINS, "migration")
OLD_REQUIREMENT_SOURCES = ("catalog", "user", "rule", "import", "module", "flow")
REQUIREMENT_SOURCES = (*OLD_REQUIREMENT_SOURCES, "migration")
OLD_PROFILE_ORIGINS = ("user", "official", "template", "import", "registry")
PROFILE_ORIGINS = (*OLD_PROFILE_ORIGINS, "migration")
# (table, constraint name, column, old values, new values, value the old check maps a new one back to on downgrade)
WIDENED = (
    ("library_scans", "trigger", "trigger", OLD_SCAN_TRIGGERS, SCAN_TRIGGERS, "manual"),
    ("collections", "origin", "origin", OLD_COLLECTION_ORIGINS, COLLECTION_ORIGINS, "import"),
    ("monitoring_targets", "origin", "origin", OLD_COLLECTION_ORIGINS, COLLECTION_ORIGINS, "import"),
    ("collection_profiles", "origin", "origin", OLD_PROFILE_ORIGINS, PROFILE_ORIGINS, "import"),
    ("quality_profiles", "origin", "origin", OLD_PROFILE_ORIGINS, PROFILE_ORIGINS, "import"),
    ("collection_requirements", "source", "source", OLD_REQUIREMENT_SOURCES, REQUIREMENT_SOURCES, "import"),
)
NEW_TABLES = ("imported_play_statistics", "listening_event_sources", "migration_exports", "migration_deferred_events",
              "migration_review_items", "migration_journal", "migration_source_mappings", "migration_checkpoints",
              "migration_job_stages", "migration_jobs", "migration_path_mappings", "migration_user_mappings",
              "migration_plans", "migration_uploads", "migration_source_credentials",
              "migration_sources")  # fmt: skip
EVENT_COLUMNS = ("external_recording_id", "album_snapshot", "artist_snapshot", "title_snapshot", "device_label",
                 "duration_source", "time_precision", "migration_job_id", "migration_source_id",
                 "origin")  # fmt: skip


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _null_or_in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IS NULL OR {_in(column, values)}"


def _json(name: str, default: str = "'{}'::jsonb") -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, postgresql.JSONB(), server_default=sa.text(default), nullable=False)


def _ts(name: str) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, sa.DateTime(timezone=True))


def _created() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _updated() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False)


def _flag(name: str, default: bool) -> sa.Column:  # type: ignore[type-arg]
    return sa.Column(name, sa.Boolean(), server_default=sa.text("true" if default else "false"), nullable=False)


def _fk(name: str, target: str, ondelete: str, *, nullable: bool = True) -> sa.Column:  # type: ignore[type-arg]
    # Postgres names the constraint <table>_<column>_fkey, as in the other migrations
    return sa.Column(name, sa.Uuid(), sa.ForeignKey(target, ondelete=ondelete), nullable=nullable)


def _id() -> sa.Column:  # type: ignore[type-arg]
    return sa.Column("id", sa.Uuid(), nullable=False)


def _pk(table: str) -> sa.PrimaryKeyConstraint:
    return sa.PrimaryKeyConstraint("id", name=f"pk_{table}")


def _check(table: str, name: str, condition: str) -> sa.CheckConstraint:
    return sa.CheckConstraint(condition, name=op.f(f"ck_{table}_{name}"))


def _swap_check(table: str, name: str, condition: str) -> None:
    op.drop_constraint(op.f(f"ck_{table}_{name}"), table, type_="check")
    op.create_check_constraint(op.f(f"ck_{table}_{name}"), table, condition)


def upgrade() -> None:
    # --- permissions ------------------------------------------------------------------------------------------
    permissions = sa.table("permissions", sa.column("code", sa.String), sa.column("description", sa.Text))
    op.bulk_insert(
        permissions, [{"code": code, "description": description} for code, description, _ in PERMISSIONS]
    )
    for code, _, roles in PERMISSIONS:
        for role in roles:
            op.execute(
                sa.text(
                    "INSERT INTO role_permissions (role_id, permission_code) SELECT id, :code FROM roles "
                    "WHERE code = :role ON CONFLICT DO NOTHING"
                ).bindparams(code=code, role=role)
            )

    # --- the installation id (bundles name it; restored backups share every row UUID, so rows can't tell) ------
    op.execute(
        sa.text(
            "INSERT INTO system_settings (key, value) VALUES ('instance', CAST(:value AS jsonb)) "
            "ON CONFLICT (key) DO NOTHING"
        ).bindparams(value=json.dumps({"instance_id": str(uuid.uuid4())}))
    )

    # --- sources, credentials, uploads ------------------------------------------------------------------------
    t = "migration_sources"
    op.create_table(
        t,
        _id(),
        sa.Column("adapter", sa.String(160), nullable=False),
        sa.Column("name", sa.String(200), nullable=False),
        _fk("owner_id", "users.id", "CASCADE", nullable=False),
        sa.Column("scope", sa.String(8), server_default="personal", nullable=False),
        sa.Column("base_url", sa.Text()),
        sa.Column("account_ref", sa.String(255)),
        sa.Column("installation_id", sa.String(128)),
        sa.Column("detected_version", sa.String(100)),
        _fk("provider_account_id", "provider_accounts.id", "SET NULL"),
        _fk("storage_location_id", "storage_locations.id", "SET NULL"),
        _fk("library_root_id", "library_roots.id", "SET NULL"),
        sa.Column("upload_ids", postgresql.ARRAY(sa.Uuid()), server_default=sa.text("'{}'::uuid[]"), nullable=False),
        _json("settings"),
        _json("capabilities"),
        _ts("capabilities_checked_at"),
        sa.Column("state", sa.String(16), server_default="active", nullable=False),
        sa.Column("last_error", sa.Text()),
        _ts("last_tested_at"),
        _ts("disconnected_at"),
        _created(),
        _updated(),
        _check(t, "scope", _in("scope", SOURCE_SCOPES)),
        _check(t, "state", _in("state", SOURCE_STATES)),
        _pk(t),
    )
    op.create_index("ix_migration_sources_owner", t, ["owner_id", "state"])
    op.create_index("ix_migration_sources_installation", t, ["adapter", "installation_id"])

    t = "migration_source_credentials"
    op.create_table(
        t,
        _id(),
        _fk("source_id", "migration_sources.id", "CASCADE", nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("secret_encrypted", sa.LargeBinary()),
        sa.Column("extra_encrypted", sa.LargeBinary()),
        sa.Column("ca_pem", sa.Text()),
        sa.Column("key_hint", sa.String(16)),
        sa.Column("remove_after", sa.String(16), server_default="never", nullable=False),
        _ts("expires_at"),
        _ts("last_used_at"),
        _created(),
        _updated(),
        _check(t, "kind", _in("kind", CREDENTIAL_KINDS)),
        _check(t, "remove_after", _in("remove_after", CREDENTIAL_REMOVAL)),
        _check(t, "expiry", "(remove_after = 'timestamp') = (expires_at IS NOT NULL)"),
        _pk(t),
    )
    op.create_index("uq_migration_source_credentials_source", t, ["source_id"], unique=True)

    t = "migration_uploads"
    op.create_table(
        t,
        _id(),
        _fk("owner_id", "users.id", "CASCADE", nullable=False),
        sa.Column("filename", sa.String(255), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("sha256", sa.String(64)),
        sa.Column("detected_kind", sa.String(16), server_default="unknown", nullable=False),
        sa.Column("stored_path", sa.Text()),
        sa.Column("state", sa.String(16), server_default="uploading", nullable=False),
        _ts("expires_at"),
        _created(),
        _check(t, "state", _in("state", UPLOAD_STATES)),
        _check(t, "detected_kind", _in("detected_kind", UPLOAD_KINDS)),
        _check(t, "size", "size_bytes >= 0"),
        _pk(t),
    )
    op.create_index("ix_migration_uploads_owner", t, ["owner_id", "created_at"])
    op.create_index("ix_migration_uploads_expiry", t, ["state", "expires_at"])

    # --- plans and their mappings -----------------------------------------------------------------------------
    t = "migration_plans"
    op.create_table(
        t,
        _id(),
        _fk("owner_id", "users.id", "CASCADE", nullable=False),
        _fk("source_id", "migration_sources.id", "CASCADE"),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("mode", sa.String(16), server_default="simple", nullable=False),
        sa.Column("wizard_step", sa.String(32)),
        _json("categories"),
        sa.Column("media_mode", sa.String(16)),
        _json("matching"),
        _json("metadata_policy"),
        sa.Column("playlist_conflict", sa.String(16), server_default="separate", nullable=False),
        _json("automation_policy"),
        _json("sync"),
        sa.Column("state", sa.String(16), server_default="draft", nullable=False),
        sa.Column("template_ref", sa.String(200)),
        _ts("cutover_at"),
        _fk("cutover_by_id", "users.id", "SET NULL"),
        _created(),
        _updated(),
        _check(t, "mode", _in("mode", PLAN_MODES)),
        _check(t, "state", _in("state", PLAN_STATES)),
        _check(t, "media_mode", _null_or_in("media_mode", MEDIA_MODES)),
        _check(t, "playlist_conflict", _in("playlist_conflict", PLAYLIST_CONFLICTS)),
        _pk(t),
    )
    op.create_index("ix_migration_plans_owner", t, ["owner_id", "state"])
    op.create_index("ix_migration_plans_source", t, ["source_id"])

    t = "migration_user_mappings"
    op.create_table(
        t,
        _id(),
        _fk("plan_id", "migration_plans.id", "CASCADE", nullable=False),
        sa.Column("source_user_id", sa.String(255), nullable=False),
        sa.Column("source_user_name", sa.String(255)),
        sa.Column("action", sa.String(16), nullable=False),
        _fk("user_id", "users.id", "SET NULL"),
        _fk("invite_id", "invites.id", "SET NULL"),
        _fk("confirmed_by_id", "users.id", "SET NULL"),
        _ts("confirmed_at"),
        _created(),
        _updated(),
        _check(t, "action", _in("action", USER_MAPPING_ACTIONS)),
        _pk(t),
    )
    op.create_index("uq_migration_user_mappings_source_user", t, ["plan_id", "source_user_id"], unique=True)
    op.create_index("ix_migration_user_mappings_user", t, ["user_id"])

    t = "migration_path_mappings"
    op.create_table(
        t,
        _id(),
        _fk("source_id", "migration_sources.id", "CASCADE", nullable=False),
        sa.Column("position", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("source_prefix", sa.Text(), nullable=False),
        sa.Column("style", sa.String(8), server_default="posix", nullable=False),
        _flag("case_insensitive", False),
        sa.Column("unicode_form", sa.String(4), server_default="none", nullable=False),
        _fk("library_root_id", "library_roots.id", "CASCADE", nullable=False),
        sa.Column("dest_prefix", sa.Text(), server_default="", nullable=False),
        _created(),
        _updated(),
        _check(t, "style", _in("style", PATH_STYLES)),
        _check(t, "unicode_form", _in("unicode_form", UNICODE_FORMS)),
        _pk(t),
    )
    op.create_index("ix_migration_path_mappings_source", t, ["source_id", "position"])

    # --- jobs, stages, checkpoints ----------------------------------------------------------------------------
    t = "migration_jobs"
    op.create_table(
        t,
        _id(),
        _fk("plan_id", "migration_plans.id", "SET NULL"),
        _fk("source_id", "migration_sources.id", "SET NULL"),
        _fk("owner_id", "users.id", "SET NULL"),
        sa.Column("kind", sa.String(16), server_default="import", nullable=False),
        sa.Column("state", sa.String(24), server_default="queued", nullable=False),
        sa.Column("waiting_for", sa.String(16)),
        sa.Column("step", sa.String(16)),
        sa.Column("job_key", sa.String(200)),
        _json("params"),
        _json("intent"),
        sa.Column("preview", postgresql.JSONB()),
        sa.Column("preview_fingerprint", sa.String(64)),
        _ts("preview_at"),
        _ts("preview_expires_at"),
        _fk("approved_by_id", "users.id", "SET NULL"),
        _ts("approved_at"),
        _json("automation_policy"),
        _json("context"),
        _json("counters"),
        _json("report"),
        sa.Column("error", sa.Text()),
        _ts("heartbeat_at"),
        sa.Column("worker_id", sa.String(128)),
        sa.Column("attempts", sa.SmallInteger(), server_default="0", nullable=False),
        _ts("next_attempt_at"),
        _ts("started_at"),
        _ts("finished_at"),
        _ts("followup_reviewed_at"),
        _fk("rollback_of_id", "migration_jobs.id", "SET NULL"),
        _created(),
        _updated(),
        _check(t, "kind", _in("kind", JOB_KINDS)),
        _check(t, "state", _in("state", JOB_STATES)),
        _check(t, "waiting_for", _null_or_in("waiting_for", JOB_WAITING_FOR)),
        _check(t, "step", _null_or_in("step", JOB_STEPS)),
        _pk(t),
    )
    op.create_index("uq_migration_jobs_active_key", t, ["job_key"], unique=True,
                    postgresql_where=sa.text("job_key IS NOT NULL AND state IN ('queued', 'running', 'pausing', "
                                             "'paused', 'waiting', 'ready', 'cancelling', "
                                             "'rolling_back')"))  # fmt: skip
    op.create_index("ix_migration_jobs_state", t, ["state", "next_attempt_at"])
    op.create_index("ix_migration_jobs_owner", t, ["owner_id", "created_at"])
    op.create_index("ix_migration_jobs_source", t, ["source_id", "created_at"])
    op.create_index("ix_migration_jobs_plan", t, ["plan_id"])
    op.create_index("ix_migration_jobs_rollback_of", t, ["rollback_of_id"],
                    postgresql_where=sa.text("rollback_of_id IS NOT NULL"))  # fmt: skip

    t = "migration_job_stages"
    op.create_table(
        t,
        _id(),
        _fk("job_id", "migration_jobs.id", "CASCADE", nullable=False),
        sa.Column("category", sa.String(32), nullable=False),
        sa.Column("stage", sa.String(8), nullable=False),
        sa.Column("position", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("state", sa.String(24), server_default="pending", nullable=False),
        _json("counters"),
        sa.Column("cursor", postgresql.JSONB()),
        _json("failures", "'[]'::jsonb"),
        sa.Column("error", sa.Text()),
        _ts("started_at"),
        _ts("finished_at"),
        _updated(),
        _check(t, "stage", _in("stage", STAGES)),
        _check(t, "state", _in("state", STAGE_STATES)),
        _pk(t),
    )
    op.create_index("uq_migration_job_stages_key", t, ["job_id", "category", "stage"], unique=True)

    t = "migration_checkpoints"
    op.create_table(
        t,
        _id(),
        _fk("source_id", "migration_sources.id", "CASCADE", nullable=False),
        sa.Column("source_user_id", sa.String(255), server_default="", nullable=False),
        sa.Column("category", sa.String(32), nullable=False),
        _json("cursor"),
        _ts("high_water_at"),
        sa.Column("change_token", sa.String(500)),
        _fk("job_id", "migration_jobs.id", "SET NULL"),
        _updated(),
        _pk(t),
    )
    op.create_index("uq_migration_checkpoints_key", t, ["source_id", "source_user_id", "category"], unique=True)

    # --- mappings, journal, reviews ---------------------------------------------------------------------------
    t = "migration_source_mappings"
    op.create_table(
        t,
        _id(),
        _fk("source_id", "migration_sources.id", "CASCADE", nullable=False),
        sa.Column("source_user_id", sa.String(255), server_default="", nullable=False),
        sa.Column("entity_type", sa.String(16), nullable=False),
        sa.Column("source_entity_id", sa.String(512), nullable=False),
        sa.Column("dest_type", sa.String(32)),
        sa.Column("dest_id", sa.Uuid()),  # no foreign key: names rows of many tables, never cascades
        _fk("external_recording_id", "external_recordings.id", "SET NULL"),
        sa.Column("state", sa.String(16), server_default="unmatched", nullable=False),
        sa.Column("confidence", sa.Numeric(4, 3)),
        sa.Column("method", sa.String(16)),
        sa.Column("decision", sa.String(16)),
        _fk("decided_by_id", "users.id", "SET NULL"),
        _ts("decided_at"),
        sa.Column("source_hash", sa.String(64)),
        _json("details"),
        _fk("job_id", "migration_jobs.id", "SET NULL"),
        sa.Column("first_imported_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        _ts("last_synced_at"),
        _ts("removed_at"),
        _updated(),
        _check(t, "entity_type", _in("entity_type", MAPPING_ENTITY_TYPES)),
        _check(t, "state", _in("state", MAPPING_STATES)),
        _check(t, "method", _null_or_in("method", MAPPING_METHODS)),
        _check(t, "decision", _null_or_in("decision", MAPPING_DECISIONS)),
        _check(t, "confidence", "confidence IS NULL OR (confidence >= 0 AND confidence <= 1)"),
        _pk(t),
    )
    op.create_index("uq_migration_source_mappings_key", t,
                    ["source_id", "source_user_id", "entity_type", "source_entity_id"], unique=True)  # fmt: skip
    op.create_index("ix_migration_source_mappings_dest", t, ["dest_type", "dest_id"])
    op.create_index("ix_migration_source_mappings_state", t, ["source_id", "entity_type", "state"])
    op.create_index("ix_migration_source_mappings_recording", t, ["external_recording_id"],
                    postgresql_where=sa.text("external_recording_id IS NOT NULL"))  # fmt: skip
    op.create_index("ix_migration_source_mappings_job", t, ["job_id"])

    t = "migration_journal"
    op.create_table(
        t,
        _id(),
        _fk("job_id", "migration_jobs.id", "CASCADE", nullable=False),
        sa.Column("category", sa.String(32)),
        sa.Column("stage", sa.String(8)),
        sa.Column("op", sa.String(16), nullable=False),
        sa.Column("target_table", sa.String(64), nullable=False),
        sa.Column("target_id", sa.String(200), nullable=False),
        _fk("mapping_id", "migration_source_mappings.id", "SET NULL"),
        sa.Column("before", postgresql.JSONB()),
        _fk("change_set_id", "metadata_change_sets.id", "SET NULL"),
        sa.Column("storage_job_id", sa.Uuid()),  # no foreign key: storage jobs are pruned on their own schedule
        _created(),
        _ts("reverted_at"),
        sa.Column("revert_state", sa.String(16)),
        _check(t, "op", _in("op", JOURNAL_OPS)),
        _check(t, "revert_state", _null_or_in("revert_state", REVERT_STATES)),
        _pk(t),
    )
    op.create_index("ix_migration_journal_job", t, ["job_id", "created_at"])
    op.create_index("ix_migration_journal_target", t, ["target_table", "target_id"])

    t = "migration_review_items"
    op.create_table(
        t,
        _id(),
        _fk("job_id", "migration_jobs.id", "SET NULL"),
        _fk("source_id", "migration_sources.id", "CASCADE", nullable=False),
        _fk("owner_id", "users.id", "CASCADE", nullable=False),
        _fk("mapping_id", "migration_source_mappings.id", "SET NULL"),
        sa.Column("kind", sa.String(32), nullable=False),
        sa.Column("category", sa.String(32)),
        sa.Column("source_key", sa.String(512), nullable=False),
        sa.Column("state", sa.String(16), server_default="open", nullable=False),
        _json("payload"),
        _json("actions", "'[]'::jsonb"),
        sa.Column("resolution", sa.String(32)),
        sa.Column("resolution_data", postgresql.JSONB()),
        _fk("resolved_by_id", "users.id", "SET NULL"),
        _ts("resolved_at"),
        _created(),
        _updated(),
        _check(t, "kind", _in("kind", REVIEW_KINDS)),
        _check(t, "state", _in("state", REVIEW_STATES)),
        _pk(t),
    )
    op.create_index("uq_migration_review_items_open", t, ["source_id", "kind", "source_key"], unique=True,
                    postgresql_where=sa.text("state IN ('open', 'deferred')"))  # fmt: skip
    op.create_index("ix_migration_review_items_owner", t, ["owner_id", "state", "created_at"])
    op.create_index("ix_migration_review_items_job", t, ["job_id", "state"])

    t = "migration_deferred_events"
    op.create_table(
        t,
        _id(),
        _fk("job_id", "migration_jobs.id", "CASCADE", nullable=False),
        sa.Column("event_type", sa.String(64), nullable=False),
        _fk("user_id", "users.id", "CASCADE"),
        _json("payload"),
        _ts("replayed_at"),
        _created(),
        _pk(t),
    )
    op.create_index("ix_migration_deferred_events_job", t, ["job_id", "event_type"])

    t = "migration_exports"
    op.create_table(
        t,
        _id(),
        _fk("owner_id", "users.id", "CASCADE", nullable=False),
        _fk("job_id", "migration_jobs.id", "SET NULL"),
        sa.Column("scope", sa.String(8), server_default="personal", nullable=False),
        sa.Column("format", sa.String(24), nullable=False),
        _json("categories", "'[]'::jsonb"),
        _json("options"),
        sa.Column("state", sa.String(16), server_default="queued", nullable=False),
        sa.Column("filename", sa.String(255)),
        sa.Column("stored_path", sa.Text()),
        sa.Column("size_bytes", sa.BigInteger()),
        sa.Column("sha256", sa.String(64)),
        _json("counts"),
        sa.Column("error", sa.Text()),
        _ts("finished_at"),
        _ts("expires_at"),
        _created(),
        _check(t, "scope", _in("scope", EXPORT_SCOPES)),
        _check(t, "state", _in("state", EXPORT_STATES)),
        _pk(t),
    )
    op.create_index("ix_migration_exports_owner", t, ["owner_id", "created_at"])
    op.create_index("ix_migration_exports_expiry", t, ["state", "expires_at"])

    # --- listening history ------------------------------------------------------------------------------------
    t = "listening_event_sources"
    op.create_table(
        t,
        _id(),
        _fk("event_id", "listening_events.id", "CASCADE", nullable=False),
        _fk("source_id", "migration_sources.id", "CASCADE", nullable=False),
        sa.Column("source_event_id", sa.String(255), nullable=False),
        _fk("job_id", "migration_jobs.id", "SET NULL"),
        _created(),
        _pk(t),
    )
    op.create_index("uq_listening_event_sources_key", t, ["source_id", "source_event_id"], unique=True)
    op.create_index("ix_listening_event_sources_event", t, ["event_id"])

    t = "imported_play_statistics"
    op.create_table(
        t,
        _id(),
        _fk("user_id", "users.id", "CASCADE", nullable=False),
        _fk("source_id", "migration_sources.id", "CASCADE", nullable=False),
        sa.Column("source_key", sa.String(512), nullable=False),
        _fk("track_id", "tracks.id", "SET NULL"),
        _fk("external_recording_id", "external_recordings.id", "SET NULL"),
        sa.Column("title_snapshot", sa.String(500)),
        sa.Column("artist_snapshot", sa.String(500)),
        sa.Column("album_snapshot", sa.String(500)),
        sa.Column("play_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("skip_count", sa.Integer(), server_default="0", nullable=False),
        _ts("first_played_at"),
        _ts("last_played_at"),
        sa.Column("listened_ms", sa.BigInteger()),
        sa.Column("as_of", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        _flag("events_imported", False),
        _fk("job_id", "migration_jobs.id", "SET NULL"),
        _created(),
        _updated(),
        _check(t, "counts", "play_count >= 0 AND skip_count >= 0"),
        _pk(t),
    )
    op.create_index("uq_imported_play_statistics_key", t, ["user_id", "source_id", "source_key"], unique=True)
    op.create_index("ix_imported_play_statistics_track", t, ["track_id"],
                    postgresql_where=sa.text("track_id IS NOT NULL"))  # fmt: skip
    op.create_index("ix_imported_play_statistics_user_track", t, ["user_id", "track_id"])
    op.create_index("ix_imported_play_statistics_job", t, ["job_id"])

    t = "listening_events"
    op.add_column(t, sa.Column("origin", sa.String(16)))
    op.add_column(t, _fk("migration_source_id", "migration_sources.id", "SET NULL"))
    op.add_column(t, _fk("migration_job_id", "migration_jobs.id", "SET NULL"))
    op.add_column(t, sa.Column("time_precision", sa.String(8)))
    op.add_column(t, sa.Column("duration_source", sa.String(8)))
    op.add_column(t, sa.Column("device_label", sa.String(120)))
    op.add_column(t, sa.Column("title_snapshot", sa.String(500)))
    op.add_column(t, sa.Column("artist_snapshot", sa.String(500)))
    op.add_column(t, sa.Column("album_snapshot", sa.String(500)))
    op.add_column(t, _fk("external_recording_id", "external_recordings.id", "SET NULL"))
    op.create_check_constraint(op.f("ck_listening_events_origin"), t, _null_or_in("origin", EVENT_ORIGINS))
    op.create_check_constraint(op.f("ck_listening_events_time_precision"), t,
                               _null_or_in("time_precision", TIME_PRECISIONS))  # fmt: skip
    op.create_check_constraint(op.f("ck_listening_events_duration_source"), t,
                               _null_or_in("duration_source", DURATION_SOURCES))  # fmt: skip
    op.create_index("ix_listening_events_migration_job", t, ["migration_job_id"],
                    postgresql_where=sa.text("migration_job_id IS NOT NULL"))  # fmt: skip
    op.create_index("ix_listening_events_migration_source", t, ["migration_source_id"],
                    postgresql_where=sa.text("migration_source_id IS NOT NULL"))  # fmt: skip
    op.create_index("ix_listening_events_external_recording", t, ["external_recording_id"],
                    postgresql_where=sa.text("external_recording_id IS NOT NULL"))  # fmt: skip

    # a long imported history passes 2^31 ms (about 24.8 days) per track
    op.alter_column("user_track_statistics", "total_listened_ms", type_=sa.BigInteger(),
                    existing_type=sa.Integer(), existing_nullable=False, existing_server_default="0")  # fmt: skip

    # --- existing tables --------------------------------------------------------------------------------------
    op.add_column("invites", _fk("user_id", "users.id", "CASCADE"))
    op.add_column("library_scans", _fk("migration_job_id", "migration_jobs.id", "SET NULL"))
    _swap_check("followed_artists", "monitoring_paused_reason",
                _null_or_in("monitoring_paused_reason", PAUSE_REASONS))  # fmt: skip
    _swap_check("monitoring_targets", "paused_reason", _null_or_in("paused_reason", PAUSE_REASONS))
    for table, name, column, _, new, _ in WIDENED:
        _swap_check(table, name, _in(column, new))


def downgrade() -> None:
    # The notification category goes with the feature (older versions don't know it).
    op.execute("DELETE FROM notifications WHERE category = 'migration'")
    op.execute("UPDATE webhooks SET categories = array_remove(categories, 'migration')")
    op.execute("UPDATE user_preferences SET muted_notifications = array_remove(muted_notifications, 'migration')")

    # Values the old checks refuse fall back to the closest old meaning; nothing is deleted.
    for table, name, column, old, _, fallback in WIDENED:
        op.drop_constraint(op.f(f"ck_{table}_{name}"), table, type_="check")
        op.execute(
            sa.text(f"UPDATE {table} SET {column} = :fallback WHERE {column} = 'migration'").bindparams(  # noqa: S608
                fallback=fallback
            )
        )
        op.create_check_constraint(op.f(f"ck_{table}_{name}"), table, _in(column, old))
    # monitoring imported by a migration stays paused, as paused by the person
    op.drop_constraint(op.f("ck_monitoring_targets_paused_reason"), "monitoring_targets", type_="check")
    op.execute("UPDATE monitoring_targets SET paused_reason = 'person' WHERE paused_reason = 'imported'")
    op.create_check_constraint(op.f("ck_monitoring_targets_paused_reason"), "monitoring_targets",
                               _null_or_in("paused_reason", OLD_PAUSE_REASONS))  # fmt: skip
    op.drop_constraint(op.f("ck_followed_artists_monitoring_paused_reason"), "followed_artists", type_="check")
    op.execute("UPDATE followed_artists SET monitoring_paused_reason = 'person' "
               "WHERE monitoring_paused_reason = 'imported'")  # fmt: skip
    op.create_check_constraint(op.f("ck_followed_artists_monitoring_paused_reason"), "followed_artists",
                               _null_or_in("monitoring_paused_reason", OLD_PAUSE_REASONS))  # fmt: skip

    op.drop_column("library_scans", "migration_job_id")
    # without user_id a pending claim link would register a new, empty account: revoke unused ones first
    op.execute("UPDATE invites SET revoked_at = now() WHERE user_id IS NOT NULL AND used_at IS NULL "
               "AND revoked_at IS NULL")  # fmt: skip
    op.drop_column("invites", "user_id")

    # totals past the integer range are capped rather than failing the downgrade
    op.execute("UPDATE user_track_statistics SET total_listened_ms = 2147483647 WHERE total_listened_ms > 2147483647")
    op.alter_column("user_track_statistics", "total_listened_ms", type_=sa.Integer(),
                    existing_type=sa.BigInteger(), existing_nullable=False, existing_server_default="0")  # fmt: skip

    t = "listening_events"
    for name in ("ix_listening_events_external_recording", "ix_listening_events_migration_source",
                 "ix_listening_events_migration_job"):  # fmt: skip
        op.drop_index(name, table_name=t)
    for name in ("duration_source", "time_precision", "origin"):
        op.drop_constraint(op.f(f"ck_listening_events_{name}"), t, type_="check")
    # Imported events stay as plain listening events (their provenance columns go with the columns); remove them
    # with the migration's rollback before downgrading if they should not stay.
    for column in EVENT_COLUMNS:
        op.drop_column(t, column)

    for table in NEW_TABLES:
        op.drop_table(table)

    for code, _, _ in PERMISSIONS:
        op.execute(
            sa.text("DELETE FROM role_permissions WHERE permission_code = :code").bindparams(code=code)
        )
        op.execute(sa.text("DELETE FROM permissions WHERE code = :code").bindparams(code=code))
