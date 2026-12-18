"""insights (Phase 43, Sonara Insights, spec §58): dashboards, reports with recipients and runs, saved filters, exports,
shares, links without an account, the analytics profile, achievements, the ledger of things that happen once, stored
answers of modules and jobs

* Fourteen new ``insights_*`` tables (docs/DATABASE.md "Insights"). None holds listening.
* ``widget_tokens``: ``kind`` (a statistics card beside Now Playing) and ``expires_at``.
* ``vault_recycle_bin.entity_type`` allows ``insights_dashboard`` and ``insights_report``; ``vault_deletion_records.kind``
  allows ``insights_data`` and ``listening_selection``.
* ``insights.use`` goes to admin, library_manager and user. Custom roles don't get it.

Revision ID: 0103
Revises: 0102
Create Date: 2027-01-01 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0103"
down_revision: str | None = "0102"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

PERMISSION = (
    "insights.use",
    "Create dashboards, reports and exports and share statistics (Sonara Insights).",
)
PERMISSION_ROLES = ("admin", "library_manager", "user")

OLD_BIN_ENTITIES = ("track", "album", "artist", "audio_file", "playlist", "playlist_folder", "collection",
                    "collection_profile", "quality_profile", "flow_workflow", "tag", "genre", "followed_artist",
                    "source_subscription", "blend")  # fmt: skip
OLD_DELETION_KINDS = ("user", "listening_history", "watch_data", "entity_purge", "track_purge", "file_purge",
                      "timemachine_data", "blend_membership", "blend_data")  # fmt: skip
# (table, column = constraint name, old values, what is new)
WIDENED = (
    ("vault_recycle_bin", "entity_type", OLD_BIN_ENTITIES, ("insights_dashboard", "insights_report")),
    ("vault_deletion_records", "kind", OLD_DELETION_KINDS, ("insights_data", "listening_selection")),
)
NEW_TABLES = (
    "insights_share_recipients",
    "insights_report_runs",
    "insights_report_recipients",
    "insights_extension_results",
    "insights_shares",
    "insights_reports",
    "insights_profiles",
    "insights_links",
    "insights_ledger",
    "insights_jobs",
    "insights_filters",
    "insights_exports",
    "insights_dashboards",
    "insights_achievements",
)  # in the order they can be dropped


def _swap_check(table: str, column: str, values: tuple[str, ...]) -> None:
    op.drop_constraint(op.f(f"ck_{table}_{column}"), table, type_="check")
    op.create_check_constraint(
        op.f(f"ck_{table}_{column}"), table, f"{column} IN ({', '.join(repr(v) for v in values)})"
    )


def upgrade() -> None:
    permissions = sa.table("permissions", sa.column("code", sa.String), sa.column("description", sa.Text))
    code, description = PERMISSION
    op.bulk_insert(permissions, [{"code": code, "description": description}])
    for role in PERMISSION_ROLES:
        op.execute(
            sa.text(
                "INSERT INTO role_permissions (role_id, permission_code) SELECT id, :code FROM roles "
                "WHERE code = :role ON CONFLICT DO NOTHING"
            ).bindparams(code=code, role=role)
        )
    for table, column, old, new in WIDENED:
        _swap_check(table, column, (*old, *new))

    op.create_table(
        "insights_achievements",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("key", sa.String(length=64), nullable=False),
        sa.Column("subject_key", sa.String(length=120), server_default="", nullable=False),
        sa.Column("reached_on", sa.Date(), nullable=False),
        sa.Column("value", sa.Double(), nullable=True),
        sa.Column("basis", sa.String(length=16), server_default="native", nullable=False),
        sa.Column(
            "data",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("seen_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("basis IN ('native', 'history')", name=op.f("ck_insights_achievements_basis")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_insights_achievements_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_insights_achievements")),
        sa.UniqueConstraint(
            "user_id", "key", "subject_key", name="uq_insights_achievements_user_key_subject"
        ),
    )
    op.create_index(
        "ix_insights_achievements_reached", "insights_achievements", ["user_id", "reached_on"], unique=False
    )
    op.create_table(
        "insights_dashboards",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=1000), server_default="", nullable=False),
        sa.Column("icon", sa.String(length=40), nullable=True),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("position", sa.Integer(), server_default="0", nullable=False),
        sa.Column("is_default", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("template_key", sa.String(length=64), nullable=True),
        sa.Column("origin", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_insights_dashboards_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_insights_dashboards")),
    )
    op.create_index(
        "ix_insights_dashboards_user", "insights_dashboards", ["user_id", "position"], unique=False
    )
    op.create_index(
        "uq_insights_dashboards_default",
        "insights_dashboards",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("is_default"),
    )
    op.create_table(
        "insights_exports",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("format", sa.String(length=8), nullable=False),
        sa.Column(
            "params",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("status", sa.String(length=16), server_default="queued", nullable=False),
        sa.Column("filename", sa.String(length=200), nullable=True),
        sa.Column("size_bytes", sa.BigInteger(), nullable=True),
        sa.Column("sha256", sa.String(length=64), nullable=True),
        sa.Column("error", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
        sa.Column(
            "permissions",
            postgresql.ARRAY(sa.String(length=64)),
            server_default=sa.text("'{}'::character varying[]"),
            nullable=False,
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "format IN ('csv', 'json', 'jsonl', 'png', 'svg', 'pdf')", name=op.f("ck_insights_exports_format")
        ),
        sa.CheckConstraint(
            "kind IN ('history', 'query', 'report', 'comparison', 'taste', 'library', 'administrative')",
            name=op.f("ck_insights_exports_kind"),
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'ready', 'failed', 'cancelled', 'expired')",
            name=op.f("ck_insights_exports_status"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_insights_exports_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_insights_exports")),
    )
    op.create_index(
        "ix_insights_exports_expires",
        "insights_exports",
        ["expires_at"],
        unique=False,
        postgresql_where=sa.text("expires_at IS NOT NULL"),
    )
    op.create_index("ix_insights_exports_user", "insights_exports", ["user_id", "created_at"], unique=False)
    op.create_table(
        "insights_filters",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("dataset", sa.String(length=64), nullable=False),
        sa.Column(
            "tree",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_insights_filters_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_insights_filters")),
        sa.UniqueConstraint("user_id", "name", name="uq_insights_filters_user_name"),
    )
    op.create_table(
        "insights_jobs",
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="queued", nullable=False),
        sa.Column("job_key", sa.String(length=200), nullable=True),
        sa.Column("origin", sa.String(length=16), server_default="user", nullable=False),
        sa.Column("permission", sa.String(length=64), nullable=True),
        sa.Column("priority", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("step", sa.String(length=32), nullable=True),
        sa.Column(
            "progress",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "params",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "result",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("failures", sa.Integer(), server_default="0", nullable=False),
        sa.Column("waiting_for", sa.String(length=32), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("worker_id", sa.String(length=128), nullable=True),
        sa.Column("heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancel_requested", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("requested_by_id", sa.UUID(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "kind IN ('query', 'report', 'export', 'recount', 'achievements', 'extension', 'snapshot', 'playlist', 'cleanup', 'validate')",
            name=op.f("ck_insights_jobs_kind"),
        ),
        sa.CheckConstraint(
            "origin IN ('user', 'system', 'schedule', 'flow')", name=op.f("ck_insights_jobs_origin")
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'waiting', 'completed', 'failed', 'cancelled')",
            name=op.f("ck_insights_jobs_status"),
        ),
        sa.ForeignKeyConstraint(
            ["requested_by_id"],
            ["users.id"],
            name=op.f("fk_insights_jobs_requested_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_insights_jobs_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_insights_jobs")),
    )
    op.create_index("ix_insights_jobs_created", "insights_jobs", ["created_at"], unique=False)
    op.create_index("ix_insights_jobs_status", "insights_jobs", ["status", "next_attempt_at"], unique=False)
    op.create_index("ix_insights_jobs_user", "insights_jobs", ["user_id", "created_at"], unique=False)
    op.create_index(
        "uq_insights_jobs_active_key",
        "insights_jobs",
        ["job_key"],
        unique=True,
        postgresql_where=sa.text("job_key IS NOT NULL AND status IN ('queued', 'running', 'waiting')"),
    )
    op.create_table(
        "insights_ledger",
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("kind", sa.String(length=40), nullable=False),
        sa.Column("subject_key", sa.String(length=120), server_default="", nullable=False),
        sa.Column("period_key", sa.String(length=32), server_default="", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_insights_ledger_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_insights_ledger")),
        sa.UniqueConstraint(
            "user_id",
            "kind",
            "subject_key",
            "period_key",
            name="uq_insights_ledger_once",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index("ix_insights_ledger_created", "insights_ledger", ["created_at"], unique=False)
    op.create_table(
        "insights_links",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("label", sa.String(length=120), server_default="", nullable=False),
        sa.Column("token_hash", sa.LargeBinary(length=32), nullable=False),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("snapshot", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
        sa.Column("mode", sa.String(length=16), server_default="snapshot", nullable=False),
        sa.Column("delay_days", sa.SmallInteger(), server_default="1", nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_on", sa.Date(), nullable=True),
        sa.Column("uses", sa.Integer(), server_default="0", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "kind IN ('profile', 'report', 'card', 'blend')", name=op.f("ck_insights_links_kind")
        ),
        sa.CheckConstraint("mode IN ('snapshot', 'live')", name=op.f("ck_insights_links_mode")),
        sa.CheckConstraint("delay_days BETWEEN 0 AND 365", name=op.f("ck_insights_links_delay_days")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_insights_links_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_insights_links")),
    )
    op.create_index("ix_insights_links_user", "insights_links", ["user_id", "created_at"], unique=False)
    op.create_index("uq_insights_links_token", "insights_links", ["token_hash"], unique=True)
    op.create_table(
        "insights_profiles",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("visibility", sa.String(length=16), server_default="private", nullable=False),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "visibility IN ('private', 'unlisted', 'public')", name=op.f("ck_insights_profiles_visibility")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_insights_profiles_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_insights_profiles")),
    )
    op.create_table(
        "insights_reports",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=120), nullable=False),
        sa.Column("description", sa.String(length=1000), server_default="", nullable=False),
        sa.Column("scope", sa.String(length=16), server_default="personal", nullable=False),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("schedule", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "delivery",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "formats",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("keep_runs", sa.Integer(), server_default="12", nullable=False),
        sa.Column("last_run_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("scope IN ('personal', 'administrative')", name=op.f("ck_insights_reports_scope")),
        sa.CheckConstraint("keep_runs BETWEEN 1 AND 500", name=op.f("ck_insights_reports_keep_runs")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_insights_reports_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_insights_reports")),
    )
    op.create_index("ix_insights_reports_user", "insights_reports", ["user_id", "created_at"], unique=False)
    op.create_table(
        "insights_shares",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column(
            "data",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column(
            "permissions",
            postgresql.ARRAY(sa.String(length=64)),
            server_default=sa.text("'{}'::character varying[]"),
            nullable=False,
        ),
        sa.Column("role", sa.String(length=40), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "kind IN ('report', 'dashboard', 'setup', 'card')", name=op.f("ck_insights_shares_kind")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_insights_shares_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_insights_shares")),
    )
    op.create_index(
        "ix_insights_shares_role",
        "insights_shares",
        ["role"],
        unique=False,
        postgresql_where=sa.text("role IS NOT NULL"),
    )
    op.create_index("ix_insights_shares_user", "insights_shares", ["user_id", "created_at"], unique=False)
    op.create_table(
        "insights_extension_results",
        sa.Column("module_id", sa.String(length=64), nullable=False),
        sa.Column("extension_key", sa.String(length=64), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("params_hash", sa.String(length=64), server_default="", nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("data", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
        sa.Column("error", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
        sa.Column("computed_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "kind IN ('metric', 'dimension', 'report', 'widget', 'billing', 'export')",
            name=op.f("ck_insights_extension_results_kind"),
        ),
        sa.ForeignKeyConstraint(
            ["module_id"],
            ["modules.id"],
            name=op.f("fk_insights_extension_results_module_id_modules"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_insights_extension_results_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_insights_extension_results")),
        sa.UniqueConstraint(
            "module_id",
            "extension_key",
            "user_id",
            "params_hash",
            name="uq_insights_extension_results_asked",
            postgresql_nulls_not_distinct=True,
        ),
    )
    op.create_index(
        "ix_insights_extension_results_expires", "insights_extension_results", ["expires_at"], unique=False
    )
    op.create_table(
        "insights_report_recipients",
        sa.Column("report_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="active", nullable=False),
        sa.Column("added_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('active', 'declined')", name=op.f("ck_insights_report_recipients_status")
        ),
        sa.ForeignKeyConstraint(
            ["report_id"],
            ["insights_reports.id"],
            name=op.f("fk_insights_report_recipients_report_id_insights_reports"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_insights_report_recipients_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("report_id", "user_id", name=op.f("pk_insights_report_recipients")),
    )
    op.create_index(
        "ix_insights_report_recipients_user", "insights_report_recipients", ["user_id"], unique=False
    )
    op.create_table(
        "insights_report_runs",
        sa.Column("report_id", sa.UUID(), nullable=True),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("scope", sa.String(length=16), server_default="personal", nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="queued", nullable=False),
        sa.Column(
            "period",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("data", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
        sa.Column(
            "warnings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("error", postgresql.JSONB(none_as_null=True, astext_type=sa.Text()), nullable=True),
        sa.Column(
            "origin",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("calculation_version", sa.Integer(), nullable=False),
        sa.Column(
            "permissions",
            postgresql.ARRAY(sa.String(length=64)),
            server_default=sa.text("'{}'::character varying[]"),
            nullable=False,
        ),
        sa.Column("keep", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "scope IN ('personal', 'administrative')", name=op.f("ck_insights_report_runs_scope")
        ),
        sa.CheckConstraint(
            "status IN ('queued', 'running', 'ready', 'failed', 'cancelled')",
            name=op.f("ck_insights_report_runs_status"),
        ),
        sa.ForeignKeyConstraint(
            ["report_id"],
            ["insights_reports.id"],
            name=op.f("fk_insights_report_runs_report_id_insights_reports"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_insights_report_runs_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_insights_report_runs")),
    )
    op.create_index(
        "ix_insights_report_runs_report", "insights_report_runs", ["report_id", "created_at"], unique=False
    )
    op.create_index(
        "ix_insights_report_runs_user", "insights_report_runs", ["user_id", "created_at"], unique=False
    )
    op.create_table(
        "insights_share_recipients",
        sa.Column("share_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.ForeignKeyConstraint(
            ["share_id"],
            ["insights_shares.id"],
            name=op.f("fk_insights_share_recipients_share_id_insights_shares"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_insights_share_recipients_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("share_id", "user_id", name=op.f("pk_insights_share_recipients")),
    )
    op.create_index(
        "ix_insights_share_recipients_user", "insights_share_recipients", ["user_id"], unique=False
    )
    op.add_column(
        "widget_tokens", sa.Column("kind", sa.String(length=24), server_default="now_playing", nullable=False)
    )
    op.add_column("widget_tokens", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))
    op.create_check_constraint(
        op.f("ck_widget_tokens_kind"), "widget_tokens", "kind IN ('now_playing', 'insights_card')"
    )


def downgrade() -> None:
    # What the running feature wrote elsewhere goes with it (older versions don't know these names).
    op.execute("DELETE FROM scheduled_tasks WHERE task_name LIKE 'insights.%'")
    op.execute("DELETE FROM system_settings WHERE key = 'insights'")
    op.execute("DELETE FROM notifications WHERE category = 'insights'")
    op.execute("UPDATE webhooks SET categories = array_remove(categories, 'insights')")
    op.execute(
        "UPDATE user_preferences SET muted_notifications = array_remove(muted_notifications, 'insights'), "
        "preferences = preferences - 'insights'"
    )
    op.execute("DELETE FROM widget_tokens WHERE kind <> 'now_playing'")
    op.execute("DELETE FROM vault_recycle_bin WHERE entity_type IN ('insights_dashboard', 'insights_report')")
    # a deletion of chosen plays was carried out; without its record an older backup would bring them back, but older
    # versions can't read it
    op.execute("DELETE FROM vault_deletion_records WHERE kind IN ('insights_data', 'listening_selection')")
    for table, column, old, _ in WIDENED:
        _swap_check(table, column, old)
    op.drop_constraint(op.f("ck_widget_tokens_kind"), "widget_tokens", type_="check")
    op.drop_column("widget_tokens", "expires_at")
    op.drop_column("widget_tokens", "kind")
    for table in NEW_TABLES:
        op.drop_table(table)
    op.execute(
        sa.text("DELETE FROM role_permissions WHERE permission_code = :code").bindparams(code=PERMISSION[0])
    )
    op.execute(sa.text("DELETE FROM permissions WHERE code = :code").bindparams(code=PERMISSION[0]))
