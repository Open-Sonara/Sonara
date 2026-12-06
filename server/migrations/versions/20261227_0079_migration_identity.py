"""migration identity (Phase 38, Sonara Migration): the indexed wishlist resolver (discovery_wishlist.title_key and
the indexes that find entries from the arrived music's side) and 'migration' as an artwork source

* ``discovery_wishlist.title_key`` is nullable without a default: existing entries keep null and the resolver fills
  their keys in bounded batches the next times it runs (the key needs Sonara's title parser, which a migration
  doesn't import). Nothing is rewritten.
* Four partial indexes on ``discovery_wishlist`` (by recording, by ISRC, by title key for entries without a recording,
  and the entries still without a key).
* The ``artwork.source`` CHECK only widens: 'migration' marks covers brought from another server.
* Downgrade drops the column and the indexes, and narrows the CHECK again after turning 'migration' artwork into
  'user' artwork (the closest earlier value: chosen, not found in the files).

Revision ID: 0079
Revises: 0078
Create Date: 2026-12-27 01:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0079"
down_revision: str | None = "0078"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ARTWORK_OLD = "source IN ('embedded', 'folder', 'cover_art_archive', 'user', 'generated', 'video', 'theme')"
ARTWORK_NEW = (
    "source IN ('embedded', 'folder', 'cover_art_archive', 'user', 'generated', 'video', 'theme', 'migration')"
)


def upgrade() -> None:
    op.add_column("discovery_wishlist", sa.Column("title_key", sa.String(length=500), nullable=True))
    op.create_index(
        "ix_discovery_wishlist_recording",
        "discovery_wishlist",
        ["recording_id"],
        postgresql_where=sa.text("recording_id IS NOT NULL"),
    )
    op.create_index(
        "ix_discovery_wishlist_isrc", "discovery_wishlist", ["isrc"], postgresql_where=sa.text("isrc IS NOT NULL")
    )
    op.create_index(
        "ix_discovery_wishlist_title_key",
        "discovery_wishlist",
        ["title_key"],
        postgresql_where=sa.text("recording_id IS NULL"),
    )
    op.create_index(
        "ix_discovery_wishlist_unkeyed", "discovery_wishlist", ["id"], postgresql_where=sa.text("title_key IS NULL")
    )
    op.drop_constraint(op.f("ck_artwork_source"), "artwork", type_="check")
    op.create_check_constraint(op.f("ck_artwork_source"), "artwork", ARTWORK_NEW)


def downgrade() -> None:
    op.execute("UPDATE artwork SET source = 'user' WHERE source = 'migration'")
    op.drop_constraint(op.f("ck_artwork_source"), "artwork", type_="check")
    op.create_check_constraint(op.f("ck_artwork_source"), "artwork", ARTWORK_OLD)
    op.drop_index("ix_discovery_wishlist_unkeyed", table_name="discovery_wishlist")
    op.drop_index("ix_discovery_wishlist_title_key", table_name="discovery_wishlist")
    op.drop_index("ix_discovery_wishlist_isrc", table_name="discovery_wishlist")
    op.drop_index("ix_discovery_wishlist_recording", table_name="discovery_wishlist")
    op.drop_column("discovery_wishlist", "title_key")
