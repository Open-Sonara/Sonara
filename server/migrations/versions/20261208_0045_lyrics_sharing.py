"""lyrics: sharing with LRCLIB (permission lyrics.share, lyrics_contributions)

Revision ID: 0045
Revises: 0044
Create Date: 2026-12-08 04:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0045"
down_revision: str | None = "0044"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# Frozen copy of the new permission (sonara/services/permissions.py at this revision) and the system roles that get it.
PERMISSION = (
    "lyrics.share",
    "Share lyrics with LRCLIB, a public lyrics database (shared lyrics can't be taken back).",
)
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
        "lyrics_contributions",
        sa.Column("id", sa.UUID(), primary_key=True),
        sa.Column("track_id", sa.UUID(), sa.ForeignKey("tracks.id", ondelete="SET NULL")),
        sa.Column("user_id", sa.UUID(), sa.ForeignKey("users.id", ondelete="SET NULL")),
        sa.Column("kind", sa.String(8), nullable=False),
        sa.Column("status", sa.String(8), nullable=False, server_default="queued"),
        sa.Column("title", sa.String(500), nullable=False),
        sa.Column("artist", sa.String(500), nullable=False),
        sa.Column("album", sa.String(500), nullable=False),
        sa.Column("duration_s", sa.Integer(), nullable=False),
        sa.Column("word_synced", sa.Boolean(), nullable=False, server_default=sa.text("false")),
        sa.Column("body", postgresql.JSONB(), nullable=False),
        sa.Column("content_sha256", sa.String(64)),
        sa.Column("lrclib_id", sa.String(64)),
        sa.Column("message", sa.Text()),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
    )
    op.create_index("ix_lyrics_contributions_track", "lyrics_contributions", ["track_id", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_lyrics_contributions_track", table_name="lyrics_contributions")
    op.drop_table("lyrics_contributions")
    op.execute(
        sa.text("DELETE FROM role_permissions WHERE permission_code = :code").bindparams(code=PERMISSION[0])
    )
    op.execute(sa.text("DELETE FROM permissions WHERE code = :code").bindparams(code=PERMISSION[0]))
