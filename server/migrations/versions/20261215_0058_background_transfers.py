"""background transfers (Phase 34): stored streaming variants can be replicated, so storage job items and stored
copies accept the asset type ``variant`` (copies of ``audio_variants`` rows)

The background transfer manager's settings and pauses live in ``system_settings`` (groups ``storage_background`` and
``storage_background_state``) and need no table. Existing rows are unchanged.

Revision ID: 0058
Revises: 0057
Create Date: 2026-12-15 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0058"
down_revision: str | None = "0057"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = ("audio", "video", "artwork", "backup", "archive")
NEW = (*OLD, "variant")
TABLES = ("storage_job_items", "media_asset_locations")


def _in(values: tuple[str, ...]) -> str:
    return f"asset_type IN ({', '.join(repr(v) for v in values)})"


def upgrade() -> None:
    for table in TABLES:
        op.drop_constraint(op.f(f"ck_{table}_asset_type"), table, type_="check")
        op.create_check_constraint(op.f(f"ck_{table}_asset_type"), table, _in(NEW))


def downgrade() -> None:
    # variant job items and copy rows can't exist under the old constraint (the objects themselves stay where they are)
    op.execute("DELETE FROM storage_job_items WHERE asset_type = 'variant'")
    op.execute("DELETE FROM media_asset_locations WHERE asset_type = 'variant'")
    for table in TABLES:
        op.drop_constraint(op.f(f"ck_{table}_asset_type"), table, type_="check")
        op.create_check_constraint(op.f(f"ck_{table}_asset_type"), table, _in(OLD))
