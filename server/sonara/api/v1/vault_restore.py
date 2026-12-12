"""Sonara Vault (Phase 40) restores and the point Explorer — owner: the restore builder (decisions §10, §11).

* Explorer: ``GET /vault/recovery-points/{id}/contents`` (per-kind counts, a page of one kind, or a section:
  ``deleted``, ``configuration``, ``operations``), ``GET /vault/recovery-points/{id}/contents/{kind}/{entity_id}``,
  ``POST /vault/recovery-points/compare``, ``GET /vault/changes``. Current permissions apply to what a point holds
  (``services/vault/restore_explorer.py``).
* Restores: ``POST /vault/restores/preview`` (202: the preview is worked out by a job), ``POST /vault/restores``
  (202 with the job), ``GET /vault/restores``, ``GET /vault/restores/{id}``, ``POST /vault/restores/{id}/cancel``,
  ``POST /vault/restores/{id}/undo`` (202).

``vault.use`` reaches every route; the services check per entity (own personal data; ``vault.restore`` for the
library; ``vault.manage`` for configuration and everyone's data). Without ``vault.manage`` a person only sees their
own restores (others answer 404).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from fastapi import Query
from fastapi.responses import JSONResponse

from sonara.api.deps import DB
from sonara.api.vault_common import (
    DEFAULT,
    Cursor,
    Limit,
    VaultUser,
    job_out,
    obj,
    time_cursor,
    vault_router,
)
from sonara.core.errors import BadRequest
from sonara.models.vault import RESTORE_STATES
from sonara.schemas.vault_restore import PointCompareIn, RestorePreviewIn, RestoreStartIn
from sonara.services import audit
from sonara.services.vault import restore_explorer, restores

router = vault_router()


@router.get("/recovery-points/{point_id}/contents")
def point_contents(
    point_id: uuid.UUID,
    db: DB,
    user: VaultUser,
    kind: str | None = Query(default=None, max_length=16),
    section: str | None = Query(default=None, max_length=16),
    q: str | None = Query(default=None, max_length=200),
    owner_id: uuid.UUID | None = None,
    album_id: uuid.UUID | None = None,
    artist_id: uuid.UUID | None = None,
    include_deleted: bool = True,
    cursor: Cursor = None,
    limit: Limit = DEFAULT,
) -> dict[str, Any]:
    if section is not None:
        return obj(restore_explorer.section(db, user, point_id, section, limit=limit, cursor=cursor))
    return obj(restore_explorer.contents(
        db, user, point_id, kind=kind, q=q, owner_id=owner_id, album_id=str(album_id) if album_id else None,
        artist_id=str(artist_id) if artist_id else None, include_deleted=include_deleted, cursor=cursor,
        limit=limit))  # fmt: skip


@router.get("/recovery-points/{point_id}/contents/{kind}/{entity_id}")
def point_entity(point_id: uuid.UUID, kind: str, entity_id: str, db: DB, user: VaultUser) -> dict[str, Any]:
    if len(kind) > 16 or len(entity_id) > 200:
        raise BadRequest("Invalid entity.")
    return obj(restore_explorer.detail(db, user, point_id, kind, entity_id))


@router.post("/recovery-points/compare")
def points_compare(body: PointCompareIn, db: DB, user: VaultUser) -> dict[str, Any]:
    return obj(restore_explorer.compare(db, user, body.from_point_id, body.to_point_id, kind=body.kind,
                                        change=body.change, cursor=body.cursor, limit=body.limit))  # fmt: skip


@router.get("/changes")
def changes_between(
    db: DB,
    user: VaultUser,
    since: datetime = Query(alias="from"),
    until: datetime = Query(alias="to"),
    kind: str | None = Query(default=None, max_length=16),
    change: str | None = Query(default=None, max_length=16),
    cursor: Cursor = None,
    limit: Limit = DEFAULT,
) -> dict[str, Any]:
    return obj(restore_explorer.changes(db, user, since, until, kind=kind, change=change, cursor=cursor,
                                        limit=limit))  # fmt: skip


def _out(db: DB, restore: Any) -> dict[str, Any]:
    return obj(restores.restore_out(db, restore))


@router.post("/restores/preview", status_code=202)
def restore_preview(body: RestorePreviewIn, db: DB, user: VaultUser) -> dict[str, Any]:
    restore = restores.preview(db, actor=user, point_id=body.point_id, source=body.source,
                               selection=body.selection.model_dump(), conflict_policy=body.conflict_policy,
                               target=body.target.model_dump(mode="json") if body.target else None)  # fmt: skip
    audit.record(db, "vault.restore.preview", actor=user, target_type="vault_restore", target_id=restore.id,
                 details={"point_id": str(body.point_id), "items": len(body.selection.items),
                          "conflict_policy": body.conflict_policy})  # fmt: skip
    return _out(db, restore)


@router.post("/restores", status_code=202)
def restore_start(body: RestoreStartIn, db: DB, user: VaultUser) -> JSONResponse:
    job = restores.start(db, actor=user, restore_id=body.restore_id, decisions=dict(body.decisions))
    restore = restores.get(db, user, body.restore_id)
    audit.record(db, "vault.restore.start", actor=user, target_type="vault_restore", target_id=restore.id,
                 details={"point_id": str(restore.point_id), "conflict_policy": restore.conflict_policy})  # fmt: skip
    return JSONResponse(status_code=202, content={"job": obj(job_out(job)), "restore": _out(db, restore)})


@router.get("/restores")
def restores_list(
    db: DB,
    user: VaultUser,
    state: str | None = Query(default=None, max_length=16),
    cursor: Cursor = None,
    limit: Limit = DEFAULT,
) -> dict[str, Any]:
    if state is not None and state not in RESTORE_STATES:
        raise BadRequest("Unknown state.", details={"states": list(RESTORE_STATES)})
    rows, following = restores.list_restores(db, user, cursor=time_cursor(cursor), limit=limit, state=state)
    return {"items": [_out(db, r) for r in rows], "next_cursor": following}


@router.get("/restores/{restore_id}")
def restore_get(restore_id: uuid.UUID, db: DB, user: VaultUser) -> dict[str, Any]:
    return _out(db, restores.get(db, user, restore_id))


@router.post("/restores/{restore_id}/cancel")
def restore_cancel(restore_id: uuid.UUID, db: DB, user: VaultUser) -> dict[str, Any]:
    restore = restores.cancel(db, actor=user, restore_id=restore_id)
    audit.record(db, "vault.restore.cancel", actor=user, target_type="vault_restore", target_id=restore.id)
    return _out(db, restore)


@router.post("/restores/{restore_id}/undo", status_code=202)
def restore_undo(restore_id: uuid.UUID, db: DB, user: VaultUser) -> JSONResponse:
    job = restores.undo(db, actor=user, restore_id=restore_id)
    audit.record(db, "vault.restore.undo", actor=user, target_type="vault_restore", target_id=restore_id)
    return JSONResponse(status_code=202, content={"job": obj(job_out(job))})
