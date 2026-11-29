"""Modules (Phase 19): third-party extensions that run as separate services, and event webhooks.

A module is described by a manifest and runs in its own container (or anywhere reachable over HTTP). Sonara never
runs module code in its own process. Modules talk to Sonara through the versioned REST API with a scoped service
credential (an API key of the module's own service account), receive events as signed HTTP hooks, answer
capability calls (catalog, recognition), and declare user-interface extensions as data that the web app renders.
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
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, Timestamps, UUIDPrimaryKey


class Module(Timestamps, Base):
    __tablename__ = "modules"

    id: Mapped[str] = mapped_column(
        String(64), primary_key=True
    )  # reverse-DNS style: community.example.scanner
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    author: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    license: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    homepage: Mapped[str | None] = mapped_column(Text)
    repository: Mapped[str | None] = mapped_column(Text)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    sonara_api_version: Mapped[str] = mapped_column(String(8), nullable=False)
    minimum_sonara_version: Mapped[str] = mapped_column(String(32), nullable=False)
    runtime: Mapped[str] = mapped_column(String(16), nullable=False)  # container | remote | static
    entrypoint: Mapped[str | None] = mapped_column(Text)  # None for static modules (no service)
    manifest_url: Mapped[str | None] = mapped_column(Text)
    manifest: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    capabilities: Mapped[list[str]] = mapped_column(ARRAY(String(32)), nullable=False, server_default="{}")
    # registered (waiting for review) | enabled | disabled | incompatible
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="registered")
    official: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    health: Mapped[str] = mapped_column(String(16), nullable=False, server_default="unknown")
    health_checked_at: Mapped[datetime | None]
    health_detail: Mapped[str | None] = mapped_column(Text)
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_error: Mapped[str | None] = mapped_column(Text)
    secret_encrypted: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)  # signs Sonara's requests
    credentials_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)  # the module's API key
    service_user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    update_available: Mapped[str | None] = mapped_column(String(32))
    registered_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    enabled_at: Mapped[datetime | None]
    # Custom component files (Phase 26): the version whose files are stored, or why they couldn't be fetched.
    assets_version: Mapped[str | None] = mapped_column(String(32))
    assets_error: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint("status IN ('registered', 'enabled', 'disabled', 'incompatible')", name="status"),
        CheckConstraint("runtime IN ('container', 'remote', 'static')", name="runtime"),
    )


class ModuleVersion(UUIDPrimaryKey, Base):
    """Every manifest version a module was registered or updated with."""

    __tablename__ = "module_versions"

    module_id: Mapped[str] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), nullable=False)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    manifest: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)  # SHA-256 of the canonical manifest
    source: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="manual"
    )  # manual | url | registry
    installed_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    installed_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_module_versions_module", "module_id", "installed_at"),)


class ModulePermission(Base):
    __tablename__ = "module_permissions"

    module_id: Mapped[str] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), primary_key=True)
    permission: Mapped[str] = mapped_column(String(32), primary_key=True)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="requested"
    )  # requested|granted|denied
    decided_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime | None]


class ModuleConfiguration(Base):
    __tablename__ = "module_configurations"

    module_id: Mapped[str] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), primary_key=True)
    values: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    secrets_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)  # fields marked secret, encrypted
    updated_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )


class ModuleEventSubscription(Base):
    __tablename__ = "module_event_subscriptions"

    module_id: Mapped[str] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(48), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_module_event_subscriptions_type", "event_type"),)


class ModuleHealthRecord(UUIDPrimaryKey, Base):
    """The module's log as Sonara sees it: health checks, hook deliveries, calls, actions, lifecycle steps."""

    __tablename__ = "module_health_records"

    module_id: Mapped[str] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(
        String(16), nullable=False
    )  # health | hook | call | action | ui | lifecycle
    status: Mapped[str] = mapped_column(String(16), nullable=False)  # ok | error | timeout | refused
    detail: Mapped[str | None] = mapped_column(Text)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)

    __table_args__ = (Index("ix_module_health_records_module", "module_id", "created_at"),)


class ModuleAsset(Base):
    """A file of a module's custom components (Phase 26), downloaded once and checked against the manifest's
    checksum. Sonara serves it to sandboxed frames; the module never sees who loads what."""

    __tablename__ = "module_assets"

    module_id: Mapped[str] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"), primary_key=True)
    path: Mapped[str] = mapped_column(String(400), primary_key=True)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    content_type: Mapped[str] = mapped_column(String(64), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    data: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)


class ModuleFieldValue(Base):
    """A value of a custom metadata field declared by a module (kept by Sonara, edited by people). Values stay
    when a module is unregistered unless its data is removed too (no foreign key on purpose)."""

    __tablename__ = "module_field_values"

    module_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    field_id: Mapped[str] = mapped_column(String(40), primary_key=True)
    entity_type: Mapped[str] = mapped_column(String(16), primary_key=True)  # track | album | artist
    entity_id: Mapped[uuid.UUID] = mapped_column(primary_key=True)
    value: Mapped[str] = mapped_column(Text, nullable=False)
    updated_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_module_field_values_entity", "entity_type", "entity_id"),)


class ModuleAnalysisResult(Base):
    """Audio analysis results a module stored for a track (``analysis:write``), kept apart from Sonara's own
    analysis (``audio_features``) and never written into it. One row per module and track; like custom field values,
    rows stay when a module is unregistered unless its data is removed too (no foreign key to modules on purpose)."""

    __tablename__ = "module_analysis_results"

    module_id: Mapped[str] = mapped_column(String(64), primary_key=True)
    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    module_version: Mapped[str] = mapped_column(String(32), nullable=False)
    values: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_module_analysis_results_track", "track_id"),)


class WebhookSubscription(UUIDPrimaryKey, Timestamps, Base):
    """A user's event webhook: chosen event types are POSTed, signed, to an address."""

    __tablename__ = "webhook_subscriptions"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    url_encrypted: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    url_hint: Mapped[str] = mapped_column(String(200), nullable=False)
    secret_encrypted: Mapped[bytes] = mapped_column(LargeBinary, nullable=False)
    event_types: Mapped[list[str]] = mapped_column(ARRAY(String(48)), nullable=False)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    failures: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    last_status: Mapped[str | None] = mapped_column(String(16))
    last_error: Mapped[str | None] = mapped_column(Text)
    last_delivery_at: Mapped[datetime | None]

    __table_args__ = (Index("ix_webhook_subscriptions_user", "user_id"),)


class WebhookDelivery(UUIDPrimaryKey, Base):
    """One event delivered (or being retried) to a webhook subscription or a module."""

    __tablename__ = "webhook_deliveries"

    subscription_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("webhook_subscriptions.id", ondelete="CASCADE")
    )
    module_id: Mapped[str | None] = mapped_column(ForeignKey("modules.id", ondelete="CASCADE"))
    event_id: Mapped[str] = mapped_column(String(32), nullable=False)
    event_type: Mapped[str] = mapped_column(String(48), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    next_attempt_at: Mapped[datetime | None]
    response_status: Mapped[int | None] = mapped_column(Integer)
    error: Mapped[str | None] = mapped_column(Text)
    duration_ms: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    delivered_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint("(subscription_id IS NULL) <> (module_id IS NULL)", name="target"),
        CheckConstraint("status IN ('pending', 'delivered', 'retrying', 'failed', 'skipped')", name="status"),
        Index("ix_webhook_deliveries_due", "status", "next_attempt_at"),
        Index("ix_webhook_deliveries_subscription", "subscription_id", "created_at"),
        Index("ix_webhook_deliveries_module", "module_id", "created_at"),
    )
