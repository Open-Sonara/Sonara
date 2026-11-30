"""The listener's equalizer (Phase 32): saved presets and an EQ of their own for single songs.

The default EQ itself lives in ``user_preferences.preferences.playback.eq`` (it changes with every slider move and
travels with the other sound settings); these tables hold what is kept by name or per song.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import CheckConstraint, Float, ForeignKey, Index, String, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, Timestamps, UUIDPrimaryKey


class EqPreset(UUIDPrimaryKey, Timestamps, Base):
    """A named equalizer the listener saved: its bands and preamp."""

    __tablename__ = "eq_presets"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    name: Mapped[str] = mapped_column(String(60), nullable=False)
    preamp_db: Mapped[float] = mapped_column(Float, nullable=False, server_default="0")
    bands: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )

    __table_args__ = (Index("uq_eq_presets_name", "user_id", func.lower(name), unique=True),)


class TrackEq(Base):
    """A song's own EQ for one listener: it replaces the default EQ or is added on top of it (``layer``)."""

    __tablename__ = "track_eq"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    track_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("tracks.id", ondelete="CASCADE"), primary_key=True)
    mode: Mapped[str] = mapped_column(String(8), nullable=False)
    preamp_db: Mapped[float] = mapped_column(Float, nullable=False, server_default="0")
    bands: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        server_default=func.now(), onupdate=func.now(), nullable=False
    )

    __table_args__ = (
        CheckConstraint("mode IN ('replace', 'layer')", name="mode"),
        Index("ix_track_eq_user_updated", "user_id", "updated_at"),
        Index("ix_track_eq_track", "track_id"),
    )
