"""FastAPI dependencies: database session, authentication, CSRF and permission checks."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Request
from sqlalchemy.orm import Session
from starlette.requests import HTTPConnection

from sonara.core.errors import CsrfFailed, Forbidden, MaintenanceMode, Unauthenticated
from sonara.core.net import client_ip
from sonara.core.ratelimit import RateLimiter
from sonara.core.redis import get_redis
from sonara.core.security import constant_time_equals
from sonara.db.session import get_sessionmaker
from sonara.models import ApiKey, AuthSession, User
from sonara.services import auth as auth_service
from sonara.services import demo, maintenance, restrictions

SESSION_COOKIE = "sonara_session"
CSRF_COOKIE = "sonara_csrf"
CSRF_HEADER = "x-csrf-token"
_SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


def get_db() -> Iterator[Session]:
    """Request-scoped unit of work: commit after the endpoint succeeds, roll back on error."""
    session = get_sessionmaker()()
    try:
        yield session
        session.commit()
    except BaseException:
        session.rollback()
        raise
    finally:
        session.close()


# scope="function": commit/rollback runs before the response is sent, so a failed commit can never be
# reported to the client as success.
DB = Annotated[Session, Depends(get_db, scope="function")]


def get_rate_limiter() -> RateLimiter:
    return RateLimiter(get_redis())


Limiter = Annotated[RateLimiter, Depends(get_rate_limiter)]


def get_client_ip(request: Request) -> str | None:
    return client_ip(request)


ClientIP = Annotated[str | None, Depends(get_client_ip)]


@dataclass(slots=True)
class AuthContext:
    user: User
    session: AuthSession | None  # None when authenticated with an API key
    via_cookie: bool
    api_key: ApiKey | None = None

    def require_session(self) -> AuthSession:
        if self.session is None:
            raise Forbidden("API keys can't be used for this. Sign in instead.", details={"api_key": True})
        return self.session


def extract_token(request: HTTPConnection) -> tuple[str | None, bool]:
    """The session token from ``Authorization: Bearer`` or the session cookie, and whether it was the cookie."""
    header = request.headers.get("authorization", "")
    scheme, _, value = header.partition(" ")
    if scheme.lower() == "bearer" and value.strip():
        return value.strip(), False
    cookie = request.cookies.get(SESSION_COOKIE)
    return (cookie, True) if cookie else (None, False)


def get_optional_auth(request: Request, db: DB) -> AuthContext | None:
    token, via_cookie = extract_token(request)
    if not token:
        return None
    if not via_cookie and token.startswith("snr_"):
        from sonara.services import api_keys

        key = api_keys.resolve(db, token)
        if key is None:
            return None
        user = db.get(User, key.user_id)
        if user is None:
            return None
        restrictions.apply(db, user)
        ctx = AuthContext(user=user, session=None, via_cookie=False, api_key=key)
        request.state.auth = ctx
        return ctx
    session = auth_service.resolve_session(db, token, ip_address=client_ip(request))
    if session is None:
        return None
    restrictions.apply(db, session.user)
    ctx = AuthContext(user=session.user, session=session, via_cookie=via_cookie)
    request.state.auth = ctx
    return ctx


OptionalAuth = Annotated[AuthContext | None, Depends(get_optional_auth)]


# Signing in and out and "who am I" keep working in maintenance mode, so the web app can explain it.
_MAINTENANCE_EXEMPT = ("/api/v1/auth/",)


def get_auth(request: Request, ctx: OptionalAuth, db: DB) -> AuthContext:
    if ctx is None:
        raise Unauthenticated("Sign in to continue.")
    if ctx.api_key is not None:
        from sonara.services import api_keys

        api_keys.check(ctx.api_key, request.method, request.url.path)
    if ctx.via_cookie and ctx.session is not None and request.method not in _SAFE_METHODS:
        supplied = request.headers.get(CSRF_HEADER, "")
        if not supplied or not constant_time_equals(supplied, ctx.session.csrf_token):
            raise CsrfFailed("Missing or invalid CSRF token. Reload the page and try again.")
    if not request.url.path.startswith(_MAINTENANCE_EXEMPT) and not ctx.user.has_permission("system.manage"):
        state = maintenance.settings(db)
        if state.maintenance_mode:
            raise MaintenanceMode(state.message or "Sonara is down for maintenance. Please try again later.")
    return ctx


Auth = Annotated[AuthContext, Depends(get_auth)]


def get_current_user(ctx: Auth) -> User:
    return ctx.user


CurrentUser = Annotated[User, Depends(get_current_user)]


def require(*permissions: str) -> Callable[[AuthContext], User]:
    """Dependency factory: the current user must hold every listed permission."""

    def checker(ctx: Auth) -> User:
        granted = ctx.user.permission_codes
        missing = [p for p in permissions if p not in granted]
        if missing:
            raise Forbidden("You do not have permission to do that.", details={"missing": missing})
        return ctx.user

    checker.__name__ = f"require_{'_'.join(p.replace('.', '_') for p in permissions)}"
    return checker


def no_demo(feature: str) -> Callable[[AuthContext], User]:
    """Dependency factory: refuse demo guests (``SONARA_DEMO_MODE``) this feature (``demo.RESTRICTED``)."""
    if feature not in demo.RESTRICTED:
        raise ValueError(f"unknown demo feature {feature!r}")

    def checker(ctx: Auth) -> User:
        demo.refuse(ctx.user, feature)
        return ctx.user

    checker.__name__ = f"no_demo_{feature}"
    return checker
