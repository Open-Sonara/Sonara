"""multi-provider integrations: external identifiers per recording, more import sources

Revision ID: 0026
Revises: 0025
Create Date: 2026-11-29 09:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0026"
down_revision: str | None = "0025"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

OLD = "source_type IN ('spotify_export', 'spotify_api', 'csv', 'json', 'm3u', 'text', 'youtube')"
NEW = ("source_type IN ('spotify_export', 'spotify_api', 'csv', 'json', 'm3u', 'text', 'youtube', 'deezer', "
       "'apple_music', 'musicbrainz')")


def upgrade() -> None:
    op.create_table(
        "track_external_ids",
        sa.Column("track_id", sa.UUID(), nullable=False),
        sa.Column("provider", sa.String(length=24), nullable=False),
        sa.Column("external_id", sa.String(length=200), nullable=False),
        sa.Column("url", sa.Text(), nullable=True),
        sa.Column("source", sa.String(length=24), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["track_id"], ["tracks.id"], name=op.f("fk_track_external_ids_track_id_tracks"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("provider", "external_id", name=op.f("pk_track_external_ids")),
    )
    op.create_index("ix_track_external_ids_track", "track_external_ids", ["track_id"], unique=False)
    op.drop_constraint(op.f("ck_import_batches_source_type"), "import_batches", type_="check")
    op.create_check_constraint(op.f("ck_import_batches_source_type"), "import_batches", NEW)


def downgrade() -> None:
    op.execute("DELETE FROM import_batches WHERE source_type IN ('deezer', 'apple_music', 'musicbrainz')")
    op.drop_constraint(op.f("ck_import_batches_source_type"), "import_batches", type_="check")
    op.create_check_constraint(op.f("ck_import_batches_source_type"), "import_batches", OLD)
    op.drop_index("ix_track_external_ids_track", table_name="track_external_ids")
    op.drop_table("track_external_ids")
