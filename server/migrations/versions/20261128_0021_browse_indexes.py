"""indexes for browsing large libraries; verified e-mail addresses

Revision ID: 0021
Revises: 0020
Create Date: 2026-11-28 22:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0021"
down_revision: str | None = "0020"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # Album and artist pages are ordered by these keys with a LIMIT; with a matching index PostgreSQL reads the
    # first rows in order instead of sorting every album or artist.
    op.create_index("ix_albums_title", "albums", ["title_normalized", "id"], unique=False)
    op.drop_index("ix_artists_sort_name", table_name="artists")
    op.create_index("ix_artists_sort_name", "artists", ["sort_name", "id"], unique=False)
    op.create_index("ix_albums_artist", "albums", ["album_artist_id"], unique=False)
    # Existing addresses start unverified: single sign-on links by e-mail only to addresses an administrator set.
    op.add_column("users", sa.Column("email_verified", sa.Boolean(), server_default=sa.text("false"), nullable=False))


def downgrade() -> None:
    op.drop_column("users", "email_verified")
    op.drop_index("ix_albums_artist", table_name="albums")
    op.drop_index("ix_artists_sort_name", table_name="artists")
    op.create_index("ix_artists_sort_name", "artists", ["sort_name"], unique=False)
    op.drop_index("ix_albums_title", table_name="albums")
