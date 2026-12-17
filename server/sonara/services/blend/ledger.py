"""Things that happen once in a Blend (``blend_ledger``): milestones, shared favorites, thresholds, notifications.

``once`` claims ``(blend, kind, subject, period)`` and says whether the caller is the first; concurrent callers get one
winner. ``put`` writes a row whose facts may still change (the current month's taste shift, what modules last said);
``read`` gives them back. Subjects and periods are ids, recording keys, numbers and dates, never a name or a title. The row
disappears with the Blend, and with the caller's transaction when that is rolled back.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import ColumnElement, delete, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.models import BlendLedgerEntry

__all__ = ["forget", "once", "put", "read", "seen"]


def _key(kind: str, subject: object, period: object) -> dict[str, str]:
    values = {"kind": kind, "subject_key": str(subject), "period_key": str(period)}
    for (name, value), limit in zip(values.items(), (32, 120, 32), strict=True):
        if len(value) > limit:
            raise ValueError(f"{name} is longer than {limit} characters")
    return values


def once(
    db: Session,
    blend_id: uuid.UUID,
    kind: str,
    subject: object = "",
    period: object = "",
    *,
    data: dict[str, Any] | None = None,
) -> bool:
    """Claim it; True for the first caller only."""
    stmt = (
        insert(BlendLedgerEntry)
        .values(id=uuid.uuid4(), blend_id=blend_id, data=data or {}, **_key(kind, subject, period))
        .on_conflict_do_nothing(index_elements=["blend_id", "kind", "subject_key", "period_key"])
        .returning(BlendLedgerEntry.id)
    )
    return db.execute(stmt).scalar() is not None


def put(
    db: Session, blend_id: uuid.UUID, kind: str, subject: object = "", period: object = "", *, data: dict[str, Any]
) -> None:  # fmt: skip
    """Write the row, or replace its facts when it's there."""
    stmt = insert(BlendLedgerEntry).values(
        id=uuid.uuid4(), blend_id=blend_id, data=data, **_key(kind, subject, period)
    )
    db.execute(
        stmt.on_conflict_do_update(
            index_elements=["blend_id", "kind", "subject_key", "period_key"],
            set_={"data": stmt.excluded.data},
        )
    )


def _is(blend_id: uuid.UUID, kind: str, subject: object, period: object) -> list[ColumnElement[bool]]:
    key = _key(kind, subject, period)
    return [
        BlendLedgerEntry.blend_id == blend_id,
        *(getattr(BlendLedgerEntry, k) == v for k, v in key.items()),
    ]


def read(
    db: Session, blend_id: uuid.UUID, kind: str, subject: object = "", period: object = ""
) -> dict[str, Any] | None:
    """The row's facts as they are in the database (None: there is no row)."""
    return db.scalar(select(BlendLedgerEntry.data).where(*_is(blend_id, kind, subject, period)))


def seen(db: Session, blend_id: uuid.UUID, kind: str, subject: object = "", period: object = "") -> bool:
    """Whether it was claimed already."""
    return db.scalar(select(BlendLedgerEntry.id).where(*_is(blend_id, kind, subject, period))) is not None


def forget(db: Session, blend_id: uuid.UUID, kind: str, subject: object | None = None) -> int:
    """Delete the claims of a kind (of one subject), so it can happen again. Returns how many there were."""
    where = [BlendLedgerEntry.blend_id == blend_id, BlendLedgerEntry.kind == kind]
    if subject is not None:
        where.append(BlendLedgerEntry.subject_key == str(subject))
    result = db.execute(delete(BlendLedgerEntry).where(*where))
    return int(getattr(result, "rowcount", 0) or 0)
