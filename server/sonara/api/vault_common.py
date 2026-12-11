"""Shared pieces of Sonara Vault's routers (``api/v1/vault_*.py``; Phase 40): permission dependencies, the router
factory (every route refuses demo guests; API keys never reach ``/vault``: ``services/api_keys.DENIED``), the job
answers, the response encoder and the cursor helpers. Foundation-owned; builders import, never edit.

Permissions: ``vault.use`` (:data:`VaultUser`: one's own revisions, recycle bin, restores within one's data);
``vault.restore`` (:data:`VaultRestorer`: library restores, protected operation reviews); ``vault.manage``
(:data:`VaultManager`: destinations, policies, keys, settings, instance restores, everyone's data). Services check
again, and check ownership: without ``vault.manage`` a person only ever sees their own jobs, restores, bin entries and
revisions (others answer 404).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated, Any, cast

from fastapi import APIRouter, Depends, Query
from fastapi.encoders import jsonable_encoder

from sonara.api.deps import no_demo, require
from sonara.core.errors import BadRequest, NotFound
from sonara.core.pagination import DEFAULT_LIMIT, MAX_LIMIT, decode_cursor, encode_cursor
from sonara.models import User, VaultJob
from sonara.schemas.vault import VaultJobAccepted, VaultJobOut

VaultUser = Annotated[User, Depends(require("vault.use"))]
VaultRestorer = Annotated[User, Depends(require("vault.use", "vault.restore"))]
VaultManager = Annotated[User, Depends(require("vault.use", "vault.manage"))]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]
Cursor = Annotated[str | None, Query(max_length=500)]
DEFAULT = DEFAULT_LIMIT


def vault_router() -> APIRouter:
    """An ``APIRouter`` under ``/vault`` that refuses demo guests on every route."""
    return APIRouter(prefix="/vault", tags=["vault"], dependencies=[Depends(no_demo("vault"))])


def is_manager(user: User) -> bool:
    return "vault.manage" in user.permission_codes


def out(value: Any) -> Any:
    """A service result (dicts, dataclasses, lists of them) as JSON-ready data."""
    return jsonable_encoder(value)


def obj(value: Any) -> dict[str, Any]:
    """:func:`out` for a result that encodes to a JSON object (a route's answer)."""
    return cast(dict[str, Any], jsonable_encoder(value))


def job_out(job: VaultJob) -> VaultJobOut:
    return VaultJobOut.model_validate(job, from_attributes=True)


def accepted(job: VaultJob) -> VaultJobAccepted:
    """The 202 answer of a route that started (or found) a job."""
    return VaultJobAccepted(job=job_out(job))


def visible_job(db: Any, user: User, job_id: uuid.UUID) -> VaultJob:
    """A job the person may see: any with ``vault.manage``, else only the ones they started (404 otherwise)."""
    job = db.get(VaultJob, job_id)
    if job is None or (not is_manager(user) and job.created_by_id != user.id):
        raise NotFound("Job not found.")
    return cast(VaultJob, job)


def time_cursor(cursor: str | None) -> tuple[datetime, uuid.UUID] | None:
    """A list cursor (``created_at``, ``id`` of the last row of the previous page; newest first)."""
    if not cursor:
        return None
    created, row_id = decode_cursor(cursor, 2)
    try:
        return datetime.fromisoformat(str(created)), uuid.UUID(str(row_id))
    except ValueError as exc:
        raise BadRequest("Invalid cursor.") from exc


def next_time_cursor(rows: list[Any], limit: int) -> str | None:
    """The next page's cursor for rows with ``created_at`` and ``id`` (None on the last page)."""
    if len(rows) < limit or not rows:
        return None
    last = rows[-1]
    return encode_cursor([last.created_at.isoformat(), str(last.id)])


__all__ = ["DEFAULT", "Cursor", "Limit", "VaultManager", "VaultRestorer", "VaultUser", "accepted", "is_manager",
           "job_out", "next_time_cursor", "obj", "out", "time_cursor", "vault_router", "visible_job"]  # fmt: skip
