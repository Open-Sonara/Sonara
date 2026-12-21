from __future__ import annotations

import logging
import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import Field
from sqlalchemy.orm import Session

from sonara.api.cookies import clear_session_cookies, cookie_secure, set_session_cookies
from sonara.api.deps import DB, Auth, ClientIP, Limiter, OptionalAuth, no_demo
from sonara.core.config import get_settings
from sonara.core.errors import NotFound, RateLimited, ServiceUnavailable, TwoFactorRequired
from sonara.core.qr import qr_svg
from sonara.core.ratelimit import Limit
from sonara.core.timeutil import utcnow
from sonara.models import User
from sonara.schemas.accounts import (
    InviteClaimOut,
    InviteValidation,
    LoginIn,
    MeResponse,
    PasswordChangeIn,
    PreferencesOut,
    RegisterIn,
    ServerFeatures,
    SessionInfo,
    SessionListItem,
    SessionResponse,
    UserOut,
)
from sonara.schemas.common import Items, Schema, UTCDateTime
from sonara.services import audit, demo, notifications, oidc, play_reports, two_factor
from sonara.services import auth as auth_service
from sonara.services.auth import IssuedSession

router = APIRouter(prefix="/auth", tags=["auth"])
logger = logging.getLogger(__name__)


def server_features(db: Session, user: User) -> ServerFeatures:
    """The server-wide switches the client needs, for ``GET /auth/me`` and every session response."""
    from sonara.services.settings import AudioSettings, NotificationSettings, get_group
    from sonara.services.visualizer import preferences as visualizer_preferences

    return ServerFeatures(
        offline_downloads=get_group(db, "audio", AudioSettings).offline_downloads and not demo.is_guest(user),
        webhooks=get_group(db, "notifications", NotificationSettings).webhooks_enabled,
        single_sign_on=oidc.configured(oidc.config(db)),
        playback_events=play_reports.SCHEMA_VERSION,
        visualizer=visualizer_preferences.available(db, user),
        demo=demo.info_for(user),
    )


def session_response(
    request: Request, response: Response, user: User, issued: IssuedSession, *, include_token: bool,
    db: Session | None = None,
) -> SessionResponse:  # fmt: skip
    set_session_cookies(request, response, issued)
    return SessionResponse(
        user=UserOut.from_user(user),
        preferences=PreferencesOut.from_model(user.preferences),
        csrf_token=issued.session.csrf_token,
        session=SessionInfo(id=issued.session.id, expires_at=issued.session.expires_at),
        token=issued.token if include_token else None,
        features=server_features(db, user) if db is not None else None,
    )


@router.post("/login", response_model=SessionResponse, responses={401: {"description": "Wrong password, or "
             "`two_factor_required` with `details.challenge` when a second step is needed"}})  # fmt: skip
def login(
    body: LoginIn, request: Request, response: Response, db: DB, limiter: Limiter, ip: ClientIP
) -> SessionResponse:
    user = auth_service.authenticate(db, limiter, login=body.username, password=body.password, ip_address=ip)
    if two_factor.enabled(db, user):
        challenge = two_factor.issue_challenge(user, remember=body.remember, issue_token=body.issue_token)
        raise TwoFactorRequired("Enter the code from your authenticator app.",
                                details={"challenge": challenge, "methods": ["totp", "recovery"],
                                         "expires_in": two_factor.CHALLENGE_TTL_S})  # fmt: skip
    issued = auth_service.create_session(
        db, user, user_agent=request.headers.get("user-agent"), ip_address=ip, persistent=body.remember
    )
    auth_service.note_sign_in(db, user, issued.session)
    return session_response(request, response, user, issued, include_token=body.issue_token, db=db)


class SecondStepIn(Schema):
    challenge: str = Field(min_length=10, max_length=200)
    code: str = Field(min_length=6, max_length=32)


