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


def _backup_out(row: Any) -> BackupOut:
    return BackupOut(id=row.id, kind=row.kind, status=row.status, filename=row.filename, size_bytes=row.size_bytes,
                     details=row.details, error=row.error, created_at=row.created_at, started_at=row.started_at,
                     finished_at=row.finished_at, file_present=row.file_present,
                     storage_location=row.storage_location)  # fmt: skip


@router.get("/admin/backups", response_model=Page[BackupOut])
def list_backups(
    db: DB,
    _: Manager,
    limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = DEFAULT_LIMIT,
    cursor: Annotated[str | None, Query(max_length=500)] = None,
) -> Page[BackupOut]:
    """Kept from 1.11 (Phase 40): the Sonara Vault recovery points that hold the database, newest first (backups
    still starting come first on the first page), and the backups of earlier versions."""
    from datetime import datetime

    from sonara.core.errors import BadRequest
    from sonara.core.pagination import decode_cursor, encode_cursor
    from sonara.services.vault import engine_legacy

    after = None
    if cursor:
        created, row_id = decode_cursor(cursor, 2)
        try:
            after = (datetime.fromisoformat(str(created)), uuid.UUID(str(row_id)))
        except ValueError as exc:
            raise BadRequest("Invalid cursor.") from exc
    rows, more = engine_legacy.list_backups(db, limit=limit, after=after)
    following = None
    if more and rows:
        following = encode_cursor([rows[-1].created_at.isoformat(), str(rows[-1].id)])
    return Page(items=[_backup_out(r) for r in rows], next_cursor=following)


@router.post("/admin/backups", response_model=BackupOut, status_code=202)
def create_backup(db: DB, admin: Manager, ip: ClientIP) -> BackupOut:
    """Back up now (in the background): runs Essential Protection, or a one-off backup of the database and the
    configuration to this server's folder when it's gone or turned off. A run already going is answered instead."""
    from sonara.services.vault import engine_legacy

    job, _ = engine_legacy.start_backup(db, actor_id=admin.id, origin="manual")
    audit.record(db, "backup.create", actor=admin, target_type="backup", target_id=job.id, ip_address=ip)
    return _backup_out(engine_legacy.legacy_job(db, job))


@router.get("/admin/backups/{backup_id}/download", response_model=None)
def download_backup(
    backup_id: uuid.UUID, db: DB, admin: Manager, ip: ClientIP
) -> FileResponse | StreamingResponse:
    """A backup of an earlier version, or the database archive of an unencrypted recovery point (409 ``encrypted``
    when every copy is encrypted: restore it in Sonara Vault). It can contain the secret key that decrypts stored
    credentials: keep it safe."""
    from sonara.services.vault import engine_legacy

    found = engine_legacy.download(db, backup_id)
    if found.path is None:
        audit.record(db, "backup.download", actor=admin, target_type="backup", target_id=backup_id, ip_address=ip,
                     details={"from_storage": True})  # fmt: skip
        headers = {"Cache-Control": "no-store",
                   "Content-Disposition": f'attachment; filename="{found.filename}"'}  # fmt: skip
        if found.size is not None:
            headers["Content-Length"] = str(found.size)
        chunks, close = found.chunks, found.close

        def body() -> Any:
            try:
                yield from chunks
            finally:
                close()

        return StreamingResponse(body(), media_type="application/gzip", headers=headers)
    audit.record(db, "backup.download", actor=admin, target_type="backup", target_id=backup_id, ip_address=ip)
    from starlette.background import BackgroundTask

    return FileResponse(found.path, media_type="application/gzip", filename=found.filename,
                        headers={"Cache-Control": "no-store"},
                        background=BackgroundTask(found.cleanup) if found.cleanup else None)  # fmt: skip


@router.delete("/admin/backups/{backup_id}", status_code=204)
def delete_backup(backup_id: uuid.UUID, db: DB, admin: Manager, ip: ClientIP) -> Response:
    """Deletes a backup of an earlier version. Recovery points answer 409 ``vault_point``: their policy's retention
    or Sonara Vault removes them."""
    from sonara.services.vault import engine_legacy

    engine_legacy.delete(db, backup_id, actor=admin)
    audit.record(db, "backup.delete", actor=admin, target_type="backup", target_id=backup_id, ip_address=ip)
    return Response(status_code=204)
