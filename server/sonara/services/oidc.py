"""Single sign-on with an OpenID Connect provider (Authentik, Authelia, Keycloak, Zitadel, Google…).

Authorization code flow with PKCE and a nonce. The ``state`` is single-use, kept ten minutes in Redis and
bound to the browser that started the flow by a separate cookie, so a sign-in can't be started in one
browser and finished in another (login CSRF). The ID token's signature is checked against the provider's
published keys (asymmetric algorithms only), with issuer, audience, expiry and nonce.

Accounts are matched by the provider's ``(issuer, subject)``. Unknown people are refused unless the
administrator turned on automatic registration, or linking by a verified e-mail address. Sonara's own
two-factor step is skipped for single sign-on: the identity provider is responsible for it.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import re
import secrets
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx
import jwt
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import User, UserIdentity
from sonara.services import audit
from sonara.services.settings import OidcSettings, get_group

logger = logging.getLogger(__name__)

STATE_TTL_S = 600
CACHE_TTL_S = 3600
ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA")
CALLBACK_PATH = "/api/v1/auth/oidc/callback"
transport: httpx.BaseTransport | None = None  # tests


class OidcError(Exception):
    """A sign-in that can't continue. ``code`` is shown to the browser as ``/login?error=<code>``."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail


def config(db: Session) -> OidcSettings:
    return get_group(db, "oidc", OidcSettings)


def configured(cfg: OidcSettings) -> bool:
    return cfg.enabled and bool(cfg.issuer) and bool(cfg.client_id)


def _client() -> httpx.Client:
    return httpx.Client(timeout=10.0, follow_redirects=False, transport=transport,
                        headers={"Accept": "application/json"})  # fmt: skip


def _cached_json(key: str, url: str, *, refresh: bool = False) -> dict[str, Any]:
    client = get_redis()
    if not refresh:
        raw = client.get(key)
        if raw:
            return dict(json.loads(raw))
    try:
        with _client() as http:
            response = http.get(url)
    except httpx.HTTPError as exc:
        raise OidcError("provider_unreachable", f"{type(exc).__name__} for {url}") from exc
    if response.status_code != 200:
        raise OidcError("provider_unreachable", f"HTTP {response.status_code} for {url}")
    try:
        data = response.json()
    except ValueError as exc:
        raise OidcError("provider_unreachable", f"not JSON: {url}") from exc
    if not isinstance(data, dict):
        raise OidcError("provider_unreachable", f"unexpected document at {url}")
    client.set(key, json.dumps(data), ex=CACHE_TTL_S)
    return data


def _same_issuer(a: str, b: str) -> bool:
    return a.rstrip("/") == b.rstrip("/")


def discovery(cfg: OidcSettings) -> dict[str, Any]:
    issuer = (cfg.issuer or "").rstrip("/")
    key = "oidc:discovery:" + hashlib.sha256(issuer.encode()).hexdigest()
    doc = _cached_json(key, f"{issuer}/.well-known/openid-configuration")
    if not _same_issuer(str(doc.get("issuer", "")), issuer):
        raise OidcError("provider_misconfigured", "the discovery document names a different issuer")
    for field in ("authorization_endpoint", "token_endpoint", "jwks_uri"):
        if not isinstance(doc.get(field), str):
            raise OidcError("provider_misconfigured", f"the discovery document has no {field}")
    return doc


def redirect_uri(base_url: str) -> str:
    public = get_settings().public_url
    return (public or base_url).rstrip("/") + CALLBACK_PATH


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def safe_next(value: str | None) -> str:
    """Only same-site paths are allowed after signing in (no open redirects)."""
    if (not value or not value.startswith("/") or value.startswith("//") or "\\" in value
            or any(ord(ch) < 32 or ord(ch) == 127 for ch in value)):  # fmt: skip
        return "/"
    return value[:500]


@dataclass(frozen=True, slots=True)
class Started:
    url: str
    binding: str  # goes into the browser-binding cookie


