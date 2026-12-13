"""timemachine held notifications (Phase 41, Sonara Time Machine automation): ``timemachine_ledger.notification``
keeps a Time Machine notification that is waiting for the end of the person's quiet hours (its title, body and data;
``due_at`` says when the hourly tick sends it). It is cleared once the notification is sent or dropped, so the ledger
row stays only as the record that the notification happened.

Revision ID: 0092
Revises: 0091
Create Date: 2027-01-01 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0092"
down_revision: str | None = "0091"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "timemachine_ledger",
        sa.Column("notification", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
    )


def downgrade() -> None:
    op.drop_column("timemachine_ledger", "notification")
