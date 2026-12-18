"""what Sonara counts of everyone's listening (Phase 43, Sonara Insights)

* ``timemachine_days`` and ``timemachine_months``: plays and starts whose outcome is known, time at the clock and
  distinct parts heard; days also plays without a listening time and their tracks' lengths; months also completed plays
  and the days with a play (``day_mask``). Everyone's rollups are built again (aggregate version 2).
* ``listening_hours``: per local day and hour, by source, client, context, what started it, quality and network.
* ``listening_sessions``: reconstructed sessions, so a year of them needn't be put together again for every request.
* ``timemachine_state``: the gap the stored sessions were split with and how far they go, and the data version Time
  Machine's own computations last followed.
* ``rewind_reports.scope_key``: a Rewind about one artist or genre, stored beside the whole one of its period.

Revision ID: 0104
Revises: 0102
Create Date: 2027-01-02 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0104"
down_revision: str | None = "0102"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _count(name: str) -> sa.Column[int]:
    return sa.Column(name, sa.Integer(), server_default="0", nullable=False)


def _big(name: str) -> sa.Column[int]:
    return sa.Column(name, sa.BigInteger(), server_default="0", nullable=False)


def _key(name: str, size: int) -> sa.Column[str]:
    return sa.Column(name, sa.String(size), server_default="", nullable=False)


def _outcomes() -> list[sa.Column[int]]:
    return [_count("known_outcome"), _count("known_plays"), _big("wall_ms"), _count("wall_events"), _big("covered_ms"),
            _count("covered_events"), _big("equivalent_milli")]  # fmt: skip


def _estimate() -> list[sa.Column[int]]:
    return [_count("unknown_plays"), _big("estimate_ms")]


def upgrade() -> None:
    for column in (*_outcomes(), *_estimate()):
        op.add_column("timemachine_days", column)
    for column in (_count("completed"), _count("day_mask"), *_outcomes()):
        op.add_column("timemachine_months", column)
    op.add_column("timemachine_state", sa.Column("session_gap_min", sa.SmallInteger(), nullable=True))
    op.add_column("timemachine_state", sa.Column("sessions_through", sa.Date(), nullable=True))
    op.add_column("timemachine_state", sa.Column("followed_version", sa.BigInteger(), nullable=True))
    op.create_table(
        "listening_hours",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("hour", sa.SmallInteger(), nullable=False),
        sa.Column("source_key", sa.String(40), nullable=False),
        _key("client_key", 130),
        _key("context_type", 16),
        _key("source_kind", 24),
        _key("quality", 12),
        _key("network", 8),
        _count("events"),
        _count("plays"),
        _big("listened_ms"),
        _count("unknown_duration"),
        _count("completed"),
        _count("skipped"),
        _count("minute_precision"),
        _count("unmatched"),
        *_outcomes(),
        *_estimate(),
        sa.CheckConstraint("hour BETWEEN -1 AND 23", name=op.f("ck_listening_hours_hour")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_listening_hours_user_id_users"),
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "day", "hour", "source_key", "client_key", "context_type", "source_kind",
                                "quality", "network", name=op.f("pk_listening_hours")),
    )  # fmt: skip
    op.create_table(
        "listening_sessions",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("first_event_id", sa.UUID(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source_key", sa.String(40), nullable=False),
        _key("client_key", 130),
        sa.Column("gap_min", sa.SmallInteger(), nullable=False),
        _count("events"),
        _count("plays"),
        _big("listened_ms"),
        _count("unknown_duration"),
        _count("completed"),
        _count("skipped"),
        _count("minute_precision"),
        _count("known_outcome"),
        _count("known_plays"),
        _count("tracks"),
        sa.Column("truncated", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_listening_sessions_user_id_users"),
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("user_id", "first_event_id", name=op.f("pk_listening_sessions")),
    )  # fmt: skip
    op.create_index("ix_listening_sessions_user_day", "listening_sessions", ["user_id", "day"])
    op.add_column("rewind_reports", sa.Column("scope_key", sa.String(48), server_default="", nullable=False))
    op.drop_index("uq_rewind_reports_user_period", table_name="rewind_reports")
    op.create_index("uq_rewind_reports_user_period", "rewind_reports", ["user_id", "period_key", "scope_key"],
                    unique=True)  # fmt: skip


def downgrade() -> None:
    op.execute("DELETE FROM rewind_reports WHERE scope_key <> ''")  # only the whole Rewind of a period fits before
    op.drop_index("uq_rewind_reports_user_period", table_name="rewind_reports")
    op.create_index("uq_rewind_reports_user_period", "rewind_reports", ["user_id", "period_key"], unique=True)
    op.drop_column("rewind_reports", "scope_key")
    op.drop_table("listening_sessions")
    op.drop_table("listening_hours")
    for column in ("followed_version", "sessions_through", "session_gap_min"):
        op.drop_column("timemachine_state", column)
    for column in reversed([_count("completed"), _count("day_mask"), *_outcomes()]):
        op.drop_column("timemachine_months", column.name)
    for column in reversed([*_outcomes(), *_estimate()]):
        op.drop_column("timemachine_days", column.name)
    # older versions count everyone again (their algorithm version is 1)
    op.execute("UPDATE timemachine_state SET algorithm_version = 0, complete_through = NULL")
