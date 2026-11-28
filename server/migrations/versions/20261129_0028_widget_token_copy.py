"""widgets: keep an encrypted copy of each widget token so its owner can see the embed codes again

Revision ID: 0028
Revises: 0027
Create Date: 2026-11-29 13:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0028"
down_revision: str | None = "0027"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("widget_tokens", sa.Column("token_encrypted", sa.LargeBinary(), nullable=True))


def downgrade() -> None:
    op.drop_column("widget_tokens", "token_encrypted")
