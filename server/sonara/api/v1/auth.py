from __future__ import annotations

import uuid

from fastapi import APIRouter, Request, Response, status

from sonara.api.cookies import clear_session_cookies, set_session_cookies
from sonara.api.deps import DB, Auth, ClientIP, Limiter, OptionalAuth
from sonara.models import User
from sonara.schemas.accounts import (
    InviteValidation,
    LoginIn,
    MeResponse,
    PasswordChangeIn,
    PreferencesOut,
    RegisterIn,
    SessionInfo,
    SessionListItem,
    SessionResponse,
    UserOut,
)
from sonara.schemas.common import Items
from sonara.services import auth as auth_service
from sonara.services.auth import IssuedSession, find_valid_invite

router = APIRouter(prefix="/auth", tags=["auth"])


def session_response(
    request: Request, response: Response, user: User, issued: IssuedSession, *, include_token: bool
) -> SessionResponse:
    set_session_cookies(request, response, issued)
    return SessionResponse(
        user=UserOut.from_user(user),
        preferences=PreferencesOut.from_model(user.preferences),
        csrf_token=issued.session.csrf_token,
        session=SessionInfo(id=issued.session.id, expires_at=issued.session.expires_at),
        token=issued.token if include_token else None,
    )


@router.post("/login", response_model=SessionResponse)
def login(
    body: LoginIn, request: Request, response: Response, db: DB, limiter: Limiter, ip: ClientIP
) -> SessionResponse:
    user = auth_service.authenticate(db, limiter, login=body.username, password=body.password, ip_address=ip)
    issued = auth_service.create_session(
        db, user, user_agent=request.headers.get("user-agent"), ip_address=ip, persistent=body.remember
    )
    return session_response(request, response, user, issued, include_token=body.issue_token)


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, db: DB, ctx: OptionalAuth) -> Response:
    # Logout is allowed without CSRF: the worst a forged request can do is sign the user out.
    if ctx is not None:
        auth_service.revoke_session(db, ctx.session)
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    clear_session_cookies(request, response)
    return response


@router.post("/refresh", response_model=SessionResponse)
def refresh(request: Request, response: Response, db: DB, ctx: Auth, ip: ClientIP) -> SessionResponse:
    issued = auth_service.rotate_session(
        db, ctx.session, user_agent=request.headers.get("user-agent"), ip_address=ip
    )
    return session_response(request, response, ctx.user, issued, include_token=not ctx.via_cookie)


@router.get("/me", response_model=MeResponse)
def me(ctx: Auth) -> MeResponse:
    return MeResponse(
        user=UserOut.from_user(ctx.user),
        preferences=PreferencesOut.from_model(ctx.user.preferences),
        csrf_token=ctx.session.csrf_token,
        session=SessionInfo(id=ctx.session.id, expires_at=ctx.session.expires_at),
    )


@router.get("/sessions", response_model=Items[SessionListItem])
def list_sessions(db: DB, ctx: Auth) -> Items[SessionListItem]:
    sessions = auth_service.list_sessions(db, ctx.user.id)
    return Items(items=[SessionListItem.from_session(s, ctx.session.id) for s in sessions])


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_session(session_id: uuid.UUID, db: DB, ctx: Auth) -> Response:
    session = auth_service.get_own_session(db, ctx.user.id, session_id)
    auth_service.revoke_session(db, session)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT)
def change_password(body: PasswordChangeIn, db: DB, ctx: Auth, ip: ClientIP) -> Response:
    auth_service.change_password(
        db,
        ctx.user,
        current_password=body.current_password,
        new_password=body.new_password,
        keep_session_id=ctx.session.id,
        ip_address=ip,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/invites/{token}", response_model=InviteValidation)
def validate_invite(token: str, db: DB) -> InviteValidation:
    invite = find_valid_invite(db, token)
    if invite is None:
        return InviteValidation(valid=False)
    return InviteValidation(
        valid=True, role=invite.role.code, email=invite.email, expires_at=invite.expires_at
    )


@router.post("/register", response_model=SessionResponse, status_code=status.HTTP_201_CREATED)
def register(
    body: RegisterIn, request: Request, response: Response, db: DB, limiter: Limiter, ip: ClientIP
) -> SessionResponse:
    user = auth_service.register(
        db,
        limiter,
        username=body.username,
        password=body.password,
        display_name=body.display_name,
        email=str(body.email) if body.email else None,
        invite_token=body.invite_token,
        ip_address=ip,
    )
    issued = auth_service.create_session(
        db, user, user_agent=request.headers.get("user-agent"), ip_address=ip
    )
    return session_response(request, response, user, issued, include_token=body.issue_token)
