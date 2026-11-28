"""TIDAL and SoundCloud link imports

Revision ID: 0035
Revises: 0034
Create Date: 2026-12-03 03:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0035"
down_revision: str | None = "0034"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = ("source_type IN ('spotify_export', 'spotify_api', 'csv', 'json', 'm3u', 'text', 'youtube', 'deezer', "
       "'apple_music', 'musicbrainz', 'jamendo', 'internet_archive', 'feed')")  # fmt: skip
NEW = ("source_type IN ('spotify_export', 'spotify_api', 'csv', 'json', 'm3u', 'text', 'youtube', 'deezer', "
       "'apple_music', 'musicbrainz', 'jamendo', 'internet_archive', 'feed', 'tidal', 'soundcloud')")  # fmt: skip


def upgrade() -> None:
    op.drop_constraint(op.f("ck_import_batches_source_type"), "import_batches", type_="check")
    op.create_check_constraint(op.f("ck_import_batches_source_type"), "import_batches", NEW)


def downgrade() -> None:
    op.execute("DELETE FROM import_batches WHERE source_type IN ('tidal', 'soundcloud')")
    op.drop_constraint(op.f("ck_import_batches_source_type"), "import_batches", type_="check")
    op.create_check_constraint(op.f("ck_import_batches_source_type"), "import_batches", OLD)
