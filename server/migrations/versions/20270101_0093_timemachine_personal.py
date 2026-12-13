"""timemachine personal (Phase 41, Sonara Time Machine, life chapters, memories, exclusions and deleting Time Machine
data)

* ``timemachine_exclusions.label`` (500): what the excluded thing was called when it was excluded (a track, artist,
  album or recording title, a date range), so the list still reads after the target is gone or was only ever known
  by its title and artist (``s:`` recording keys).
* ``vault_deletion_records.kind`` allows ``timemachine_data``: deleting all of a person's Time Machine data
  (``DELETE /timemachine/data``) is recorded like deleting Watch data, so restoring an older backup doesn't bring
  memories, life chapters or images back.

The downgrade deletes the ``timemachine_data`` records first so the old check holds, then drops the column.

Revision ID: 0093
Revises: 0089
Create Date: 2027-01-01 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0093"
down_revision: str | None = "0089"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

_KINDS = "'user', 'listening_history', 'watch_data', 'entity_purge', 'track_purge', 'file_purge'"


def upgrade() -> None:
    op.add_column("timemachine_exclusions", sa.Column("label", sa.String(length=500), nullable=True))
    op.drop_constraint(op.f("ck_vault_deletion_records_kind"), "vault_deletion_records", type_="check")
    op.create_check_constraint(
        op.f("ck_vault_deletion_records_kind"),
        "vault_deletion_records",
        f"kind IN ({_KINDS}, 'timemachine_data')",
    )


def downgrade() -> None:
    op.execute("DELETE FROM vault_deletion_records WHERE kind = 'timemachine_data'")
    op.drop_constraint(op.f("ck_vault_deletion_records_kind"), "vault_deletion_records", type_="check")
    op.create_check_constraint(
        op.f("ck_vault_deletion_records_kind"), "vault_deletion_records", f"kind IN ({_KINDS})"
    )
    op.drop_column("timemachine_exclusions", "label")
