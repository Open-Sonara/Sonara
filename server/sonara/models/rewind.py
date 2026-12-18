"""Sonara Rewind: finalized reports, quizzes, shared challenges and achievements."""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any

from sqlalchemy import Boolean, CheckConstraint, Date, ForeignKey, Index, Integer, SmallInteger, String, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, Timestamps, UUIDPrimaryKey

DIFFICULTIES = ("easy", "normal", "hard", "expert")


class RewindReport(UUIDPrimaryKey, Timestamps, Base):
    """A stored Rewind. Reports of finished periods are kept as generated until the user regenerates them."""

    __tablename__ = "rewind_reports"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    period_key: Mapped[str] = mapped_column(String(32), nullable=False)  # 2026 | 2026-Q4 | 2026-11 | 2026-W47
    kind: Mapped[str] = mapped_column(String(16), nullable=False)  # week | month | quarter | year | custom
    tz: Mapped[str] = mapped_column(String(64), nullable=False)
    first_day: Mapped[date] = mapped_column(Date, nullable=False)
    last_day: Mapped[date] = mapped_column(Date, nullable=False)
    data: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    finalized: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    generated_at: Mapped[datetime] = mapped_column(nullable=False)
    # The Rewind playlists' track ids ({key: [id, ...]}), frozen with the report; None until captured.
    collections: Mapped[dict[str, list[str]] | None] = mapped_column(JSONB)
    # When imported history first overlapped this report's period (migration 0080); the report is kept as generated
    # until the person updates it ("Update with imported history"), which clears this.
    stale_at: Mapped[datetime | None]
    # Phase 41: the name of a saved historical Rewind (kind ``custom``, ``period_key`` "saved:" + 12 hex), e.g.
    # "Summer 2020 Rewind". Saved reports are never auto-stored, finalized or overwritten.
    label: Mapped[str | None] = mapped_column(String(120))
    # Phase 43 (migration 0104): what the report is about: "" everything, "artist:<id>" or "genre:<id>".
    scope_key: Mapped[str] = mapped_column(String(48), nullable=False, server_default="")

    __table_args__ = (
        Index("uq_rewind_reports_user_period", "user_id", "period_key", "scope_key", unique=True),
        CheckConstraint("kind IN ('week', 'month', 'quarter', 'year', 'custom')", name="kind"),
    )


class RewindChallenge(UUIDPrimaryKey, Timestamps, Base):
    """A shared quiz about the library (not anyone's history) that several people can take and compare."""

    __tablename__ = "rewind_challenges"

    code: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    difficulty: Mapped[str] = mapped_column(String(8), nullable=False)
    questions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)  # with answers: never sent
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    expires_at: Mapped[datetime | None]

    __table_args__ = (
        Index("uq_rewind_challenges_code", "code", unique=True),
        CheckConstraint("difficulty IN ('easy', 'normal', 'hard', 'expert')", name="difficulty"),
    )


class RewindQuiz(UUIDPrimaryKey, Timestamps, Base):
    """One quiz attempt. Answers are checked on the server; the correct choices are only revealed per answer."""

    __tablename__ = "rewind_quizzes"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), nullable=False)
    period_key: Mapped[str | None] = mapped_column(String(32))
    difficulty: Mapped[str] = mapped_column(String(8), nullable=False)
    challenge_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("rewind_challenges.id", ondelete="CASCADE")
    )
    questions: Mapped[list[dict[str, Any]]] = mapped_column(JSONB, nullable=False)
    answers: Mapped[list[dict[str, Any]]] = mapped_column(
        JSONB, nullable=False, server_default=text("'[]'::jsonb")
    )
    time_bonus: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("true"))
    score: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    correct: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    streak: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    best_streak: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    finished_at: Mapped[datetime | None]
    on_leaderboard: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    # When each question was first served ({"0": iso time}); the time bonus is measured from it.
    served_at: Mapped[dict[str, str]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    # A retake of a challenge: allowed, but it never reaches the leaderboard (nor high scores or achievements).
    practice: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))

    __table_args__ = (
        Index("ix_rewind_quizzes_user", "user_id", "difficulty"),
        Index("ix_rewind_quizzes_challenge", "challenge_id"),
        CheckConstraint("difficulty IN ('easy', 'normal', 'hard', 'expert')", name="difficulty"),
    )


class RewindAchievement(Base):
    __tablename__ = "rewind_achievements"

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    code: Mapped[str] = mapped_column(String(32), primary_key=True)
    earned_at: Mapped[datetime] = mapped_column(nullable=False)
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
