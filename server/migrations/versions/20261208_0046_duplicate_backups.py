"""duplicates: backups of files moved out of their library by a merge (duplicate_backups)

Revision ID: 0046
Revises: 0045
Create Date: 2026-12-08 06:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0046"
down_revision: str | None = "0045"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "duplicate_backups",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("group_id", sa.UUID(), sa.ForeignKey("duplicate_groups.id", ondelete="SET NULL")),
        sa.Column("track_id", sa.UUID(), sa.ForeignKey("tracks.id", ondelete="SET NULL")),
        sa.Column("library_root_id", sa.UUID(), sa.ForeignKey("library_roots.id", ondelete="SET NULL")),
        sa.Column("root_name", sa.String(200), nullable=False),
        sa.Column("relative_path", sa.Text(), nullable=False),
        sa.Column("backup_path", sa.Text(), nullable=False),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("artist", sa.String(500), nullable=False, server_default=""),
        sa.Column("size_bytes", sa.BigInteger()),
        sa.Column("status", sa.String(16), nullable=False, server_default="backed_up"),
        sa.Column("moved_by_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("restored_at", sa.DateTime(timezone=True)),
        sa.Column("restored_path", sa.Text()),
    )
    op.create_index("ix_duplicate_backups_status", "duplicate_backups", ["status", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_duplicate_backups_status", table_name="duplicate_backups")
    op.drop_table("duplicate_backups")