@router.post("/login/2fa", response_model=SessionResponse)
def login_second_step(
    body: SecondStepIn, request: Request, response: Response, db: DB, limiter: Limiter, ip: ClientIP
) -> SessionResponse:
    """Finish a sign-in with a code from the authenticator app or a recovery code."""
    user, challenge, method = two_factor.complete_challenge(
        db, limiter, body.challenge, body.code, ip_address=ip
    )
    user.last_login_at = utcnow()
    audit.record(db, "auth.login", actor=user, target_type="user", target_id=user.id, ip_address=ip,
                 details={"second_factor": method})  # fmt: skip
    issued = auth_service.create_session(
        db, user, user_agent=request.headers.get("user-agent"), ip_address=ip, persistent=challenge.remember
    )
    auth_service.note_sign_in(db, user, issued.session)
    if method == "recovery":
        left = len(two_factor.get(db, user).recovery_codes)  # type: ignore[union-attr]
        notifications.notify(db, user.id, "account", "A recovery code was used to sign in",
                             f"{left} recovery codes left. Create new ones in Settings \u2192 Account if you're running low.")  # fmt: skip
    return session_response(request, response, user, issued, include_token=challenge.issue_token, db=db)


# --- two-factor sign-in -------------------------------------------------------------------------------------


class TwoFactorStatus(Schema):
    enabled: bool
    enabled_at: UTCDateTime | None
    recovery_codes_left: int
    available: bool  # false for accounts without a password (single sign-on only)


class PasswordIn(Schema):
    password: str = Field(min_length=1, max_length=1024)


class TwoFactorSetupOut(Schema):
    secret: str
    otpauth_url: str
    qr_svg: str


class CodeIn(Schema):
    code: str = Field(min_length=6, max_length=32)


class DisableIn(Schema):
    password: str = Field(min_length=1, max_length=1024)
    code: str = Field(min_length=6, max_length=32)


class RecoveryCodesOut(Schema):
    recovery_codes: list[str]


@router.get("/2fa", response_model=TwoFactorStatus)
def two_factor_status(db: DB, ctx: Auth) -> TwoFactorStatus:
    row = two_factor.get(db, ctx.user)
    on = two_factor.enabled(db, ctx.user)
    return TwoFactorStatus(enabled=on, enabled_at=row.enabled_at if row and on else None,
                           recovery_codes_left=len(row.recovery_codes) if row and on else 0,
                           available=ctx.user.password_set)  # fmt: skip


@router.post("/2fa/setup", response_model=TwoFactorSetupOut, dependencies=[Depends(no_demo("account"))])
def two_factor_setup(body: PasswordIn, db: DB, ctx: Auth) -> TwoFactorSetupOut:
    """Start setting up an authenticator app: scan the QR code (or type the secret), then confirm a code."""
    setup = two_factor.start_setup(db, ctx.user, body.password)
    return TwoFactorSetupOut(secret=setup.secret, otpauth_url=setup.uri, qr_svg=qr_svg(setup.uri))


@router.post("/2fa/enable", response_model=RecoveryCodesOut, dependencies=[Depends(no_demo("account"))])
def two_factor_enable(body: CodeIn, db: DB, ctx: Auth, ip: ClientIP) -> RecoveryCodesOut:
    """Turn two-factor sign-in on. Other sessions are signed out. The recovery codes are shown only now."""
    codes = two_factor.confirm_setup(
        db, ctx.user, body.code, keep_session_id=ctx.require_session().id, ip_address=ip
    )
    return RecoveryCodesOut(recovery_codes=codes)


