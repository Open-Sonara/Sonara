"""storage job origin (Phase 31): the Sonara Flow step that started a migration or replication, so the job's completion
event carries it and Flow's chain and depth limits apply to workflows that react to it.

Revision ID: 0050
Revises: 0049
Create Date: 2026-12-12 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0050"
down_revision: str | None = "0049"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

TABLES = ("storage_migration_jobs", "storage_replication_jobs")


def upgrade() -> None:
    for table in TABLES:
        op.add_column(table, sa.Column("origin", postgresql.JSONB(astext_type=sa.Text()), nullable=True))


def downgrade() -> None:
    for table in TABLES:
        op.drop_column(table, "origin")
