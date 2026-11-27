"""fingerprints and duplicates

Revision ID: 0012
Revises: 0011
Create Date: 2026-11-27 22:05:12.877517+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012"
down_revision: str | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "duplicate_groups",
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("status", sa.String(length=16), server_default="open", nullable=False),
        sa.Column("resolution", sa.String(length=16), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=False),
        sa.Column("signature", sa.String(length=64), nullable=False),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resolved_by_id", sa.UUID(), nullable=True),
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["resolved_by_id"],
            ["users.id"],
            name=op.f("fk_duplicate_groups_resolved_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_duplicate_groups")),
    )
    op.create_index("ix_duplicate_groups_signature", "duplicate_groups", ["signature"], unique=False)
    op.create_index("ix_duplicate_groups_status", "duplicate_groups", ["status"], unique=False)
    op.create_table(
        "duplicate_ignores",
        sa.Column("track_a", sa.UUID(), nullable=False),
        sa.Column("track_b", sa.UUID(), nullable=False),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["created_by_id"],
            ["users.id"],
            name=op.f("fk_duplicate_ignores_created_by_id_users"),
            ondelete="SET NULL",
        ),
        sa.ForeignKeyConstraint(
            ["track_a"], ["tracks.id"], name=op.f("fk_duplicate_ignores_track_a_tracks"), ondelete="CASCADE"
        ),
        sa.ForeignKeyConstraint(
            ["track_b"], ["tracks.id"], name=op.f("fk_duplicate_ignores_track_b_tracks"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("track_a", "track_b", name=op.f("pk_duplicate_ignores")),
    )
    op.create_table(
        "duplicate_members",
        sa.Column("group_id", sa.UUID(), nullable=False),
        sa.Column("track_id", sa.UUID(), nullable=False),
        sa.Column(
            "reasons", postgresql.ARRAY(sa.String(length=32)), server_default=sa.text("'{}'"), nullable=False
        ),
        sa.Column("similarity", sa.Float(), nullable=True),
        sa.ForeignKeyConstraint(
            ["group_id"],
            ["duplicate_groups.id"],
            name=op.f("fk_duplicate_members_group_id_duplicate_groups"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["track_id"], ["tracks.id"], name=op.f("fk_duplicate_members_track_id_tracks"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("group_id", "track_id", name=op.f("pk_duplicate_members")),
    )
    op.create_index("ix_duplicate_members_track_id", "duplicate_members", ["track_id"], unique=False)
    op.create_table(
        "audio_fingerprints",
        sa.Column("audio_file_id", sa.UUID(), nullable=False),
        sa.Column("algorithm", sa.String(length=16), server_default="chromaprint", nullable=False),
        sa.Column("status", sa.String(length=16), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("duration_s", sa.Float(), nullable=True),
        sa.Column("fingerprint", sa.LargeBinary(), nullable=True),
        sa.Column("file_size", sa.BigInteger(), nullable=False),
        sa.Column("file_mtime", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(
            ["audio_file_id"],
            ["audio_files.id"],
            name=op.f("fk_audio_fingerprints_audio_file_id_audio_files"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("audio_file_id", name=op.f("pk_audio_fingerprints")),
    )


def downgrade() -> None:
    op.drop_table("audio_fingerprints")
    op.drop_index("ix_duplicate_members_track_id", table_name="duplicate_members")
    op.drop_table("duplicate_members")
    op.drop_table("duplicate_ignores")
    op.drop_index("ix_duplicate_groups_status", table_name="duplicate_groups")
    op.drop_index("ix_duplicate_groups_signature", table_name="duplicate_groups")
    op.drop_table("duplicate_groups")
