"""vault revisions (Phase 40, Sonara Vault, spec 55.23): indexes for the metadata history's Vault links

* ``ix_metadata_change_sets_operation``: change sets of one protected operation, Flow run or migration job
  (``GET /metadata/changes?operation_id=``).
* ``ix_metadata_change_sets_reverts`` and ``ix_metadata_change_sets_restored_from``: the self references an undo and a
  restore set, so deleting old change sets (``metadata_history.trim``) doesn't scan the table for each one.
* ``ix_migration_journal_change_set``: the journal entries that keep a change set from being trimmed.

All partial (``IS NOT NULL``); nothing is rewritten. The downgrade drops them.

Revision ID: 0086
Revises: 0085
Create Date: 2026-12-31 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0086"
down_revision: str | None = "0085"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_INDEXES = (
    ("ix_metadata_change_sets_operation", "metadata_change_sets", "operation_id"),
    ("ix_metadata_change_sets_reverts", "metadata_change_sets", "reverts_id"),
    ("ix_metadata_change_sets_restored_from", "metadata_change_sets", "restored_from_id"),
    ("ix_migration_journal_change_set", "migration_journal", "change_set_id"),
)


def upgrade() -> None:
    for name, table, column in _INDEXES:
        op.create_index(name, table, [column], unique=False, postgresql_where=sa.text(f"{column} IS NOT NULL"))


def downgrade() -> None:
    for name, table, _column in reversed(_INDEXES):
        op.drop_index(name, table_name=table)
