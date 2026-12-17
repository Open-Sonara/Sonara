"""Sonara Blend's covers and requests (Phase 42): ``blend_artwork_designs`` holds the designs people keep for the covers of
their Blends (from ``blend_artwork`` templates) and the copy a Blend is drawn by;
``blend_discoveries.missing_recording_id`` is Collections' missing recording that somebody asked for, so a discovery is
found again when the request was made for the same recording under another provider's entry.

Revision ID: 0100
Revises: 0093
Create Date: 2027-01-01 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0100"
down_revision: str | None = "0093"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "blend_artwork_designs",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("user_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("blend_id", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.Text(), server_default="", nullable=False),
        sa.Column("design", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"),
                  nullable=False),
        sa.Column("ref", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("(user_id IS NULL) <> (blend_id IS NULL)", name=op.f("ck_blend_artwork_designs_belongs")),
        sa.ForeignKeyConstraint(["blend_id"], ["blends.id"], name=op.f("fk_blend_artwork_designs_blend_id_blends"),
                                ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_blend_artwork_designs_user_id_users"),
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_artwork_designs")),
    )
    op.create_index(op.f("ix_blend_artwork_designs_user"), "blend_artwork_designs", ["user_id"],
                    postgresql_where=sa.text("user_id IS NOT NULL"))
    op.create_index(op.f("uq_blend_artwork_designs_blend"), "blend_artwork_designs", ["blend_id"], unique=True,
                    postgresql_where=sa.text("blend_id IS NOT NULL"))


    op.add_column("blend_discoveries", sa.Column("missing_recording_id", postgresql.UUID(as_uuid=True), nullable=True))


def downgrade() -> None:
    op.drop_column("blend_discoveries", "missing_recording_id")
    op.drop_table("blend_artwork_designs")
