"""blend appearances (Phase 42, Sonara Blend): when each recording was in a Blend's playlist, and an index for plays
started from a playlist

* ``blend_appearances``: a play counts for a Blend only while its recording was in the playlist. Snapshots are pruned
  (``snapshots_kept``), so what they say about that is kept here. Filled from the snapshots that still exist the first
  time something reads or makes a playlist (``services/blend/appearances.py``): nothing is backfilled here.
* ``listening_events``: a partial index on ``(context_id, started_at)`` for plays started from a playlist (a Blend's kept
  playlist), like ``ix_listening_events_blend`` for plays started from the Blend itself.

Revision ID: 0099
Revises: 0098
Create Date: 2027-01-01 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0099"
down_revision: str | None = "0098"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "blend_appearances",
        sa.Column("blend_id", sa.UUID(), nullable=False),
        sa.Column("member_ids", postgresql.ARRAY(sa.UUID()), server_default=sa.text("'{}'::uuid[]"),
                  nullable=False),
        sa.Column("shown_from", sa.DateTime(timezone=True), nullable=False),
        sa.Column("shown_to", sa.DateTime(timezone=True), nullable=False),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("recording_key", sa.String(length=80), nullable=False),
        sa.Column("track_id", sa.UUID(), nullable=True),
        sa.Column("external_recording_id", sa.UUID(), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("artist", sa.String(length=500), nullable=True),
        sa.Column("album", sa.String(length=500), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.ForeignKeyConstraint(["blend_id"], ["blends.id"], name=op.f("fk_blend_appearances_blend_id_blends"),
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_blend_appearances")),
    )  # fmt: skip
    op.create_index("ix_blend_appearances_recording", "blend_appearances", ["blend_id", "recording_key"])
    op.create_index("ix_blend_appearances_shown", "blend_appearances", ["blend_id", "shown_to"])
    op.create_index(
        "ix_listening_events_playlist",
        "listening_events",
        ["context_id", "started_at"],
        postgresql_where=sa.text("context_type = 'playlist'"),
    )


def downgrade() -> None:
    op.drop_index("ix_listening_events_playlist", table_name="listening_events")
    op.drop_table("blend_appearances")
