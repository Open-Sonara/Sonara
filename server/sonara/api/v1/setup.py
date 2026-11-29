from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

from sonara.api.deps import DB, ClientIP, require
from sonara.api.v1.auth import session_response
from sonara.api.v1.system import collect_services
from sonara.core.redis import get_redis
from sonara.models import User
from sonara.schemas.accounts import SessionResponse, SetupAdminIn
from sonara.schemas.system import IntegrationOut, LibraryRootOut, SetupStatusOut, SetupSummary
from sonara.services import auth as auth_service
from sonara.services import library_roots
from sonara.services import setup as setup_service
from sonara.services.integrations import list_integrations
from sonara.services.settings import all_public_groups

router = APIRouter(prefix="/setup", tags=["setup"])
SystemAdmin = Annotated[User, Depends(require("system.manage"))]


@router.get("/status", response_model=SetupStatusOut)
def get_status(db: DB) -> SetupStatusOut:
    s = setup_service.status(db)
    return SetupStatusOut(
        completed=s.completed,
        admin_exists=s.admin_exists,
        requires_setup_token=s.requires_setup_token,
        steps=s.steps,
    )


@router.post("/admin", response_model=SessionResponse, status_code=status.HTTP_201_CREATED)
def create_admin(
    body: SetupAdminIn, request: Request, response: Response, db: DB, ip: ClientIP
) -> SessionResponse:
    user = setup_service.create_first_admin(
        db,
        username=body.username,
        password=body.password,
        display_name=body.display_name,
        email=str(body.email) if body.email else None,
        setup_token=body.setup_token,
        ip_address=ip,
    )
    issued = auth_service.create_session(
        db, user, user_agent=request.headers.get("user-agent"), ip_address=ip
    )
    return session_response(request, response, user, issued, include_token=False, db=db)


def build_summary(db: DB) -> SetupSummary:
    return SetupSummary(
        library_roots=[LibraryRootOut.from_root(r) for r in library_roots.list_roots(db)],
        settings={name: group.model_dump(mode="json") for name, group in all_public_groups(db).items()},
        integrations=[IntegrationOut.from_info(i) for i in list_integrations(db)],
        services=collect_services(db, get_redis()),
    )


@router.get("/summary", response_model=SetupSummary)
def summary(db: DB, _: SystemAdmin) -> SetupSummary:
    return build_summary(db)


@router.post("/integrations/ack", status_code=status.HTTP_204_NO_CONTENT)
def acknowledge_integrations(db: DB, _: SystemAdmin) -> Response:
    setup_service.mark_step(db, "integrations")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/complete", response_model=SetupSummary)
def complete(db: DB, admin: SystemAdmin, ip: ClientIP) -> SetupSummary:
    setup_service.complete(db, actor=admin, ip_address=ip)
    return build_summary(db)
