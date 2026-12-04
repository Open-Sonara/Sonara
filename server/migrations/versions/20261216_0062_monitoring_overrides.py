"""collections monitoring (Phase 35, B2): followed_artists.overrides, the monitoring settings a person set for one
artist (everything else is inherited from the artist's profile, their library defaults and the server)

Revision ID: 0062
Revises: 0060
Create Date: 2026-12-16 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0062"
down_revision: str | None = "0060"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Existing follows set nothing for themselves: an empty object (every value inherited) keeps them as they are.
    op.add_column(
        "followed_artists",
        sa.Column("overrides", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )


def downgrade() -> None:
    op.drop_column("followed_artists", "overrides")
