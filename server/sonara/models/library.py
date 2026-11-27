from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, CheckConstraint, String, Text, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, Timestamps, UUIDPrimaryKey


class LibraryRoot(UUIDPrimaryKey, Timestamps, Base):
    """A directory tree Sonara indexes. Read-only roots are never written to."""

    __tablename__ = "library_roots"

    name: Mapped[str] = mapped_column(String(100), nullable=False)
    path: Mapped[str] = mapped_column(Text, unique=True, nullable=False)
    read_only: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    managed: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    excluded_patterns: Mapped[list[str]] = mapped_column(
        ARRAY(Text), nullable=False, server_default=text("'{}'::text[]")
    )
    organization_template: Mapped[str | None] = mapped_column(Text)
    last_scan_started_at: Mapped[datetime | None]
    last_scan_completed_at: Mapped[datetime | None]

    __table_args__ = (CheckConstraint("NOT (read_only AND managed)", name="managed_requires_writable"),)
