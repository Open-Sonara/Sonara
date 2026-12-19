"""What the checks of the listening data last found (Phase 43, migration 0114; ``services/insights/integrity.py``)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import BigInteger, ForeignKey, String, UniqueConstraint, func, text
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, UUIDPrimaryKey


class InsightsCheck(UUIDPrimaryKey, Base):
    """The last result of one check of one person's listening (``user_id`` null: of the server's data). ``found`` of the
    ``looked_at`` things had the problem, ``repaired`` of them were put right at once; ``details`` holds days, months, ids
    and counts only. Left out of backups: checked again."""

    __tablename__ = "insights_checks"

    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    check_key: Mapped[str] = mapped_column(String(40), nullable=False)
    looked_at: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    found: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    repaired: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    details: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    checked_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    found_at: Mapped[datetime | None]  # since when there is something (null: nothing is)

    __table_args__ = (
        UniqueConstraint("user_id", "check_key", name="uq_insights_checks_key", postgresql_nulls_not_distinct=True),
    )  # fmt: skip
