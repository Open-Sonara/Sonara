"""lyrics: LRCLIB lyrics timed by line are checked again for word timings

Lyrics from LRCLIB used to be final once they were synced (``next_retry_at`` null). LRCLIB now also keeps word
timings, so stored LRCLIB lyrics without them are due for one more lookup; afterwards Sonara checks them every
30 days until they have word timings. Nothing else changes: word timings live in ``synced_lrc`` (enhanced LRC).

Revision ID: 0044
Revises: 0043
Create Date: 2026-12-08 03:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

from alembic import op

revision: str = "0044"
down_revision: str | None = "0043"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        r"""
        UPDATE track_lyrics
        SET next_retry_at = now()
        WHERE source = 'lrclib'
          AND synced_lrc IS NOT NULL
          AND NOT locked
          AND next_retry_at IS NULL
          AND synced_lrc !~ '<\d{1,3}:\d{1,2}([.:]\d{1,3})?>'
        """
    )


def downgrade() -> None:
    # Earlier versions never look synced lyrics up again, whatever next_retry_at says.
    pass
