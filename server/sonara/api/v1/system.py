from __future__ import annotations

import uuid
from typing import Annotated, Any

import redis
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import FileResponse, JSONResponse, StreamingResponse
from sqlalchemy.orm import Session

from sonara import __version__
from sonara.api.deps import DB, ClientIP, CurrentUser, require
from sonara.core.config import get_settings
from sonara.core.pagination import DEFAULT_LIMIT, MAX_LIMIT
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.db.migrations import migrations_current
from sonara.models import User
from sonara.schemas.common import Items, Page
from sonara.schemas.system import (
    AdminOverview,
    AuditLogOut,
    BackupOut,
    HealthOut,
    IntegrationOut,
    MaintenanceInfo,
    ReadinessOut,
    ServiceHealthOut,
    StorageOut,
    SystemInfo,
    SystemStatus,
    UpdateStatusOut,
)
from sonara.services import audit, health
from sonara.services import auth as auth_service
from sonara.services import setup as setup_service
from sonara.services.integrations import list_integrations

router = APIRouter(tags=["system"])


def collect_services(db: Session, client: redis.Redis) -> dict[str, ServiceHealthOut]:
    return {
        "database": ServiceHealthOut.from_health(health.check_database(db)),
        "redis": ServiceHealthOut.from_health(health.check_redis(client)),
        "worker": ServiceHealthOut.from_health(health.check_workers(client)),
        "scheduler": ServiceHealthOut.from_health(health.check_scheduler(client)),
    }


@router.get("/health", response_model=HealthOut)
def liveness() -> HealthOut:
    return HealthOut(status="ok")


@router.get("/health/ready", response_model=ReadinessOut, responses={503: {"model": ReadinessOut}})
def readiness(db: DB) -> JSONResponse:
    checks = {
        "database": health.check_database(db).status,
        "redis": health.check_redis(get_redis()).status,
    }
    checks["migrations"] = "ok" if checks["database"] == "ok" and migrations_current(db) else "pending"
    ok = all(v == "ok" for v in checks.values())
    body = ReadinessOut(status="ok" if ok else "unavailable", checks=checks)
    return JSONResponse(body.model_dump(), status_code=200 if ok else 503)


@router.get("/system/info", response_model=SystemInfo)
def system_info(db: DB) -> SystemInfo:
    from sonara.services import maintenance

    state = maintenance.settings(db)
    return SystemInfo(
        name="Sonara",
        version=__version__,
        api_version="v1",
        setup_completed=setup_service.is_completed(db),
        registration_open=auth_service.registration_open(db),
        demo_mode=get_settings().demo_mode,
        server_time=utcnow(),
        maintenance=MaintenanceInfo(enabled=state.maintenance_mode, message=state.message),
    )


@router.get("/system/status", response_model=SystemStatus)
def system_status(
    request: Request, db: DB, _: Annotated[User, Depends(require("system.view"))]
) -> SystemStatus:
    return SystemStatus(
        version=__version__,
        started_at=request.app.state.started_at,
        services=collect_services(db, get_redis()),
        storage=[StorageOut.from_usage(u) for u in health.storage_usage()],
    )


@router.get("/integrations", response_model=Items[IntegrationOut])
def integrations(db: DB, _: CurrentUser) -> Items[IntegrationOut]:
    return Items(items=[IntegrationOut.from_info(i) for i in list_integrations(db)])


@router.get("/admin/audit-logs", response_model=Page[AuditLogOut])
def audit_logs(
    db: DB,
    _: Annotated[User, Depends(require("audit.view"))],
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
    action: Annotated[str | None, Query(max_length=64)] = None,
) -> Page[AuditLogOut]:
    rows, next_cursor = audit.list_entries(db, limit=limit, cursor=cursor, action=action)
    return Page(items=[AuditLogOut.from_entry(r) for r in rows], next_cursor=next_cursor)


@router.get("/admin/overview", response_model=AdminOverview)
def admin_overview(db: DB, _: Annotated[User, Depends(require("system.view"))]) -> AdminOverview:
    """Dashboard figures: library size, people, who is listening right now, and background work.
    Health and disk space are in ``/system/status``."""
    from sonara.services import admin_overview as overview_service

    return AdminOverview.model_validate(overview_service.overview(db))


