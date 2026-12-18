"""files written by modules, and playlists that follow a question (Phase 43, Sonara Insights)

* ``insights_exports.format`` also takes ``module``: a format that a module adds (``insights:extend``).
* ``smart_playlists.question``: the Insights question a playlist is filled from, where no rules say the same.

Revision ID: 0111
Revises: 0106
Create Date: 2027-01-01 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0111"
down_revision: str | None = "0106"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NAME = "ck_insights_exports_format"


def upgrade() -> None:
    op.drop_constraint(op.f(NAME), "insights_exports", type_="check")
    op.create_check_constraint(
        op.f(NAME), "insights_exports", "format IN ('csv', 'json', 'jsonl', 'png', 'svg', 'pdf', 'module')"
    )
    op.add_column("smart_playlists", sa.Column("question", postgresql.JSONB(), nullable=True))


def downgrade() -> None:
    # without its question a playlist would have no rules, and those match every track: it becomes an ordinary one
    op.execute("UPDATE playlists SET kind = 'custom' WHERE id IN "
               "(SELECT playlist_id FROM smart_playlists WHERE question IS NOT NULL)")  # fmt: skip
    op.execute("DELETE FROM smart_playlists WHERE question IS NOT NULL")
    op.drop_column("smart_playlists", "question")
    op.execute("DELETE FROM insights_exports WHERE format = 'module'")
    op.drop_constraint(op.f(NAME), "insights_exports", type_="check")
    op.create_check_constraint(
        op.f(NAME), "insights_exports", "format IN ('csv', 'json', 'jsonl', 'png', 'svg', 'pdf')"
    )
