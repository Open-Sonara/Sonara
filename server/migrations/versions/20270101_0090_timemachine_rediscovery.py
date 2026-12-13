"""timemachine rediscovery (Phase 41, Sonara Time Machine): ``timemachine_runs`` (when each person's forgotten
favorites, milestones and missing recordings were last computed, with the data version and scope signature they
used) and ``timemachine_missing`` (the stored list of recordings a person played that can't be played now, with
their reason and when each was first found missing). Both are derived: dropping them only means the next computation
starts over (and sends no per-item events).

Revision ID: 0090
Revises: 0089
Create Date: 2027-01-01 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0090"
down_revision: str | None = "0089"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# frozen copies of the vocabularies in models/timemachine_rediscovery.py
RUN_KINDS = "'forgotten', 'milestones', 'missing'"
MISSING_REASONS = "'deleted', 'file_missing', 'storage_unavailable', 'not_imported', 'unmatched_reference', 'version_missing'"


def upgrade() -> None:
    op.create_table(
        "timemachine_runs",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("data_version", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("signature", sa.String(length=64), server_default="", nullable=False),
        sa.Column("algorithm_version", sa.Integer(), server_default="0", nullable=False),
        sa.Column(
            "summary",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.CheckConstraint(f"kind IN ({RUN_KINDS})", name=op.f("ck_timemachine_runs_kind")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_timemachine_runs_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "kind", name=op.f("pk_timemachine_runs")),
    )
    op.create_table(
        "timemachine_missing",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("recording_key", sa.String(length=80), nullable=False),
        sa.Column("track_id", sa.UUID(), nullable=True),
        sa.Column("external_recording_id", sa.UUID(), nullable=True),
        sa.Column("title", sa.String(length=500), nullable=True),
        sa.Column("artist", sa.String(length=500), nullable=True),
        sa.Column("album", sa.String(length=500), nullable=True),
        sa.Column("reason", sa.String(length=32), nullable=False),
        sa.Column("plays", sa.Integer(), server_default="0", nullable=False),
        sa.Column("listened_ms", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("first_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("first_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("computed_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(f"reason IN ({MISSING_REASONS})", name=op.f("ck_timemachine_missing_reason")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_timemachine_missing_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "recording_key", name=op.f("pk_timemachine_missing")),
    )
    op.create_index(
        "ix_timemachine_missing_user_plays", "timemachine_missing", ["user_id", "plays"], unique=False
    )
    op.create_index(
        "ix_timemachine_missing_user_reason", "timemachine_missing", ["user_id", "reason"], unique=False
    )


def downgrade() -> None:
    op.drop_index("ix_timemachine_missing_user_reason", table_name="timemachine_missing")
    op.drop_index("ix_timemachine_missing_user_plays", table_name="timemachine_missing")
    op.drop_table("timemachine_missing")
    op.drop_table("timemachine_runs")