@router.get("/admin/config/export")
def export_configuration(db: DB, _: Annotated[User, Depends(require("system.manage"))]) -> Response:
    """Every settings group and the non-secret deployment settings as a JSON download. Secrets are never
    included, only whether they are set."""
    import json

    from sonara.services import admin_overview as overview_service

    body = json.dumps(overview_service.export_configuration(db), indent=2, ensure_ascii=False)
    stamp = utcnow().strftime("%Y%m%d")
    return Response(body, media_type="application/json; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="sonara-configuration-{stamp}.json"'})  # fmt: skip


# --- updates and backups ------------------------------------------------------------------------------------

Manager = Annotated[User, Depends(require("system.manage"))]


@router.get("/admin/update", response_model=UpdateStatusOut)
def update_status(db: DB, _: Manager) -> UpdateStatusOut:
    """The result of the last update check (only made when ``maintenance.check_for_updates`` is on)."""
    from sonara.services import maintenance

    s = maintenance.update_status(db)
    enabled = maintenance.settings(db).check_for_updates
    return UpdateStatusOut(current=s.current, latest=s.latest, url=s.url, available=s.available,
                           checked_at=s.checked_at, error=s.error, enabled=enabled)  # fmt: skip


@router.post("/admin/update/check", response_model=UpdateStatusOut)
def check_update_now(db: DB, admin: Manager) -> UpdateStatusOut:
    from sonara.core.errors import Conflict
    from sonara.services import maintenance

    if not maintenance.settings(db).check_for_updates:
        raise Conflict("Turn on update checks in the maintenance settings first.")
    s = maintenance.check_updates(db)
    return UpdateStatusOut(current=s.current, latest=s.latest, url=s.url, available=s.available,
                           checked_at=s.checked_at, error=s.error, enabled=True)  # fmt: skip


def _backup_out(record: Any) -> BackupOut:
    from sonara.services import backup

    try:
        present = backup.has_file(record)
    except Exception:
        present = False
    location = None
    if record.storage_location_id is not None:
        from sqlalchemy.orm import object_session

        from sonara.models import StorageLocation

        session = object_session(record)
        found = session.get(StorageLocation, record.storage_location_id) if session is not None else None
        location = {"id": record.storage_location_id, "name": found.name if found else ""}
    return BackupOut(id=record.id, kind=record.kind, status=record.status, filename=record.filename,
                     size_bytes=record.size_bytes, details=record.details, error=record.error,
                     created_at=record.created_at, started_at=record.started_at, finished_at=record.finished_at,
                     file_present=present, storage_location=location)  # fmt: skip


@router.get("/admin/backups", response_model=Items[BackupOut])
def list_backups(db: DB, _: Manager) -> Items[BackupOut]:
    from sqlalchemy import select

    from sonara.models import BackupRecord

    rows = db.scalars(select(BackupRecord).order_by(BackupRecord.created_at.desc()).limit(200))
    return Items(items=[_backup_out(r) for r in rows])


@router.post("/admin/backups", response_model=BackupOut, status_code=202)
def create_backup(db: DB, admin: Manager, ip: ClientIP) -> BackupOut:
    """Start a backup now (in the background)."""
    from sonara.services import backup
    from sonara.worker import dispatch

    record = backup.queue(db, kind="manual", actor_id=admin.id)
    audit.record(db, "backup.create", actor=admin, target_type="backup", target_id=record.id, ip_address=ip)
    dispatch.enqueue_after_commit(db, "maintenance.backup", queue="default", record_id=str(record.id))
    return _backup_out(record)


@router.get("/admin/backups/{backup_id}/download", response_model=None)
def download_backup(
    backup_id: uuid.UUID, db: DB, admin: Manager, ip: ClientIP
) -> FileResponse | StreamingResponse:
    """The backup file (from its storage location when it's only there). It can contain the secret key that decrypts
    stored credentials: keep it safe."""
    from sonara.core.errors import NotFound
    from sonara.services import backup

    record = backup.get(db, backup_id)
    try:
        path = backup.file_for(record)
    except NotFound:
        if not backup.is_remote(record):
            raise
        chunks, size, close = backup.open_remote(db, record)
        audit.record(db, "backup.download", actor=admin, target_type="backup", target_id=record.id, ip_address=ip,
                     details={"from_storage": True})  # fmt: skip
        headers = {"Cache-Control": "no-store",
                   "Content-Disposition": f'attachment; filename="{record.filename}"'}  # fmt: skip
        if size is not None:
            headers["Content-Length"] = str(size)

        def body() -> Any:
            try:
                yield from chunks
            finally:
                close()

        return StreamingResponse(body(), media_type="application/gzip", headers=headers)
    audit.record(db, "backup.download", actor=admin, target_type="backup", target_id=record.id, ip_address=ip)
    return FileResponse(path, media_type="application/gzip", filename=path.name,
                        headers={"Cache-Control": "no-store"})  # fmt: skip


@router.delete("/admin/backups/{backup_id}", status_code=204)
def delete_backup(backup_id: uuid.UUID, db: DB, admin: Manager, ip: ClientIP) -> Response:
    from sonara.services import backup

    record = backup.get(db, backup_id)
    if record.status in ("queued", "running"):
        from sonara.core.errors import Conflict

        raise Conflict("This backup is still running.")
    backup.remove(db, record, actor=admin)
    audit.record(db, "backup.delete", actor=admin, target_type="backup", target_id=backup_id, ip_address=ip)
    return Response(status_code=204)
