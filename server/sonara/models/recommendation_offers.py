"""What Sonara recommended (Phase 43, §58.14 and §58.15): which recordings a list held, when the list was on a screen,
and, once the single rows are old, how many of them were played, liked or hidden, per day.

Which of them were *played* isn't stored here: plays say what they were started from (``listening_events.source_kind``,
``source_ref``), and ``services/insights/discovery/outcomes.py`` puts the two together when it is read. So a deleted play
takes its part of every number along, and a play that arrives late still counts.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime

from sqlalchemy import Date, ForeignKey, Index, Integer, SmallInteger, String, func, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base

# What is counted of each offer; the columns of ``recommendation_offer_days`` (migration 0107 keeps a copy)
OFFER_OUTCOMES = ("offered", "shown", "selected", "played", "completed", "skipped", "first_listens", "repeated",
                  "liked", "hidden", "added", "acquired")  # fmt: skip


def _user() -> Mapped[uuid.UUID]:
    return mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)


def _providers(*, primary_key: bool = False) -> Mapped[list[str]]:
    # (a list can't be part of an object's identity, a tuple can)
    return mapped_column(ARRAY(String(64), as_tuple=primary_key), nullable=False, primary_key=primary_key,
                         server_default=text("'{}'::character varying[]"))  # fmt: skip


def _count() -> Mapped[int]:
    return mapped_column(Integer, nullable=False, server_default="0")


class RecommendationOffer(Base):
    """One recording that one algorithm offered a person in one place (``surface``) within a month (its first day, UTC).
    ``recording_key`` as in ``timemachine_months`` (``t:<track>``, ``x:<reference>``), or ``a:<artist>`` where artists are
    recommended. ``providers``: the music services or modules it came from (empty: Sonara itself). ``sets``: the lists it
    was in (``daily-2``), so a list that came onto the screen finds its recordings. ``shown_at``: the first time one of
    them was really on a screen; null: never, or the place has no list to show (radio)."""

    __tablename__ = "recommendation_offers"

    user_id: Mapped[uuid.UUID] = _user()
    month: Mapped[date] = mapped_column(Date, primary_key=True)
    surface: Mapped[str] = mapped_column(String(24), primary_key=True)
    algorithm: Mapped[str] = mapped_column(String(64), primary_key=True)
    recording_key: Mapped[str] = mapped_column(String(80), primary_key=True)
    algorithm_version: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="1")
    providers: Mapped[list[str]] = _providers()
    sets: Mapped[list[str]] = mapped_column(ARRAY(String(96)), nullable=False,
                                            server_default=text("'{}'::character varying[]"))  # fmt: skip
    times: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    first_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    last_at: Mapped[datetime] = mapped_column(nullable=False, server_default=func.now())
    shown_at: Mapped[datetime | None]

    __table_args__ = (
        Index("ix_recommendation_offers_last", "last_at"),
        Index("ix_recommendation_offers_recording", "recording_key"),
    )


class RecommendationOfferDay(Base):
    """What became of the offers first made on one local day, once their rows are gone (``insights.retention.offers``).
    Counts only: no recording can be told from them."""

    __tablename__ = "recommendation_offer_days"

    user_id: Mapped[uuid.UUID] = _user()
    day: Mapped[date] = mapped_column(Date, primary_key=True)
    surface: Mapped[str] = mapped_column(String(24), primary_key=True)
    algorithm: Mapped[str] = mapped_column(String(64), primary_key=True)
    algorithm_version: Mapped[int] = mapped_column(SmallInteger, primary_key=True)
    providers: Mapped[list[str]] = _providers(primary_key=True)
    offered: Mapped[int] = _count()
    shown: Mapped[int] = _count()
    selected: Mapped[int] = _count()
    played: Mapped[int] = _count()
    completed: Mapped[int] = _count()
    skipped: Mapped[int] = _count()
    first_listens: Mapped[int] = _count()
    repeated: Mapped[int] = _count()
    liked: Mapped[int] = _count()
    hidden: Mapped[int] = _count()
    added: Mapped[int] = _count()
    acquired: Mapped[int] = _count()
