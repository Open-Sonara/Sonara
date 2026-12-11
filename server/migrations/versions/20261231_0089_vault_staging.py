"""vault staging databases (Phase 40, Sonara Vault selective restore)

* ``vault_staging_databases``: a recovery point's database restored into a temporary database
  (``sonara_vault_stage_<8 hex>``) that selective restore previews and jobs read; one live (creating or ready) per
  point; dropped an hour after its last use. Nothing existing changes.
* The downgrade drops the table (the staging databases themselves are dropped by the maintenance pass and the
  startup sweep; a downgrade doesn't touch other databases).

Revision ID: 0089
Revises: 0083
Create Date: 2026-12-31 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0089"
down_revision: str | None = "0083"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "vault_staging_databases",
        sa.Column("point_id", sa.UUID(), nullable=True),
        sa.Column("database_name", sa.String(length=63), nullable=False),
        sa.Column("state", sa.String(length=16), server_default="creating", nullable=False),
        sa.Column("alembic_revision", sa.String(length=32), nullable=True),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("job_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_used_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("dropped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.CheckConstraint(
            "state IN ('creating', 'ready', 'failed', 'dropped')", name=op.f("ck_vault_staging_databases_state")
        ),
        sa.ForeignKeyConstraint(
            ["job_id"],
            ["vault_jobs.id"],
            name=op.f("fk_vault_staging_databases_job_id_vault_jobs"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["point_id"],
            ["vault_recovery_points.id"],
            name=op.f("fk_vault_staging_databases_point_id_vault_recovery_points"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_vault_staging_databases")),
        sa.UniqueConstraint("database_name", name=op.f("uq_vault_staging_databases_database_name")),
    )
    op.create_index(
        "uq_vault_staging_databases_point",
        "vault_staging_databases",
        ["point_id"],
        unique=True,
        postgresql_where=sa.text("state IN ('creating', 'ready')"),
    )
    op.create_index(
        "ix_vault_staging_databases_state", "vault_staging_databases", ["state", "expires_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_vault_staging_databases_state", table_name="vault_staging_databases")
    op.drop_index(
        "uq_vault_staging_databases_point",
        table_name="vault_staging_databases",
        postgresql_where=sa.text("state IN ('creating', 'ready')"),
    )
    op.drop_table("vault_staging_databases")
