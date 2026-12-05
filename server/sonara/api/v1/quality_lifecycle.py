"""Sonara Quality (Phase 36), QL: a recording's assets and preferred asset, cancelling an upgrade in progress,
rollback, and the Backup Manager (backups of replaced assets, their verification, restoration, deletion and cleanup
previews; a cleanup preview is confirmed with ``POST /quality/jobs/{id}/confirm`` or, for a large one,
``POST /quality/backups/cleanup-confirm``). Destructive routes need ``quality.manage`` and an explicit confirmation.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response
from pydantic import Field

from sonara.api.deps import DB, require
from sonara.api.v1.quality import accepted, job_out, keyset, next_cursor
from sonara.core.errors import BadRequest, NotFound
from sonara.core.pagination import MAX_LIMIT
from sonara.models import Track, User
from sonara.schemas.common import Schema
from sonara.schemas.quality import QualityJobAccepted, QualityJobOut
from sonara.schemas.quality_lifecycle import (
    AssetOut,
    BackupOut,
    BackupPage,
    BackupSummaryOut,
    CleanupConfirmIn,
    PreferredOut,
    RollbackPreviewOut,
    TrackAssetsOut,
)
from sonara.services.library import browse
from sonara.services.quality import assets, backups, jobs, rollback, upgrade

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
def track_audio_files(
    track_id: uuid.UUID, db: DB, user: QualityUser, include_retired: bool = True
) -> TrackAssetsOut:
    """QL: the recording's assets (preferred, primary, retired ones and their backups; never paths; which location
    holds a copy only for people who manage Quality or Storage)."""
    items = assets.list_assets(db, user, track_id, include_retired=include_retired)
    track = db.get(Track, track_id)
    assert track is not None  # list_assets answered 404 otherwise
    active = [job_out(j) for j in assets.active_upgrade_jobs(db, track_id) if jobs.can_see(user, j)]
    return TrackAssetsOut(track_id=track.id, preferred_audio_file_id=track.preferred_audio_file_id,
                          primary_audio_file_id=track.primary_audio_file_id,
                          items=[AssetOut.model_validate(i) for i in items], active_jobs=active)  # fmt: skip


@router.put("/tracks/{track_id}/preferred-audio-file")
def track_preferred_audio_file(
    track_id: uuid.UUID, body: PreferredIn, db: DB, user: QualityManager
) -> PreferredOut:
    """QL: choose the preferred asset (it changes which file everyone hears: ``quality.manage``)."""
    browse.get_track(db, track_id)  # 404 for a recording the person can't see (content restrictions)
    track = assets.set_preferred(db, user, track_id, body.audio_file_id)
    return PreferredOut(track_id=track.id, preferred_audio_file_id=track.preferred_audio_file_id,
                        primary_audio_file_id=track.primary_audio_file_id)  # fmt: skip


@router.post("/quality/upgrades/{candidate_id}/cancel")
def quality_upgrade_cancel(candidate_id: uuid.UUID, db: DB, user: QualityManager) -> QualityJobOut:
    """QL: cancel an upgrade in progress (what it started is undone; the current asset stays)."""
    return job_out(upgrade.cancel(db, user, candidate_id))


@router.get("/tracks/{track_id}/quality/rollback-preview")
def track_rollback_preview(track_id: uuid.UUID, db: DB, user: QualityUser, backup_id: uuid.UUID | None = None,
                           audio_file_id: uuid.UUID | None = None) -> RollbackPreviewOut:  # fmt: skip
    """QL: what restoring a previous asset would do (and whether its backup is reachable)."""
    browse.get_track(db, track_id)  # 404 for a recording the person can't see (content restrictions)
    return RollbackPreviewOut.model_validate(
        rollback.preview(db, user, track_id=track_id, backup_id=backup_id, audio_file_id=audio_file_id)
    )


@router.post("/tracks/{track_id}/quality/rollback", status_code=202)
def track_rollback(track_id: uuid.UUID, body: RollbackIn, db: DB, user: QualityManager) -> QualityJobAccepted:
    """QL: restore a previous asset (202 with the rollback job)."""
    browse.get_track(db, track_id)  # 404 for a recording the person can't see (content restrictions)
    return accepted(rollback.start(db, user, track_id=track_id, backup_id=body.backup_id,
                                   audio_file_id=body.audio_file_id, retire_current=body.retire_current))  # fmt: skip


@router.get("/quality/backups")
def quality_backups(db: DB, user: QualityUser, state: str | None = Query(default=None, max_length=16),
                    track_id: uuid.UUID | None = None, limit: Limit = 50, cursor: str | None = None) -> BackupPage:  # fmt: skip
    """QL: the Backup Manager's list (locations only for people who manage Quality or Storage)."""
    rows = backups.list_backups(db, user, state=state, track_id=track_id, before=keyset(cursor), limit=limit)
    names = backups.sees_locations(user)
    return BackupPage(items=[BackupOut.model_validate(backups.backup_out(db, b, locations=names)) for b in rows],
                      next_cursor=next_cursor(rows, limit))  # fmt: skip


