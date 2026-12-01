"""transfer metering (Phase 34): transfer accounting with dimensions, provider pricing profiles, more storage
counters, billed charges and budget state

Revision ID: 0056
Revises: 0055
Create Date: 2026-12-15 00:00:00.000000+00:00

Existing data: location ``pricing`` documents are kept exactly as they are (they become overrides of the new, empty
provider profiles, and their legacy keys keep their meaning); the new counters start at 0; nothing is backfilled.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0056"
down_revision: str | None = "0055"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSONB_EMPTY = sa.text("'{}'::jsonb")
NEW_COUNTERS = ("requests_list", "requests_restore", "requests_background", "early_delete_byte_days")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    op.add_column(
        "storage_providers",
        sa.Column("pricing", postgresql.JSONB(), nullable=False, server_default=JSONB_EMPTY),
    )
    for name in NEW_COUNTERS:
        op.add_column("storage_usage_records", sa.Column(name, sa.BigInteger(), nullable=False, server_default="0"))

    op.create_table(
        "transfer_usage_records",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("location_id", sa.UUID(), sa.ForeignKey("storage_locations.id", ondelete="CASCADE")),
        sa.Column("user_id", sa.UUID()),
        sa.Column("device_id", sa.UUID()),
        sa.Column("media_type", sa.String(16), nullable=False),
        sa.Column("traffic_class", sa.String(16), nullable=False),
        sa.Column("delivery", sa.String(16), nullable=False),
        sa.Column("network", sa.String(8)),
        *(sa.Column(name, sa.BigInteger(), nullable=False, server_default="0")
          for name in ("exact_bytes", "estimated_bytes", "requests", "presigns")),  # fmt: skip
        sa.CheckConstraint(_in("media_type", ("audio", "video", "artwork", "other")),
                           name=op.f("ck_transfer_usage_records_media_type")),  # fmt: skip
        sa.CheckConstraint(_in("traffic_class", ("interactive", "prefetch", "offline", "sync", "background")),
                           name=op.f("ck_transfer_usage_records_traffic_class")),  # fmt: skip
        sa.CheckConstraint(_in("delivery", ("local", "cached", "proxied", "direct", "gateway", "transcoded")),
                           name=op.f("ck_transfer_usage_records_delivery")),  # fmt: skip
        sa.CheckConstraint(f"network IS NULL OR {_in('network', ('local', 'remote'))}",
                           name=op.f("ck_transfer_usage_records_network")),  # fmt: skip
        sa.UniqueConstraint("day", "location_id", "user_id", "device_id", "media_type", "traffic_class", "delivery",
                            "network", name="uq_transfer_usage_records_dims",
                            postgresql_nulls_not_distinct=True),  # fmt: skip
    )
    op.create_index("ix_transfer_usage_records_day", "transfer_usage_records", ["day"])
    op.create_index("ix_transfer_usage_records_user", "transfer_usage_records", ["user_id", "day"])

    op.create_table(
        "storage_billed_charges",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("provider_id", sa.UUID(), sa.ForeignKey("storage_providers.id", ondelete="CASCADE"),
                  nullable=False),  # fmt: skip
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("amount", sa.Numeric(14, 4), nullable=False),
        sa.Column("currency", sa.String(3), nullable=False),
        sa.Column("note", sa.Text()),
        sa.Column("created_by_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.CheckConstraint("amount >= 0", name=op.f("ck_storage_billed_charges_amount")),
        sa.CheckConstraint("period_end > period_start", name=op.f("ck_storage_billed_charges_period")),
    )
    op.create_index("ix_storage_billed_charges_provider", "storage_billed_charges", ["provider_id", "period_start"])

    op.create_table(
        "storage_budget_states",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("provider_id", sa.UUID(), sa.ForeignKey("storage_providers.id", ondelete="CASCADE")),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("period_end", sa.Date(), nullable=False),
        sa.Column("estimated_cost", sa.Float()),
        sa.Column("allowance", sa.Float()),
        sa.Column("currency", sa.String(3)),
        sa.Column("percent", sa.Float()),
        sa.Column("suspended", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("suspended_at", sa.DateTime(timezone=True)),
        sa.Column("background_paused", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("replication_paused", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("reasons", postgresql.JSONB(), nullable=False, server_default=sa.text("'[]'::jsonb")),
        sa.Column("checked_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.UniqueConstraint("provider_id", name="uq_storage_budget_states_provider",
                            postgresql_nulls_not_distinct=True),  # fmt: skip
    )


def downgrade() -> None:
    op.drop_table("storage_budget_states")
    op.drop_index("ix_storage_billed_charges_provider", table_name="storage_billed_charges")
    op.drop_table("storage_billed_charges")
    op.drop_index("ix_transfer_usage_records_user", table_name="transfer_usage_records")
    op.drop_index("ix_transfer_usage_records_day", table_name="transfer_usage_records")
    op.drop_table("transfer_usage_records")
    for name in reversed(NEW_COUNTERS):
        op.drop_column("storage_usage_records", name)
    op.drop_column("storage_providers", "pricing")
