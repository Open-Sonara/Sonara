"""vault policies (Phase 40, Sonara Vault, spec §55.6–55.8, §55.16, §55.30): a policy's 3-2-1 target, the
retention a point keeps after its policy is deleted, and which usage thresholds were already announced

* ``vault_policies.protection_target`` (``none`` | ``3-2-1`` | ``3-2-1-1-0``, default ``none``): the protection the
  policy's destinations are assessed against (official profiles set it).
* ``vault_recovery_points.retention_snapshot`` (jsonb, null): written when a point's policy is deleted (``policy_id``
  becomes null): the policy's id, name, retention rules and time zone, so retention keeps treating the point the way
  its policy did and the point is listed as "from a deleted policy".
* ``vault_usage_records.notified`` (jsonb, default ``{}``): the limits whose 80 % threshold and whose end were already
  announced this month (``vault.retention_threshold_reached``, ``vault.backup_quota_reached`` once per month).
* Nothing existing is rewritten. The downgrade drops the three columns.

Revision ID: 0084
Revises: 0083
Create Date: 2026-12-31 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0084"
down_revision: str | None = "0083"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "vault_policies",
        sa.Column("protection_target", sa.String(16), nullable=False, server_default="none"),
    )
    op.create_check_constraint(
        op.f("ck_vault_policies_protection_target"),
        "vault_policies",
        "protection_target IN ('none', '3-2-1', '3-2-1-1-0')",
    )
    op.add_column(
        "vault_recovery_points",
        sa.Column("retention_snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )
    op.add_column(
        "vault_usage_records",
        sa.Column(
            "notified",
            postgresql.JSONB(astext_type=sa.Text()),
            nullable=False,
            server_default=sa.text("'{}'::jsonb"),
        ),
    )


def downgrade() -> None:
    op.drop_column("vault_usage_records", "notified")
    op.drop_column("vault_recovery_points", "retention_snapshot")
    op.drop_constraint(op.f("ck_vault_policies_protection_target"), "vault_policies", type_="check")
    op.drop_column("vault_policies", "protection_target")
