"""Sonara Time Machine (Phase 41), rediscovery area: when each person's forgotten favorites, milestones and missing
recordings were last computed (``timemachine_runs``) and the stored list of missing recordings
(``timemachine_missing``). Both are derived and can be thrown away: the next computation rebuilds them (the first one
after that sends no per-item events). Migration 0091.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, CheckConstraint, ForeignKey, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base

RUN_KINDS = ("forgotten", "milestones", "missing")
MISSING_REASONS = (
    "deleted",
    "file_missing",
    "storage_unavailable",
    "not_imported",
    "unmatched_reference",
    "version_missing",
)


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class TimeMachineRun(Base):
    """The last computation of one rediscovery result for one person: when it ran, the ``data_version`` and the
    scope ``signature`` (time zone, sources, exclusions and the thresholds that shape the result) it ran with, so a
    reader can tell it is out of date, and a short ``summary``. No row: never computed (the first computation sends
    no per-item events)."""

    __tablename__ = "timemachine_runs"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    kind: Mapped[str] = mapped_column(String(16), primary_key=True)
    computed_at: Mapped[datetime] = mapped_column(nullable=False)
    data_version: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    signature: Mapped[str] = mapped_column(String(64), nullable=False, server_default="")
    algorithm_version: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    summary: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))

    __table_args__ = (CheckConstraint(_in("kind", RUN_KINDS), name="kind"),)


class TimeMachineMissing(Base):
    """A recording the person played that can't be played now, as of ``computed_at``: its reason
    (``MISSING_REASONS``), the labels to show (the track's at computation, else the plays' snapshots), its counted
    plays over all history and when it was first found missing. Read through ``services/timemachine/missing.py``,
    which checks each shown row against the library again."""

    __tablename__ = "timemachine_missing"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    recording_key: Mapped[str] = mapped_column(String(80), primary_key=True)
    track_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    external_recording_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    title: Mapped[str | None] = mapped_column(String(500))
    artist: Mapped[str | None] = mapped_column(String(500))
    album: Mapped[str | None] = mapped_column(String(500))
    reason: Mapped[str] = mapped_column(String(32), nullable=False)
    plays: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    listened_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    first_at: Mapped[datetime | None]
    last_at: Mapped[datetime | None]
    first_seen_at: Mapped[datetime] = mapped_column(nullable=False)
    computed_at: Mapped[datetime] = mapped_column(nullable=False)

    __table_args__ = (
        CheckConstraint(_in("reason", MISSING_REASONS), name="reason"),
        Index("ix_timemachine_missing_user_plays", "user_id", "plays"),
        Index("ix_timemachine_missing_user_reason", "user_id", "reason"),
    )
