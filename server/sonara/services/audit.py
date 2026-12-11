from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import BadRequest
from sonara.core.logging import redact
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.models import AuditLog, User

logger = logging.getLogger(__name__)


def record(
    db: Session,
    action: str,
    *,
    actor: User | None = None,
    target_type: str | None = None,
    target_id: uuid.UUID | str | None = None,
    ip_address: str | None = None,
    details: dict[str, Any] | None = None,
) -> AuditLog:
    """Append an audit entry in the caller's transaction. Secrets in ``details`` are redacted."""
    entry = AuditLog(
        actor_id=actor.id if actor else None,
        action=action,
        target_type=target_type,
        target_id=str(target_id) if target_id is not None else None,
        ip_address=ip_address,
        details=redact(details or {}),
    )
    db.add(entry)
    return entry


def record_separately(
    action: str,
    *,
    actor: User | None = None,
    target_type: str | None = None,
    target_id: uuid.UUID | str | None = None,
    ip_address: str | None = None,
    details: dict[str, Any] | None = None,
) -> None:
    """Append an audit entry in a transaction of its own, committed at once: for events that come with an error
    (a failed sign-in), whose request's transaction is rolled back. Best effort: a failure is logged, never raised."""
    from sonara.db.session import session_scope

    try:
        actor_id = (
            actor.id if actor is not None else None
        )  # read before: ``actor`` belongs to the caller's session
        with session_scope() as own:
            entry = record(own, action, target_type=target_type, target_id=target_id, ip_address=ip_address,
                           details=details)  # fmt: skip
            entry.actor_id = actor_id
    except Exception:
        logger.warning("audit entry %s could not be written", action, exc_info=True)


def list_entries(
    db: Session, *, limit: int, cursor: str | None, action: str | None = None
) -> tuple[list[AuditLog], str | None]:
    stmt = select(AuditLog).order_by(AuditLog.id.desc())  # UUIDv7 ids are time-ordered
    if action:
        stmt = stmt.where(AuditLog.action == action)
    if cursor:
        (last_id,) = decode_cursor(cursor, 1)
        try:
            stmt = stmt.where(AuditLog.id < uuid.UUID(str(last_id)))
        except ValueError as exc:
            raise BadRequest("Invalid cursor.") from exc
    rows = list(db.scalars(stmt.limit(limit + 1)))
    next_cursor = encode_cursor([str(rows[limit - 1].id)]) if len(rows) > limit else None
    return rows[:limit], next_cursor
