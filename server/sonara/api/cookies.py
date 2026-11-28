from __future__ import annotations

from fastapi import Request, Response

from sonara.api.deps import CSRF_COOKIE, SESSION_COOKIE
from sonara.core.config import get_settings
from sonara.core.net import request_is_https
from sonara.models import AuthSession
from sonara.services.auth import IssuedSession


def _secure(request: Request) -> bool:
    mode = get_settings().cookie_secure
    if mode == "true":
        return True
    if mode == "false":
        return False
    return request_is_https(request)


def cookie_secure(request: Request) -> bool:
    """Whether cookies set on this request get the ``Secure`` flag."""
    return _secure(request)


def set_session_cookies(request: Request, response: Response, issued: IssuedSession) -> None:
    session: AuthSession = issued.session
    max_age = None
    if session.persistent:
        max_age = max(int((session.expires_at - session.created_at).total_seconds()), 0)
    secure = _secure(request)
    response.set_cookie(
        SESSION_COOKIE,
        issued.token,
        max_age=max_age,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )
    response.set_cookie(
        CSRF_COOKIE,
        session.csrf_token,
        max_age=max_age,
        httponly=False,  # read by the web client and echoed in X-CSRF-Token
        secure=secure,
        samesite="lax",
        path="/",
    )


def clear_session_cookies(request: Request, response: Response) -> None:
    secure = _secure(request)
    for name in (SESSION_COOKIE, CSRF_COOKIE):
        response.delete_cookie(name, path="/", secure=secure, samesite="lax", httponly=name == SESSION_COOKIE)
