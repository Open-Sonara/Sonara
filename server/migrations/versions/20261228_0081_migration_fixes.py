"""migration fixes (Phase 38): indexes for bulk mapping deletes and job-wide provenance removal

* ``ix_migration_journal_mapping`` and ``ix_migration_review_items_mapping``: partial indexes on ``mapping_id``
  (``WHERE mapping_id IS NOT NULL``). Both columns are foreign keys ``ON DELETE SET NULL`` into
  ``migration_source_mappings``; rollback forgets mappings in bulk and a deleted source cascades its mappings, and
  without an index every deleted mapping scanned both tables.
* ``ix_listening_event_sources_job``: a partial index on ``listening_event_sources.job_id`` (``WHERE job_id IS NOT
  NULL``): rollback removes a job's provenance rows by job, and deleting a job sets them to null.

Nothing existing is rewritten; the downgrade drops the three indexes.

Revision ID: 0081
Revises: 0080
Create Date: 2026-12-28 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0081"
down_revision: str | None = "0080"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

INDEXES = (
    ("ix_migration_journal_mapping", "migration_journal", "mapping_id"),
    ("ix_migration_review_items_mapping", "migration_review_items", "mapping_id"),
    ("ix_listening_event_sources_job", "listening_event_sources", "job_id"),
)


def upgrade() -> None:
    for name, table, column in INDEXES:
        op.create_index(name, table, [column], postgresql_where=sa.text(f"{column} IS NOT NULL"))


def downgrade() -> None:
    for name, table, _ in reversed(INDEXES):
        op.drop_index(name, table_name=table)
