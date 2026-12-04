"""split a download into tracks (Phase 35): download_jobs.split, what the person asked for ("it's a whole album or
mix") and how far it got, with a partial index for the downloads whose split hasn't started yet

Revision ID: 0066
Revises: 0062
Create Date: 2026-12-17 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0066"
down_revision: str | None = "0062"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Existing downloads have none (null): they were never asked to be split.
    op.add_column("download_jobs", sa.Column("split", postgresql.JSONB()))
    op.create_index("ix_download_jobs_split_waiting", "download_jobs", ["finished_at"],
                    postgresql_where=sa.text("(split ->> 'state') = 'waiting'"))  # fmt: skip


def downgrade() -> None:
    op.drop_index("ix_download_jobs_split_waiting", table_name="download_jobs")
    op.drop_column("download_jobs", "split")
