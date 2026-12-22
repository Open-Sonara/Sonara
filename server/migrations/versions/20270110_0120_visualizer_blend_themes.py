"""the look a Blend shares (Phase 44, Sonara Visualizer, spec §59.33)

* ``visualizer_blend_themes``: one row per Blend that shares a preset, a collection or where colors come from. Its members see
  it while they play from the Blend and none of their own rules fits. ``set_by_member_id``: who chose it, as a member.
* ``visualizer_blend_theme_offs``: the people who turned it off for themselves.

Both go with the Blend; nothing is filled in.

Revision ID: 0120
Revises: 0119
Create Date: 2027-01-10 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0120"
down_revision: str | None = "0119"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "visualizer_blend_themes",
        sa.Column("blend_id", sa.UUID(), nullable=False),
        sa.Column(
            "action",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("set_by_member_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["blend_id"], ["blends.id"], name=op.f("fk_visualizer_blend_themes_blend_id_blends"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["set_by_member_id"],
            ["blend_members.id"],
            name=op.f("fk_visualizer_blend_themes_set_by_member_id_blend_members"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("blend_id", name=op.f("pk_visualizer_blend_themes")),
    )
    op.create_index(
        "ix_visualizer_blend_themes_member", "visualizer_blend_themes", ["set_by_member_id"], unique=False
    )
    op.create_table(
        "visualizer_blend_theme_offs",
        sa.Column("blend_id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["blend_id"], ["blends.id"], name=op.f("fk_visualizer_blend_theme_offs_blend_id_blends"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_visualizer_blend_theme_offs_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("blend_id", "user_id", name=op.f("pk_visualizer_blend_theme_offs")),
    )
    op.create_index(
        "ix_visualizer_blend_theme_offs_user", "visualizer_blend_theme_offs", ["user_id"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_visualizer_blend_theme_offs_user", table_name="visualizer_blend_theme_offs")
    op.drop_table("visualizer_blend_theme_offs")
    op.drop_index("ix_visualizer_blend_themes_member", table_name="visualizer_blend_themes")
    op.drop_table("visualizer_blend_themes")
