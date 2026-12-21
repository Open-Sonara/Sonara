"""Developer access: personal API keys, public widget tokens and what a user shares publicly."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Index, LargeBinary, String, Uuid, text
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, CreatedAt, UUIDPrimaryKey

API_SCOPES = ("playback:read", "playback:write", "library:read", "library:write", "playlists:read",
              "playlists:write", "statistics:read", "downloads:read", "downloads:write", "imports:write",
              "library:scan", "inbox:write", "flow:run", "visualizer:read")  # fmt: skip


WIDGET_KINDS = ("now_playing", "insights_card", "visualizer_overlay")


class ApiKey(UUIDPrimaryKey, CreatedAt, Base):
    """A personal access key with limited scopes. Only its SHA-256 hash is stored."""

    __tablename__ = "api_keys"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    prefix: Mapped[str] = mapped_column(String(16), nullable=False)  # shown to recognize the key
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    scopes: Mapped[list[str]] = mapped_column(ARRAY(String(32)), nullable=False)
    last_used_at: Mapped[datetime | None]
    expires_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]

    __table_args__ = (
        Index("uq_api_keys_hash", "token_hash", unique=True),
        Index("ix_api_keys_user", "user_id"),
    )


class WidgetToken(UUIDPrimaryKey, CreatedAt, Base):
    """A public identifier for one embeddable widget: Now Playing, or a statistics card (``kind``, migration 0103). It
    can only read what the user made public, and nothing once ``expires_at`` has passed (null: until it's revoked).
    ``visualizer_overlay`` (migration 0115) is the Visualizer's page for OBS: it shows only what its options name."""

    __tablename__ = "widget_tokens"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    token_hash: Mapped[bytes] = mapped_column(LargeBinary(32), nullable=False)
    # The token is public by design (it is part of every embed URL); an encrypted copy lets the owner see
    # their embed codes again. API keys, by contrast, are never kept.
    token_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    prefix: Mapped[str] = mapped_column(String(16), nullable=False)
    options: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    allowed_domains: Mapped[list[str]] = mapped_column(
        ARRAY(String(253)), nullable=False, server_default=text("'{}'")
    )
    kind: Mapped[str] = mapped_column(String(24), nullable=False, server_default="now_playing")
    last_used_at: Mapped[datetime | None]
    expires_at: Mapped[datetime | None]
    revoked_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(f"kind IN ({', '.join(repr(k) for k in WIDGET_KINDS)})", name="kind"),
        Index("uq_widget_tokens_hash", "token_hash", unique=True),
        Index("ix_widget_tokens_user", "user_id"),
    )


class PublicProfile(Base):
    """What a user shares outside Sonara. Everything is off until the user turns it on."""

    __tablename__ = "public_profiles"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    # The public handle used in /public/users/{handle}/… (never the login name unless the user picks it).
    handle: Mapped[str | None] = mapped_column(String(32))
    now_playing: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    history: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    statistics: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    hide_explicit: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    hidden_artist_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(Uuid()), nullable=False, server_default=text("'{}'")
    )
    hidden_playlist_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(Uuid()), nullable=False, server_default=text("'{}'")
    )
    private_until: Mapped[datetime | None]  # a private listening session: nothing is shown until then
    updated_at: Mapped[datetime] = mapped_column(server_default=text("now()"), nullable=False)

    __table_args__ = (Index("uq_public_profiles_handle", text("lower(handle)"), unique=True),)
