"""watch fixes (Phase 37 fix round): deferred deliveries found by an index, no recoverable calendar feed tokens

* ``ix_notifications_outbound_deferred``: a partial index on ``notifications (created_at, id)`` where
  ``data->>'outbound' = 'deferred'`` (webhooks and module delivery held during a person's quiet hours). The
  ``watch.reminders`` pass checks it every ten minutes, so it stays one lookup in an (almost always empty) index
  instead of reading every notification.
* ``watch_calendar_feeds.token_encrypted`` is dropped: nothing ever read it (a feed's address is shown once, when
  it's created), so the server keeps only the token's hash.

The downgrade drops the index and adds the column back, empty (the tokens aren't recoverable).

Revision ID: 0076
Revises: 0075
Create Date: 2026-12-24 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0076"
down_revision: str | None = "0075"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.execute(
        "CREATE INDEX ix_notifications_outbound_deferred ON notifications (created_at, id) "
        "WHERE (data ->> 'outbound') = 'deferred'"
    )
    op.drop_column("watch_calendar_feeds", "token_encrypted")


def downgrade() -> None:
    op.add_column("watch_calendar_feeds", sa.Column("token_encrypted", sa.LargeBinary(), nullable=True))
    op.execute("DROP INDEX IF EXISTS ix_notifications_outbound_deferred")
