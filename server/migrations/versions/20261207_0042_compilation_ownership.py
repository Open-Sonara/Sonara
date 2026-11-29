"""compilations: which download an import made itself, and whether every song is by the album artist

Revision ID: 0042
Revises: 0038
Create Date: 2026-12-07 03:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0042"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # The download job of a link source was started by this import (not an earlier request or a file the library
    # already had), and the audio file that download created: only that file may be removed after a split.
    op.add_column("compilation_sources",
                  sa.Column("own_download", sa.Boolean(), server_default=sa.text("false"), nullable=False))  # fmt: skip
    op.add_column("compilation_sources", sa.Column("downloaded_file_id", sa.UUID(), nullable=True))
    op.create_foreign_key(op.f("fk_compilation_sources_downloaded_file_id_audio_files"), "compilation_sources",
                          "audio_files", ["downloaded_file_id"], ["id"], ondelete="SET NULL")  # fmt: skip
    # Chapters without an artist are by the album artist only when someone says so.
    op.add_column("compilation_imports",
                  sa.Column("same_artist", sa.Boolean(), server_default=sa.text("false"), nullable=False))  # fmt: skip


def downgrade() -> None:
    op.drop_column("compilation_imports", "same_artist")
    op.drop_constraint(op.f("fk_compilation_sources_downloaded_file_id_audio_files"), "compilation_sources",
                       type_="foreignkey")  # fmt: skip
    op.drop_column("compilation_sources", "downloaded_file_id")
    op.drop_column("compilation_sources", "own_download")
