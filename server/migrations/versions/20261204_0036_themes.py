"""themes: installed theme packages, a person's chosen theme, theme images as artwork

Revision ID: 0036
Revises: 0035
Create Date: 2026-12-04 03:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0036"
down_revision: str | None = "0035"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ARTWORK_OLD = "source IN ('embedded', 'folder', 'cover_art_archive', 'user', 'generated', 'video')"
ARTWORK_NEW = "source IN ('embedded', 'folder', 'cover_art_archive', 'user', 'generated', 'video', 'theme')"


def upgrade() -> None:
    op.create_table(
        "themes",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("version", sa.String(length=32), nullable=False),
        sa.Column("author", sa.String(length=200), server_default="", nullable=False),
        sa.Column("license", sa.String(length=64), server_default="", nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("official", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("source", sa.String(length=16), nullable=False),
        sa.Column("manifest_url", sa.Text(), nullable=True),
        sa.Column("modes", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("radius", sa.Integer(), server_default="10", nullable=False),
        sa.Column("font", sa.String(length=16), server_default="system", nullable=False),
        sa.Column("preview_artwork_id", sa.UUID(), nullable=True),
        sa.Column("background_artwork_id", sa.UUID(), nullable=True),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("installed_by_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("source IN ('registry', 'upload')", name=op.f("ck_themes_source")),
        sa.CheckConstraint("font IN ('system', 'serif', 'mono', 'rounded')", name=op.f("ck_themes_font")),
        sa.CheckConstraint("radius BETWEEN 0 AND 24", name=op.f("ck_themes_radius")),
        sa.ForeignKeyConstraint(["preview_artwork_id"], ["artwork.id"], name=op.f("fk_themes_preview_artwork_id_artwork"),
                                ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["background_artwork_id"], ["artwork.id"],
                                name=op.f("fk_themes_background_artwork_id_artwork"), ondelete="SET NULL"),
        sa.ForeignKeyConstraint(["installed_by_id"], ["users.id"], name=op.f("fk_themes_installed_by_id_users"),
                                ondelete="SET NULL"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_themes")),
    )  # fmt: skip
    op.add_column("user_preferences", sa.Column("theme_id", sa.String(length=64), nullable=True))
    op.create_foreign_key(op.f("fk_user_preferences_theme_id_themes"), "user_preferences", "themes", ["theme_id"], ["id"],
                          ondelete="SET NULL")  # fmt: skip
    op.drop_constraint(op.f("ck_artwork_source"), "artwork", type_="check")
    op.create_check_constraint(op.f("ck_artwork_source"), "artwork", ARTWORK_NEW)


def downgrade() -> None:
    op.execute("UPDATE artwork SET source = 'generated' WHERE source = 'theme'")
    op.drop_constraint(op.f("ck_artwork_source"), "artwork", type_="check")
    op.create_check_constraint(op.f("ck_artwork_source"), "artwork", ARTWORK_OLD)
    op.drop_constraint(op.f("fk_user_preferences_theme_id_themes"), "user_preferences", type_="foreignkey")
    op.drop_column("user_preferences", "theme_id")
    op.drop_table("themes")
