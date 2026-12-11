"""Subsonic apps (Phase 39): the credentials people create for Subsonic apps and the apps' bookmarks.

Only these credentials work on ``/rest`` (the OpenSubsonic API): app passwords (kept encrypted, because the Subsonic
token sign-in needs the password itself) and Subsonic API keys (only their SHA-256 is kept).
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, LargeBinary, String, func, text
from sqlalchemy.dialects.postgresql import INET
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, CreatedAt, UUIDPrimaryKey

CREDENTIAL_KINDS = ("password", "api_key")


class SubsonicCredential(UUIDPrimaryKey, CreatedAt, Base):
    """An app password (``password``: Fernet-encrypted, shown once) or a Subsonic API key (``api_key``: SHA-256)."""

    __tablename__ = "subsonic_credentials"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    secret_encrypted: Mapped[bytes | None] = mapped_column(LargeBinary)
    token_hash: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    hint: Mapped[str] = mapped_column(String(16), nullable=False)  # the secret's last 4 characters
    last_used_at: Mapped[datetime | None]
    last_client: Mapped[str | None] = mapped_column(String(64))
    last_ip: Mapped[str | None] = mapped_column(INET)
    revoked_at: Mapped[datetime | None]

    __table_args__ = (
        Index("uq_subsonic_credentials_token_hash", "token_hash", unique=True),
        Index(
            "ix_subsonic_credentials_user_live",
            "user_id",
            "kind",
            postgresql_where=text("revoked_at IS NULL"),
        ),
        CheckConstraint("kind IN ('password', 'api_key')", name="kind"),
        CheckConstraint(
            "(kind = 'password' AND secret_encrypted IS NOT NULL) OR (kind = 'api_key' AND token_hash IS NOT NULL)",
            name="secret",
        ),
    )


class SubsonicBookmark(Base):
    """Where someone stopped in a track, saved by a Subsonic app (``createBookmark``). Sonara's own players don't
    show these."""

    __tablename__ = "subsonic_bookmarks"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    position_ms: Mapped[int] = mapped_column(BigInteger, nullable=False)
    comment: Mapped[str] = mapped_column(String(500), nullable=False, server_default="")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    changed_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (Index("ix_subsonic_bookmarks_track", "track_id"),)
