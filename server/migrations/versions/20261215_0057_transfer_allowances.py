"""transfer allowances (Phase 34): allowances with ordered exhaustion actions, their persistent counters, protective
actions against abnormal usage, and the per-location "may serve as a paid fallback" flag

Nothing is created for existing installations: no allowance, no protective action, and every location keeps
paid_fallback off, so streaming behaves exactly as before.

Revision ID: 0057
Revises: 0056
Create Date: 2026-12-15 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0057"
down_revision: str | None = "0056"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


SCOPES = ("installation", "role", "user", "device", "provider", "location", "library", "media_type")
PROTECTIVE_ACTIONS = (
    "notify",
    "reduce_concurrency",
    "disable_prefetch",
    "suspend_cloud",
    "require_reauth",
    "force_proxy",
    "restrict_account",
)


def upgrade() -> None:
    op.add_column(
        "storage_locations",
        sa.Column("paid_fallback", sa.Boolean(), server_default=sa.text("false"), nullable=False),
    )
    op.create_table(
        "transfer_allowances",
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("scope", sa.String(length=16), nullable=False),
        sa.Column("scope_id", sa.UUID(), nullable=True),
        sa.Column("media_type", sa.String(length=16), nullable=True),
        sa.Column("per_user", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("traffic_class", sa.String(length=16), server_default="interactive", nullable=False),
        sa.Column("deliveries", sa.String(length=16), server_default="cloud", nullable=False),
        sa.Column("period", sa.String(length=16), server_default="month", nullable=False),
        sa.Column("transfer_bytes", sa.BigInteger(), nullable=True),
        sa.Column("emergency_bytes", sa.BigInteger(), nullable=True),
        sa.Column("requests_per_minute", sa.Integer(), nullable=True),
        sa.Column("requests_per_period", sa.BigInteger(), nullable=True),
        sa.Column("max_streams", sa.SmallInteger(), nullable=True),
        sa.Column("max_rate_kbps", sa.Integer(), nullable=True),
        sa.Column("low_percent", sa.SmallInteger(), server_default="20", nullable=False),
        sa.Column("reduced_quality", sa.String(length=16), server_default="data_saver", nullable=False),
        sa.Column("actions", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"),
                  nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(_in("scope", SCOPES), name=op.f("ck_transfer_allowances_scope")),
        sa.CheckConstraint(_in("traffic_class", ("interactive", "offline", "all")),
                           name=op.f("ck_transfer_allowances_traffic_class")),
        sa.CheckConstraint(_in("deliveries", ("cloud", "all")), name=op.f("ck_transfer_allowances_deliveries")),
        sa.CheckConstraint(_in("period", ("day", "week", "month", "billing")),
                           name=op.f("ck_transfer_allowances_period")),
        sa.CheckConstraint(_in("reduced_quality", ("high", "standard", "data_saver")),
                           name=op.f("ck_transfer_allowances_reduced_quality")),
        sa.CheckConstraint("media_type IS NULL OR " + _in("media_type", ("audio", "video")),
                           name=op.f("ck_transfer_allowances_media_type")),
        sa.CheckConstraint(
            "(scope = 'installation' AND scope_id IS NULL AND media_type IS NULL)"
            " OR (scope = 'media_type' AND scope_id IS NULL AND media_type IS NOT NULL)"
            " OR (scope NOT IN ('installation', 'media_type') AND scope_id IS NOT NULL AND media_type IS NULL)",
            name=op.f("ck_transfer_allowances_scope_target"),
        ),
        sa.CheckConstraint("transfer_bytes IS NULL OR transfer_bytes > 0",
                           name=op.f("ck_transfer_allowances_transfer_bytes")),
        sa.CheckConstraint("emergency_bytes IS NULL OR emergency_bytes > 0",
                           name=op.f("ck_transfer_allowances_emergency_bytes")),
        sa.CheckConstraint("requests_per_minute IS NULL OR requests_per_minute > 0",
                           name=op.f("ck_transfer_allowances_requests_per_minute")),
        sa.CheckConstraint("requests_per_period IS NULL OR requests_per_period > 0",
                           name=op.f("ck_transfer_allowances_requests_per_period")),
        sa.CheckConstraint("max_streams IS NULL OR max_streams > 0", name=op.f("ck_transfer_allowances_max_streams")),
        sa.CheckConstraint("max_rate_kbps IS NULL OR max_rate_kbps >= 64",
                           name=op.f("ck_transfer_allowances_max_rate_kbps")),
        sa.CheckConstraint("low_percent BETWEEN 0 AND 99", name=op.f("ck_transfer_allowances_low_percent")),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"], name=op.f("fk_transfer_allowances_created_by_id_users"),
                                ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_transfer_allowances")),
    )
    op.create_index("ix_transfer_allowances_scope", "transfer_allowances", ["scope", "scope_id"], unique=False)

    op.create_table(
        "transfer_allowance_counters",
        sa.Column("allowance_id", sa.UUID(), nullable=False),
        sa.Column("subject", sa.String(length=64), nullable=False),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("used_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("requests", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("granted_bytes", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("exhausted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approval_requested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("used_bytes >= 0 AND requests >= 0 AND granted_bytes >= 0",
                           name=op.f("ck_transfer_allowance_counters_non_negative")),
        sa.ForeignKeyConstraint(["allowance_id"], ["transfer_allowances.id"],
                                name=op.f("fk_transfer_allowance_counters_allowance_id_transfer_allowances"),
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("allowance_id", "subject", "period_start",
                                name=op.f("pk_transfer_allowance_counters")),
    )
    op.create_index("ix_transfer_allowance_counters_period", "transfer_allowance_counters", ["period_end"],
                    unique=False)

    op.create_table(
        "storage_protective_actions",
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("action", sa.String(length=32), nullable=False),
        sa.Column("value", sa.Integer(), nullable=True),
        sa.Column("until", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("source", sa.String(length=16), server_default="admin", nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"),
                  nullable=False),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("lifted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lifted_by_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(_in("action", PROTECTIVE_ACTIONS), name=op.f("ck_storage_protective_actions_action")),
        sa.CheckConstraint(_in("source", ("detector", "admin", "flow", "budget")),
                           name=op.f("ck_storage_protective_actions_source")),
        sa.CheckConstraint("user_id IS NOT NULL OR action = 'suspend_cloud'",
                           name=op.f("ck_storage_protective_actions_installation_action")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_storage_protective_actions_user_id_users"),
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["created_by_id"], ["users.id"],
                                name=op.f("fk_storage_protective_actions_created_by_id_users"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["lifted_by_id"], ["users.id"],
                                name=op.f("fk_storage_protective_actions_lifted_by_id_users"), ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_storage_protective_actions")),
    )
    op.create_index("ix_storage_protective_actions_active", "storage_protective_actions", ["user_id", "until"],
                    unique=False, postgresql_where=sa.text("lifted_at IS NULL"))


def downgrade() -> None:
    op.drop_index("ix_storage_protective_actions_active", table_name="storage_protective_actions",
                  postgresql_where=sa.text("lifted_at IS NULL"))
    op.drop_table("storage_protective_actions")
    op.drop_index("ix_transfer_allowance_counters_period", table_name="transfer_allowance_counters")
    op.drop_table("transfer_allowance_counters")
    op.drop_index("ix_transfer_allowances_scope", table_name="transfer_allowances")
    op.drop_table("transfer_allowances")
    op.drop_column("storage_locations", "paid_fallback")
