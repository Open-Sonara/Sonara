"""watch sources (Phase 37, Sonara Watch: labels, compositions, credits, feeds, discovery searches and module targets):
an index on ``catalog_change_events`` by the reference a change came from (``source_kind``, ``source_id``,
``observed_at``), which a monitoring target's matches, its Discovery Inbox items and an artist's collaborations are
read through. No data changes.

Revision ID: 0072
Revises: 0069
Create Date: 2026-12-23 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0072"
down_revision: str | None = "0069"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index(
        "ix_catalog_change_events_source", "catalog_change_events", ["source_kind", "source_id", "observed_at"]
    )


def downgrade() -> None:
    op.drop_index("ix_catalog_change_events_source", table_name="catalog_change_events")
