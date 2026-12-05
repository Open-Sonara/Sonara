"""scan skipped formats (Phase 36, Sonara Quality analysis): library_scans.skipped_formats, the audio files a scan
found in formats Sonara doesn't catalogue, per library and extension (``{"<library root id>": {".tak": 3}}``), so Audio
Health can report them. Existing scans get an empty object; nothing else changes.

Revision ID: 0068
Revises: 0067
Create Date: 2026-12-19 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0068"
down_revision: str | None = "0067"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column(
        "library_scans",
        sa.Column("skipped_formats", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
    )


def downgrade() -> None:
    op.drop_column("library_scans", "skipped_formats")
