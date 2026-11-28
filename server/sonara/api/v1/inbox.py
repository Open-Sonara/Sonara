"""The Sonara Inbox: status, runs and previews, the import report, quarantine and rollback."""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, status
from pydantic import Field

from sonara.api.deps import DB, ClientIP, require
from sonara.models import InboxItem, InboxRun, User
from sonara.schemas.common import Schema, UTCDateTime
from sonara.services import audit
from sonara.services.inbox import service
from sonara.worker import dispatch

router = APIRouter(prefix="/inbox", tags=["inbox"])
Manager = Annotated[User, Depends(require("library.manage"))]


class RunOut(Schema):
    id: uuid.UUID
    trigger: str
    dry_run: bool
    status: str
    counts: dict[str, int]
    usage: dict[str, Any]
    error: str | None
    started_at: UTCDateTime | None
    finished_at: UTCDateTime | None
    created_at: UTCDateTime


class RunsOut(Schema):
    items: list[RunOut]
    total: int


class ItemOut(Schema):
    id: uuid.UUID
    run_id: uuid.UUID
    source_path: str
    batch: str
    size_bytes: int
    status: str
    reason: str | None
    operation: str | None
    destination_root_id: uuid.UUID | None
    destination_path: str | None
    quarantine_path: str | None
    details: dict[str, Any]
    score: float | None
    duplicate_of_track_id: uuid.UUID | None
    track_id: uuid.UUID | None
    error: str | None
    created_at: UTCDateTime
    updated_at: UTCDateTime


class ItemsOut(Schema):
    items: list[ItemOut]
    total: int


class StatusOut(Schema):
    enabled: bool
    mode: str
    path: str
    exists: bool
    writable: bool
    quarantine_path: str
    pending: dict[str, int]
    quarantined: int
    problems: list[str]
    last_run_id: uuid.UUID | None
    last_run_at: UTCDateTime | None


class RetryIn(Schema):
    title: str | None = Field(default=None, max_length=500)
    artist: str | None = Field(default=None, max_length=500)
    album: str | None = Field(default=None, max_length=500)
    root_id: uuid.UUID | None = None
    allow_duplicate: bool = False
    allow_unidentified: bool = False


class TemplateIn(Schema):
    template: str = Field(min_length=1, max_length=300)


def _run(run: InboxRun) -> RunOut:
    return RunOut.model_validate(run, from_attributes=True)


def _item(item: InboxItem) -> ItemOut:
    return ItemOut.model_validate(item, from_attributes=True)


def _start(db: DB, user: User, ip: str | None, *, dry_run: bool) -> dict[str, uuid.UUID]:
    run = service.create_run(db, trigger="preview" if dry_run else "manual", dry_run=dry_run, actor=user)
    audit.record(db, "inbox.preview" if dry_run else "inbox.run", actor=user, target_type="inbox_run",
                 target_id=run.id, ip_address=ip)  # fmt: skip
    dispatch.enqueue_after_commit(db, "inbox.run", queue="default", run_id=str(run.id))
    return {"run_id": run.id}


@router.get("/status", response_model=StatusOut)
def get_status(db: DB, _: Manager) -> StatusOut:
    return StatusOut(**service.status(db))


@router.post("/run", status_code=status.HTTP_202_ACCEPTED)
def run_now(db: DB, user: Manager, ip: ClientIP) -> dict[str, uuid.UUID]:
    return _start(db, user, ip, dry_run=False)


@router.post("/preview", status_code=status.HTTP_202_ACCEPTED)
def preview(db: DB, user: Manager, ip: ClientIP) -> dict[str, uuid.UUID]:
    return _start(db, user, ip, dry_run=True)


@router.get("/runs", response_model=RunsOut)
def list_runs(
    db: DB,
    _: Manager,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> RunsOut:
    runs, total = service.list_runs(db, limit=limit, offset=offset)
    return RunsOut(items=[_run(r) for r in runs], total=total)


@router.get("/runs/{run_id}", response_model=RunOut)
def get_run(run_id: uuid.UUID, db: DB, _: Manager) -> RunOut:
    return _run(service.get_run(db, run_id))


@router.get("/items", response_model=ItemsOut)
def list_items(
    db: DB,
    _: Manager,
    run_id: uuid.UUID | None = None,
    status_filter: Annotated[str | None, Query(alias="status", max_length=16)] = None,
    reason: Annotated[str | None, Query(max_length=32)] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0, le=1000000)] = 0,
) -> ItemsOut:
    items, total = service.list_items(db, run_id=run_id, status=status_filter, reason=reason, limit=limit,
                                      offset=offset)  # fmt: skip
    return ItemsOut(items=[_item(i) for i in items], total=total)


@router.delete("/runs/{run_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_preview(run_id: uuid.UUID, db: DB, _: Manager) -> None:
    """Delete a preview (previews never touched any file; they also expire after 30 days)."""
    service.delete_preview(db, service.get_run(db, run_id))


@router.post("/runs/{run_id}/rollback")
def rollback(run_id: uuid.UUID, db: DB, user: Manager, ip: ClientIP) -> dict[str, int]:
    result = service.rollback(db, service.get_run(db, run_id))
    audit.record(db, "inbox.rollback", actor=user, target_type="inbox_run", target_id=run_id, ip_address=ip,
                 details=result)  # fmt: skip
    return result


@router.post("/items/{item_id}/retry", response_model=ItemOut)
def retry(item_id: uuid.UUID, body: RetryIn, db: DB, user: Manager, ip: ClientIP) -> ItemOut:
    item = service.retry(db, service.get_item(db, item_id), service.Overrides(**body.model_dump()))
    audit.record(db, "inbox.retry", actor=user, target_type="inbox_item", target_id=item.id, ip_address=ip,
                 details={"status": item.status})  # fmt: skip
    return _item(item)


@router.post("/items/{item_id}/restore", response_model=ItemOut)
def restore(item_id: uuid.UUID, db: DB, user: Manager, ip: ClientIP) -> ItemOut:
    item = service.restore(db, service.get_item(db, item_id))
    audit.record(db, "inbox.restore", actor=user, target_type="inbox_item", target_id=item.id, ip_address=ip)
    return _item(item)


@router.delete("/items/{item_id}/file", response_model=ItemOut)
def delete_file(item_id: uuid.UUID, db: DB, user: Manager, ip: ClientIP) -> ItemOut:
    item = service.delete_file(db, service.get_item(db, item_id))
    audit.record(db, "inbox.delete_file", actor=user, target_type="inbox_item", target_id=item.id, ip_address=ip,
                 details={"path": item.source_path})  # fmt: skip
    return _item(item)


@router.post("/templates/preview")
def preview_template(body: TemplateIn, db: DB, _: Manager) -> dict[str, list[dict[str, str]]]:
    return {"examples": service.preview_template(db, body.template)}


@router.get("/reasons")
def reasons(_: Manager) -> dict[str, list[str]]:
    return {"reasons": list(service.REASONS)}