def start(
    db: Session, *, base_url: str, next_path: str | None = None, link_user_id: uuid.UUID | None = None
) -> Started:
    cfg = config(db)
    if not configured(cfg):
        raise OidcError("disabled")
    meta = discovery(cfg)
    state, nonce, verifier, binding = (secrets.token_urlsafe(32) for _ in range(4))
    record = {"nonce": nonce, "verifier": verifier, "next": safe_next(next_path), "binding": _hash(binding),
              "link_user_id": str(link_user_id) if link_user_id else None, "redirect_uri": redirect_uri(base_url)}  # fmt: skip
    get_redis().set("oidc:state:" + _hash(state), json.dumps(record), ex=STATE_TTL_S)
    params = {
        "response_type": "code",
        "client_id": cfg.client_id,
        "redirect_uri": record["redirect_uri"],
        "scope": cfg.scopes,
        "state": state,
        "nonce": nonce,
        "code_challenge": _b64url(hashlib.sha256(verifier.encode("ascii")).digest()),
        "code_challenge_method": "S256",
    }
    endpoint = str(meta["authorization_endpoint"])
    return Started(endpoint + ("&" if urlsplit(endpoint).query else "?") + urlencode(params), binding)


def _exchange(cfg: OidcSettings, meta: dict[str, Any], code: str, record: dict[str, Any]) -> dict[str, Any]:
    secret = get_settings().oidc_client_secret
    form = {"grant_type": "authorization_code", "code": code, "redirect_uri": record["redirect_uri"],
            "code_verifier": record["verifier"], "client_id": cfg.client_id or ""}  # fmt: skip
    auth: tuple[str | bytes, str | bytes] | None = None
    if secret is not None:
        methods = meta.get("token_endpoint_auth_methods_supported") or ["client_secret_basic"]
        if "client_secret_basic" in methods:
            auth = (cfg.client_id or "", secret.get_secret_value())
        else:
            form["client_secret"] = secret.get_secret_value()
    try:
        with _client() as http:
            response = http.post(
                str(meta["token_endpoint"]), data=form, auth=auth or httpx.USE_CLIENT_DEFAULT
            )
    except httpx.HTTPError as exc:
        raise OidcError("provider_unreachable", f"token request failed: {type(exc).__name__}") from exc
    if response.status_code != 200:
        raise OidcError("token_rejected", f"token endpoint answered HTTP {response.status_code}")
    try:
        tokens = response.json()
    except ValueError as exc:
        raise OidcError("token_rejected", "the token response is not JSON") from exc
    if not isinstance(tokens, dict) or not isinstance(tokens.get("id_token"), str):
        raise OidcError("token_rejected", "no ID token in the token response")
    return tokens


def _verify(cfg: OidcSettings, meta: dict[str, Any], id_token: str, nonce: str) -> dict[str, Any]:
    try:
        header = jwt.get_unverified_header(id_token)
    except jwt.PyJWTError as exc:
        raise OidcError("invalid_token", "the ID token can't be read") from exc
    alg, kid = header.get("alg"), header.get("kid")
    if alg not in ALGORITHMS:
        raise OidcError("invalid_token", f"unsupported signing algorithm {alg!r}")
    jwks_key = "oidc:jwks:" + hashlib.sha256(str(meta["jwks_uri"]).encode()).hexdigest()
    key = None
    for refresh in (False, True):  # the provider may have rotated its keys since we cached them
        keys = _cached_json(jwks_key, str(meta["jwks_uri"]), refresh=refresh).get("keys") or []
        candidates = [k for k in keys if isinstance(k, dict) and (kid is None or k.get("kid") == kid)]
        if candidates:
            try:
                key = jwt.PyJWK.from_dict(candidates[0], algorithm=alg)
            except jwt.PyJWTError as exc:
                raise OidcError("invalid_token", "the signing key can't be used") from exc
            break
    if key is None:
        raise OidcError("invalid_token", "no matching signing key")
    try:
        claims = jwt.decode(id_token, key.key, algorithms=[alg], audience=cfg.client_id, issuer=str(meta["issuer"]),
                            leeway=60, options={"require": ["exp", "iat", "iss", "aud", "sub"]})  # fmt: skip
    except jwt.PyJWTError as exc:
        raise OidcError("invalid_token", f"ID token rejected: {exc}") from exc
    if claims.get("nonce") != nonce:
        raise OidcError("invalid_token", "nonce mismatch")
    audience = claims.get("aud")
    if isinstance(audience, list) and len(audience) > 1 and claims.get("azp") != cfg.client_id:
        raise OidcError("invalid_token", "the token was issued to another client")
    return dict(claims)


