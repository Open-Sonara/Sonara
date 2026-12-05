"""Sonara Quality (Phase 36), QL: a recording's assets and preferred asset, cancelling an upgrade in progress,
rollback, and the Backup Manager (backups of replaced assets, their verification, restoration, deletion and cleanup
previews; a cleanup preview is confirmed with ``POST /quality/jobs/{id}/confirm``). Destructive routes need
``quality.manage`` and an explicit confirmation. Parts that aren't built yet answer ``501 not_supported``.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import Field

from sonara.api.deps import DB, require
from sonara.api.v1.quality import keyset
from sonara.core.errors import BadRequest
from sonara.core.pagination import MAX_LIMIT
from sonara.models import User
from sonara.schemas.common import Schema
from sonara.services.quality import assets, backups, rollback, upgrade

router = APIRouter(tags=["quality"])
QualityUser = Annotated[User, Depends(require("quality.use"))]
QualityManager = Annotated[User, Depends(require("quality.manage"))]
Limit = Annotated[int, Query(ge=1, le=MAX_LIMIT)]


class PreferredIn(Schema):
    audio_file_id: uuid.UUID | None  # null clears the pin (the ranking decides)


class RollbackIn(Schema):
    backup_id: uuid.UUID | None = None
    audio_file_id: uuid.UUID | None = None  # a retired asset of the track
    retire_current: bool = False


class CleanupIn(Schema):
    filters: dict[str, Any] = Field(default_factory=dict)


@router.get("/tracks/{track_id}/audio-files")
def track_audio_files(track_id: uuid.UUID, db: DB, user: QualityUser, include_retired: bool = True) -> Any:
    """QL: the recording's assets (preferred, primary, retired ones and their backups; never paths)."""
    return assets.list_assets(db, user, track_id, include_retired=include_retired)


@router.put("/tracks/{track_id}/preferred-audio-file")
def track_preferred_audio_file(track_id: uuid.UUID, body: PreferredIn, db: DB, user: QualityManager) -> Any:
    """QL: choose the preferred asset (it changes which file everyone hears: ``quality.manage``)."""
    return assets.set_preferred(db, user, track_id, body.audio_file_id)


@router.post("/quality/upgrades/{candidate_id}/cancel")
def quality_upgrade_cancel(candidate_id: uuid.UUID, db: DB, user: QualityManager) -> Any:
    """QL: cancel an upgrade in progress (what it started is undone; the current asset stays)."""
    return upgrade.cancel(db, user, candidate_id)


@router.get("/tracks/{track_id}/quality/rollback-preview")
def track_rollback_preview(track_id: uuid.UUID, db: DB, user: QualityUser, backup_id: uuid.UUID | None = None,
                           audio_file_id: uuid.UUID | None = None) -> Any:  # fmt: skip
    """QL: what restoring a previous asset would do (and whether its backup is reachable)."""
    return rollback.preview(db, user, track_id=track_id, backup_id=backup_id, audio_file_id=audio_file_id)


@router.post("/tracks/{track_id}/quality/rollback", status_code=202)
def track_rollback(track_id: uuid.UUID, body: RollbackIn, db: DB, user: QualityManager) -> Any:
    """QL: restore a previous asset (202 with the rollback job)."""
    return rollback.start(db, user, track_id=track_id, backup_id=body.backup_id, audio_file_id=body.audio_file_id,
                          retire_current=body.retire_current)  # fmt: skip


@router.get("/quality/backups")
def quality_backups(db: DB, user: QualityUser, state: str | None = Query(default=None, max_length=16),
                    track_id: uuid.UUID | None = None, limit: Limit = 50, cursor: str | None = None) -> Any:  # fmt: skip
    """QL: the Backup Manager's list."""
    return backups.list_backups(db, user, state=state, track_id=track_id, before=keyset(cursor), limit=limit)


@router.post("/quality/backups/cleanup-preview", status_code=202)
def quality_backups_cleanup_preview(body: CleanupIn, db: DB, user: QualityManager) -> Any:
    """QL: what a cleanup would delete (202 with the preview job; confirm it with ``/quality/jobs/{id}/confirm``)."""
    return backups.cleanup_preview(db, user, filters=body.filters)


@router.get("/quality/backups/{backup_id}")
def quality_backup(backup_id: uuid.UUID, db: DB, user: QualityUser) -> Any:
    return backups.get(db, user, backup_id)


@router.post("/quality/backups/{backup_id}/verify", status_code=202)
def quality_backup_verify(backup_id: uuid.UUID, db: DB, user: QualityManager) -> Any:
    """QL: check a backup's checksum now (202 with the job)."""
    return backups.request_verify(db, user, backups.get(db, user, backup_id))


@router.post("/quality/backups/{backup_id}/restore", status_code=202)
def quality_backup_restore(backup_id: uuid.UUID, db: DB, user: QualityManager) -> Any:
    """QL: restore the backed-up asset (a rollback job, 202)."""
    return rollback.start(db, user, backup_id=backup_id)


@router.delete("/quality/backups/{backup_id}", status_code=204)
def quality_backup_delete(
    backup_id: uuid.UUID, db: DB, user: QualityManager, confirm: bool = False
) -> Response:
    """QL: delete a backup (``confirm=true`` required: the replaced asset can't be restored afterwards)."""
    if not confirm:
        raise BadRequest("Deleting a backup can't be undone: confirm it.", details={"confirm": "required"})
    backups.delete(db, user, backups.get(db, user, backup_id))
    return Response(status_code=204)
