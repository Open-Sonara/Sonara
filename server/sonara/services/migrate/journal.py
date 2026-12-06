"""The migration journal (decisions §11, MX51): every row a migration creates, links, updates or replaces, written
by the category writers of every builder, read by rollback (MP) and reports.

One entry per operation with a stable ``op`` (``created``, ``linked``, ``updated``, ``replaced``,
``deleted_by_move``), the table and the row's id as text (composite keys as ``a:b``), ids only: ``before`` holds the
previous values of an update or replacement (plain JSON, never a secret, never file contents). Entries outlive the
rows they name, so rollback can tell "already gone" from "still there" and resume after an interruption (MX63).

Listening events aren't journaled row by row (they carry ``listening_events.migration_job_id``) and aggregates carry
``imported_play_statistics.job_id``.

While the engine runs a stage, :data:`current_stage` holds ``(category, stage)`` and :func:`record` fills them in, so a
writer deep inside a builder's code needn't pass them. The format is documented for a future Sonara Vault: ids,
operations and previous values only.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, insert, select, update
from sqlalchemy.orm import Session

from sonara.core.sql import in_values
from sonara.core.timeutil import utcnow
from sonara.models import MigrationJob, MigrationJournalEntry
from sonara.models.migrate import JOURNAL_OPS, REVERT_STATES

# (category, stage) of the stage the engine is running (None outside the engine)
current_stage: ContextVar[tuple[str, str] | None] = ContextVar("migration_stage", default=None)
TARGET_ID_MAX = 200
BULK_CHUNK = 1000


@contextmanager
def stage(category: str, name: str) -> Iterator[None]:
    """Journal entries written in the block belong to ``category``/``name`` (the engine wraps each stage)."""
    token = current_stage.set((category, name))
    try:
        yield
    finally:
        current_stage.reset(token)


def target_key(target_id: Any) -> str:
    """A row id as the journal stores it: a UUID or text as is, a composite key (tuple) as ``a:b``."""
    key = ":".join(str(part) for part in target_id) if isinstance(target_id, tuple | list) else str(target_id)
    if not key:
        raise ValueError("a journal entry needs a target id")
    if len(key) > TARGET_ID_MAX:
        raise ValueError(f"journal target ids are at most {TARGET_ID_MAX} characters")
    return key


def jsonable(value: Any) -> Any:
    """``before`` values as plain JSON (UUIDs, times and decimals as text)."""
    if isinstance(value, dict):
        return {str(k): jsonable(v) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [jsonable(v) for v in value]
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, bytes):
        raise ValueError("journal entries never hold binary data")
    return value


def _job_id(job: MigrationJob | uuid.UUID) -> uuid.UUID:
    return job.id if isinstance(job, MigrationJob) else job


def _where(category: str | None, stage_name: str | None) -> tuple[str | None, str | None]:
    current = current_stage.get()
    if current is not None:
        category = category or current[0]
        stage_name = stage_name or current[1]
    return category, stage_name


def record(
    db: Session,
    job: MigrationJob | uuid.UUID,
    op: str,
    table: str,
    target_id: Any,
    *,
    mapping_id: uuid.UUID | None = None,
    before: dict[str, Any] | None = None,
    change_set_id: uuid.UUID | None = None,
    storage_job_id: uuid.UUID | None = None,
    category: str | None = None,
    stage: str | None = None,
) -> MigrationJournalEntry:
    """Journal one operation (flushed with the caller's transaction, so it commits or rolls back with the write it
    describes). ``before`` is required for ``updated`` and ``replaced``."""
    if op not in JOURNAL_OPS:
        raise ValueError(f"unknown journal operation {op!r}")
    if op in ("updated", "replaced") and before is None:
        raise ValueError(f"a {op!r} journal entry needs the previous values (before)")
    category, stage = _where(category, stage)
    entry = MigrationJournalEntry(job_id=_job_id(job), category=category, stage=stage, op=op,
                                  target_table=table[:64], target_id=target_key(target_id), mapping_id=mapping_id,
                                  before=jsonable(before) if before is not None else None,
                                  change_set_id=change_set_id, storage_job_id=storage_job_id)  # fmt: skip
    db.add(entry)
    db.flush()
    return entry


def record_many(
    db: Session,
    job: MigrationJob | uuid.UUID,
    op: str,
    table: str,
    target_ids: Iterable[Any],
    *,
    mapping_ids: dict[str, uuid.UUID] | None = None,
    category: str | None = None,
    stage: str | None = None,
) -> int:
    """Journal one operation on many rows of one table in bulk (``created``/``linked``: no previous values).
    ``mapping_ids`` maps a target key to its mapping. Returns how many entries were written."""
    if op not in ("created", "linked", "deleted_by_move"):
        raise ValueError(
            "record_many is for created, linked and deleted_by_move entries (no previous values)"
        )
    category, stage = _where(category, stage)
    job_id = _job_id(job)
    rows: list[dict[str, Any]] = []
    total = 0
    for target in target_ids:
        key = target_key(target)
        rows.append({"id": uuid.uuid4(), "job_id": job_id, "category": category, "stage": stage, "op": op,
                     "target_table": table[:64], "target_id": key,
                     "mapping_id": (mapping_ids or {}).get(key)})  # fmt: skip
        if len(rows) >= BULK_CHUNK:
            db.execute(insert(MigrationJournalEntry), rows)
            total += len(rows)
            rows = []
    if rows:
        db.execute(insert(MigrationJournalEntry), rows)
        total += len(rows)
    return total


def entries(
    db: Session,
    job_id: uuid.UUID,
    *,
    pending_only: bool = True,
    newest_first: bool = True,
    before_created: tuple[datetime, uuid.UUID] | None = None,
    tables: Iterable[str] | None = None,
    limit: int = 1000,
) -> list[MigrationJournalEntry]:
    """A job's entries for rollback: newest first (undo in reverse), only those not reverted yet unless
    ``pending_only`` is false; keyset pagination on ``(created_at, id)`` through ``before_created``."""
    query = select(MigrationJournalEntry).where(MigrationJournalEntry.job_id == job_id)
    if pending_only:
        query = query.where(MigrationJournalEntry.reverted_at.is_(None))
    if tables is not None:
        query = query.where(in_values(MigrationJournalEntry.target_table, list(tables)))
    if before_created is not None:
        created, entry_id = before_created
        if newest_first:
            query = query.where((MigrationJournalEntry.created_at < created)
                                | ((MigrationJournalEntry.created_at == created)
                                   & (MigrationJournalEntry.id < entry_id)))  # fmt: skip
        else:
            query = query.where((MigrationJournalEntry.created_at > created)
                                | ((MigrationJournalEntry.created_at == created)
                                   & (MigrationJournalEntry.id > entry_id)))  # fmt: skip
    if newest_first:
        query = query.order_by(MigrationJournalEntry.created_at.desc(), MigrationJournalEntry.id.desc())
    else:
        query = query.order_by(MigrationJournalEntry.created_at, MigrationJournalEntry.id)
    return list(db.scalars(query.limit(max(1, min(limit, 10_000)))))


def mark_reverted(db: Session, entry_ids: Iterable[uuid.UUID], state: str) -> int:
    """Record what rollback did with entries (``reverted``, ``kept_modified``, ``kept_referenced``, ``review``)."""
    if state not in REVERT_STATES:
        raise ValueError(f"unknown revert state {state!r}")
    ids = list(entry_ids)
    if not ids:
        return 0
    result = db.execute(update(MigrationJournalEntry).where(in_values(MigrationJournalEntry.id, ids))
                        .values(reverted_at=utcnow(), revert_state=state))  # fmt: skip
    return int(getattr(result, "rowcount", 0) or 0)


def created_ids(db: Session, job_id: uuid.UUID, table: str, *, pending_only: bool = True) -> list[str]:
    """The ids of the rows of ``table`` the job created (text, as journaled)."""
    query = select(MigrationJournalEntry.target_id).where(MigrationJournalEntry.job_id == job_id,
                                                          MigrationJournalEntry.target_table == table,
                                                          MigrationJournalEntry.op == "created")  # fmt: skip
    if pending_only:
        query = query.where(MigrationJournalEntry.reverted_at.is_(None))
    return list(db.scalars(query))


def summary(db: Session, job_id: uuid.UUID) -> dict[str, dict[str, int]]:
    """Counts per table and operation (reports, rollback previews): ``{table: {op: n}}``."""
    rows = db.execute(select(MigrationJournalEntry.target_table, MigrationJournalEntry.op, func.count())
                      .where(MigrationJournalEntry.job_id == job_id)
                      .group_by(MigrationJournalEntry.target_table, MigrationJournalEntry.op)).all()  # fmt: skip
    out: dict[str, dict[str, int]] = {}
    for table, op, n in rows:
        out.setdefault(str(table), {})[str(op)] = int(n)
    return out


def has_entries(db: Session, job_id: uuid.UUID) -> bool:
    """Whether a job journaled anything that isn't reverted yet (rollback is offered only then)."""
    return db.scalar(select(MigrationJournalEntry.id).where(MigrationJournalEntry.job_id == job_id,
                                                            MigrationJournalEntry.reverted_at.is_(None))
                     .limit(1)) is not None  # fmt: skip


__all__ = [
    "created_ids",
    "current_stage",
    "entries",
    "has_entries",
    "jsonable",
    "mark_reverted",
    "record",
    "record_many",
    "stage",
    "summary",
    "target_key",
]  # fmt: skip
