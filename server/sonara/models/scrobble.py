"""Scrobbling (Phase 43, §58.44): the listening services a person connected, and what is sent to them.

``scrobble_accounts`` are a person's own accounts at Last.fm, ListenBrainz or a server that speaks ListenBrainz's
protocol; their tokens are encrypted like every other credential. ``scrobble_queue`` holds what is to be sent, what was
sent (only which event and when, for :mod:`sonara.services.scrobble.returning`) and what a service refused. It is never
part of a backup: restoring it would send old plays again.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    SmallInteger,
    String,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, CreatedAt, Timestamps, UUIDPrimaryKey

# Vocabularies (migration 0106 keeps frozen copies)
SCROBBLE_SERVICES = ("lastfm", "listenbrainz")
SCROBBLE_ACCOUNT_STATUSES = ("connected", "disconnected")
SCROBBLE_KINDS = ("play", "love")
# waiting: to be sent; sending: a worker is sending it, or stopped while it did; sent; refused: the service (or its
# rules) won't take it; expired: it couldn't be sent in time
SCROBBLE_ITEM_STATUSES = ("waiting", "sending", "sent", "refused", "expired")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class ScrobbleAccount(UUIDPrimaryKey, Timestamps, Base):
    """One account of one person at one service. ``base_url`` null: the service's own address. ``checked_at`` null: the
    sign-in has to be checked before anything is sent (after a restore). Plays that started before ``plays_from`` are
    never sent: set when the account is connected, and moved on when history is deleted or a backup is restored."""

    __tablename__ = "scrobble_accounts"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    service: Mapped[str] = mapped_column(String(16), nullable=False)
    base_url: Mapped[str | None] = mapped_column(String(500))
    external_user: Mapped[str] = mapped_column(String(200), nullable=False)
    credentials_encrypted: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="connected")
    paused: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    now_playing: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    include_private: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    include_subsonic: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    include_explicit: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    sync_loved: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    plays_from: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    checked_at: Mapped[datetime | None]
    last_sent_at: Mapped[datetime | None]
    sent_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    failures: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")  # in a row
    retry_at: Mapped[datetime | None]  # nothing is sent before this
    last_error: Mapped[str | None] = mapped_column(String(40))  # a code of services/scrobble/registry.py
    last_error_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("service", SCROBBLE_SERVICES), name="service"),
        CheckConstraint(_in("status", SCROBBLE_ACCOUNT_STATUSES), name="status"),
        # the same account twice would send every play twice
        Index("uq_scrobble_accounts_account", "user_id", "service", text("coalesce(base_url, '')"),
              text("lower(external_user)"), unique=True),
    )  # fmt: skip


class ScrobbleItem(UUIDPrimaryKey, CreatedAt, Base):
    """One play (or a loved track) for one account. ``event_id`` is the play's ``client_event_id``, so a play is queued
    once per account whatever is reported again; a loved track is ``love:<track id>`` and its row is used again.
    ``payload`` holds the names as they were when it was queued, so a retry sends exactly the same; it is emptied once
    sent. ``track_id`` has no foreign key: the queue outlives a deleted track."""

    __tablename__ = "scrobble_queue"

    account_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("scrobble_accounts.id", ondelete="CASCADE"), nullable=False
    )
    kind: Mapped[str] = mapped_column(String(8), nullable=False, server_default="play")
    event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    track_id: Mapped[uuid.UUID | None]
    started_at: Mapped[datetime] = mapped_column(nullable=False)  # exact, as in listening_events
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    status: Mapped[str] = mapped_column(String(12), nullable=False, server_default="waiting")
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    reason: Mapped[str | None] = mapped_column(String(40))  # a code of services/scrobble/registry.py
    expires_at: Mapped[datetime] = mapped_column(nullable=False)
    sending_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("kind", SCROBBLE_KINDS), name="kind"),
        CheckConstraint(_in("status", SCROBBLE_ITEM_STATUSES), name="status"),
        Index("uq_scrobble_queue_account_event", "account_id", "event_id", unique=True),
        Index("ix_scrobble_queue_open", "account_id", "started_at",
              postgresql_where=text("status IN ('waiting', 'sending')")),
        Index("ix_scrobble_queue_started", "account_id", "started_at"),
        Index("ix_scrobble_queue_finished", "finished_at", postgresql_where=text("finished_at IS NOT NULL")),
    )  # fmt: skip
