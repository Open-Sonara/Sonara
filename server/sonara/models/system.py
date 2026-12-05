from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, INET, JSONB
from sqlalchemy.orm import Mapped, mapped_column, relationship

from sonara.db.base import Base, CreatedAt, Timestamps, UUIDPrimaryKey
from sonara.models.accounts import User


class SystemSetting(Base):
    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    updated_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )


class AuditLog(UUIDPrimaryKey, CreatedAt, Base):
    __tablename__ = "audit_logs"

    actor_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    target_type: Mapped[str | None] = mapped_column(String(32))
    target_id: Mapped[str | None] = mapped_column(String(64))
    ip_address: Mapped[str | None] = mapped_column(INET)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))

    actor: Mapped[User | None] = relationship(lazy="joined")

    __table_args__ = (
        Index("ix_audit_logs_created_at", "created_at"),
        Index("ix_audit_logs_target", "target_type", "target_id"),
        Index("ix_audit_logs_action", "action"),
    )


class Notification(UUIDPrimaryKey, CreatedAt, Base):
    __tablename__ = "notifications"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    category: Mapped[str] = mapped_column(String(48), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    body: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    read_at: Mapped[datetime | None]
    # Unread notifications with the same key are merged ("Sam added 5 tracks" instead of five rows).
    group_key: Mapped[str | None] = mapped_column(String(160))
    count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("ix_notifications_user_created", "user_id", "created_at"),
        Index("ix_notifications_unread", "user_id", "group_key", postgresql_where=text("read_at IS NULL")),
        # deliveries waiting for quiet hours to end (notifications.deliver_deferred; the watch.reminders guard)
        Index(
            "ix_notifications_outbound_deferred",
            "created_at",
            "id",
            postgresql_where=text("(data ->> 'outbound') = 'deferred'"),
        ),
    )


class Webhook(UUIDPrimaryKey, Timestamps, Base):
    """Where a user's notifications are also sent: a Discord channel webhook or a generic JSON endpoint."""

    __tablename__ = "webhooks"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    url_encrypted: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    url_hint: Mapped[str] = mapped_column(String(200), nullable=False)
    secret_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    # Empty = every category the user receives.
    categories: Mapped[list[str]] = mapped_column(
        ARRAY(String(32)), nullable=False, server_default=text("'{}'::varchar[]")
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    last_status: Mapped[str | None] = mapped_column(String(16))
    last_error: Mapped[str | None] = mapped_column(Text)
    last_sent_at: Mapped[datetime | None]
    failures: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    __table_args__ = (
        Index("ix_webhooks_user", "user_id"),
        CheckConstraint("kind IN ('discord', 'generic')", name="kind"),
    )


class BackupRecord(UUIDPrimaryKey, CreatedAt, Base):
    """A backup run and the file it produced in the backup folder."""

    __tablename__ = "backup_records"

    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # manual | scheduled
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="queued")
    filename: Mapped[str | None] = mapped_column(String(200))
    size_bytes: Mapped[int | None] = mapped_column(BigInteger)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    error: Mapped[str | None] = mapped_column(Text)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    # Phase 31: a copy of the backup file on a storage location (both NULL: only in the backup folder).
    storage_location_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("storage_locations.id", ondelete="RESTRICT")
    )
    object_key: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index("ix_backup_records_created", "created_at"),
        CheckConstraint("kind IN ('manual', 'scheduled')", name="kind"),
        CheckConstraint("status IN ('queued', 'running', 'completed', 'failed')", name="status"),
    )


class ScheduledTask(UUIDPrimaryKey, Timestamps, Base):
    """A recurring task whose schedule state is durable across restarts."""

    __tablename__ = "scheduled_tasks"

    task_name: Mapped[str] = mapped_column(String(96), nullable=False)
    entity_id: Mapped[uuid.UUID | None]
    interval_seconds: Mapped[int | None] = mapped_column(Integer)
    cron: Mapped[str | None] = mapped_column(String(128))
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    next_run_at: Mapped[datetime] = mapped_column(nullable=False)
    last_run_at: Mapped[datetime | None]
    last_status: Mapped[str | None] = mapped_column(String(16))
    last_error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        Index(
            "uq_scheduled_tasks_task_entity",
            "task_name",
            "entity_id",
            unique=True,
            postgresql_nulls_not_distinct=True,
        ),
        Index("ix_scheduled_tasks_due", "next_run_at", postgresql_where=text("enabled")),
        CheckConstraint("interval_seconds IS NOT NULL OR cron IS NOT NULL", name="has_schedule"),
        CheckConstraint("interval_seconds IS NULL OR interval_seconds >= 60", name="min_interval"),
    )
