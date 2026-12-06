"""imported history (Phase 38, builder MH): which part of a person's track statistics came from imported history,
and stored Rewind reports that imported history made out of date

* ``user_track_statistics.imported_play_count`` (integer) and ``imported_listened_ms`` (bigint), both ``NOT NULL
  DEFAULT 0``: how much of ``play_count`` and ``total_listened_ms`` imported history and imported play counts add
  (the combination rule in ``privacy.rebuild_track_statistics``). Milestones and live listening counters subtract
  them, so imported history never earns a milestone. Existing rows get 0, which is right: nothing was imported
  before this phase.
* ``rewind_reports.stale_at`` (timestamptz, nullable): when imported history first overlapped a stored report's
  period. The report itself is kept as generated ("Update with imported history" regenerates it, which clears the
  mark). Existing reports get null (not stale).

Nothing existing is rewritten; the downgrade drops the three columns.

Revision ID: 0081
Revises: 0077
Create Date: 2026-12-27 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0081"
down_revision: str | None = "0077"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "user_track_statistics",
        sa.Column("imported_play_count", sa.Integer(), server_default="0", nullable=False),
    )
    op.add_column(
        "user_track_statistics",
        sa.Column("imported_listened_ms", sa.BigInteger(), server_default="0", nullable=False),
    )
    op.add_column("rewind_reports", sa.Column("stale_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("rewind_reports", "stale_at")
    op.drop_column("user_track_statistics", "imported_listened_ms")
    op.drop_column("user_track_statistics", "imported_play_count")
