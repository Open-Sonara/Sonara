"""modules: inbox uploads (permission inbox.upload) and audio analysis results from modules

Revision ID: 0043
Revises: 0042
Create Date: 2026-12-07 03:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0043"
down_revision: str | None = "0042"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy of the new permission (sonara/services/permissions.py at this revision) and the system roles that get it.
PERMISSION = ("inbox.upload", "Hand audio files to the Inbox over the API, to be sorted into the library.")
ROLES = ("admin", "library_manager")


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
        "module_analysis_results",
        sa.Column("module_id", sa.String(64), primary_key=True),
        sa.Column("track_id", sa.UUID(), sa.ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("module_version", sa.String(32), nullable=False),
        sa.Column("values", postgresql.JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )
    op.create_index("ix_module_analysis_results_track", "module_analysis_results", ["track_id"])


def downgrade() -> None:
    op.drop_index("ix_module_analysis_results_track", table_name="module_analysis_results")
    op.drop_table("module_analysis_results")
    op.execute(sa.text("DELETE FROM role_permissions WHERE permission_code = :code").bindparams(code=PERMISSION[0]))
    op.execute(sa.text("DELETE FROM permissions WHERE code = :code").bindparams(code=PERMISSION[0]))
