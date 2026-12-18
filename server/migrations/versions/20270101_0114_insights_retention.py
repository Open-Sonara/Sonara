"""summarizing old plays for good, and what the data checks found (Phase 43, Sonara Insights)

* ``sealed`` on ``timemachine_days``, ``timemachine_months``, ``listening_hours`` (part of their keys) and
  ``listening_sessions``: counts of plays that are no longer kept one by one. Such rows are never rebuilt; the others of
  the same month still are. ``timemachine_months.by_day``: what a sealed row counted on each of its days.
* ``timemachine_state.sealed_before`` (months before it are summarized) and ``sealed_open`` (when the last of
  them ended, per source and device, for the sessions that went on across it).
* ``imported_play_statistics.sealed_after``: summarized plays of the day the totals were read on that came after them.
* ``insights_checks``: the last result of each check of the listening data.

Revision ID: 0114
Revises: 0112
Create Date: 2027-01-01 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0114"
down_revision: str | None = "0112"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KEYS = {
    "timemachine_days": ("user_id", "day", "source_key"),
    "timemachine_months": ("user_id", "month", "source_key", "recording_key"),
    "listening_hours": ("user_id", "day", "hour", "source_key", "client_key", "context_type", "source_kind", "quality",
                        "network"),
}  # fmt: skip


def upgrade() -> None:
    for table, columns in KEYS.items():
        op.add_column(table, sa.Column("sealed", sa.Boolean(), server_default=sa.text("false"), nullable=False))
        op.drop_constraint(op.f(f"pk_{table}"), table, type_="primary")
        op.create_primary_key(op.f(f"pk_{table}"), table, [*columns, "sealed"])
    op.add_column("listening_sessions",
                  sa.Column("sealed", sa.Boolean(), server_default=sa.text("false"), nullable=False))  # fmt: skip
    op.add_column("timemachine_months", sa.Column("by_day", postgresql.JSONB(), nullable=True))
    op.add_column("timemachine_state", sa.Column("sealed_before", sa.Date(), nullable=True))
    op.add_column("timemachine_state", sa.Column("sealed_open", postgresql.JSONB(),
                                                 server_default=sa.text("'[]'::jsonb"), nullable=False))  # fmt: skip
    op.add_column("imported_play_statistics", sa.Column("sealed_after", postgresql.JSONB(), nullable=True))
    op.create_table(
        "insights_checks",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=True),
        sa.Column("check_key", sa.String(40), nullable=False),
        sa.Column("looked_at", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("found", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("repaired", sa.BigInteger(), server_default="0", nullable=False),
        sa.Column("details", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("found_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_insights_checks_user_id_users"),
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_insights_checks")),
        sa.UniqueConstraint("user_id", "check_key", name="uq_insights_checks_key", postgresql_nulls_not_distinct=True),
    )  # fmt: skip


def downgrade() -> None:
    op.drop_table("insights_checks")
    op.drop_column("imported_play_statistics", "sealed_after")
    # plays that were summarized are gone: an older version counts only what is still there one by one
    op.drop_column("timemachine_state", "sealed_open")
    op.drop_column("timemachine_state", "sealed_before")
    op.drop_column("timemachine_months", "by_day")
    op.execute("DELETE FROM listening_sessions WHERE sealed")
    op.drop_column("listening_sessions", "sealed")
    for table, columns in reversed(KEYS.items()):
        op.execute(f"DELETE FROM {table} WHERE sealed")  # noqa: S608 - fixed names
        op.drop_constraint(op.f(f"pk_{table}"), table, type_="primary")
        op.create_primary_key(op.f(f"pk_{table}"), table, list(columns))
        op.drop_column(table, "sealed")
