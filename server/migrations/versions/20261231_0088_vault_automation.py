"""vault automation (Phase 40, Sonara Vault): the protected operation kind ``flow.checkpoint`` (a workflow's "create
an operation recovery point" step, recorded and never guarded) and the Vault job kind ``rollback`` (putting a
protected operation's rows and files back).

Only two CHECK constraints change. The downgrade deletes the rows that use the new values first (the operations a
workflow recorded and rollback jobs), so the old constraints hold.

Revision ID: 0088
Revises: 0087
Create Date: 2026-12-31 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0088"
down_revision: str | None = "0087"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# frozen copies (the models may grow after this migration)
_OPERATION_KINDS = ("library_root.remove", "tracks.purge", "audio_file.purge", "duplicates.merge", "inbox.rollback",
                    "inbox.delete_file", "compilations.remove_original", "quality.replace", "storage.delete_source",
                    "library.rewrite_tags", "library.organize", "metadata.merge", "metadata.bulk_edit",
                    "playlist.replace", "migration.import", "user.delete", "flow.replace", "settings.change",
                    "db.upgrade", "collections.cleanup", "privacy.delete")  # fmt: skip
_JOB_KINDS = ("backup", "verify", "restore", "restore_test", "retention", "gc", "protect", "purge", "trash", "reindex",
              "sync", "rotate_key", "report")  # fmt: skip


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _replace(table: str, name: str, condition: str) -> None:
    op.drop_constraint(op.f(name), table, type_="check")
    op.create_check_constraint(op.f(name), table, condition)


def upgrade() -> None:
    _replace("vault_operations", "ck_vault_operations_kind", _in("kind", (*_OPERATION_KINDS, "flow.checkpoint")))
    _replace("vault_jobs", "ck_vault_jobs_kind", _in("kind", (*_JOB_KINDS, "rollback")))


def downgrade() -> None:
    op.execute("DELETE FROM vault_jobs WHERE kind = 'rollback'")
    op.execute("DELETE FROM vault_operations WHERE kind = 'flow.checkpoint'")
    _replace("vault_jobs", "ck_vault_jobs_kind", _in("kind", _JOB_KINDS))
    _replace("vault_operations", "ck_vault_operations_kind", _in("kind", _OPERATION_KINDS))
