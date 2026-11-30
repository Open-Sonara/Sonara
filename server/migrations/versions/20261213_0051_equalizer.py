"""equalizer (Phase 32): saved equalizer presets and songs' own EQs, per listener.

Revision ID: 0051
Revises: 0050
Create Date: 2026-12-13 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0051"
down_revision: str | None = "0050"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "eq_presets",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("preamp_db", sa.Float(), server_default="0", nullable=False),
        sa.Column("bands", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"),
                  nullable=False),  # fmt: skip
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_eq_presets_user_id_users"),
                                ondelete="CASCADE"),  # fmt: skip
        sa.PrimaryKeyConstraint("id", name=op.f("pk_eq_presets")),
    )
    op.create_index("uq_eq_presets_name", "eq_presets", ["user_id", sa.text("lower(name)")], unique=True)

    op.create_table(
        "track_eq",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("track_id", sa.Uuid(), nullable=False),
        sa.Column("mode", sa.String(length=8), nullable=False),
        sa.Column("preamp_db", sa.Float(), server_default="0", nullable=False),
        sa.Column("bands", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"),
                  nullable=False),  # fmt: skip
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("mode IN ('replace', 'layer')", name=op.f("ck_track_eq_mode")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_track_eq_user_id_users"),
                                ondelete="CASCADE"),  # fmt: skip
        sa.ForeignKeyConstraint(["track_id"], ["tracks.id"], name=op.f("fk_track_eq_track_id_tracks"),
                                ondelete="CASCADE"),  # fmt: skip
        sa.PrimaryKeyConstraint("user_id", "track_id", name=op.f("pk_track_eq")),
    )
    op.create_index("ix_track_eq_user_updated", "track_eq", ["user_id", "updated_at"])
    op.create_index("ix_track_eq_track", "track_eq", ["track_id"])


def downgrade() -> None:
    op.drop_index("ix_track_eq_track", table_name="track_eq")
    op.drop_index("ix_track_eq_user_updated", table_name="track_eq")
    op.drop_table("track_eq")
    op.drop_index("uq_eq_presets_name", table_name="eq_presets")
    op.drop_table("eq_presets")
