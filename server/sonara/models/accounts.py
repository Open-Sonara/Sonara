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


class User(UUIDPrimaryKey, Timestamps, Base):
    __tablename__ = "users"

    username: Mapped[str] = mapped_column(String(32), nullable=False)
    display_name: Mapped[str] = mapped_column(String(64), nullable=False)
    email: Mapped[str | None] = mapped_column(String(254))
    # True when an administrator (or a verified invitation or identity provider) set the address; False after
    # the user changes it themselves. Single sign-on only links accounts by verified addresses.
    email_verified: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    password_hash: Mapped[str] = mapped_column(Text, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    # person, or module: the service account of a module (never signs in, never listed or shared with)
    kind: Mapped[str] = mapped_column(String(16), nullable=False, server_default="person")
    history_enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    last_login_at: Mapped[datetime | None]
    password_changed_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    # False for accounts created through single sign-on until the user sets a password.
    password_set: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    # Content restrictions set by an administrator: {"hide_explicit": bool, "library_root_ids": [uuid]}.
    restrictions: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )

    roles: Mapped[list[Role]] = relationship(secondary="user_roles", lazy="selectin", order_by="Role.code")
    preferences: Mapped[UserPreferences | None] = relationship(
        back_populates="user", uselist=False, cascade="all, delete-orphan", lazy="joined"
    )
    two_factor: Mapped[TwoFactor | None] = relationship(uselist=False, lazy="selectin", viewonly=True)

    __table_args__ = (
        Index("uq_users_username_lower", func.lower(username), unique=True),
        Index("uq_users_email_lower", func.lower(email), unique=True, postgresql_where=email.isnot(None)),
    )

    @property
    def role_codes(self) -> list[str]:
        return sorted(role.code for role in self.roles)

    @property
    def permission_codes(self) -> set[str]:
        return {perm.code for role in self.roles for perm in role.permissions}

    def has_permission(self, code: str) -> bool:
        return code in self.permission_codes

    @property
    def two_factor_enabled(self) -> bool:
        tf = self.two_factor
        return tf is not None and tf.enabled_at is not None and tf.secret_encrypted is not None


class Permission(Base):
    __tablename__ = "permissions"

    code: Mapped[str] = mapped_column(String(64), primary_key=True)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")


class Role(UUIDPrimaryKey, CreatedAt, Base):
    __tablename__ = "roles"

    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(64), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    is_system: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))

    permissions: Mapped[list[Permission]] = relationship(
        secondary="role_permissions", lazy="selectin", order_by="Permission.code"
    )


class RolePermission(Base):
    __tablename__ = "role_permissions"

    role_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("roles.id", ondelete="CASCADE"), primary_key=True)
    permission_code: Mapped[str] = mapped_column(
        ForeignKey("permissions.code", ondelete="CASCADE", onupdate="CASCADE"), primary_key=True
    )


class UserRole(Base):
    __tablename__ = "user_roles"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    role_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("roles.id", ondelete="RESTRICT"), primary_key=True)


class UserPreferences(Base):
    __tablename__ = "user_preferences"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    theme: Mapped[str] = mapped_column(String(16), nullable=False, server_default="dark")
    accent_color: Mapped[str | None] = mapped_column(String(7))
    # An installed theme's palette (None: Sonara's own); ``theme`` stays the dark/light/system choice.
    theme_id: Mapped[str | None] = mapped_column(ForeignKey("themes.id", ondelete="SET NULL"))
    streaming_quality: Mapped[str] = mapped_column(String(16), nullable=False, server_default="original")
    custom_bitrate_kbps: Mapped[int | None] = mapped_column(Integer)
    # Phase 34: the codec of custom quality (None: the server's transcoding codec), and the quality used on remote
    # connections (None: the same as above).
    custom_codec: Mapped[str | None] = mapped_column(String(8))
    remote_streaming_quality: Mapped[str | None] = mapped_column(String(16))
    remote_custom_bitrate_kbps: Mapped[int | None] = mapped_column(Integer)
    remote_custom_codec: Mapped[str | None] = mapped_column(String(8))
    # IANA time zone for things computed on the server on the user's behalf (Rewind periods); None = UTC.
    timezone: Mapped[str | None] = mapped_column(String(64))
    preferences: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    # Notification categories the user doesn't want in the notification center.
    muted_notifications: Mapped[list[str]] = mapped_column(
        ARRAY(String(32)), nullable=False, server_default=text("'{}'::varchar[]")
    )
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    user: Mapped[User] = relationship(back_populates="preferences")

    __table_args__ = (
        CheckConstraint("theme IN ('dark', 'light', 'system')", name="theme"),
        CheckConstraint(
            "streaming_quality IN ('original', 'lossless', 'high', 'standard', 'data_saver', 'custom')",
            name="streaming_quality",
        ),
        CheckConstraint(
            "remote_streaming_quality IS NULL OR remote_streaming_quality IN ('original', 'lossless', 'high', "
            "'standard', 'data_saver', 'custom')",
            name="remote_streaming_quality",
        ),
        CheckConstraint(
            "custom_codec IS NULL OR custom_codec IN ('opus', 'aac', 'mp3')", name="custom_codec"
        ),
        CheckConstraint(
            "remote_custom_codec IS NULL OR remote_custom_codec IN ('opus', 'aac', 'mp3')",
            name="remote_custom_codec",
        ),
        CheckConstraint("accent_color IS NULL OR accent_color ~ '^#[0-9a-f]{6}$'", name="accent_color"),
    )


