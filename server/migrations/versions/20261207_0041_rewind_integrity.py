"""rewind integrity: frozen Rewind playlists, server-timed quiz questions, practice retakes of challenges

Revision ID: 0041
Revises: 0038
Create Date: 2026-12-07 03:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0041"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

BACKFILL_SQL = (
    "UPDATE rewind_quizzes AS q SET practice = true, on_leaderboard = false "
    "FROM (SELECT id, row_number() OVER (PARTITION BY user_id, challenge_id ORDER BY created_at, id) AS n "
    "      FROM rewind_quizzes WHERE challenge_id IS NOT NULL) AS r "
    "WHERE q.id = r.id AND r.n > 1"
)


def upgrade() -> None:
    # The track ids of a stored report's eight playlists, captured when it is finalized (null: not captured yet).
    op.add_column("rewind_reports", sa.Column("collections", postgresql.JSONB(), nullable=True))
    # When each question was first served ({"0": "2026-12-07T03:00:00+00:00", …}): the time bonus is measured here.
    op.add_column(
        "rewind_quizzes",
        sa.Column("served_at", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )
    # Retakes of a challenge are practice: they never reach its leaderboard.
    op.add_column(
        "rewind_quizzes", sa.Column("practice", sa.Boolean(), nullable=False, server_default=sa.text("false"))
    )
    # Attempts made before this: only each person's first attempt at a challenge stays ranked.
    op.execute(BACKFILL_SQL)


def downgrade() -> None:
    op.drop_column("rewind_quizzes", "practice")
    op.drop_column("rewind_quizzes", "served_at")
    op.drop_column("rewind_reports", "collections")
