"""storage (Phase 31, Sonara Storage): providers, credentials, capabilities, locations, extra copies of media,
routing rules, migration and replication jobs, integrity checks, usage and health records, the local cache; the
storage.manage permission; storage columns on library roots, audio and video files, artwork, backups and duplicate
backups. Seeds the built-in local provider "This server" and gives every existing library root a local location.

Revision ID: 0049
Revises: 0048
Create Date: 2026-12-11 00:00:00.000000+00:00
"""

from __future__ import annotations

import os
import time
import uuid
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0049"
down_revision: str | None = "0048"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copies (sonara/services/permissions.py and sonara/models/storage.py at this revision).
PERMISSION = ("storage.manage", "Manage storage locations, routing, caching, migrations and replication.")
ROLES = ("admin",)
BUILTIN_PROVIDER_ID = "0193a4f0-0000-7000-8000-000000000001"
BUILTIN_PROVIDER_NAME = "This server"

JSONB_EMPTY = sa.text("'{}'::jsonb")
FALSE, TRUE = sa.text("false"), sa.text("true")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


JOB_STATES = ("estimating", "ready", "scheduled", "running", "pausing", "paused", "completed",
              "completed_with_errors", "failed", "cancelled", "rolling_back", "rolled_back")  # fmt: skip
REPLICATION_STATES = tuple(s for s in JOB_STATES if s not in ("rolling_back", "rolled_back"))
ASSET_TYPES = ("audio", "video", "artwork", "backup", "archive")
ROUTABLE = ("audio", "lossless", "archived", "video", "album_artwork", "artist_artwork", "backups",
            "acquisition_temp", "transcode_cache")  # fmt: skip


def _uuid7() -> str:
    """A time-ordered UUID (v7), like sonara.core.ids.uuid7 (frozen here: migrations don't import app code)."""
    ms = time.time_ns() // 1_000_000
    rand = int.from_bytes(os.urandom(10), "big")
    value = (ms & ((1 << 48) - 1)) << 80
    value |= 0x7 << 76
    value |= ((rand >> 62) & 0xFFF) << 64
    value |= 0b10 << 62
    value |= rand & ((1 << 62) - 1)
    return str(uuid.UUID(int=value))


def _timestamps() -> list[sa.Column[object]]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    ]


def _users_fk(name: str = "created_by_id") -> sa.Column[object]:
    return sa.Column(name, sa.UUID(), sa.ForeignKey("users.id", ondelete="SET NULL"))


