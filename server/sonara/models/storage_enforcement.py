"""Phase 34 (spec §50.21.5-7, §50.21.10-11): transfer allowances, their persistent counters, and protective actions.

The services live in :mod:`sonara.services.storage.quota` (allowances, reservations), :mod:`~.streams` (active
streams), :mod:`~.enforce` (the stream authorization step) and :mod:`~.protection` (abnormal usage, protective
actions). Migration 0057 creates the tables; ``docs/DATABASE.md`` ("Storage enforcement") describes them. Nothing
here exists until an administrator configures it: a server without allowances streams exactly as before.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    ForeignKey,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, CreatedAt, Timestamps, UUIDPrimaryKey

# Vocabularies shared by the CHECK constraints below, the services and the API (keep them in step with 0057).
ALLOWANCE_SCOPES = ("installation", "role", "user", "device", "provider", "location", "library", "media_type")
ALLOWANCE_CLASSES = ("interactive", "offline", "all")
ALLOWANCE_DELIVERIES = ("cloud", "all")
ALLOWANCE_PERIODS = ("day", "week", "month", "billing")
ALLOWANCE_MEDIA_TYPES = ("audio", "video")
REDUCED_QUALITIES = ("high", "standard", "data_saver")
# Exhaustion actions, applied in the order an allowance lists them (spec §50.21.7).
EXHAUSTION_ACTIONS = (
    "prefer_local",  # play a copy on this server or in its cache
    "other_location",  # another location marked "may serve as a paid fallback"
    "reduce_quality",  # while some allowance remains (below low_percent): a lower quality
    "force_proxy",  # while some allowance remains (below low_percent): stream through Sonara, counted exactly
    "emergency",  # the allowance's emergency bytes
    "require_approval",  # refuse and ask administrators, who can grant more
    "block_cloud",  # refuse further cloud streaming (stops the list)
    "disable_prefetch",  # restrictions that apply once the allowance runs out, whatever is played
    "block_offline",
    "restrict_video",
    "pause_background",
)
PROTECTIVE_ACTIONS = (
    "notify",
    "reduce_concurrency",
    "disable_prefetch",
    "suspend_cloud",
    "require_reauth",
    "force_proxy",
    "restrict_account",
)
PROTECTIVE_SOURCES = ("detector", "admin", "flow", "budget")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class TransferAllowance(UUIDPrimaryKey, Timestamps, Base):
    """A transfer allowance: how much one scope may stream in a period, and what happens when it runs out.

    ``scope`` names who or what it covers (``scope_id`` is the role, user, device, provider, location or library
    root; ``media_type`` for the media type scope). ``per_user`` gives everyone covered their own counter instead of
    one shared pool. ``traffic_class`` says which transfers count (``interactive``: playback and next-track
    prefetching; ``offline``: offline downloads and sync); ``deliveries`` whether music on this server counts too
    (``all``) or only cloud copies (``cloud``). Every limit is optional; ``actions`` is the ordered list of
    exhaustion actions (:data:`EXHAUSTION_ACTIONS`)."""

    __tablename__ = "transfer_allowances"

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    scope_id: Mapped[uuid.UUID | None]
    media_type: Mapped[str | None] = mapped_column(String(16))
    per_user: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    traffic_class: Mapped[str] = mapped_column(String(16), nullable=False, server_default="interactive")
    deliveries: Mapped[str] = mapped_column(String(16), nullable=False, server_default="cloud")
    period: Mapped[str] = mapped_column(String(16), nullable=False, server_default="month")
    transfer_bytes: Mapped[int | None] = mapped_column(BigInteger)
    emergency_bytes: Mapped[int | None] = mapped_column(BigInteger)
    requests_per_minute: Mapped[int | None] = mapped_column(Integer)
    requests_per_period: Mapped[int | None] = mapped_column(BigInteger)
    max_streams: Mapped[int | None] = mapped_column(SmallInteger)
    max_rate_kbps: Mapped[int | None] = mapped_column(Integer)
    low_percent: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="20")
    reduced_quality: Mapped[str] = mapped_column(String(16), nullable=False, server_default="data_saver")
    actions: Mapped[list[str]] = mapped_column(JSONB, nullable=False, server_default=text("'[]'::jsonb"))
    notes: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    __table_args__ = (
        CheckConstraint(_in("scope", ALLOWANCE_SCOPES), name="scope"),
        CheckConstraint(_in("traffic_class", ALLOWANCE_CLASSES), name="traffic_class"),
        CheckConstraint(_in("deliveries", ALLOWANCE_DELIVERIES), name="deliveries"),
        CheckConstraint(_in("period", ALLOWANCE_PERIODS), name="period"),
        CheckConstraint(_in("reduced_quality", REDUCED_QUALITIES), name="reduced_quality"),
        CheckConstraint(
            "media_type IS NULL OR " + _in("media_type", ALLOWANCE_MEDIA_TYPES), name="media_type"
        ),
        CheckConstraint(
            "(scope = 'installation' AND scope_id IS NULL AND media_type IS NULL)"
            " OR (scope = 'media_type' AND scope_id IS NULL AND media_type IS NOT NULL)"
            " OR (scope NOT IN ('installation', 'media_type') AND scope_id IS NOT NULL AND media_type IS NULL)",
            name="scope_target",
        ),
        CheckConstraint("transfer_bytes IS NULL OR transfer_bytes > 0", name="transfer_bytes"),
        CheckConstraint("emergency_bytes IS NULL OR emergency_bytes > 0", name="emergency_bytes"),
        CheckConstraint("requests_per_minute IS NULL OR requests_per_minute > 0", name="requests_per_minute"),
        CheckConstraint("requests_per_period IS NULL OR requests_per_period > 0", name="requests_per_period"),
        CheckConstraint("max_streams IS NULL OR max_streams > 0", name="max_streams"),
        CheckConstraint("max_rate_kbps IS NULL OR max_rate_kbps >= 64", name="max_rate_kbps"),
        CheckConstraint("low_percent BETWEEN 0 AND 99", name="low_percent"),
        Index("ix_transfer_allowances_scope", "scope", "scope_id"),
    )


class TransferAllowanceCounter(Base):
    """What one allowance's subject used in one period, mirrored from Redis (``storage.enforcement``, every minute)
    so allowances survive restarts and the loss of Redis. ``subject`` is ``"*"`` for a shared pool, ``user:<id>``
    or ``device:<id>`` for per-user and per-device counters. ``granted_bytes`` is what administrators added this
    period (an approval); ``approval_requested_at`` is set when a ``require_approval`` allowance asked for it."""

    __tablename__ = "transfer_allowance_counters"

    allowance_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("transfer_allowances.id", ondelete="CASCADE"), primary_key=True
    )
    subject: Mapped[str] = mapped_column(String(64), primary_key=True)
    period_start: Mapped[date] = mapped_column(Date, primary_key=True)
    period_end: Mapped[date] = mapped_column(Date, nullable=False)
    used_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    requests: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    granted_bytes: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    exhausted_at: Mapped[datetime | None]
    approval_requested_at: Mapped[datetime | None]
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint("used_bytes >= 0 AND requests >= 0 AND granted_bytes >= 0", name="non_negative"),
        Index("ix_transfer_allowance_counters_period", "period_end"),
    )


class StorageProtectiveAction(UUIDPrimaryKey, CreatedAt, Base):
    """A protective action on one account (``user_id``) or the whole installation (``user_id`` null, only
    ``suspend_cloud``): taken by the abnormal usage detector, an administrator, a Sonara Flow workflow or a budget.
    Every action expires (``until``) and can be lifted early; both are audited."""

    __tablename__ = "storage_protective_actions"

    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    action: Mapped[str] = mapped_column(String(32), nullable=False)
    value: Mapped[int | None] = mapped_column(Integer)
    until: Mapped[datetime] = mapped_column(nullable=False)
    reason: Mapped[str] = mapped_column(Text, nullable=False)
    source: Mapped[str] = mapped_column(String(16), nullable=False, server_default="admin")
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    lifted_at: Mapped[datetime | None]
    lifted_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    __table_args__ = (
        CheckConstraint(_in("action", PROTECTIVE_ACTIONS), name="action"),
        CheckConstraint(_in("source", PROTECTIVE_SOURCES), name="source"),
        CheckConstraint("user_id IS NOT NULL OR action = 'suspend_cloud'", name="installation_action"),
        Index(
            "ix_storage_protective_actions_active",
            "user_id",
            "until",
            postgresql_where=text("lifted_at IS NULL"),
        ),
    )
