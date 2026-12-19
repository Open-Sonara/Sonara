"""recommendation offers (Phase 43, §58.14, §58.15, §58.33)

* ``recommendation_offers``: which recordings a recommendation list held, per person, place, algorithm and month, and
  when the list was on a screen. Kept ``insights.retention.offers`` days.
* ``recommendation_offer_days``: what became of them, as counts per day, once the single rows are gone.
* ``timemachine_mixes.strategy``: ``top_artists``, ``forgotten_albums`` and ``past_genres``.

Revision ID: 0107
Revises: 0106
Create Date: 2027-01-03 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0107"
down_revision: str | None = "0106"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OUTCOMES = ("offered", "shown", "selected", "played", "completed", "skipped", "first_listens", "repeated", "liked",
            "hidden", "added", "acquired")  # fmt: skip
STRATEGIES = ("most_played", "most_listened", "historical_favorites", "first_discoveries", "forgotten_favorites",
              "representative", "chronological", "deep_cuts", "artist_journey", "custom", "on_this_day")  # fmt: skip
NEW_STRATEGIES = ("top_artists", "forgotten_albums", "past_genres")
CONSTRAINT = "ck_timemachine_mixes_strategy"  # (op.f only works while a migration runs: backups read the files, too)


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _list(name: str, length: int) -> sa.Column[object]:
    return sa.Column(
        name,
        postgresql.ARRAY(sa.String(length)),
        server_default=sa.text("'{}'::character varying[]"),
        nullable=False,
    )


def _time(name: str, *, nullable: bool = False) -> sa.Column[object]:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=None if nullable else sa.text("now()"),
        nullable=nullable,
    )


def upgrade() -> None:
    op.create_table(
        "recommendation_offers",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("month", sa.Date(), nullable=False),
        sa.Column("surface", sa.String(24), nullable=False),
        sa.Column("algorithm", sa.String(64), nullable=False),
        sa.Column("recording_key", sa.String(80), nullable=False),
        sa.Column("algorithm_version", sa.SmallInteger(), server_default="1", nullable=False),
        _list("providers", 64),
        _list("sets", 96),
        sa.Column("times", sa.Integer(), server_default="1", nullable=False),
        _time("first_at"),
        _time("last_at"),
        _time("shown_at", nullable=True),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_recommendation_offers_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "user_id",
            "month",
            "surface",
            "algorithm",
            "recording_key",
            name=op.f("pk_recommendation_offers"),
        ),
    )
    op.create_index("ix_recommendation_offers_last", "recommendation_offers", ["last_at"])
    op.create_index("ix_recommendation_offers_recording", "recommendation_offers", ["recording_key"])
    op.create_table(
        "recommendation_offer_days",
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("day", sa.Date(), nullable=False),
        sa.Column("surface", sa.String(24), nullable=False),
        sa.Column("algorithm", sa.String(64), nullable=False),
        sa.Column("algorithm_version", sa.SmallInteger(), nullable=False),
        _list("providers", 64),
        *(sa.Column(name, sa.Integer(), server_default="0", nullable=False) for name in OUTCOMES),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_recommendation_offer_days_user_id_users"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint(
            "user_id",
            "day",
            "surface",
            "algorithm",
            "algorithm_version",
            "providers",
            name=op.f("pk_recommendation_offer_days"),
        ),
    )
    op.drop_constraint(op.f(CONSTRAINT), "timemachine_mixes", type_="check")
    op.create_check_constraint(op.f(CONSTRAINT), "timemachine_mixes", _in("strategy", STRATEGIES + NEW_STRATEGIES))


def downgrade() -> None:
    # A mix made with a strategy the older version doesn't know can't be generated there; the playlists made from it
    # stay. Its definition would break every list of mixes, so it goes.
    op.execute(sa.text(f"DELETE FROM timemachine_mixes WHERE {_in('strategy', NEW_STRATEGIES)}"))  # noqa: S608
    op.drop_constraint(op.f(CONSTRAINT), "timemachine_mixes", type_="check")
    op.create_check_constraint(op.f(CONSTRAINT), "timemachine_mixes", _in("strategy", STRATEGIES))
    op.drop_table("recommendation_offer_days")
    op.drop_table("recommendation_offers")
