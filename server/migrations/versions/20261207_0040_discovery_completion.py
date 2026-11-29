"""discovery completion: external-reference playlist entries, wishlist source alternatives, automatic
acquisitions (for the storage quota) and creator-catalog rules

Revision ID: 0040
Revises: 0038
Create Date: 2026-12-07 03:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0040"
down_revision: str | None = "0038"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

JSON_LIST = sa.text("'[]'::jsonb")
OLD_KINDS = "kind IN ('recommendations', 'followed_releases', 'genres', 'originals')"
NEW_KINDS = "kind IN ('recommendations', 'followed_releases', 'genres', 'originals', 'creator_catalogs')"


def upgrade() -> None:
    # A playlist slot can name a recording found outside the library; it fills in once the music is imported.
    op.add_column("playlist_entries", sa.Column("external_recording_id", sa.UUID(), nullable=True))
    op.create_foreign_key(
        op.f("fk_playlist_entries_external_recording_id_external_recordings"),
        "playlist_entries",
        "external_recordings",
        ["external_recording_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index(
        "ix_playlist_entries_external_recording",
        "playlist_entries",
        ["external_recording_id"],
        postgresql_where=sa.text("external_recording_id IS NOT NULL"),
    )

    # Every source found for a wishlist entry (authorized or not), and whether a rule requested it.
    op.add_column(
        "discovery_wishlist",
        sa.Column("source_candidates", postgresql.JSONB(), nullable=False, server_default=JSON_LIST),
    )
    op.add_column("discovery_wishlist", sa.Column("searched_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column(
        "discovery_wishlist",
        sa.Column("automatic", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )

    op.drop_constraint(
        op.f("ck_discovery_acquisition_rules_kind"), "discovery_acquisition_rules", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_discovery_acquisition_rules_kind"), "discovery_acquisition_rules", NEW_KINDS
    )


def downgrade() -> None:
    op.execute("DELETE FROM discovery_acquisition_rules WHERE kind = 'creator_catalogs'")
    op.drop_constraint(
        op.f("ck_discovery_acquisition_rules_kind"), "discovery_acquisition_rules", type_="check"
    )
    op.create_check_constraint(
        op.f("ck_discovery_acquisition_rules_kind"), "discovery_acquisition_rules", OLD_KINDS
    )
    op.drop_column("discovery_wishlist", "automatic")
    op.drop_column("discovery_wishlist", "searched_at")
    op.drop_column("discovery_wishlist", "source_candidates")
    op.drop_index("ix_playlist_entries_external_recording", table_name="playlist_entries")
    op.drop_constraint(
        op.f("fk_playlist_entries_external_recording_id_external_recordings"),
        "playlist_entries",
        type_="foreignkey",
    )
    op.drop_column("playlist_entries", "external_recording_id")
