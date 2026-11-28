"""waveform bars in audio analysis (analyzer version 2)

Revision ID: 0037
Revises: 0036
Create Date: 2026-12-05 03:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0037"
down_revision: str | None = "0036"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("audio_features", sa.Column("waveform", sa.LargeBinary(), nullable=True))


def downgrade() -> None:
    op.drop_column("audio_features", "waveform")
