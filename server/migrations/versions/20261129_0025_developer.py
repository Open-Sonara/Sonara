"""developer access: API keys, widget tokens, public profiles

Revision ID: 0025
Revises: 0024
Create Date: 2026-11-29 07:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0025"
down_revision: str | None = "0024"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "api_keys",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("prefix", sa.String(length=16), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(length=32), nullable=False),
        sa.Column("scopes", postgresql.ARRAY(sa.String(length=32)), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_api_keys_user_id_users"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_api_keys")),
    )
    op.create_index("uq_api_keys_hash", "api_keys", ["token_hash"], unique=True)
    op.create_index("ix_api_keys_user", "api_keys", ["user_id"], unique=False)

    op.create_table(
        "widget_tokens",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(length=32), nullable=False),
        sa.Column("prefix", sa.String(length=16), nullable=False),
        sa.Column("options", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("allowed_domains", postgresql.ARRAY(sa.String(length=253)), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_widget_tokens_user_id_users"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_widget_tokens")),
    )
    op.create_index("uq_widget_tokens_hash", "widget_tokens", ["token_hash"], unique=True)
    op.create_index("ix_widget_tokens_user", "widget_tokens", ["user_id"], unique=False)

    op.create_table(
        "public_profiles",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("handle", sa.String(length=32), nullable=True),
        sa.Column("now_playing", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("history", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("statistics", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("hide_explicit", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("hidden_artist_ids", postgresql.ARRAY(sa.Uuid()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("hidden_playlist_ids", postgresql.ARRAY(sa.Uuid()), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("private_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_public_profiles_user_id_users"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_public_profiles")),
    )
    op.create_index("uq_public_profiles_handle", "public_profiles", [sa.text("lower(handle)")], unique=True)


def downgrade() -> None:
    op.drop_index("uq_public_profiles_handle", table_name="public_profiles")
    op.drop_table("public_profiles")
    op.drop_index("ix_widget_tokens_user", table_name="widget_tokens")
    op.drop_index("uq_widget_tokens_hash", table_name="widget_tokens")
    op.drop_table("widget_tokens")
    op.drop_index("ix_api_keys_user", table_name="api_keys")
    op.drop_index("uq_api_keys_hash", table_name="api_keys")
    op.drop_table("api_keys")
