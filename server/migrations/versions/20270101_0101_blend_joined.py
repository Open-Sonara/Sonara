"""blend guests' waiting ratings (Phase 42, Sonara Blend, joining its areas)

* ``blend_guests.next_ratings``: what a guest without a name rated counts from the next tick on, like their votes, so nobody
  can tell from the moment who it was.

Revision ID: 0101
Revises: 0099
Create Date: 2027-01-01 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0101"
down_revision: str | None = "0099"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("blend_guests", sa.Column("next_ratings", postgresql.JSONB(none_as_null=True), nullable=True))


def downgrade() -> None:
    # Older code has no tick for them: they count from now on.
    op.execute("UPDATE blend_guests SET taste = jsonb_set(taste, '{ratings}', next_ratings) WHERE next_ratings IS NOT NULL")
    op.drop_column("blend_guests", "next_ratings")
