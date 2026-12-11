"""Field locks and the metadata change history (change sets with per-field entries)."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest, NotFound
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.sql import in_values
from sonara.models import MetadataChangeSet, MetadataHistory, MetadataLock, User

ENTITY_TYPES = ("track", "album", "artist")


def locked_fields(db: Session, entity_type: str, entity_id: uuid.UUID) -> set[str]:
    return set(
        db.scalars(
            select(MetadataLock.field).where(
                MetadataLock.entity_type == entity_type, MetadataLock.entity_id == entity_id
            )
        )
    )


def locked_map(db: Session, entity_type: str, ids: Sequence[uuid.UUID]) -> dict[uuid.UUID, set[str]]:
    out: dict[uuid.UUID, set[str]] = defaultdict(set)
    if ids:
        for entity_id, name in db.execute(
            select(MetadataLock.entity_id, MetadataLock.field).where(
                MetadataLock.entity_type == entity_type, in_values(MetadataLock.entity_id, ids)
            )
        ):
            out[entity_id].add(name)
    return out


def set_lock(
    db: Session, entity_type: str, entity_id: uuid.UUID, name: str, locked: bool, user_id: uuid.UUID | None
) -> None:
    if locked:
        db.execute(
            insert(MetadataLock)
            .values(entity_type=entity_type, entity_id=entity_id, field=name, locked_by_id=user_id)
            .on_conflict_do_nothing()
        )
    else:
        db.execute(
            delete(MetadataLock).where(
                MetadataLock.entity_type == entity_type,
                MetadataLock.entity_id == entity_id,
                MetadataLock.field == name,
            )
        )


def drop_locks(db: Session, entity_type: str, entity_id: uuid.UUID) -> None:
    db.execute(
        delete(MetadataLock).where(
            MetadataLock.entity_type == entity_type, MetadataLock.entity_id == entity_id
        )
    )


def new_change_set(
    db: Session,
    user: User | None,
    *,
    action: str,
    entity_type: str,
    summary: str = "",
    source: str = "user",
    undoable: bool = True,
    reverts_id: uuid.UUID | None = None,
    operation_id: uuid.UUID | None = None,
) -> MetadataChangeSet:
    """A change set. ``operation_id`` defaults to the protected operation, Flow run or migration job doing the work
    (Phase 40), so a bulk automated change shares one id."""
    if operation_id is None:
        from sonara.services.vault import revisions_metadata

        operation_id = revisions_metadata.current_operation()
    change_set = MetadataChangeSet(
        actor_id=user.id if user else None,
        source=source,
        action=action,
        entity_type=entity_type,
        summary=summary[:300],
        undoable=undoable,
        reverts_id=reverts_id,
        operation_id=operation_id,
    )
    db.add(change_set)
    db.flush()
    return change_set


def record(
    db: Session,
    change_set: MetadataChangeSet,
    entity_type: str,
    entity_id: uuid.UUID,
    name: str,
    old: Any,
    new: Any,
    *,
    old_locked: bool | None = None,
    new_locked: bool | None = None,
) -> bool:
    """Write one entry if the value or the lock state changed. Returns True when something was written."""
    if old == new and old_locked == new_locked:
        return False
    db.add(
        MetadataHistory(
            change_set_id=change_set.id,
            entity_type=entity_type,
            entity_id=entity_id,
            field=name,
            old_value=old,
            new_value=new,
            old_locked=old_locked,
            new_locked=new_locked,
        )
    )
    return True


def finish(db: Session, change_set: MetadataChangeSet) -> MetadataChangeSet:
    from sonara.services.discovery.smart import mark_dirty

    mark_dirty(db)  # metadata changed: smart playlists re-evaluate
    db.flush()
    change_set.entity_count = len(
        set(
            db.execute(
                select(MetadataHistory.entity_type, MetadataHistory.entity_id).where(
                    MetadataHistory.change_set_id == change_set.id
                )
            ).all()
        )
    )
    db.flush()
    return change_set


def get_change_set(db: Session, change_set_id: uuid.UUID) -> MetadataChangeSet:
    change_set = db.get(MetadataChangeSet, change_set_id)
    if change_set is None:
        raise NotFound("Change not found.")
    return change_set


def entries(db: Session, change_set_id: uuid.UUID) -> list[MetadataHistory]:
    return list(
        db.scalars(
            select(MetadataHistory)
            .where(MetadataHistory.change_set_id == change_set_id)
            .order_by(MetadataHistory.created_at, MetadataHistory.id)
        )
    )


def list_change_sets(
    db: Session,
    *,
    limit: int,
    cursor: str | None,
    entity_type: str | None = None,
    entity_id: uuid.UUID | None = None,
    operation_id: uuid.UUID | None = None,
) -> tuple[list[MetadataChangeSet], str | None]:
    stmt = select(MetadataChangeSet)
    if operation_id is not None:
        stmt = stmt.where(MetadataChangeSet.operation_id == operation_id)
    if entity_id is not None:
        stmt = stmt.where(
            MetadataChangeSet.id.in_(
                select(MetadataHistory.change_set_id).where(
                    MetadataHistory.entity_id == entity_id,
                    *([MetadataHistory.entity_type == entity_type] if entity_type else []),
                )
            )
        )
    elif entity_type is not None:
        stmt = stmt.where(MetadataChangeSet.entity_type == entity_type)
    if cursor:
        stamp, last_id = decode_cursor(cursor, 2)
        try:
            when, last = datetime.fromisoformat(str(stamp)), uuid.UUID(str(last_id))
        except ValueError as exc:
            raise BadRequest("Invalid cursor.") from exc
        stmt = stmt.where(
            or_(
                MetadataChangeSet.created_at < when,
                and_(MetadataChangeSet.created_at == when, MetadataChangeSet.id < last),
            )
        )
    rows = list(
        db.scalars(
            stmt.order_by(MetadataChangeSet.created_at.desc(), MetadataChangeSet.id.desc()).limit(limit + 1)
        )
    )
    next_cursor = None
    if len(rows) > limit:
        last_row = rows[limit - 1]
        next_cursor = encode_cursor([last_row.created_at.isoformat(), str(last_row.id)])
    return rows[:limit], next_cursor
