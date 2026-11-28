"""customize everything: theme components, backgrounds and requirements; static modules and component files

Revision ID: 0038
Revises: 0037
Create Date: 2026-12-06 03:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0038"
down_revision: str | None = "0037"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_OBJECT = sa.text("'{}'::jsonb")
JSON_LIST = sa.text("'[]'::jsonb")


def upgrade() -> None:
    op.add_column("themes", sa.Column("backgrounds", postgresql.JSONB(), nullable=False, server_default=JSON_OBJECT))
    op.add_column("themes", sa.Column("components", postgresql.JSONB(), nullable=False, server_default=JSON_OBJECT))
    op.add_column("themes", sa.Column("requires", postgresql.JSONB(), nullable=False, server_default=JSON_LIST))
    op.add_column("themes", sa.Column("suggests", postgresql.JSONB(), nullable=False, server_default=JSON_LIST))
    # the page background of themes installed before: area "main"
    op.execute(
        "UPDATE themes SET backgrounds = jsonb_build_object('main', jsonb_build_object("
        "'artwork_id', background_artwork_id::text, 'fit', 'top', 'opacity', 1.0)) "
        "WHERE background_artwork_id IS NOT NULL"
    )

    op.alter_column("modules", "entrypoint", existing_type=sa.Text(), nullable=True)
    op.drop_constraint(op.f("ck_modules_runtime"), "modules", type_="check")
    op.create_check_constraint(op.f("ck_modules_runtime"), "modules", "runtime IN ('container', 'remote', 'static')")
    op.add_column("modules", sa.Column("assets_version", sa.String(32), nullable=True))
    op.add_column("modules", sa.Column("assets_error", sa.Text(), nullable=True))
    op.create_table(
        "module_assets",
        sa.Column("module_id", sa.String(64), sa.ForeignKey("modules.id", ondelete="CASCADE"), primary_key=True),
        sa.Column("path", sa.String(400), primary_key=True),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("content_type", sa.String(64), nullable=False),
        sa.Column("size", sa.Integer(), nullable=False),
        sa.Column("data", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
    )


def downgrade() -> None:
    op.drop_table("module_assets")
    op.drop_column("modules", "assets_error")
    op.drop_column("modules", "assets_version")
    op.execute("DELETE FROM modules WHERE runtime = 'static'")
    op.drop_constraint(op.f("ck_modules_runtime"), "modules", type_="check")
    op.create_check_constraint(op.f("ck_modules_runtime"), "modules", "runtime IN ('container', 'remote')")
    op.alter_column("modules", "entrypoint", existing_type=sa.Text(), nullable=False)
    op.drop_column("themes", "suggests")
    op.drop_column("themes", "requires")
    op.drop_column("themes", "components")
    op.drop_column("themes", "backgrounds")
