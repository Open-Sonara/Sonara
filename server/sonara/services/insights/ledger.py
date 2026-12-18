"""Things that happen once (``insights_ledger``): an event that was announced, a notification that was sent.

``once`` claims ``(person, kind, subject, period)`` and says whether the caller is the first; of concurrent callers one
wins. The person is None for what is about the server. Subjects and periods are ids, codes, numbers and days, never a
name or a title. A claim disappears with the person, and with the caller's transaction when that is rolled back.
"""

from __future__ import annotations

import uuid
from datetime import datetime, timedelta

from sqlalchemy import ColumnElement, delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import InsightsLedgerEntry

__all__ = ["KEEP", "forget", "once", "prune", "seen"]

KEEP = timedelta(days=800)  # nothing recurs under the same period after two years
_LIMITS = {"kind": 40, "subject_key": 120, "period_key": 32}


def _key(kind: str, subject: object, period: object) -> dict[str, str]:
    values = {"kind": kind, "subject_key": str(subject), "period_key": str(period)}
    for name, value in values.items():
        if len(value) > _LIMITS[name]:
            raise ValueError(f"{name} is longer than {_LIMITS[name]} characters")
    return values


def _is(user_id: uuid.UUID | None, kind: str, subject: object, period: object) -> list[ColumnElement[bool]]:
    return [
        InsightsLedgerEntry.user_id.is_(None) if user_id is None else InsightsLedgerEntry.user_id == user_id,
        *(getattr(InsightsLedgerEntry, k) == v for k, v in _key(kind, subject, period).items()),
    ]


def once(
    db: Session, user_id: uuid.UUID | None, kind: str, subject: object = "", period: object = ""
) -> bool:
    """Claim it; True for the first caller only."""
    stmt = (
        insert(InsightsLedgerEntry)
        .values(id=uuid.uuid4(), user_id=user_id, **_key(kind, subject, period))
        .on_conflict_do_nothing(constraint="uq_insights_ledger_once")
        .returning(InsightsLedgerEntry.id)
    )
    return db.execute(stmt).scalar() is not None


def seen(
    db: Session, user_id: uuid.UUID | None, kind: str, subject: object = "", period: object = ""
) -> bool:
    """Whether it was claimed already."""
    return db.scalar(select(InsightsLedgerEntry.id).where(*_is(user_id, kind, subject, period))) is not None


def forget(
    db: Session, user_id: uuid.UUID | None, kind: str | None = None, subject: object | None = None
) -> int:
    """Delete a person's claims (of one kind, about one subject), so it can happen again. Returns how many there
    were."""
    where = [
        InsightsLedgerEntry.user_id.is_(None) if user_id is None else InsightsLedgerEntry.user_id == user_id
    ]
    if kind is not None:
        where.append(InsightsLedgerEntry.kind == kind)
    if subject is not None:
        where.append(InsightsLedgerEntry.subject_key == str(subject))
    result = db.execute(delete(InsightsLedgerEntry).where(*where))
    return int(getattr(result, "rowcount", 0) or 0)


def prune(db: Session, *, now: datetime | None = None) -> int:
    """Delete claims that can't matter any more (a step of ``insights.tick``)."""
    before = (now or utcnow()) - KEEP
    result = db.execute(delete(InsightsLedgerEntry).where(InsightsLedgerEntry.created_at < before))
    return int(getattr(result, "rowcount", 0) or 0)
