"""migration adoption (Phase 38, builder MA): move and rename detection is counted on library scans

* ``library_scans.files_moved`` (integer, default 0): files a scan found at a new path and paired with the row of the
  file that disappeared (the same size, and the same SHA-256 or the same duration and identifying tags; unique pairs
  only), so their tracks kept their favorites, history, playlists and migration mappings. Existing scans keep 0.

The downgrade drops the column (the moves themselves stay done: rows already point at the new paths).

Revision ID: 0078
Revises: 0077
Create Date: 2026-12-27 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0078"
down_revision: str | None = "0077"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("library_scans", sa.Column("files_moved", sa.Integer(), nullable=False, server_default="0"))


def downgrade() -> None:
    op.drop_column("library_scans", "files_moved")
