"""blend voting (Phase 42, Sonara Blend, voting and curating): what an anonymous vote needs so that the moment it was cast
doesn't give anyone away, and what the curated section needs.

* ``blend_feedback.held``: nobody but its author sees this vote yet; ``next_value``: what a vote that counts already
  changes to (``cleared``: it goes away). The next tick publishes both.
* ``blend_exclusions.held`` and ``withdrawn``: the same for what a person leaves out.
* ``blend_curated.suggested``: the track came in as a suggestion that was approved.
* ``blends.curation_version``: guards reordering of the curated section (``expected_version``).

Revision ID: 0098
Revises: 0093
Create Date: 2027-01-01 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0098"
down_revision: str | None = "0093"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NEXT_VALUES = ("like", "love", "dislike", "skip", "more", "less", "veto", "approve", "reject", "cleared")
FLAGS = (
    ("blend_feedback", "held"),
    ("blend_exclusions", "held"),
    ("blend_exclusions", "withdrawn"),
    ("blend_curated", "suggested"),
)


def upgrade() -> None:
    for table, column in FLAGS:
        op.add_column(
            table, sa.Column(column, sa.Boolean(), server_default=sa.text("false"), nullable=False)
        )
    op.add_column("blend_feedback", sa.Column("next_value", sa.String(length=16), nullable=True))
    op.create_check_constraint(
        op.f("ck_blend_feedback_next_value"),
        "blend_feedback",
        f"next_value IN ({', '.join(repr(v) for v in NEXT_VALUES)})",
    )
    op.add_column(
        "blends", sa.Column("curation_version", sa.Integer(), server_default="1", nullable=False)
    )


def downgrade() -> None:
    # Votes nobody has seen yet wait for a tick that older code doesn't have: they count from now on, as older code
    # would have counted them at once, and what was taken back goes.
    op.execute("DELETE FROM blend_feedback WHERE next_value = 'cleared'")
    op.execute("UPDATE blend_feedback SET value = next_value WHERE next_value IS NOT NULL")
    op.execute("DELETE FROM blend_exclusions WHERE withdrawn")
    op.drop_column("blends", "curation_version")
    op.drop_constraint(op.f("ck_blend_feedback_next_value"), "blend_feedback", type_="check")
    op.drop_column("blend_feedback", "next_value")
    for table, column in reversed(FLAGS):
        op.drop_column(table, column)