@router.post(
    "/2fa/disable", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(no_demo("account"))]
)
def two_factor_disable(body: DisableIn, db: DB, ctx: Auth, ip: ClientIP) -> Response:
    two_factor.disable(db, ctx.user, password=body.password, code=body.code, ip_address=ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post(
    "/2fa/recovery-codes", response_model=RecoveryCodesOut, dependencies=[Depends(no_demo("account"))]
)
def two_factor_recovery_codes(body: PasswordIn, db: DB, ctx: Auth) -> RecoveryCodesOut:
    """Replace the recovery codes; the old ones stop working."""
    return RecoveryCodesOut(recovery_codes=two_factor.new_recovery_codes(db, ctx.user, body.password))


# --- single sign-on (OpenID Connect) ------------------------------------------------------------------------

OIDC_COOKIE = "sonara_oidc"
OIDC_COOKIE_PATH = "/api/v1/auth/oidc"


class OidcInfo(Schema):
    enabled: bool
    provider_name: str | None


class OidcLinkOut(Schema):
    url: str


class IdentityOut(Schema):
    id: uuid.UUID
    issuer: str
    email: str | None
    created_at: UTCDateTime
    last_login_at: UTCDateTime | None


def _binding_cookie(request: Request, response: Response, binding: str) -> None:
    response.set_cookie(OIDC_COOKIE, binding, max_age=oidc.STATE_TTL_S, path=OIDC_COOKIE_PATH, httponly=True,
                        samesite="lax", secure=cookie_secure(request))  # fmt: skip


@router.get("/oidc", response_model=OidcInfo)
def oidc_info(db: DB) -> OidcInfo:
    """Whether the sign-in page should offer single sign-on, and the button's provider name."""
    cfg = oidc.config(db)
    on = oidc.configured(cfg)
    return OidcInfo(enabled=on, provider_name=cfg.provider_name if on else None)


@router.get("/oidc/start", include_in_schema=True)
def oidc_start(
    request: Request, db: DB, next: Annotated[str | None, Query(max_length=500)] = None
) -> Response:
    """Go to the identity provider to sign in. Comes back to ``/auth/oidc/callback``."""
    try:
        started = oidc.start(db, base_url=str(request.base_url), next_path=next)
    except oidc.OidcError as exc:
        logger.warning("single sign-on could not start", extra={"code": exc.code, "detail": exc.detail})
        return RedirectResponse(f"/login?error={exc.code}", status_code=303)
    response = RedirectResponse(started.url, status_code=303)
    _binding_cookie(request, response, started.binding)
    return response


@router.post("/oidc/link", response_model=OidcLinkOut, dependencies=[Depends(no_demo("account"))])
def oidc_link(request: Request, response: Response, db: DB, ctx: Auth) -> OidcLinkOut:
    """Link your identity-provider account to this Sonara account: open the returned URL in this browser."""
    try:
        started = oidc.start(db, base_url=str(request.base_url), link_user_id=ctx.user.id)
    except oidc.OidcError as exc:
        raise ServiceUnavailable(
            "Single sign-on isn't available right now.", details={"reason": exc.code}
        ) from exc
    _binding_cookie(request, response, started.binding)
    return OidcLinkOut(url=started.url)


@router.get("/oidc/callback", include_in_schema=False)
def oidc_callback(request: Request, db: DB, ip: ClientIP, ctx: OptionalAuth) -> Response:
    params = {
        k: v for k, v in request.query_params.items() if k in ("code", "state", "error", "error_description")
    }
    try:
        outcome = oidc.callback(db, params=params, binding=request.cookies.get(OIDC_COOKIE), ip_address=ip,
                                current_user=ctx.user if ctx else None)  # fmt: skip
    except oidc.OidcError as exc:
        logger.info("single sign-on failed", extra={"code": exc.code, "detail": exc.detail})
        response: Response = RedirectResponse(f"/login?error={exc.code}", status_code=303)
        response.delete_cookie(OIDC_COOKIE, path=OIDC_COOKIE_PATH)
        return response
    response = RedirectResponse(outcome.next_path, status_code=303)
    response.delete_cookie(OIDC_COOKIE, path=OIDC_COOKIE_PATH)
    if not outcome.linked:
        issued = auth_service.create_session(db, outcome.user, user_agent=request.headers.get("user-agent"),
                                             ip_address=ip)  # fmt: skip
        auth_service.note_sign_in(db, outcome.user, issued.session, method="single sign-on")
        set_session_cookies(request, response, issued)
    return response


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
def logout(request: Request, db: DB, ctx: OptionalAuth) -> Response:
    # Logout is allowed without CSRF: the worst a forged request can do is sign the user out.
    if ctx is not None:
        auth_service.revoke_session(db, ctx.require_session())
        if demo.is_guest(ctx.user):
            demo.remove(db, ctx.user)  # a guest that signs out is gone, with everything it made
    response = Response(status_code=status.HTTP_204_NO_CONTENT)
    clear_session_cookies(request, response)
    return response


@router.post("/refresh", response_model=SessionResponse)
def refresh(request: Request, response: Response, db: DB, ctx: Auth, ip: ClientIP) -> SessionResponse:
    issued = auth_service.rotate_session(
        db, ctx.require_session(), user_agent=request.headers.get("user-agent"), ip_address=ip
    )
    return session_response(request, response, ctx.user, issued, include_token=not ctx.via_cookie, db=db)


@router.get("/me", response_model=MeResponse)
def me(ctx: Auth, db: DB) -> MeResponse:
    return MeResponse(
        user=UserOut.from_user(ctx.user),
        preferences=PreferencesOut.from_model(ctx.user.preferences),
        csrf_token=ctx.require_session().csrf_token,
        session=SessionInfo(id=ctx.require_session().id, expires_at=ctx.require_session().expires_at),
        features=server_features(db, ctx.user),
    )


@router.get("/sessions", response_model=Items[SessionListItem])
def list_sessions(db: DB, ctx: Auth) -> Items[SessionListItem]:
    sessions = auth_service.list_sessions(db, ctx.user.id)
    return Items(items=[SessionListItem.from_session(s, ctx.require_session().id) for s in sessions])


@router.delete("/sessions/{session_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_session(session_id: uuid.UUID, db: DB, ctx: Auth) -> Response:
    session = auth_service.get_own_session(db, ctx.user.id, session_id)
    auth_service.revoke_session(db, session)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/password", status_code=status.HTTP_204_NO_CONTENT, dependencies=[Depends(no_demo("account"))])
def change_password(body: PasswordChangeIn, db: DB, ctx: Auth, ip: ClientIP) -> Response:
    auth_service.change_password(
        db,
        ctx.user,
        current_password=body.current_password,
        new_password=body.new_password,
        keep_session_id=ctx.require_session().id,
        ip_address=ip,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


class DemoInfo(Schema):
    enabled: bool
    guest_hours: int | None
    restricted: dict[str, str]


@router.get("/demo", response_model=DemoInfo)
def demo_info() -> DemoInfo:
    """Whether this server is a public demo (``SONARA_DEMO_MODE``) and what guests can't do."""
    return DemoInfo(**demo.public_info())


@router.post("/demo", response_model=SessionResponse, status_code=status.HTTP_201_CREATED,
             responses={404: {"description": "Demo mode is off"}, 503: {"description": "The demo is full"}})  # fmt: skip
def start_demo(
    request: Request, response: Response, db: DB, limiter: Limiter, ip: ClientIP
) -> SessionResponse:
    """Sign in as a new temporary guest. The guest and everything it creates are deleted after
    ``SONARA_DEMO_GUEST_HOURS``; the session ends then too."""
    if not demo.enabled():
        raise NotFound("This server isn't a demo.")
    if ip:
        try:
            limiter.consume(Limit(f"demo:ip:{ip}", get_settings().demo_guests_per_ip, 3600))
        except RateLimited as exc:
            wait = int((exc.details or {}).get("retry_after_s") or 3600)
            raise RateLimited(
                wait,
                message=f"Too many new demo visits from your address. Try again in about "
                f"{max(1, round(wait / 60))} minutes.",
            ) from exc
    guest = demo.create_guest(db)
    issued = auth_service.create_session(db, guest.user, user_agent=request.headers.get("user-agent"),
                                         ip_address=ip, persistent=True)  # fmt: skip
    issued.session.expires_at = guest.expires_at
    guest.user.last_login_at = utcnow()
    db.flush()
    audit.record(db, "auth.demo_guest", actor=guest.user, target_type="user", target_id=guest.user.id,
                 ip_address=ip, details={"expires_at": guest.expires_at.isoformat()})  # fmt: skip
    return session_response(request, response, guest.user, issued, include_token=False, db=db)


@router.get("/invites/{token}", response_model=InviteValidation)
def validate_invite(token: str, db: DB) -> InviteValidation:
    checked = auth_service.check_invite(db, token)
    claim = checked.claim
    return InviteValidation(
        valid=checked.valid,
        role=checked.role,
        email=checked.email,
        expires_at=checked.expires_at,
        claim=InviteClaimOut(
            username=claim.username, display_name=claim.display_name, imported=claim.imported
        )
        if claim is not None
        else None,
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
    return session_response(request, response, user, issued, include_token=body.issue_token, db=db)
