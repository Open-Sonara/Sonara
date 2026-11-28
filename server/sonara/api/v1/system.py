from __future__ import annotations

from typing import Annotated

import redis
from fastapi import APIRouter, Depends, Query, Request, Response
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from sonara import __version__
from sonara.api.deps import DB, CurrentUser, require
from sonara.core.pagination import DEFAULT_LIMIT, MAX_LIMIT
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.db.migrations import migrations_current
from sonara.models import User
from sonara.schemas.common import Items, Page
from sonara.schemas.system import (
    AdminOverview,
    AuditLogOut,
    HealthOut,
    IntegrationOut,
    ReadinessOut,
    ServiceHealthOut,
    StorageOut,
    SystemInfo,
    SystemStatus,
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
    return SystemInfo(
        name="Sonara",
        version=__version__,
        api_version="v1",
        setup_completed=setup_service.is_completed(db),
        registration_open=auth_service.registration_open(db),
        server_time=utcnow(),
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
