"""workspace: library sidebar order, pins and shortcuts; workspace layouts; panel preferences

Revision ID: 0029
Revises: 0028
Create Date: 2026-11-30 09:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0029"
down_revision: str | None = "0028"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "user_panel_preferences",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("panel", sa.String(length=32), nullable=False),
        sa.Column(
            "settings",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_panel_preferences_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", "panel", name=op.f("pk_user_panel_preferences")),
    )
    op.create_table(
        "user_pinned_collections",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("item_key", sa.String(length=120), nullable=False),
        sa.Column("position", sa.String(length=64, collation="C"), nullable=False),
        sa.Column("pinned_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_pinned_collections_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", "item_key", name=op.f("pk_user_pinned_collections")),
    )
    op.create_table(
        "user_sidebar_items",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("item_key", sa.String(length=120), nullable=False),
        sa.Column("position", sa.String(length=64, collation="C"), nullable=True),
        sa.Column("added", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("hidden", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_user_sidebar_items_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "item_key", name=op.f("pk_user_sidebar_items")),
    )
    op.create_table(
        "user_workspace_layouts",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("preset", sa.String(length=32), nullable=True),
        sa.Column(
            "config",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("active", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_user_workspace_layouts_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_user_workspace_layouts")),
    )
    op.create_index(
        "uq_user_workspace_layouts_active",
        "user_workspace_layouts",
        ["user_id"],
        unique=True,
        postgresql_where=sa.text("active"),
    )
    op.create_index(
        "uq_user_workspace_layouts_name",
        "user_workspace_layouts",
        ["user_id", sa.literal_column("lower(name)")],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_user_workspace_layouts_name", table_name="user_workspace_layouts")
    op.drop_index(
        "uq_user_workspace_layouts_active",
        table_name="user_workspace_layouts",
        postgresql_where=sa.text("active"),
    )
    op.drop_table("user_workspace_layouts")
    op.drop_table("user_sidebar_items")
    op.drop_table("user_pinned_collections")
    op.drop_table("user_panel_preferences")
