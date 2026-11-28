"""Themes installed on this server: palettes for dark and light mode, a corner radius and a font (no stylesheets)."""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, ForeignKey, Integer, String, Text, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, Timestamps

THEME_SOURCES = ("registry", "upload")


class Theme(Timestamps, Base):
    """One installed theme. ``modes`` maps ``dark``/``light`` to the twelve color tokens (contrast-checked)."""

    __tablename__ = "themes"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # reverse-DNS, like module ids
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    version: Mapped[str] = mapped_column(String(32), nullable=False)
    author: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    license: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    description: Mapped[str] = mapped_column(Text, nullable=False, server_default="")
    official: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    source: Mapped[str] = mapped_column(String(16), nullable=False)
    manifest_url: Mapped[str | None] = mapped_column(Text)
    modes: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    radius: Mapped[int] = mapped_column(Integer, nullable=False, server_default="10")
    font: Mapped[str] = mapped_column(String(16), nullable=False, server_default="system")
    preview_artwork_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("artwork.id", ondelete="SET NULL")
    )
    background_artwork_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("artwork.id", ondelete="SET NULL")
    )
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    installed_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    __table_args__ = (
        CheckConstraint("source IN " + str(THEME_SOURCES), name="source"),
        CheckConstraint("font IN ('system', 'serif', 'mono', 'rounded')", name="font"),
        CheckConstraint("radius BETWEEN 0 AND 24", name="radius"),
    )
