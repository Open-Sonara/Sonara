"""scrobbling (Phase 43, §58.44)

* ``scrobble_accounts``: a person's accounts at Last.fm, ListenBrainz and compatible servers (tokens encrypted), what
  each one gets, and how sending goes.
* ``scrobble_queue``: plays and loved tracks to send, once per account and event; never part of a backup.

Revision ID: 0106
Revises: 0102
Create Date: 2027-01-01 00:00:00.000000+00:00
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0106"
down_revision: str | None = "0102"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

SERVICES = ("lastfm", "listenbrainz")
ACCOUNT_STATUSES = ("connected", "disconnected")
KINDS = ("play", "love")
ITEM_STATUSES = ("waiting", "sending", "sent", "refused", "expired")


def _in(column: str, values: Sequence[str]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


def _flag(name: str, default: bool) -> sa.Column[bool]:
    return sa.Column(name, sa.Boolean(), server_default=sa.text("true" if default else "false"), nullable=False)


def _time(name: str, *, now: bool = False, nullable: bool = True) -> sa.Column[object]:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        server_default=sa.text("now()") if now else None,
        nullable=nullable and not now,
    )


def upgrade() -> None:
    op.create_table(
        "scrobble_accounts",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("user_id", sa.UUID(), nullable=False),
        sa.Column("service", sa.String(16), nullable=False),
        sa.Column("base_url", sa.String(500), nullable=True),
        sa.Column("external_user", sa.String(200), nullable=False),
        sa.Column("credentials_encrypted", sa.LargeBinary(), nullable=False),
        sa.Column("status", sa.String(16), server_default="connected", nullable=False),
        _flag("paused", False),
        _flag("now_playing", True),
        _flag("include_private", False),
        _flag("include_subsonic", False),
        _flag("include_explicit", True),
        _flag("sync_loved", False),
        _time("plays_from", now=True),
        _time("checked_at"),
        _time("last_sent_at"),
        sa.Column("sent_count", sa.Integer(), server_default="0", nullable=False),
        sa.Column("failures", sa.SmallInteger(), server_default="0", nullable=False),
        _time("retry_at"),
        sa.Column("last_error", sa.String(40), nullable=True),
        _time("last_error_at"),
        _time("created_at", now=True),
        _time("updated_at", now=True),
        sa.CheckConstraint(_in("service", SERVICES), name=op.f("ck_scrobble_accounts_service")),
        sa.CheckConstraint(_in("status", ACCOUNT_STATUSES), name=op.f("ck_scrobble_accounts_status")),
        sa.ForeignKeyConstraint(["user_id"], ["users.id"], name=op.f("fk_scrobble_accounts_user_id_users"),
                                ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_scrobble_accounts")),
    )  # fmt: skip
    op.create_index("uq_scrobble_accounts_account", "scrobble_accounts",
                    ["user_id", "service", sa.text("coalesce(base_url, '')"), sa.text("lower(external_user)")],
                    unique=True)  # fmt: skip
    op.create_table(
        "scrobble_queue",
        sa.Column("id", sa.UUID(), nullable=False),
        sa.Column("account_id", sa.UUID(), nullable=False),
        sa.Column("kind", sa.String(8), server_default="play", nullable=False),
        sa.Column("event_id", sa.String(64), nullable=False),
        sa.Column("track_id", sa.UUID(), nullable=True),
        _time("started_at", nullable=False),
        sa.Column("payload", postgresql.JSONB(), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("status", sa.String(12), server_default="waiting", nullable=False),
        sa.Column("attempts", sa.SmallInteger(), server_default="0", nullable=False),
        sa.Column("reason", sa.String(40), nullable=True),
        _time("expires_at", nullable=False),
        _time("sending_at"),
        _time("finished_at"),
        _time("created_at", now=True),
        sa.CheckConstraint(_in("kind", KINDS), name=op.f("ck_scrobble_queue_kind")),
        sa.CheckConstraint(_in("status", ITEM_STATUSES), name=op.f("ck_scrobble_queue_status")),
        sa.ForeignKeyConstraint(["account_id"], ["scrobble_accounts.id"],
                                name=op.f("fk_scrobble_queue_account_id_scrobble_accounts"), ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_scrobble_queue")),
    )  # fmt: skip
    op.create_index("uq_scrobble_queue_account_event", "scrobble_queue", ["account_id", "event_id"], unique=True)
    op.create_index("ix_scrobble_queue_open", "scrobble_queue", ["account_id", "started_at"],
                    postgresql_where=sa.text("status IN ('waiting', 'sending')"))  # fmt: skip
    op.create_index("ix_scrobble_queue_started", "scrobble_queue", ["account_id", "started_at"])
    op.create_index("ix_scrobble_queue_finished", "scrobble_queue", ["finished_at"],
                    postgresql_where=sa.text("finished_at IS NOT NULL"))  # fmt: skip


def downgrade() -> None:
    op.drop_table("scrobble_queue")
    op.drop_table("scrobble_accounts")
    op.execute("DELETE FROM scheduled_tasks WHERE task_name = 'scrobble.tick'")
    op.execute("DELETE FROM system_settings WHERE key = 'scrobbling'")
    op.execute("DELETE FROM notifications WHERE category = 'scrobbling'")