def _userinfo(meta: dict[str, Any], tokens: dict[str, Any], sub: str) -> dict[str, Any]:
    endpoint, access = meta.get("userinfo_endpoint"), tokens.get("access_token")
    if not isinstance(endpoint, str) or not isinstance(access, str):
        return {}
    try:
        with _client() as http:
            response = http.get(endpoint, headers={"Authorization": f"Bearer {access}"})
        info = response.json() if response.status_code == 200 else {}
    except (httpx.HTTPError, ValueError):
        return {}
    # The userinfo subject must be the same person as the ID token's.
    return info if isinstance(info, dict) and info.get("sub") == sub else {}


@dataclass(frozen=True, slots=True)
class Outcome:
    user: User
    next_path: str
    linked: bool  # a signed-in user linked their account (no new session)
    created: bool


def _username_from(claims: dict[str, Any], cfg: OidcSettings, db: Session) -> str:
    raw = str(claims.get(cfg.username_claim) or claims.get("preferred_username") or claims.get("email") or "")
    base = re.sub(r"[^a-z0-9_.-]", "", raw.split("@")[0].lower())
    base = re.sub(r"^[^a-z0-9]+", "", base)[:28] or "user"
    if len(base) < 3:
        base = f"{base}user"[:28]
    candidate, n = base, 1
    while db.scalar(select(User.id).where(User.username == candidate)) is not None:
        n += 1
        candidate = f"{base}{n}"
    return candidate