def upgrade() -> None:
    permissions = sa.table("permissions", sa.column("code", sa.String), sa.column("description", sa.Text))
    op.bulk_insert(permissions, [{"code": PERMISSION[0], "description": PERMISSION[1]}])
    for role in ROLES:
        op.execute(
            sa.text(
                "INSERT INTO role_permissions (role_id, permission_code) SELECT id, :code FROM roles "
                "WHERE code = :role ON CONFLICT DO NOTHING"
            ).bindparams(code=PERMISSION[0], role=role)
        )

    op.create_table(
        "storage_providers",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("flavor", sa.String(64), nullable=False),
        sa.Column("module_id", sa.String(64), sa.ForeignKey("modules.id", ondelete="RESTRICT")),
        sa.Column("builtin", sa.Boolean(), nullable=False, server_default=FALSE),
        sa.Column("endpoint_url", sa.Text()),
        sa.Column("region", sa.String(64)),
        sa.Column("addressing_style", sa.String(16), nullable=False, server_default="auto"),
        sa.Column("allow_private_network", sa.Boolean(), nullable=False, server_default=FALSE),
        sa.Column("ca_certificate", sa.Text()),
        sa.Column("connect_timeout_s", sa.Integer(), nullable=False, server_default="5"),
        sa.Column("read_timeout_s", sa.Integer(), nullable=False, server_default="30"),
        sa.Column("max_attempts", sa.SmallInteger(), nullable=False, server_default="3"),
        sa.Column("backoff_base_ms", sa.Integer(), nullable=False, server_default="200"),
        sa.Column("options", postgresql.JSONB(), nullable=False, server_default=JSONB_EMPTY),
        sa.Column("credential_id", sa.UUID()),
        sa.Column("last_test_at", sa.DateTime(timezone=True)),
        sa.Column("last_test_ok", sa.Boolean()),
        _users_fk(),
        *_timestamps(),
        sa.UniqueConstraint("name", name=op.f("uq_storage_providers_name")),
        sa.CheckConstraint(_in("kind", ("local", "s3", "module")), name=op.f("ck_storage_providers_kind")),
        sa.CheckConstraint(_in("addressing_style", ("auto", "path", "virtual")),
                           name=op.f("ck_storage_providers_addressing_style")),  # fmt: skip
        sa.CheckConstraint("connect_timeout_s BETWEEN 1 AND 120", name=op.f("ck_storage_providers_connect_timeout")),
        sa.CheckConstraint("read_timeout_s BETWEEN 1 AND 600", name=op.f("ck_storage_providers_read_timeout")),
        sa.CheckConstraint("max_attempts BETWEEN 1 AND 10", name=op.f("ck_storage_providers_max_attempts")),
        sa.CheckConstraint("backoff_base_ms BETWEEN 0 AND 60000", name=op.f("ck_storage_providers_backoff_base")),
        sa.CheckConstraint("(kind = 'module') = (module_id IS NOT NULL)", name=op.f("ck_storage_providers_module_kind")),
    )
    op.create_index("uq_storage_providers_builtin", "storage_providers", ["builtin"], unique=True,
                    postgresql_where=sa.text("builtin"))  # fmt: skip

    op.create_table(
        "storage_credentials",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("provider_id", sa.UUID(), sa.ForeignKey("storage_providers.id", ondelete="CASCADE"),
                  nullable=False),  # fmt: skip
        sa.Column("label", sa.String(100), nullable=False, server_default=""),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("access_key_encrypted", sa.LargeBinary()),
        sa.Column("secret_encrypted", sa.LargeBinary()),
        sa.Column("extra_encrypted", sa.LargeBinary()),
        sa.Column("reference", postgresql.JSONB(), nullable=False, server_default=JSONB_EMPTY),
        sa.Column("key_hint", sa.String(16)),
        _users_fk(),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("activated_at", sa.DateTime(timezone=True)),
        sa.Column("retired_at", sa.DateTime(timezone=True)),
        sa.Column("last_used_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(_in("kind", ("static", "env", "file", "none", "module")),
                           name=op.f("ck_storage_credentials_kind")),  # fmt: skip
        sa.CheckConstraint(_in("state", ("pending", "active", "retired")), name=op.f("ck_storage_credentials_state")),
    )
    op.create_index("ix_storage_credentials_provider", "storage_credentials", ["provider_id", "state"])
    op.create_index("uq_storage_credentials_active", "storage_credentials", ["provider_id"], unique=True,
                    postgresql_where=sa.text("state = 'active'"))  # fmt: skip
    op.create_foreign_key(op.f("fk_storage_providers_credential_id_storage_credentials"), "storage_providers",
                          "storage_credentials", ["credential_id"], ["id"], ondelete="SET NULL")  # fmt: skip

    op.create_table(
        "storage_locations",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("provider_id", sa.UUID(), sa.ForeignKey("storage_providers.id", ondelete="RESTRICT"),
                  nullable=False),  # fmt: skip
        sa.Column("name", sa.String(100), nullable=False),
        sa.Column("purpose", sa.String(16), nullable=False, server_default="general"),
        sa.Column("bucket", sa.String(255)),
        sa.Column("prefix", sa.Text(), nullable=False, server_default=""),
        sa.Column("base_path", sa.Text()),
        sa.Column("mode", sa.String(16), nullable=False, server_default="read_write"),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=FALSE),
        sa.Column("quota_bytes", sa.BigInteger()),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("tier", sa.String(16), nullable=False, server_default="hot"),
        sa.Column("media_types", postgresql.ARRAY(sa.String(32)), nullable=False,
                  server_default=sa.text("'{}'::varchar[]")),  # fmt: skip
        sa.Column("storage_class", sa.String(64)),
        sa.Column("streaming_mode", sa.String(16), nullable=False, server_default="proxied"),
        sa.Column("url_expiry_s", sa.Integer(), nullable=False, server_default="300"),
        sa.Column("max_concurrency", sa.SmallInteger(), nullable=False, server_default="4"),
        sa.Column("requests_per_second", sa.Float()),
        sa.Column("cache_policy", sa.String(16), nullable=False, server_default="default"),
        sa.Column("fetch_for_analysis", sa.Boolean(), nullable=False, server_default=TRUE),
        sa.Column("pricing", postgresql.JSONB(), nullable=False, server_default=JSONB_EMPTY),
        sa.Column("thresholds", postgresql.JSONB(), nullable=False, server_default=JSONB_EMPTY),
        sa.Column("background_restricted", sa.Boolean(), nullable=False, server_default=FALSE),
        sa.Column("restricted_reason", sa.Text()),
        sa.Column("event_token_hash", sa.LargeBinary(32)),
        sa.Column("events_enabled", sa.Boolean(), nullable=False, server_default=FALSE),
        sa.Column("health_status", sa.String(16), nullable=False, server_default="unknown"),
        sa.Column("health_checked_at", sa.DateTime(timezone=True)),
        sa.Column("health_error", sa.Text()),
        sa.Column("consecutive_failures", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("unavailable_since", sa.DateTime(timezone=True)),
        sa.Column("next_probe_at", sa.DateTime(timezone=True)),
        sa.Column("used_bytes", sa.BigInteger()),
        sa.Column("object_count", sa.BigInteger()),
        sa.Column("usage_checked_at", sa.DateTime(timezone=True)),
        sa.Column("last_test_at", sa.DateTime(timezone=True)),
        sa.Column("last_test_ok", sa.Boolean()),
        _users_fk(),
        *_timestamps(),
        sa.UniqueConstraint("name", name=op.f("uq_storage_locations_name")),
        sa.CheckConstraint(_in("purpose", ("library", "general")), name=op.f("ck_storage_locations_purpose")),
        sa.CheckConstraint(_in("mode", ("read_write", "read_only")), name=op.f("ck_storage_locations_mode")),
        sa.CheckConstraint(_in("tier", ("hot", "warm", "cold", "archive")), name=op.f("ck_storage_locations_tier")),
        sa.CheckConstraint(_in("streaming_mode", ("proxied", "direct", "auto")),
                           name=op.f("ck_storage_locations_streaming_mode")),  # fmt: skip
        sa.CheckConstraint(_in("cache_policy", ("default", "always", "never")),
                           name=op.f("ck_storage_locations_cache_policy")),  # fmt: skip
        sa.CheckConstraint(_in("health_status", ("unknown", "healthy", "degraded", "unavailable")),
                           name=op.f("ck_storage_locations_health_status")),  # fmt: skip
        sa.CheckConstraint("url_expiry_s BETWEEN 30 AND 604800", name=op.f("ck_storage_locations_url_expiry")),
        sa.CheckConstraint("max_concurrency BETWEEN 1 AND 64", name=op.f("ck_storage_locations_max_concurrency")),
        sa.CheckConstraint("requests_per_second IS NULL OR requests_per_second > 0",
                           name=op.f("ck_storage_locations_requests_per_second")),  # fmt: skip
        sa.CheckConstraint("quota_bytes IS NULL OR quota_bytes > 0", name=op.f("ck_storage_locations_quota")),
    )
    op.create_index("ix_storage_locations_provider", "storage_locations", ["provider_id"])
    op.create_index("ix_storage_locations_probe", "storage_locations", ["next_probe_at"],
                    postgresql_where=sa.text("enabled"))  # fmt: skip

    op.create_table(
        "storage_capabilities",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("provider_id", sa.UUID(), sa.ForeignKey("storage_providers.id", ondelete="CASCADE"),
                  nullable=False),  # fmt: skip
        sa.Column("location_id", sa.UUID(), sa.ForeignKey("storage_locations.id", ondelete="CASCADE")),
        sa.Column("capability", sa.String(32), nullable=False),
        sa.Column("supported", sa.Boolean(), nullable=False),
        sa.Column("source", sa.String(16), nullable=False),
        sa.Column("detail", sa.Text()),
        sa.Column("checked_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(_in("source", ("declared", "detected", "override")),
                           name=op.f("ck_storage_capabilities_source")),  # fmt: skip
        sa.UniqueConstraint("provider_id", "location_id", "capability", name="uq_storage_capabilities_scope",
                            postgresql_nulls_not_distinct=True),  # fmt: skip
    )

    op.create_table(
        "storage_routing_rules",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("name", sa.String(200), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=TRUE),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        sa.Column("action", sa.String(16), nullable=False),
        sa.Column("content_type", sa.String(32), nullable=False),
        sa.Column("conditions", postgresql.JSONB()),
        sa.Column("location_id", sa.UUID(), sa.ForeignKey("storage_locations.id", ondelete="RESTRICT"),
                  nullable=False),  # fmt: skip
        sa.Column("role", sa.String(16)),
        sa.Column("schedule", sa.String(16)),
        sa.Column("options", postgresql.JSONB(), nullable=False, server_default=JSONB_EMPTY),
        sa.Column("last_run_at", sa.DateTime(timezone=True)),
        _users_fk(),
        *_timestamps(),
        sa.CheckConstraint(_in("action", ("place", "replicate", "migrate")), name=op.f("ck_storage_routing_rules_action")),
        sa.CheckConstraint(_in("content_type", ROUTABLE), name=op.f("ck_storage_routing_rules_content_type")),
        sa.CheckConstraint("role IS NULL OR " + _in("role", ("secondary", "backup", "replica")),
                           name=op.f("ck_storage_routing_rules_role")),  # fmt: skip
        sa.CheckConstraint("schedule IS NULL OR " + _in("schedule", ("on_import", "hourly", "daily", "weekly")),
                           name=op.f("ck_storage_routing_rules_schedule")),  # fmt: skip
    )
    op.create_index("ix_storage_routing_rules_order", "storage_routing_rules", ["action", "enabled", "priority"])

    for table, states, extra in (
        ("storage_migration_jobs", JOB_STATES,
         [sa.Column("delete_source", sa.Boolean(), nullable=False, server_default=FALSE)]),
        ("storage_replication_jobs", REPLICATION_STATES,
         [sa.Column("role", sa.String(16), nullable=False, server_default="replica")]),
    ):  # fmt: skip
        checks = [
            sa.CheckConstraint(_in("state", states), name=op.f(f"ck_{table}_state")),
            sa.CheckConstraint(_in("verify", ("checksum", "size")), name=op.f(f"ck_{table}_verify")),
            sa.CheckConstraint(_in("trigger", ("manual", "rule", "flow", "on_import")), name=op.f(f"ck_{table}_trigger")),
        ]
        if table == "storage_replication_jobs":
            checks.append(sa.CheckConstraint(_in("role", ("secondary", "backup", "replica")), name=op.f(f"ck_{table}_role")))
        op.create_table(
            table,
            sa.Column("id", sa.UUID(), primary_key=True),
            sa.Column("name", sa.String(200)),
            sa.Column("state", sa.String(24), nullable=False, server_default="estimating"),
            sa.Column("selection", postgresql.JSONB(), nullable=False),
            sa.Column("destination_location_id", sa.UUID(), sa.ForeignKey("storage_locations.id", ondelete="SET NULL")),
            sa.Column("verify", sa.String(16), nullable=False, server_default="checksum"),
            sa.Column("schedule_at", sa.DateTime(timezone=True)),
            sa.Column("rule_id", sa.UUID(), sa.ForeignKey("storage_routing_rules.id", ondelete="SET NULL")),
            sa.Column("trigger", sa.String(16), nullable=False, server_default="manual"),
            sa.Column("items_total", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("items_done", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("items_failed", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("items_skipped", sa.Integer(), nullable=False, server_default="0"),
            sa.Column("bytes_total", sa.BigInteger(), nullable=False, server_default="0"),
            sa.Column("bytes_done", sa.BigInteger(), nullable=False, server_default="0"),
            sa.Column("estimate", postgresql.JSONB()),
            sa.Column("error", sa.Text()),
            _users_fk(),
            sa.Column("worker_id", sa.String(128)),
            sa.Column("heartbeat_at", sa.DateTime(timezone=True)),
            sa.Column("started_at", sa.DateTime(timezone=True)),
            sa.Column("finished_at", sa.DateTime(timezone=True)),
            *_timestamps(),
            *extra,
            *checks,
        )
        op.create_index(f"ix_{table}_state", table, ["state", "schedule_at"])
        op.create_index(f"ix_{table}_created", table, ["created_at"])

    op.create_table(
        "storage_job_items",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("migration_job_id", sa.UUID(), sa.ForeignKey("storage_migration_jobs.id", ondelete="CASCADE")),
        sa.Column("replication_job_id", sa.UUID(), sa.ForeignKey("storage_replication_jobs.id", ondelete="CASCADE")),
        sa.Column("asset_type", sa.String(16), nullable=False),
        sa.Column("asset_id", sa.UUID(), nullable=False),
        sa.Column("source_location_id", sa.UUID(), sa.ForeignKey("storage_locations.id", ondelete="SET NULL")),
        sa.Column("source_key", sa.Text(), nullable=False),
        sa.Column("dest_location_id", sa.UUID(), sa.ForeignKey("storage_locations.id", ondelete="SET NULL")),
        sa.Column("dest_key", sa.Text()),
        sa.Column("size_bytes", sa.BigInteger()),
        sa.Column("state", sa.String(16), nullable=False, server_default="pending"),
        sa.Column("attempts", sa.SmallInteger(), nullable=False, server_default="0"),
        sa.Column("checksum_sha256", sa.LargeBinary(32)),
        sa.Column("error", sa.Text()),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(_in("asset_type", ASSET_TYPES), name=op.f("ck_storage_job_items_asset_type")),
        sa.CheckConstraint(_in("state", ("pending", "copying", "verifying", "switching", "done", "skipped", "failed",
                                         "rolled_back")), name=op.f("ck_storage_job_items_state")),  # fmt: skip
        sa.CheckConstraint("(migration_job_id IS NULL) <> (replication_job_id IS NULL)",
                           name=op.f("ck_storage_job_items_one_job")),  # fmt: skip
    )
    op.create_index("ix_storage_job_items_migration", "storage_job_items", ["migration_job_id", "state"])
    op.create_index("ix_storage_job_items_replication", "storage_job_items", ["replication_job_id", "state"])

    op.create_table(
        "media_asset_locations",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("asset_type", sa.String(16), nullable=False),
        sa.Column("asset_id", sa.UUID(), nullable=False),
        sa.Column("location_id", sa.UUID(), sa.ForeignKey("storage_locations.id", ondelete="RESTRICT"),
                  nullable=False),  # fmt: skip
        sa.Column("object_key", sa.Text(), nullable=False),
        sa.Column("object_version", sa.String(200)),
        sa.Column("etag", sa.String(200)),
        sa.Column("checksum_sha256", sa.LargeBinary(32)),
        sa.Column("size_bytes", sa.BigInteger()),
        sa.Column("role", sa.String(16), nullable=False),
        sa.Column("preferred_for_streaming", sa.Boolean(), nullable=False, server_default=FALSE),
        sa.Column("state", sa.String(16), nullable=False, server_default="present"),
        sa.Column("storage_class", sa.String(64)),
        sa.Column("restore_requested_at", sa.DateTime(timezone=True)),
        sa.Column("restore_expires_at", sa.DateTime(timezone=True)),
        sa.Column("verified_at", sa.DateTime(timezone=True)),
        sa.Column("verify_ok", sa.Boolean()),
        sa.Column("last_seen_at", sa.DateTime(timezone=True)),
        sa.Column("job_item_id", sa.UUID(), sa.ForeignKey("storage_job_items.id", ondelete="SET NULL")),
        *_timestamps(),
        sa.CheckConstraint(_in("asset_type", ASSET_TYPES), name=op.f("ck_media_asset_locations_asset_type")),
        sa.CheckConstraint(_in("role", ("secondary", "backup", "replica", "archive")),
                           name=op.f("ck_media_asset_locations_role")),  # fmt: skip
        sa.CheckConstraint(_in("state", ("copying", "present", "missing", "archived", "restoring", "failed",
                                         "deleted")), name=op.f("ck_media_asset_locations_state")),  # fmt: skip
    )
    op.create_index("uq_media_asset_locations_asset", "media_asset_locations",
                    ["asset_type", "asset_id", "location_id"], unique=True)  # fmt: skip
    op.create_index("uq_media_asset_locations_key", "media_asset_locations", ["location_id", "object_key"],
                    unique=True, postgresql_where=sa.text("state <> 'deleted'"))  # fmt: skip

    op.create_table(
        "storage_integrity_checks",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("asset_type", sa.String(16), nullable=False),
        sa.Column("asset_id", sa.UUID(), nullable=False),
        sa.Column("location_id", sa.UUID(), sa.ForeignKey("storage_locations.id", ondelete="SET NULL")),
        sa.Column("object_key", sa.Text(), nullable=False),
        sa.Column("method", sa.String(24), nullable=False),
        sa.Column("expected", sa.Text()),
        sa.Column("actual", sa.Text()),
        sa.Column("result", sa.String(16), nullable=False),
        sa.Column("detail", sa.Text()),
        sa.Column("job_item_id", sa.UUID(), sa.ForeignKey("storage_job_items.id", ondelete="SET NULL")),
        sa.Column("checked_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint(_in("asset_type", ASSET_TYPES), name=op.f("ck_storage_integrity_checks_asset_type")),
        sa.CheckConstraint(_in("method", ("sha256", "provider_checksum", "content_md5", "size")),
                           name=op.f("ck_storage_integrity_checks_method")),  # fmt: skip
        sa.CheckConstraint(_in("result", ("ok", "mismatch", "missing", "error", "skipped")),
                           name=op.f("ck_storage_integrity_checks_result")),  # fmt: skip
    )
    op.create_index("ix_storage_integrity_checks_location", "storage_integrity_checks", ["location_id", "checked_at"])
    op.create_index("ix_storage_integrity_checks_result", "storage_integrity_checks", ["result", "checked_at"])
    op.create_index("ix_storage_integrity_checks_asset", "storage_integrity_checks", ["asset_type", "asset_id"])

    op.create_table(
        "storage_usage_records",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("location_id", sa.UUID(), sa.ForeignKey("storage_locations.id", ondelete="CASCADE"),
                  nullable=False),  # fmt: skip
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("stored_bytes", sa.BigInteger()),
        sa.Column("object_count", sa.BigInteger()),
        *(sa.Column(name, sa.BigInteger(), nullable=False, server_default="0") for name in (
            "uploaded_bytes", "downloaded_bytes", "requests_class_a", "requests_class_b", "cache_hits",
            "cache_misses", "replication_bytes", "migration_bytes")),  # fmt: skip
    )
    op.create_index("uq_storage_usage_records_day", "storage_usage_records", ["location_id", "day"], unique=True)

    op.create_table(
        "storage_health_records",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("location_id", sa.UUID(), sa.ForeignKey("storage_locations.id", ondelete="CASCADE"),
                  nullable=False),  # fmt: skip
        sa.Column("checked_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("ok", sa.Boolean(), nullable=False),
        sa.Column("latency_ms", sa.Integer()),
        sa.Column("error_kind", sa.String(32)),
        sa.Column("message", sa.Text()),
    )
    op.create_index("ix_storage_health_records_location", "storage_health_records", ["location_id", "checked_at"])
    op.create_index("ix_storage_health_records_checked", "storage_health_records", ["checked_at"])

    op.create_table(
        "cache_policies",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("kind", sa.String(16), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False, server_default=TRUE),
        sa.Column("target_id", sa.UUID()),
        sa.Column("params", postgresql.JSONB(), nullable=False, server_default=JSONB_EMPTY),
        sa.Column("location_id", sa.UUID(), sa.ForeignKey("storage_locations.id", ondelete="CASCADE")),
        sa.Column("priority", sa.Integer(), nullable=False, server_default="100"),
        _users_fk(),
        *_timestamps(),
        sa.CheckConstraint(_in("kind", ("frequent", "favorites", "playlist", "artist", "album", "recent")),
                           name=op.f("ck_cache_policies_kind")),  # fmt: skip
    )

    op.create_table(
        "cache_entries",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("asset_type", sa.String(16), nullable=False),
        sa.Column("asset_id", sa.UUID(), nullable=False),
        sa.Column("source_location_id", sa.UUID(), sa.ForeignKey("storage_locations.id", ondelete="RESTRICT"),
                  nullable=False),  # fmt: skip
        sa.Column("source_key", sa.Text(), nullable=False),
        sa.Column("source_etag", sa.String(200)),
        sa.Column("source_version", sa.String(200)),
        sa.Column("relative_path", sa.Text(), nullable=False),
        sa.Column("size_bytes", sa.BigInteger()),
        sa.Column("state", sa.String(16), nullable=False, server_default="downloading"),
        sa.Column("pinned", sa.Boolean(), nullable=False, server_default=FALSE),
        _users_fk("pinned_by_id"),
        sa.Column("pinned_at", sa.DateTime(timezone=True)),
        sa.Column("policy_id", sa.UUID(), sa.ForeignKey("cache_policies.id", ondelete="SET NULL")),
        sa.Column("reason", sa.String(64)),
        sa.Column("hits", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("last_access_at", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint(_in("asset_type", ASSET_TYPES), name=op.f("ck_cache_entries_asset_type")),
        sa.CheckConstraint(_in("state", ("downloading", "ready", "failed")), name=op.f("ck_cache_entries_state")),
    )
    op.create_index("uq_cache_entries_asset", "cache_entries", ["asset_type", "asset_id"], unique=True)
    op.create_index("ix_cache_entries_access", "cache_entries", ["state", "last_access_at"])
    op.create_index("ix_cache_entries_location", "cache_entries", ["source_location_id"])

    # --- columns on existing tables ------------------------------------------------------------------------------
    def location_fk(table: str) -> None:
        op.add_column(table, sa.Column("storage_location_id", sa.UUID()))
        op.create_foreign_key(op.f(f"fk_{table}_storage_location_id_storage_locations"), table,
                              "storage_locations", ["storage_location_id"], ["id"], ondelete="RESTRICT")  # fmt: skip

    location_fk("library_roots")
    op.add_column("audio_files", sa.Column("object_etag", sa.String(200)))
    op.add_column("audio_files", sa.Column("object_version", sa.String(200)))
    location_fk("video_files")
    op.add_column("video_files", sa.Column("object_etag", sa.String(200)))
    location_fk("artwork")
    location_fk("backup_records")
    op.add_column("backup_records", sa.Column("object_key", sa.Text()))
    location_fk("duplicate_backups")
    op.add_column("duplicate_backups", sa.Column("object_key", sa.Text()))

    # --- the built-in provider, and a local location for every existing library root -----------------------------
    conn = op.get_bind()
    conn.execute(
        sa.text("INSERT INTO storage_providers (id, name, kind, flavor, builtin) "
                "VALUES (CAST(:id AS uuid), :name, 'local', 'disk', true)"),  # fmt: skip
        {"id": BUILTIN_PROVIDER_ID, "name": BUILTIN_PROVIDER_NAME},
    )
    taken: set[str] = set()
    roots = conn.execute(sa.text("SELECT id, name, path, read_only FROM library_roots ORDER BY created_at, id")).all()
    for root_id, root_name, root_path, read_only in roots:
        base = (root_name or "Library").strip()[:90] or "Library"
        name, counter = base, 2
        while name.casefold() in taken:
            name = f"{base} ({counter})"
            counter += 1
        taken.add(name.casefold())
        location_id = _uuid7()
        conn.execute(
            sa.text(
                "INSERT INTO storage_locations (id, provider_id, name, purpose, prefix, base_path, mode, enabled, "
                "health_status, health_checked_at) VALUES (CAST(:id AS uuid), CAST(:provider AS uuid), :name, "
                "'library', '', :path, :mode, true, 'healthy', now())"
            ),
            {"id": location_id, "provider": BUILTIN_PROVIDER_ID, "name": name, "path": root_path,
             "mode": "read_only" if read_only else "read_write"},  # fmt: skip
        )
        conn.execute(
            sa.text("UPDATE library_roots SET storage_location_id = CAST(:loc AS uuid) WHERE id = :root"),
            {"loc": location_id, "root": root_id},
        )
    op.alter_column("library_roots", "storage_location_id", nullable=False)
    op.create_unique_constraint(op.f("uq_library_roots_storage_location_id"), "library_roots", ["storage_location_id"])


def downgrade() -> None:
    op.drop_constraint(op.f("uq_library_roots_storage_location_id"), "library_roots", type_="unique")
    for table in ("duplicate_backups", "backup_records", "artwork", "video_files", "library_roots"):
        op.drop_constraint(op.f(f"fk_{table}_storage_location_id_storage_locations"), table, type_="foreignkey")
        op.drop_column(table, "storage_location_id")
    op.drop_column("duplicate_backups", "object_key")
    op.drop_column("backup_records", "object_key")
    op.drop_column("video_files", "object_etag")
    op.drop_column("audio_files", "object_version")
    op.drop_column("audio_files", "object_etag")

    for table in ("cache_entries", "cache_policies", "storage_health_records", "storage_usage_records",
                  "storage_integrity_checks", "media_asset_locations", "storage_job_items",
                  "storage_replication_jobs", "storage_migration_jobs", "storage_routing_rules",
                  "storage_capabilities", "storage_locations"):  # fmt: skip
        op.drop_table(table)
    op.drop_constraint(op.f("fk_storage_providers_credential_id_storage_credentials"), "storage_providers",
                       type_="foreignkey")  # fmt: skip
    op.drop_table("storage_credentials")
    op.drop_table("storage_providers")
    op.execute(
        sa.text("DELETE FROM role_permissions WHERE permission_code = :code").bindparams(code=PERMISSION[0])
    )
    op.execute(sa.text("DELETE FROM permissions WHERE code = :code").bindparams(code=PERMISSION[0]))
