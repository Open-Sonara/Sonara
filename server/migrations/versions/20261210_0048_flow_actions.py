"""flow actions: scans of one folder of a library root (library_scans.sub_path) and scans requested by automations
(trigger "automation"); downloads requested by automations (download_jobs.automatic), which never skip the
authorized sources

Revision ID: 0048
Revises: 0047
Create Date: 2026-12-10 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0048"
down_revision: str | None = "0047"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


_TRIGGERS = "'manual', 'scheduled', 'setup', 'root_added', 'watch'"


def upgrade() -> None:
    op.add_column("library_scans", sa.Column("sub_path", sa.Text()))
    op.drop_constraint(op.f("ck_library_scans_trigger"), "library_scans", type_="check")
    op.create_check_constraint(
        op.f("ck_library_scans_trigger"), "library_scans", f"trigger IN ({_TRIGGERS}, 'automation')"
    )
    op.add_column(
        "download_jobs", sa.Column("automatic", sa.Boolean(), nullable=False, server_default=sa.text("false"))
    )


def downgrade() -> None:
    op.drop_column("download_jobs", "automatic")
    op.execute("UPDATE library_scans SET trigger = 'manual' WHERE trigger = 'automation'")
    op.drop_constraint(op.f("ck_library_scans_trigger"), "library_scans", type_="check")
    op.create_check_constraint(op.f("ck_library_scans_trigger"), "library_scans", f"trigger IN ({_TRIGGERS})")
    op.drop_column("library_scans", "sub_path")
