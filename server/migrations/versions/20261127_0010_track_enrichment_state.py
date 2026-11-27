"""track enrichment state

Revision ID: 0010
Revises: 0009
Create Date: 2026-11-27 21:32:59.210498+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "track_enrichment",
        sa.Column("track_id", sa.UUID(), nullable=False),
        sa.Column("provider", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="pending", nullable=False),
        sa.Column("method", sa.String(length=16), nullable=True),
        sa.Column("score", sa.SmallInteger(), nullable=True),
        sa.Column("recording_id", sa.UUID(), nullable=True),
        sa.Column("release_id", sa.UUID(), nullable=True),
        sa.Column(
            "candidates",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'[]'::jsonb"),
            nullable=False,
        ),
        sa.Column("attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("last_error", sa.Text(), nullable=True),
        sa.Column("attempted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["track_id"], ["tracks.id"], name=op.f("fk_track_enrichment_track_id_tracks"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("track_id", "provider", name=op.f("pk_track_enrichment")),
    )
    op.create_index("ix_track_enrichment_next_attempt", "track_enrichment", ["next_attempt_at"], unique=False)
    op.create_index("ix_track_enrichment_status", "track_enrichment", ["provider", "status"], unique=False)


def downgrade() -> None:
    op.drop_index("ix_track_enrichment_status", table_name="track_enrichment")
    op.drop_index("ix_track_enrichment_next_attempt", table_name="track_enrichment")
    op.drop_table("track_enrichment")
