"""statistics cards and achievements (Phase 43, Sonara Insights)

* ``insights_card_designs``: how somebody's cards look; at most one is the one they use when they choose none.
* ``insights_cards``: cards as they were when they were made: their content, never a picture.
* ``insights_achievement_states``: when somebody's achievements were worked out, and what the next time compares with.

Revision ID: 0112
Revises: 0111
Create Date: 2027-01-01 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0112"
down_revision: str | None = "0111"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

KINDS = ("favorite_track", "favorite_artist", "top_tracks", "top_artists", "listening_time", "genres", "heatmap",
         "discovery", "achievement", "taste_profile", "blend")  # fmt: skip


def _json(name: str, default: str = "'{}'::jsonb") -> sa.Column[object]:
    return sa.Column(
        name, postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text(default), nullable=False
    )


def _created(name: str = "created_at") -> sa.Column[object]:
    return sa.Column(name, sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False)


def upgrade() -> None:
    op.create_table(
        "insights_card_designs",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("description", sa.String(length=1000), server_default="", nullable=False),
        _json("design"),
        sa.Column("ref", sa.String(length=64), nullable=True),
        sa.Column("is_default", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("id", sa.Uuid(), nullable=False),
        _created(),
        _created("updated_at"),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_insights_card_designs_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_insights_card_designs")),
    )
    op.create_index("ix_insights_card_designs_user", "insights_card_designs", ["user_id", "created_at"])
    op.create_index("uq_insights_card_designs_default", "insights_card_designs", ["user_id"], unique=True,
                    postgresql_where=sa.text("is_default"))  # fmt: skip
    op.create_table(
        "insights_cards",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=24), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=False),
        _json("data"),
        _json("design"),
        sa.Column("first_day", sa.Date(), nullable=True),
        sa.Column("last_day", sa.Date(), nullable=True),
        sa.Column("origin", sa.String(length=16), server_default="user", nullable=False),
        sa.Column("job_key", sa.String(length=200), nullable=True),
        sa.Column("id", sa.Uuid(), nullable=False),
        _created(),
        sa.CheckConstraint(f"kind IN ({', '.join(repr(k) for k in KINDS)})", name=op.f("ck_insights_cards_kind")),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_insights_cards_user_id_users"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_insights_cards")),
    )  # fmt: skip
    op.create_index("ix_insights_cards_user", "insights_cards", ["user_id", "created_at"])
    op.create_index("uq_insights_cards_key", "insights_cards", ["user_id", "job_key"], unique=True,
                    postgresql_where=sa.text("job_key IS NOT NULL"))  # fmt: skip

    op.create_table(
        "insights_achievement_states",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("full_at", sa.DateTime(timezone=True), nullable=True),
        _json("data"),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_insights_achievement_states_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("user_id", name=op.f("pk_insights_achievement_states")),
    )


def downgrade() -> None:
    op.drop_table("insights_achievement_states")
    op.drop_table("insights_cards")
    op.drop_table("insights_card_designs")
