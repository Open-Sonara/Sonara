"""The per-request sign-in on ``/rest``.

Checks, in order (each failure is a Subsonic error with HTTP 200):

1. Subsonic apps turned off → 0.
2. ``apiKey`` with any of ``u``/``p``/``t``/``s``, or ``p`` with ``t``/``s`` → 43; no credentials, or one longer
   than :data:`MAX_CREDENTIAL_LENGTH` → 10. Any non-empty salt is accepted (apps that send short ones work).
3. Token sign-in while ``token_auth`` is off → 41.
4. Too many failed sign-ins (per username and address, and per address) → 0 with ``Retry-After``.
5. The credential: an API key that is unknown, revoked or a Sonara key (``snr_``) → 44; a username with no live app
   password matching ``p`` (plain or ``enc:`` hex) or ``t`` = md5(app password + ``s``) → 40.
6. The person: inactive or not a person → 40 (44 with an API key), so accounts can't be probed; without
   ``subsonic.use`` → 50; maintenance mode without ``system.manage`` → 0.
7. The session gets the person's restrictions; ``request.state.auth`` is set (the storage Guard reads it).

Only failures are throttled and audited (``subsonic.auth_failed``, in a transaction of its own); a successful request
costs one rate-limit check and no writes, except the credential's last use at most every 5 minutes.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass

from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.requests import Request

from sonara.core.config import get_settings
from sonara.core.errors import RateLimited
from sonara.core.ratelimit import Limit, RateLimiter
from sonara.core.redis import get_redis
from sonara.models import SubsonicCredential, User
from sonara.services import audit, maintenance, restrictions
from sonara.services.subsonic import config, credentials
from sonara.services.subsonic.errors import (
    CONFLICTING_AUTH,
    GENERIC,
    INVALID_API_KEY,
    NOT_AUTHORIZED,
    TOKEN_AUTH_NOT_SUPPORTED,
    WRONG_CREDENTIALS,
    SubsonicError,
    invalid,
    missing,
)
from sonara.services.subsonic.params import Params

TURNED_OFF = "Subsonic apps are turned off on this server."
WRONG = (
    "Wrong username or password. Subsonic apps sign in with an app password from Settings → Subsonic apps, "
    "not your Sonara password."
)
BAD_KEY = "This API key isn't valid. Create a Subsonic API key in Settings → Subsonic apps."
SONARA_KEY = "Sonara API keys don't work in Subsonic apps. Create a Subsonic API key in Settings → Subsonic apps instead."
MAX_CREDENTIAL_LENGTH = (
    256  # u, p, t, s and apiKey: real ones are far shorter (and md5 of a huge salt costs CPU)
)
_NO_ONE = uuid.UUID(int=0)


@dataclass(slots=True)
class SignIn:
    user: User
    credential: SubsonicCredential
    method: str  # password | token | api_key


def check_enabled(db: Session) -> None:
    if not config.settings(db).enabled:
        raise SubsonicError(GENERIC, TURNED_OFF)


def _value(params: Params, name: str) -> str | None:
    value = params.str(name)
    return value if value else None


def _limits(username: str | None, ip: str | None) -> tuple[Limit, ...]:
    settings = get_settings()
    window = settings.login_rate_limit_window_s
    limits = []
    if username is not None:
        account = username.strip().lower()[:64]
        limits.append(
            Limit(f"subsonic:user-ip:{account}:{ip or '-'}", settings.login_rate_limit_per_user, window)
        )
    if ip:
        limits.append(Limit(f"subsonic:ip:{ip}", settings.login_rate_limit_per_ip, window))
    elif username is None:
        limits.append(Limit("subsonic:ip:-", settings.login_rate_limit_per_ip, window))
    return tuple(limits)


def _decode_password(value: str) -> str | None:
    if value.startswith("enc:"):
        try:
            return bytes.fromhex(value[4:]).decode("utf-8")
        except ValueError:
            return None
    return value


def authenticate(db: Session, params: Params, request: Request, *, client: str, ip: str | None) -> SignIn:
    """Sign the request in (see the module docstring) or raise :class:`SubsonicError`."""
    check_enabled(db)
    username, password, token, salt = (_value(params, n) for n in ("u", "p", "t", "s"))
    api_key = _value(params, "apiKey")
    for name, value in (("u", username), ("p", password), ("t", token), ("s", salt), ("apiKey", api_key)):
        if value is not None and len(value) > MAX_CREDENTIAL_LENGTH:
            raise invalid(name, f"is longer than {MAX_CREDENTIAL_LENGTH} characters")
    if api_key is not None and any(v is not None for v in (username, password, token, salt)):
        raise SubsonicError(CONFLICTING_AUTH, "Send an API key on its own, without u, p, t or s.")
    if password is not None and (token is not None or salt is not None):
        raise SubsonicError(
            CONFLICTING_AUTH, "Send either a password (p) or a token and salt (t and s), not both."
        )
    if api_key is not None:
        method = "api_key"
    elif username is None:
        raise missing("u")
    elif password is not None:
        method = "password"
    elif token is not None and salt is not None:
        method = "token"
    else:
        raise missing("s" if token is not None else "t" if salt is not None else "p")
    if method == "token":
        if not config.settings(db).token_auth:
            raise SubsonicError(
                TOKEN_AUTH_NOT_SUPPORTED,
                "Token sign-in is turned off on this server. Use an app password (p) or a Subsonic API key.",
            )
        assert salt is not None

    limiter = RateLimiter(get_redis())
    limits = _limits(None if method == "api_key" else username, ip)
    try:
        limiter.check(*limits)
    except RateLimited as exc:
        seconds = (exc.details or {}).get("retry_after_s", 60)
        raise SubsonicError(
            GENERIC, f"Too many failed sign-ins. Try again in {seconds} seconds.", headers=exc.headers
        ) from exc

    user: User | None = None
    credential: SubsonicCredential | None = None
    if method == "api_key":
        assert api_key is not None
        credential = credentials.find_api_key(db, api_key)
        user = db.get(User, credential.user_id) if credential is not None else None
        if credential is None or user is None or not user.is_active or user.kind != "person":
            _failed(limiter, limits, method, username=None, client=client, ip=ip, user=user)
            raise SubsonicError(
                INVALID_API_KEY, SONARA_KEY if api_key.startswith(credentials.SONARA_KEY_PREFIX) else BAD_KEY
            )
    else:
        assert username is not None
        user = db.scalar(select(User).where(func.lower(User.username) == username.strip().lower()))
        # the same query for an unknown username, so its answer doesn't come back sooner
        candidates = credentials.password_credentials(db, user.id if user is not None else _NO_ONE)
        if method == "password":
            assert password is not None
            plain = _decode_password(password)
            credential = credentials.match_password(candidates, plain) if plain is not None else None
        else:
            assert token is not None
            assert salt is not None
            credential = credentials.match_token(candidates, token, salt)
        if credential is None or user is None or not user.is_active or user.kind != "person":
            _failed(limiter, limits, method, username=username, client=client, ip=ip, user=user)
            raise SubsonicError(WRONG_CREDENTIALS, WRONG)

    if not user.has_permission("subsonic.use"):
        raise SubsonicError(NOT_AUTHORIZED, "Your account isn't allowed to use Subsonic apps.")
    if not user.has_permission("system.manage"):
        state = maintenance.settings(db)
        if state.maintenance_mode:
            raise SubsonicError(GENERIC, state.message or "Sonara is in maintenance mode.")

    restrictions.apply(db, user)
    from sonara.api.deps import AuthContext

    request.state.auth = AuthContext(user=user, session=None, via_cookie=False)
    credentials.touch(credential, client=client, ip=ip)
    return SignIn(user=user, credential=credential, method=method)


def _failed(
    limiter: RateLimiter,
    limits: tuple[Limit, ...],
    method: str,
    *,
    username: str | None,
    client: str,
    ip: str | None,
    user: User | None,
) -> None:
    limiter.hit(*limits)
    details = {"client": client, "method": method}
    if username is not None:
        details["username"] = username[:64]
    audit.record_separately("subsonic.auth_failed", actor=user, target_type="user" if user else None,
                            target_id=user.id if user else None, ip_address=ip, details=details)  # fmt: skip