class Device(UUIDPrimaryKey, CreatedAt, Base):
    __tablename__ = "devices"

    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    device_type: Mapped[str] = mapped_column(String(16), nullable=False, server_default="browser")
    client_name: Mapped[str | None] = mapped_column(String(64))
    client_version: Mapped[str | None] = mapped_column(String(32))
    last_active_at: Mapped[datetime | None]
    capabilities: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    quality_override: Mapped[str | None] = mapped_column(String(16))
    # Phase 34: the device's quality on remote connections (None: its quality_override, else the user's).
    remote_quality_override: Mapped[str | None] = mapped_column(String(16))
    # Phase 43: the person's own name for devices that belong together ("Living room"), and when a device went out of
    # the list because the person has too many; it comes back when it's used again.
    group_name: Mapped[str | None] = mapped_column(String(64))
    hidden_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(
            "device_type IN ('browser', 'desktop', 'mobile', 'tablet', 'tv', 'speaker', 'other')",
            name="device_type",
        ),
    )


class AuthSession(UUIDPrimaryKey, Base):
    """A login session. Only the SHA-256 hash of the bearer token is stored."""

    __tablename__ = "sessions"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True, nullable=False)
    csrf_token: Mapped[str] = mapped_column(String(64), nullable=False)
    device_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("devices.id", ondelete="SET NULL"))
    user_agent: Mapped[str | None] = mapped_column(String(512))
    ip_address: Mapped[str | None] = mapped_column(INET)
    persistent: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    last_seen_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(nullable=False)
    revoked_at: Mapped[datetime | None]

    user: Mapped[User] = relationship(lazy="joined")

    __table_args__ = (
        Index("ix_sessions_user_active", "user_id", postgresql_where=text("revoked_at IS NULL")),
        Index("ix_sessions_expires_at", "expires_at"),
    )


class TwoFactor(Base):
    """A user's authenticator-app (TOTP) second factor."""

    __tablename__ = "user_two_factor"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    secret_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    pending_secret_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    enabled_at: Mapped[datetime | None]
    last_step: Mapped[int | None] = mapped_column(BigInteger)  # the newest code used; older ones are refused
    # SHA-256 hashes of the unused recovery codes.
    recovery_codes: Mapped[list[str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )


class UserIdentity(UUIDPrimaryKey, CreatedAt, Base):
    """An account at an OpenID Connect provider linked to a Sonara user."""

    __tablename__ = "user_identities"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    provider: Mapped[str] = mapped_column(String(16), nullable=False, server_default="oidc")
    issuer: Mapped[str] = mapped_column(String(500), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    email: Mapped[str | None] = mapped_column(String(254))
    last_login_at: Mapped[datetime | None]

    __table_args__ = (
        Index("uq_user_identities_subject", "issuer", "subject", unique=True),
        Index("ix_user_identities_user", "user_id"),
    )


class Invite(UUIDPrimaryKey, CreatedAt, Base):
    __tablename__ = "invites"

    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), unique=True, nullable=False)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    role_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("roles.id", ondelete="RESTRICT"), nullable=False)
    email: Mapped[str | None] = mapped_column(String(254))
    expires_at: Mapped[datetime] = mapped_column(nullable=False)
    used_at: Mapped[datetime | None]
    used_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    revoked_at: Mapped[datetime | None]
    # Phase 38 (migration 0077): a claim invitation bound to an existing inactive account (a migrated source user):
    # accepting it sets that account's password and activates it instead of creating a new account.
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))

    role: Mapped[Role] = relationship(lazy="joined")
    created_by: Mapped[User | None] = relationship(foreign_keys=[created_by_id], lazy="joined")
    used_by: Mapped[User | None] = relationship(foreign_keys=[used_by_id], lazy="joined")
