"""how lamps looked before they followed the music (Phase 44, Sonara Visualizer, spec §59.31)

* ``visualizer_lights.snapshot`` and ``snapshot_at``: the state of a device's lamps before Sonara changed them, as long as they
  follow the music. They're put back from it at the end, also by the next start when a server stopped in the middle.

Revision ID: 0119
Revises: 0116
Create Date: 2027-01-09 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0119"
down_revision: str | None = "0116"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "visualizer_lights", sa.Column("snapshot", postgresql.JSONB(astext_type=sa.Text()), nullable=True)
    )
    op.add_column("visualizer_lights", sa.Column("snapshot_at", sa.DateTime(timezone=True), nullable=True))


def downgrade() -> None:
    op.drop_column("visualizer_lights", "snapshot_at")
    op.drop_column("visualizer_lights", "snapshot")