@router.get("/quality/backups/summary")
def quality_backups_summary(db: DB, user: QualityUser) -> BackupSummaryOut:
    """QL: counts per state, the bytes backups hold and the backup quota."""
    return BackupSummaryOut.model_validate(backups.summary_counts(db))


@router.post("/quality/backups/cleanup-preview", status_code=202)
def quality_backups_cleanup_preview(body: CleanupIn, db: DB, user: QualityManager) -> QualityJobAccepted:
    """QL: what a cleanup would delete (202 with the preview job; confirm it with ``/quality/jobs/{id}/confirm``)."""
    return accepted(backups.cleanup_preview(db, user, filters=body.filters))


@router.post("/quality/backups/cleanup-confirm", status_code=202)
def quality_backups_cleanup_confirm(
    body: CleanupConfirmIn, db: DB, user: QualityManager
) -> QualityJobAccepted:
    """QL: carry out a ready cleanup preview; more than ``cleanup_confirm_over`` backups needs an administrator and
    ``confirm_large``."""
    job = jobs.get(db, user, body.job_id)
    if job.kind != "backup_cleanup":
        raise NotFound("Job not found.")
    return accepted(backups.cleanup_confirm(db, user, job, confirm_large=body.confirm_large))


@router.get("/quality/backups/{backup_id}")
def quality_backup(backup_id: uuid.UUID, db: DB, user: QualityUser) -> BackupOut:
    backup = backups.get(db, user, backup_id)
    return BackupOut.model_validate(backups.backup_out(db, backup, locations=backups.sees_locations(user)))


@router.post("/quality/backups/{backup_id}/verify", status_code=202)
def quality_backup_verify(backup_id: uuid.UUID, db: DB, user: QualityManager) -> QualityJobAccepted:
    """QL: check a backup's checksum now (202 with the job)."""
    return accepted(backups.request_verify(db, user, backups.get(db, user, backup_id)))


@router.post("/quality/backups/{backup_id}/restore", status_code=202)
def quality_backup_restore(backup_id: uuid.UUID, db: DB, user: QualityManager) -> QualityJobAccepted:
    """QL: restore the backed-up asset (a rollback job, 202)."""
    return accepted(rollback.start(db, user, backup_id=backup_id))


@router.delete("/quality/backups/{backup_id}", status_code=204)
def quality_backup_delete(
    backup_id: uuid.UUID, db: DB, user: QualityManager, confirm: bool = False
) -> Response:
    """QL: delete a backup (``confirm=true`` required: the replaced asset can't be restored afterwards; a backup
    protected within its retention also needs ``system.manage``)."""
    if not confirm:
        raise BadRequest("Deleting a backup can't be undone: confirm it.", details={"confirm": "required"})
    backups.delete(db, user, backups.get(db, user, backup_id))
    return Response(status_code=204)
