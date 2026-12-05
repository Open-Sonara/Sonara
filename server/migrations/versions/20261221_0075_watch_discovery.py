"""watch discovery (Phase 37, Sonara Watch, WD): generated playlists keep one copy of each recording, and Release
Radar remembers its last weekly snapshot

* ``smart_playlists.distinct_recordings`` (false): a recording that's on several releases (a single and its album:
  the same MusicBrainz recording or ISRC) is listed once. Watch's generated playlists set it; existing generated
  playlists get it, every other smart playlist keeps today's behaviour.
* ``smart_playlists.snapshot_at``: when Release Radar's last weekly snapshot (the Radar archive) was taken, so a
  deleted snapshot isn't taken again the same week.

Nothing existing is deleted; the downgrade drops the two columns.

Revision ID: 0075
Revises: 0073
Create Date: 2026-12-21 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0075"
down_revision: str | None = "0073"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    t = "smart_playlists"
    op.add_column(
        t, sa.Column("distinct_recordings", sa.Boolean(), nullable=False, server_default=sa.text("false"))
    )
    op.add_column(t, sa.Column("snapshot_at", sa.DateTime(timezone=True)))
    op.execute("UPDATE smart_playlists SET distinct_recordings = true WHERE generator IS NOT NULL")


def downgrade() -> None:
    op.drop_column("smart_playlists", "snapshot_at")
    op.drop_column("smart_playlists", "distinct_recordings")