def callback(db: Session, *, params: dict[str, str], binding: str | None, ip_address: str | None,
             current_user: User | None = None) -> Outcome:  # fmt: skip
    """Finish a sign-in or account link. Raises :class:`OidcError` with a short code on any problem."""
    state = params.get("state") or ""
    raw = get_redis().getdel("oidc:state:" + _hash(state)) if state else None
    if not raw:
        raise OidcError("expired")
    record = json.loads(raw)
    if not binding or _hash(binding) != record.get("binding"):
        raise OidcError("expired", "the sign-in was started in another browser")
    if params.get("error"):
        raise OidcError("denied", str(params.get("error_description") or params["error"])[:200])
    code = params.get("code")
    if not code:
        raise OidcError("denied", "no authorization code")
    cfg = config(db)
    if not configured(cfg):
        raise OidcError("disabled")
    meta = discovery(cfg)
    tokens = _exchange(cfg, meta, code, record)
    claims = _verify(cfg, meta, tokens["id_token"], record["nonce"])
    sub = str(claims["sub"])
    needed = {cfg.username_claim, "email", "email_verified", cfg.groups_claim, "name"}
    if needed - set(claims):
        claims = {**_userinfo(meta, tokens, sub), **claims}
    issuer = str(meta["issuer"])
    email = str(claims["email"]).strip().lower() if claims.get("email") else None
    email_verified = claims.get("email_verified") in (True, "true")

    if cfg.allowed_groups:
        groups = claims.get(cfg.groups_claim) or []
        groups = [groups] if isinstance(groups, str) else groups
        if not set(map(str, groups)) & set(cfg.allowed_groups):
            raise OidcError("not_allowed", "not in an allowed group")

    identity = db.scalar(
        select(UserIdentity).where(UserIdentity.issuer == issuer, UserIdentity.subject == sub)
    )
    now = utcnow()
    link_id = record.get("link_user_id")
    if link_id:
        user = db.get(User, uuid.UUID(link_id))
        if user is None or not user.is_active or (current_user is not None and current_user.id != user.id):
            raise OidcError("expired")
        if identity is not None and identity.user_id != user.id:
            raise OidcError("already_linked", "that account is linked to another Sonara user")
        if identity is None:
            db.add(UserIdentity(user_id=user.id, issuer=issuer, subject=sub, email=email, last_login_at=now))
            audit.record(db, "auth.identity_link", actor=user, target_type="user", target_id=user.id,
                         ip_address=ip_address, details={"issuer": issuer})  # fmt: skip
        db.flush()
        return Outcome(user, "/settings/account?linked=1", linked=True, created=False)

    created = False
    if identity is not None:
        user = db.get(User, identity.user_id)
    else:
        user = None
        if cfg.link_by_email and email and email_verified:
            match = db.scalar(select(User).where(User.email == email))
            # Only addresses Sonara itself trusts, and never accounts that can administer the server or that use
            # two-factor sign-in: those link from their settings while signed in.
            if (match is not None and match.email_verified and not match.two_factor_enabled
                    and not match.has_permission("system.manage") and not match.has_permission("users.manage")):  # fmt: skip
                user = match
        if user is None and cfg.auto_register:
            from sonara.services import accounts

            user = accounts.create_user(db, username=_username_from(claims, cfg, db), password=secrets.token_urlsafe(32),
                                        display_name=str(claims.get("name") or "")[:64] or None,
                                        email=email if email and email_verified and not _email_taken(db, email) else None,
                                        role_codes=[cfg.default_role], ip_address=ip_address,
                                        email_verified=bool(email and email_verified))  # fmt: skip
            user.password_set = False
            created = True
        if user is None:
            raise OidcError("no_account", "no Sonara account is linked to this sign-in")
        identity = UserIdentity(user_id=user.id, issuer=issuer, subject=sub, email=email)
        db.add(identity)
        audit.record(db, "auth.identity_link", actor=user, target_type="user", target_id=user.id, ip_address=ip_address,
                     details={"issuer": issuer, "automatic": True, "by_email": not created})  # fmt: skip
        if not created:
            from sonara.services import notifications

            notifications.notify(db, user.id, "account", "A single sign-on account was linked to yours",
                                 f"It matched your e-mail address ({email}). If this wasn't you, unlink it in "
                                 "Settings \u2192 Account and tell your administrator.")  # fmt: skip
    if user is None or not user.is_active:
        raise OidcError("account_disabled")
    identity.last_login_at, identity.email = now, email or identity.email
    user.last_login_at = now
    db.flush()
    audit.record(db, "auth.login", actor=user, target_type="user", target_id=user.id, ip_address=ip_address,
                 details={"method": "oidc", "created": created})  # fmt: skip
    return Outcome(user, record.get("next") or "/", linked=False, created=created)


def _email_taken(db: Session, email: str) -> bool:
    return db.scalar(select(User.id).where(User.email == email)) is not None


def identities(db: Session, user: User) -> list[UserIdentity]:
    return list(
        db.scalars(
            select(UserIdentity).where(UserIdentity.user_id == user.id).order_by(UserIdentity.created_at)
        )
    )


def unlink(db: Session, user: User, identity_id: uuid.UUID, *, ip_address: str | None) -> None:
    from sonara.core.errors import Conflict, NotFound

    identity = db.get(UserIdentity, identity_id)
    if identity is None or identity.user_id != user.id:
        raise NotFound("Linked account not found.")
    if not user.password_set and len(identities(db, user)) <= 1:
        raise Conflict("Set a password first, or you won't be able to sign in.")
    db.delete(identity)
    audit.record(db, "auth.identity_unlink", actor=user, target_type="user", target_id=user.id, ip_address=ip_address,
                 details={"issuer": identity.issuer})  # fmt: skip
    db.flush()
