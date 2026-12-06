"""Shared pieces of Sonara Migration's routers (``api/v1/migrate*.py``; Phase 38): permission dependencies, the
router factory (every route refuses demo guests; API keys never reach ``/migration``: ``services/api_keys.DENIED``),
the response encoder and the cursor helpers. Foundation-owned; builders import, never edit.

Permissions: everything needs ``migration.use`` (:data:`Migrator`); administrator routes (source accounts, path and
user mappings, everyone's data) need ``migration.manage`` too (:data:`MigrationAdmin`). Services check again, and
check ownership: a ``migration.use`` person only ever sees their own sources, plans, jobs, reviews, uploads and
exports (others answer 404).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, Query
from fastapi.encoders import jsonable_encoder

from sonara.api.deps import no_demo, require
from sonara.core.errors import BadRequest
from sonara.core.pagination import DEFAULT_LIMIT, MAX_LIMIT, decode_cursor, encode_cursor
from sonara.models import MigrationJob, User

Migrator = Annotated[User, Depends(require("migration.use"))]
MigrationAdmin = Annotated[User, Depends(require("migration.use", "migration.manage"))]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]
Cursor = Annotated[str | None, Query(max_length=500)]
DEFAULT = DEFAULT_LIMIT


def migration_router() -> APIRouter:
    """An ``APIRouter`` under ``/migration`` that refuses demo guests on every route."""
    return APIRouter(prefix="/migration", tags=["migration"], dependencies=[Depends(no_demo("migration"))])


def out(value: Any) -> Any:
    """A service result (dicts, dataclasses, lists of them) as JSON-ready data."""
    return jsonable_encoder(value)


def obj(value: Any) -> dict[str, Any]:
    """:func:`out` for a result that encodes to a JSON object (a route's answer)."""
    return cast(dict[str, Any], jsonable_encoder(value))


def job_cursor(cursor: str | None) -> tuple[datetime, uuid.UUID] | None:
    """A jobs list cursor (``created_at``, ``id`` of the last job of the previous page)."""
    if not cursor:
        return None
    created, job_id = decode_cursor(cursor, 2)
    try:
        return datetime.fromisoformat(str(created)), uuid.UUID(str(job_id))
    except ValueError as exc:
        raise BadRequest("Invalid cursor.") from exc


def next_job_cursor(rows: list[MigrationJob], limit: int) -> str | None:
    if len(rows) < limit or not rows:
        return None
    last = rows[-1]
    return encode_cursor([last.created_at.isoformat(), str(last.id)])


__all__ = ["DEFAULT", "Cursor", "Limit", "MigrationAdmin", "Migrator", "job_cursor", "migration_router",
           "next_job_cursor", "obj", "out"]  # fmt: skip
