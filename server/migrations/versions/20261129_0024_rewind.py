"""Sonara Rewind: stored reports, quizzes, challenges, achievements; user time zone

Revision ID: 0024
Revises: 0023
Create Date: 2026-11-29 05:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0024"
down_revision: str | None = "0023"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _timestamps() -> list[sa.Column]:
    return [
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
    ]


def upgrade() -> None:
    op.add_column("user_preferences", sa.Column("timezone", sa.String(length=64), nullable=True))

    op.create_table(
        "rewind_reports",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("period_key", sa.String(length=32), nullable=False),
        sa.Column("kind", sa.String(length=16), nullable=False),
        sa.Column("tz", sa.String(length=64), nullable=False),
        sa.Column("first_day", sa.Date(), nullable=False),
        sa.Column("last_day", sa.Date(), nullable=False),
        sa.Column("data", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("finalized", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("generated_at", sa.DateTime(timezone=True), nullable=False),
        *_timestamps(),
        sa.CheckConstraint("kind IN ('week', 'month', 'quarter', 'year')", name=op.f("ck_rewind_reports_kind")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_rewind_reports_user_id_users"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rewind_reports")),
    )
    op.create_index("uq_rewind_reports_user_period", "rewind_reports", ["user_id", "period_key"], unique=True)

    op.create_table(
        "rewind_challenges",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("code", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("difficulty", sa.String(length=8), nullable=False),
        sa.Column("questions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_by_id", sa.UUID(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        *_timestamps(),
        sa.CheckConstraint(
            "difficulty IN ('easy', 'normal', 'hard', 'expert')", name=op.f("ck_rewind_challenges_difficulty")
        ),
        sa.ForeignKeyConstraint(
            ["created_by_id"], ["users.id"], name=op.f("fk_rewind_challenges_created_by_id_users"), ondelete="SET NULL"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rewind_challenges")),
    )
    op.create_index("uq_rewind_challenges_code", "rewind_challenges", ["code"], unique=True)

    op.create_table(
        "rewind_quizzes",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("period_key", sa.String(length=32), nullable=True),
        sa.Column("difficulty", sa.String(length=8), nullable=False),
        sa.Column("challenge_id", sa.UUID(), nullable=True),
        sa.Column("questions", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("answers", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("time_bonus", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column("score", sa.Integer(), server_default="0", nullable=False),
        sa.Column("correct", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("streak", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("best_streak", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("on_leaderboard", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        *_timestamps(),
        sa.CheckConstraint("difficulty IN ('easy', 'normal', 'hard', 'expert')", name=op.f("ck_rewind_quizzes_difficulty")),
        sa.ForeignKeyConstraint(
            ["challenge_id"], ["rewind_challenges.id"], name=op.f("fk_rewind_quizzes_challenge_id_rewind_challenges"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_rewind_quizzes_user_id_users"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rewind_quizzes")),
    )
    op.create_index("ix_rewind_quizzes_user", "rewind_quizzes", ["user_id", "difficulty"], unique=False)
    op.create_index("ix_rewind_quizzes_challenge", "rewind_quizzes", ["challenge_id"], unique=False)

    op.create_table(
        "rewind_achievements",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("code", sa.String(length=32), nullable=False),
        sa.Column("earned_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("details", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_rewind_achievements_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("user_id", "code", name=op.f("pk_rewind_achievements")),
    )


def downgrade() -> None:
    op.drop_table("rewind_achievements")
    op.drop_index("ix_rewind_quizzes_challenge", table_name="rewind_quizzes")
    op.drop_index("ix_rewind_quizzes_user", table_name="rewind_quizzes")
    op.drop_table("rewind_quizzes")
    op.drop_index("uq_rewind_challenges_code", table_name="rewind_challenges")
    op.drop_table("rewind_challenges")
    op.drop_index("uq_rewind_reports_user_period", table_name="rewind_reports")
    op.drop_table("rewind_reports")
    op.drop_column("user_preferences", "timezone")
