"""visualizer collections remember what was published (Phase 44): ``visualizer_collections.base``, so an update of an installed
collection keeps what the person changed, as it does for presets

Revision ID: 0116
Revises: 0115
Create Date: 2027-01-06 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0116"
down_revision: str | None = "0115"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "visualizer_collections", sa.Column("base", postgresql.JSONB(astext_type=sa.Text()), nullable=True)
    )


def downgrade() -> None:
    op.drop_column("visualizer_collections", "base")
