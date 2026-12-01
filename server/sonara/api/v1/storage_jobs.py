"""Sonara Storage jobs (Phase 31): routing rules, migrations, replication, copies, archive restores and integrity
checks (``/api/v1/storage/...`` and ``POST /api/v1/tracks/{id}/storage/restore``), and the background transfer
manager's status, pauses and resumes (Phase 34, ``/api/v1/storage/background``).

Everything needs ``storage.manage``; changes are refused to demo guests. The services are in
``sonara.services.storage.jobs`` and ``sonara.services.storage.routing``.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy import select, tuple_
from sqlalchemy.orm import Session

from sonara.api.deps import DB, ClientIP, no_demo, require
from sonara.core.errors import NotFound, ValidationFailed
from sonara.core.pagination import decode_cursor, encode_cursor
from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    MusicVideo,
    StorageIntegrityCheck,
    StorageJobItem,
    StorageLocation,
    StorageMigrationJob,
    StorageReplicationJob,
    StorageRoutingRule,
    Track,
    User,
    VideoFile,
)
from sonara.schemas.common import Items, Page
from sonara.schemas.storage_jobs import (
    BackgroundPauseIn,
    BackgroundResumeIn,
    BackgroundStatusOut,
    CopyPatch,
    FieldOut,
    IntegrityCheckOut,
    IntegrityResult,
    IntegritySummaryOut,
    ItemState,
    JobItemOut,
    JobState,
    MigrationIn,
    MigrationJobOut,
    QueuedOut,
    ReplicationIn,
    ReplicationJobOut,
    RestoreIn,
    ResumedOut,
    RuleIn,
    RuleOut,
    RulePatch,
    RulePreviewIn,
    RulePreviewOut,
    RuleRunOut,
    VerifyIn,
)
from sonara.services.storage import background, routing
from sonara.services.storage.jobs import (
    common,
    detail,
    integrity,
    migration,
    replication,
    restore,
    rules,
    tiering,
)

router = APIRouter(prefix="/storage", tags=["storage"])
tracks_router = APIRouter(tags=["storage"])
Manager = Annotated[User, Depends(require("storage.manage"))]
NO_DEMO = [Depends(no_demo("outbound"))]
PAGE = 50


# --- shaping ------------------------------------------------------------------------------------------------------


def _tiered(location: StorageLocation | None) -> dict[str, Any] | None:
    return routing.describe_rule_location(location)


def _rule_out(db: Session, rule: StorageRoutingRule) -> RuleOut:
    return RuleOut(id=rule.id, name=rule.name, enabled=rule.enabled, priority=rule.priority, action=rule.action,
                   content_type=rule.content_type, conditions=rule.conditions,
                   location=_tiered(db.get(StorageLocation, rule.location_id)), role=rule.role,
                   schedule=rule.schedule, options=rule.options or {}, last_run_at=rule.last_run_at,
                   created_at=rule.created_at)  # fmt: skip


def _job_fields(db: Session, job: StorageMigrationJob | StorageReplicationJob) -> dict[str, Any]:
    rule = db.get(StorageRoutingRule, job.rule_id) if job.rule_id else None
    creator = db.get(User, job.created_by_id) if job.created_by_id else None
    destination = (
        db.get(StorageLocation, job.destination_location_id) if job.destination_location_id else None
    )
    return {"id": job.id, "name": job.name, "state": job.state, "selection": job.selection or {},
            "destination": _tiered(destination), "verify": job.verify, "schedule_at": job.schedule_at,
            "trigger": job.trigger, "rule": {"id": rule.id, "name": rule.name} if rule else None,
            "items_total": job.items_total, "items_done": job.items_done, "items_failed": job.items_failed,
            "items_skipped": job.items_skipped, "bytes_total": job.bytes_total, "bytes_done": job.bytes_done,
            "estimate": job.estimate, "error": job.error,
            "created_by": {"id": creator.id, "display_name": creator.display_name} if creator else None,
            "started_at": job.started_at, "finished_at": job.finished_at, "created_at": job.created_at}  # fmt: skip


def _migration_out(db: Session, job: StorageMigrationJob) -> MigrationJobOut:
    count = migration.rollbackable(db, job) if job.state in ("completed", "completed_with_errors", "failed",
                                                              "cancelled", "paused") else 0  # fmt: skip
    return MigrationJobOut.model_validate({**_job_fields(db, job), "delete_source": job.delete_source,
                                           "rollbackable": count})  # fmt: skip


def _replication_out(db: Session, job: StorageReplicationJob) -> ReplicationJobOut:
    return ReplicationJobOut.model_validate({**_job_fields(db, job), "role": job.role})


def _items_out(db: Session, items: list[StorageJobItem]) -> list[JobItemOut]:
    found = db.execute(
        select(AudioFile.id, AudioFile.track_id).where(AudioFile.id.in_([i.asset_id for i in items]))
    )
    audio_tracks: dict[uuid.UUID, uuid.UUID | None] = {row[0]: row[1] for row in found}
    briefs = common.track_briefs(db, audio_tracks.values())
    locations = {loc.id: loc for loc in db.scalars(select(StorageLocation))}
    video_ids = [i.asset_id for i in items if i.asset_type == "video"]
    videos: dict[uuid.UUID, dict[str, Any]] = {
        file_id: {"id": file_id, "title": title or relative}
        for file_id, title, relative in db.execute(
            select(VideoFile.id, MusicVideo.title, VideoFile.relative_path)
            .outerjoin(MusicVideo, MusicVideo.id == VideoFile.video_id).where(VideoFile.id.in_(video_ids)))
    } if video_ids else {}  # fmt: skip
    out = []
    for item in items:
        track_id = audio_tracks.get(item.asset_id) if item.asset_type == "audio" else None
        out.append(JobItemOut.model_validate({
            "id": item.id, "asset_type": item.asset_type, "track": briefs.get(track_id) if track_id else None,
            "video": videos.get(item.asset_id) if item.asset_type == "video" else None,
            "source": common.location_brief(locations.get(item.source_location_id)) if item.source_location_id else None,
            "source_key": item.source_key,
            "dest": common.location_brief(locations.get(item.dest_location_id)) if item.dest_location_id else None,
            "dest_key": item.dest_key, "size_bytes": item.size_bytes, "state": item.state, "attempts": item.attempts,
            "error": item.error, "started_at": item.started_at, "finished_at": item.finished_at}))  # fmt: skip
    return out


def _schedule_at(db: Session, schedule_at: Any, defer: bool) -> Any:
    """When a new job starts: ``schedule_at``, or the start of the next billing period (``defer``)."""
    if defer:
        if schedule_at is not None:
            raise ValidationFailed({"defer_to_next_billing_period": ["send schedule_at or this, not both"]})
        return background.next_period_start(db)
    return schedule_at


def _location(db: Session, location_id: uuid.UUID) -> StorageLocation:
    location = db.get(StorageLocation, location_id)
    if location is None:
        raise ValidationFailed({"destination_location_id": ["no such storage location"]})
    return location


# --- rules --------------------------------------------------------------------------------------------------------


@router.get("/rules/fields", response_model=Items[FieldOut])
def rule_fields(db: DB, _: Manager) -> Items[FieldOut]:
    return Items(items=[FieldOut.model_validate(f) for f in routing.field_catalogue(db)])


@router.get("/rules", response_model=Items[RuleOut])
def list_rules(db: DB, _: Manager) -> Items[RuleOut]:
    return Items(items=[_rule_out(db, r) for r in rules.list_rules(db)])


@router.post("/rules", response_model=RuleOut, status_code=status.HTTP_201_CREATED, dependencies=NO_DEMO)
def create_rule(body: RuleIn, db: DB, user: Manager, ip: ClientIP) -> RuleOut:
    data = body.model_dump()
    data["options"] = body.options.model_dump(exclude_none=True)
    return _rule_out(db, rules.create_rule(db, data, actor=user, ip=ip))


@router.patch("/rules/{rule_id}", response_model=RuleOut, dependencies=NO_DEMO)
def update_rule(rule_id: uuid.UUID, body: RulePatch, db: DB, user: Manager, ip: ClientIP) -> RuleOut:
    changes = {k: getattr(body, k) for k in body.model_fields_set}
    if "options" in changes and body.options is not None:
        changes["options"] = body.options.model_dump(exclude_none=True)
    return _rule_out(db, rules.update_rule(db, rules.get_rule(db, rule_id), changes, actor=user, ip=ip))


@router.delete("/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=NO_DEMO)
def delete_rule(rule_id: uuid.UUID, db: DB, user: Manager, ip: ClientIP) -> Response:
    rules.delete_rule(db, rules.get_rule(db, rule_id), actor=user, ip=ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/rules/preview", response_model=RulePreviewOut)
def preview_rule(body: RulePreviewIn, db: DB, _: Manager) -> RulePreviewOut:
    if (body.rule is None) == (body.rule_id is None):
        raise ValidationFailed({"rule": ["send a rule or a rule_id"]})
    if body.rule_id is not None:
        rule = rules.get_rule(db, body.rule_id)
    else:
        assert body.rule is not None
        data = body.rule.model_dump()
        data["options"] = body.rule.options.model_dump(exclude_none=True)
        rule = rules.preview_rule(db, data)
    return RulePreviewOut.model_validate(tiering.preview(db, rule))


@router.post("/rules/{rule_id}/run", response_model=RuleRunOut, dependencies=NO_DEMO)
def run_rule(rule_id: uuid.UUID, db: DB, user: Manager) -> RuleRunOut:
    rule = rules.get_rule(db, rule_id)
    job = tiering.run_rule(db, rule, actor=user, manual=True)
    assert job is not None
    rule_kind = "migration" if isinstance(job, StorageMigrationJob) else "replication"
    return RuleRunOut(job_id=job.id, kind=rule_kind)


# --- jobs (shared) ------------------------------------------------------------------------------------------------


def _page(db: Session, model: Any, state: str | None, cursor: str | None) -> tuple[list[Any], str | None]:
    stmt = select(model).order_by(model.created_at.desc(), model.id.desc())
    if state:
        stmt = stmt.where(model.state == state)
    if cursor:
        created, job_id = decode_cursor(cursor, 2)
        from datetime import datetime

        stmt = stmt.where(
            tuple_(model.created_at, model.id)
            < (datetime.fromisoformat(str(created)), uuid.UUID(str(job_id)))
        )
    rows = list(db.scalars(stmt.limit(PAGE + 1)))
    nxt = (
        encode_cursor([rows[PAGE - 1].created_at.isoformat(), str(rows[PAGE - 1].id)])
        if len(rows) > PAGE
        else None
    )
    return rows[:PAGE], nxt


def _items_page(db: Session, kind: common.JobKind, job_id: uuid.UUID, state: str | None,
                cursor: str | None) -> Page[JobItemOut]:  # fmt: skip
    common.get_job(db, kind, job_id)
    stmt = select(StorageJobItem).where(kind.item_fk == job_id).order_by(StorageJobItem.id)
    if state:
        stmt = stmt.where(StorageJobItem.state == state)
    if cursor:
        (last,) = decode_cursor(cursor, 1)
        stmt = stmt.where(StorageJobItem.id > uuid.UUID(str(last)))
    rows = list(db.scalars(stmt.limit(PAGE + 1)))
    nxt = encode_cursor([str(rows[PAGE - 1].id)]) if len(rows) > PAGE else None
    return Page(items=_items_out(db, rows[:PAGE]), next_cursor=nxt)


# --- migrations ---------------------------------------------------------------------------------------------------


@router.get("/migrations", response_model=Page[MigrationJobOut])
def list_migrations(db: DB, _: Manager, state: JobState | None = None,
                    cursor: Annotated[str | None, Query(max_length=500)] = None) -> Page[MigrationJobOut]:  # fmt: skip
    rows, nxt = _page(db, StorageMigrationJob, state, cursor)
    return Page(items=[_migration_out(db, j) for j in rows], next_cursor=nxt)


@router.post("/migrations", response_model=MigrationJobOut, status_code=status.HTTP_201_CREATED,
             dependencies=NO_DEMO)  # fmt: skip
def create_migration(body: MigrationIn, db: DB, user: Manager, ip: ClientIP) -> MigrationJobOut:
    job = migration.create(db, selection=body.selection, destination=_location(db, body.destination_location_id),
                           actor=user, name=body.name, delete_source=body.delete_source, verify=body.verify,
                           schedule_at=_schedule_at(db, body.schedule_at, body.defer_to_next_billing_period),
                           ip=ip)  # fmt: skip
    return _migration_out(db, job)


@router.get("/migrations/{job_id}", response_model=MigrationJobOut)
def get_migration(job_id: uuid.UUID, db: DB, _: Manager) -> MigrationJobOut:
    return _migration_out(db, common.get_job(db, common.MIGRATION, job_id))  # type: ignore[arg-type]


@router.get("/migrations/{job_id}/items", response_model=Page[JobItemOut])
def migration_items(job_id: uuid.UUID, db: DB, _: Manager, state: ItemState | None = None,
                    cursor: Annotated[str | None, Query(max_length=200)] = None) -> Page[JobItemOut]:  # fmt: skip
    return _items_page(db, common.MIGRATION, job_id, state, cursor)


@router.post("/migrations/{job_id}/{action}", response_model=MigrationJobOut, dependencies=NO_DEMO)
def migration_action(job_id: uuid.UUID, action: str, db: DB, user: Manager, ip: ClientIP) -> MigrationJobOut:
    job = common.get_job(db, common.MIGRATION, job_id)
    assert isinstance(job, StorageMigrationJob)
    if action == "rollback":
        migration.rollback(db, job, actor=user, ip=ip)
    elif action in ("start", "pause", "resume", "cancel"):
        getattr(common, action)(db, job, actor=user, ip=ip)
    else:
        raise NotFound("Unknown action.")
    return _migration_out(db, job)


# --- replication --------------------------------------------------------------------------------------------------


@router.get("/replications", response_model=Page[ReplicationJobOut])
def list_replications(db: DB, _: Manager, state: JobState | None = None,
                      cursor: Annotated[str | None, Query(max_length=500)] = None) -> Page[ReplicationJobOut]:  # fmt: skip
    rows, nxt = _page(db, StorageReplicationJob, state, cursor)
    return Page(items=[_replication_out(db, j) for j in rows], next_cursor=nxt)


@router.post("/replications", response_model=ReplicationJobOut, status_code=status.HTTP_201_CREATED,
             dependencies=NO_DEMO)  # fmt: skip
def create_replication(body: ReplicationIn, db: DB, user: Manager, ip: ClientIP) -> ReplicationJobOut:
    job = replication.create(db, selection=body.selection, destination=_location(db, body.destination_location_id),
                             actor=user, role=body.role, name=body.name, verify=body.verify,
                             schedule_at=_schedule_at(db, body.schedule_at, body.defer_to_next_billing_period),
                             ip=ip)  # fmt: skip
    return _replication_out(db, job)


@router.get("/replications/{job_id}", response_model=ReplicationJobOut)
def get_replication(job_id: uuid.UUID, db: DB, _: Manager) -> ReplicationJobOut:
    return _replication_out(db, common.get_job(db, common.REPLICATION, job_id))  # type: ignore[arg-type]


@router.get("/replications/{job_id}/items", response_model=Page[JobItemOut])
def replication_items(job_id: uuid.UUID, db: DB, _: Manager, state: ItemState | None = None,
                      cursor: Annotated[str | None, Query(max_length=200)] = None) -> Page[JobItemOut]:  # fmt: skip
    return _items_page(db, common.REPLICATION, job_id, state, cursor)


@router.post("/replications/{job_id}/{action}", response_model=ReplicationJobOut, dependencies=NO_DEMO)
def replication_action(
    job_id: uuid.UUID, action: str, db: DB, user: Manager, ip: ClientIP
) -> ReplicationJobOut:
    job = common.get_job(db, common.REPLICATION, job_id)
    assert isinstance(job, StorageReplicationJob)
    if action not in ("start", "pause", "resume", "cancel"):
        raise NotFound("Unknown action.")
    getattr(common, action)(db, job, actor=user, ip=ip)
    return _replication_out(db, job)


# --- copies and restores ------------------------------------------------------------------------------------------


def _audio_of(db: Session, asset_id: uuid.UUID) -> AudioFile:
    audio = db.get(AudioFile, asset_id)
    if audio is None:
        raise NotFound("The copy's file is no longer in the library.")
    return audio


@router.patch("/copies/{copy_id}", dependencies=NO_DEMO)
def update_copy(copy_id: uuid.UUID, body: CopyPatch, db: DB, user: Manager, ip: ClientIP) -> Any:
    row = replication.get_copy(db, copy_id)
    replication.set_preferred(db, row, body.preferred_for_streaming, actor=user, ip=ip)
    return detail.track_storage(db, _audio_of(db, row.asset_id), actor=user)


@router.delete("/copies/{copy_id}", status_code=status.HTTP_204_NO_CONTENT, dependencies=NO_DEMO)
def delete_copy(copy_id: uuid.UUID, db: DB, user: Manager, ip: ClientIP,
                confirm: Annotated[bool, Query()] = False) -> Response:  # fmt: skip
    if not confirm:
        raise ValidationFailed({"confirm": ["add confirm=true: the copy's object is deleted"]})
    replication.delete_copy(db, replication.get_copy(db, copy_id), actor=user, ip=ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/copies/{copy_id}/restore", dependencies=NO_DEMO)
def restore_copy(copy_id: uuid.UUID, body: RestoreIn, db: DB, user: Manager, ip: ClientIP) -> Any:
    row = replication.get_copy(db, copy_id)
    restore.restore_copy(db, row, days=body.days, actor=user, ip=ip)
    return detail.track_storage(db, _audio_of(db, row.asset_id), actor=user)


@tracks_router.post("/tracks/{track_id}/storage/restore", dependencies=NO_DEMO)
def restore_track(track_id: uuid.UUID, body: RestoreIn, db: DB, user: Manager, ip: ClientIP) -> Any:
    track = db.get(Track, track_id)
    if track is None:
        raise NotFound("Track not found.")
    audio = restore.restore_track(db, track, days=body.days, actor=user, ip=ip)
    return detail.track_storage(db, audio, actor=user)


# --- integrity ----------------------------------------------------------------------------------------------------


@router.post("/integrity/verify", response_model=QueuedOut, dependencies=NO_DEMO)
def verify(body: VerifyIn, db: DB, user: Manager, ip: ClientIP) -> QueuedOut:
    location = None
    if body.location_id is not None:
        location = db.get(StorageLocation, body.location_id)
        if location is None:
            raise ValidationFailed({"location_id": ["no such storage location"]})
    queued = integrity.queue_verify(db, selection=body.selection, location=location, sample=body.sample, actor=user,
                                    ip=ip)  # fmt: skip
    return QueuedOut(queued=queued)


@router.get("/integrity", response_model=Page[IntegrityCheckOut])
def list_checks(db: DB, _: Manager, result: IntegrityResult | None = None, location_id: uuid.UUID | None = None,
                cursor: Annotated[str | None, Query(max_length=500)] = None) -> Page[IntegrityCheckOut]:  # fmt: skip
    model = StorageIntegrityCheck
    stmt = select(model).order_by(model.checked_at.desc(), model.id.desc())
    if result:
        stmt = stmt.where(model.result == result)
    if location_id:
        stmt = stmt.where(model.location_id == location_id)
    if cursor:
        from datetime import datetime

        checked, check_id = decode_cursor(cursor, 2)
        stmt = stmt.where(tuple_(model.checked_at, model.id) < (datetime.fromisoformat(str(checked)),
                                                                uuid.UUID(str(check_id))))  # fmt: skip
    rows = list(db.scalars(stmt.limit(PAGE + 1)))
    nxt = (
        encode_cursor([rows[PAGE - 1].checked_at.isoformat(), str(rows[PAGE - 1].id)])
        if len(rows) > PAGE
        else None
    )
    rows = rows[:PAGE]
    found = db.execute(
        select(AudioFile.id, AudioFile.track_id).where(AudioFile.id.in_([r.asset_id for r in rows]))
    )
    audio_tracks: dict[uuid.UUID, uuid.UUID | None] = {row[0]: row[1] for row in found}
    briefs = common.track_briefs(db, audio_tracks.values())
    locations = {loc.id: loc for loc in db.scalars(select(StorageLocation))}
    items = [IntegrityCheckOut.model_validate({
        "id": r.id, "asset_type": r.asset_type,
        "track": briefs.get(audio_tracks[r.asset_id]) if audio_tracks.get(r.asset_id) else None,  # type: ignore[arg-type]
        "location": common.location_brief(locations.get(r.location_id)) if r.location_id else None,
        "object_key": r.object_key, "method": r.method, "result": r.result, "detail": r.detail,
        "checked_at": r.checked_at}) for r in rows]  # fmt: skip
    return Page(items=items, next_cursor=nxt)


@router.get("/integrity/summary", response_model=IntegritySummaryOut)
def integrity_summary(db: DB, _: Manager) -> IntegritySummaryOut:
    return IntegritySummaryOut.model_validate(integrity.summary(db))


# --- background transfers (Phase 34) ------------------------------------------------------------------------------


@router.get("/background", response_model=BackgroundStatusOut)
def background_status(db: DB, _: Manager) -> BackgroundStatusOut:
    """The background transfer manager: settings (``/settings/storage_background``), what may run now, pauses."""
    return BackgroundStatusOut.model_validate(background.status(db))


@router.post("/background/pause", response_model=BackgroundStatusOut, dependencies=NO_DEMO)
def background_pause(body: BackgroundPauseIn, db: DB, user: Manager) -> BackgroundStatusOut:
    if body.until is not None and body.until_next_billing_period:
        raise ValidationFailed({"until": ["send until or until_next_billing_period, not both"]})
    if body.until is not None and body.until <= utcnow():
        raise ValidationFailed({"until": ["must be in the future"]})
    until = background.next_period_start(db) if body.until_next_billing_period else body.until
    background.pause(db, list(body.kinds or []) or None, until=until, reason=body.reason.strip(), actor=user)
    return BackgroundStatusOut.model_validate(background.status(db))


@router.post("/background/resume", response_model=ResumedOut, dependencies=NO_DEMO)
def background_resume(body: BackgroundResumeIn, db: DB, user: Manager) -> ResumedOut:
    return ResumedOut(resumed=background.resume(db, list(body.kinds or []) or None, actor=user))
