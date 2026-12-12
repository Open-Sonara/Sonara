"""vault recycle bin (Phase 40, Sonara Vault, spec §55.21-55.22): when an entry's owner was told it expires soon, and
deletion records looked up by kind

* ``vault_recycle_bin.expiry_notified_at``: set when the owner (or, for library items, the people with
  ``vault.manage``) was told that the entry leaves the bin within three days, so the daily pass tells them once.
* ``ix_vault_deletion_records_kind`` (kind, created_at): the scanner reads the purged files of a library at the start
  of every scan, and restores re-apply records by kind.

Revision ID: 0085
Revises: 0084
Create Date: 2026-12-31 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0085"
down_revision: str | None = "0084"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("vault_recycle_bin", sa.Column("expiry_notified_at", sa.DateTime(timezone=True)))
    op.create_index("ix_vault_deletion_records_kind", "vault_deletion_records", ["kind", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_vault_deletion_records_kind", table_name="vault_deletion_records")
    op.drop_column("vault_recycle_bin", "expiry_notified_at")
