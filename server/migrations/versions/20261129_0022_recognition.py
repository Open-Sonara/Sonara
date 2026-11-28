"""audio recognition, permanent fingerprints and duplicate tiers

Revision ID: 0022
Revises: 0021
Create Date: 2026-11-29 01:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0022"
down_revision: str | None = "0021"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "recording_fingerprints",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("algorithm", sa.String(length=16), server_default="chromaprint", nullable=False),
        sa.Column("algorithm_version", sa.SmallInteger(), server_default="1", nullable=False),
        sa.Column("fingerprint", sa.LargeBinary(), nullable=False),
        sa.Column("duration_s", sa.Float(), nullable=True),
        sa.Column("sample_rate_hz", sa.Integer(), nullable=True),
        sa.Column("channels", sa.SmallInteger(), nullable=True),
        sa.Column("codec", sa.String(length=24), nullable=True),
        sa.Column("file_sha256", sa.LargeBinary(length=32), nullable=False),
        sa.Column("file_size", sa.BigInteger(), nullable=True),
        sa.Column("track_id", sa.UUID(), nullable=True),
        sa.Column("musicbrainz_recording_id", sa.UUID(), nullable=True),
        sa.Column("isrc", sa.String(length=15), nullable=True),
        sa.Column("confidence", sa.Float(), server_default=sa.text("1"), nullable=False),
        sa.Column("source", sa.String(length=16), server_default="local", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["track_id"], ["tracks.id"], name=op.f("fk_recording_fingerprints_track_id_tracks"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_recording_fingerprints")),
    )
    op.create_index(
        "uq_recording_fingerprints_file",
        "recording_fingerprints",
        ["file_sha256", "algorithm", "algorithm_version"],
        unique=True,
    )
    op.create_index("ix_recording_fingerprints_duration", "recording_fingerprints", ["duration_s"], unique=False)
    op.create_index("ix_recording_fingerprints_track", "recording_fingerprints", ["track_id"], unique=False)

    op.create_table(
        "track_recognitions",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("track_id", sa.UUID(), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="queued", nullable=False),
        sa.Column("reason", sa.String(length=32), nullable=False),
        sa.Column(
            "candidates", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False
        ),
        sa.Column("best_score", sa.Float(), nullable=True),
        sa.Column("applied_recording_id", sa.UUID(), nullable=True),
        sa.Column("providers", postgresql.ARRAY(sa.String(length=24)), server_default=sa.text("'{}'"), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("attempts", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_by_id", sa.UUID(), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('queued', 'matched', 'review', 'no_match', 'failed', 'applied', 'rejected')",
            name=op.f("ck_track_recognitions_status"),
        ),
        sa.ForeignKeyConstraint(
            ["decided_by_id"], ["users.id"], name=op.f("fk_track_recognitions_decided_by_id_users"), ondelete="SET NULL"
        ),
        sa.ForeignKeyConstraint(
            ["track_id"], ["tracks.id"], name=op.f("fk_track_recognitions_track_id_tracks"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_track_recognitions")),
    )
    op.create_index("uq_track_recognitions_track", "track_recognitions", ["track_id"], unique=True)
    op.create_index("ix_track_recognitions_status", "track_recognitions", ["status", "next_attempt_at"], unique=False)

    op.add_column("duplicate_groups", sa.Column("tier", sa.SmallInteger(), server_default="3", nullable=False))
    op.execute("UPDATE duplicate_groups SET tier = 2 WHERE kind = 'identical'")


def downgrade() -> None:
    op.drop_column("duplicate_groups", "tier")
    op.drop_index("ix_track_recognitions_status", table_name="track_recognitions")
    op.drop_index("uq_track_recognitions_track", table_name="track_recognitions")
    op.drop_table("track_recognitions")
    op.drop_index("ix_recording_fingerprints_track", table_name="recording_fingerprints")
    op.drop_index("ix_recording_fingerprints_duration", table_name="recording_fingerprints")
    op.drop_index("uq_recording_fingerprints_file", table_name="recording_fingerprints")
    op.drop_table("recording_fingerprints")
