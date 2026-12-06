"""TIDAL account connections (per person, OAuth with PKCE): their own playlists, private ones included.

Uses the same app as the catalog (Settings → Integrations → API keys, or ``SONARA_TIDAL_CLIENT_ID`` / ``SONARA_TIDAL_CLIENT_SECRET``). The app must list the
redirect address (``tidal_redirect_uri`` in the integrations settings, by default ``SONARA_PUBLIC_URL`` +
``/api/v1/integrations/tidal/callback``). Tokens are stored encrypted and only read playlists and the profile name.
Metadata only, like the catalog.
"""

from __future__ import annotations

import json
import secrets
import uuid
from urllib.parse import urlencode

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.crypto import decrypt_secret, encrypt_secret
from sonara.core.errors import BadRequest, Forbidden, NotFound, ValidationFailed
from sonara.core.net import same_site_path
from sonara.core.redis import get_redis
from sonara.db.session import get_sessionmaker
from sonara.models import ProviderAccount, User
from sonara.providers.catalog import tidal
from sonara.providers.catalog.base import AuthRequired
from sonara.services import audit
from sonara.services.settings import IntegrationSettings, get_group

PROVIDER = "tidal"
CALLBACK_PATH = "/api/v1/integrations/tidal/callback"
_STATE_PREFIX = "sonara:tidal:oauth:"
_STATE_TTL_S = 600
RETURN_PREFIX = "/migration"  # the only pages a sign-in returns to besides the Integrations page
COLLECTION_SCOPE = (
    "collection.read"  # favorites; asked for only when a person starts a TIDAL migration (Phase 38)
)


def configured() -> bool:
    return tidal.credentials() is not None


def redirect_uri(db: Session) -> str:
    cfg = get_group(db, "integrations", IntegrationSettings)
    if cfg.tidal_redirect_uri:
        return cfg.tidal_redirect_uri
    public = (get_settings().public_url or "").rstrip("/")
    return (
        public + CALLBACK_PATH if public.startswith("https://") else f"http://127.0.0.1:8080{CALLBACK_PATH}"
    )


def account(db: Session, user: User | uuid.UUID) -> ProviderAccount | None:
    user_id = user if isinstance(user, uuid.UUID) else user.id
    return db.scalar(select(ProviderAccount).where(ProviderAccount.user_id == user_id,
                                                   ProviderAccount.provider == PROVIDER))  # fmt: skip


def _require_configured() -> None:
    if not configured():
        raise ValidationFailed(
            {
                "tidal": [
                    "an administrator must add TIDAL's client ID and secret in Settings → Integrations → API keys"
                ]
            }
        )


def requested_scopes(existing: ProviderAccount | None, *, collection: bool = False) -> tuple[str, ...]:
    """What a sign-in asks for: playlists and the profile, plus ``collection.read`` (favorites) when a migration asks
    for it or the connection already has it (reconnecting never drops what a person allowed)."""
    granted = set(existing.scopes or []) if existing is not None else set()
    if collection or COLLECTION_SCOPE in granted:
        return (*tidal.USER_SCOPES, COLLECTION_SCOPE)
    return tidal.USER_SCOPES


def has_collection_scope(existing: ProviderAccount | None) -> bool:
    return existing is not None and COLLECTION_SCOPE in set(existing.scopes or [])


def _authorize_url(uri: str, state: str, challenge: str, scopes: tuple[str, ...]) -> str:
    if scopes == tidal.USER_SCOPES:
        return tidal.authorize_url(uri, state, challenge)
    pair = tidal.credentials()
    if pair is None:  # pragma: no cover - _require_configured ran first
        raise AuthRequired("TIDAL needs app credentials (Settings → Integrations → API keys).")
    query = urlencode({"response_type": "code", "client_id": pair[0], "redirect_uri": uri, "scope": " ".join(scopes),
                       "code_challenge_method": "S256", "code_challenge": challenge, "state": state})  # fmt: skip
    return f"{tidal.LOGIN}?{query}"


def start_authorization(
    db: Session, user: User, *, collection: bool = False, return_to: str | None = None
) -> str:
    """The TIDAL sign-in address. ``collection`` also asks to read favorites (``collection.read``: Sonara Migration's
    incremental consent; a regular connection asks for playlists and the profile only). ``return_to`` (a Migration
    center page) is where the callback sends the browser afterwards instead of the Integrations page."""
    _require_configured()
    verifier, challenge = tidal.pkce_pair()
    state = secrets.token_urlsafe(24)
    uri = redirect_uri(db)
    scopes = requested_scopes(account(db, user), collection=collection)
    get_redis().set(_STATE_PREFIX + state, json.dumps({"user_id": str(user.id), "verifier": verifier, "redirect": uri,
                                                       "scopes": list(scopes),
                                                       "return_to": same_site_path(return_to, RETURN_PREFIX)}),
                    ex=_STATE_TTL_S)  # fmt: skip
    return _authorize_url(uri, state, challenge, scopes)


def pending_return_to(state: str | None) -> str | None:
    """Where a sign-in that is still pending asked to come back to (``start_authorization``'s ``return_to``), read
    without using the sign-in up; None for the Integrations page."""
    if not state:
        return None
    raw = get_redis().get(_STATE_PREFIX + state[:256])
    if not raw:
        return None
    try:
        data = json.loads(str(raw))
    except ValueError:
        return None
    return same_site_path(data.get("return_to"), RETURN_PREFIX) if isinstance(data, dict) else None


def _encrypt(tokens: tidal.UserTokens) -> bytes:
    return encrypt_secret(json.dumps({"access_token": tokens.access_token, "refresh_token": tokens.refresh_token,
                                      "expires_at": tokens.expires_at, "scope": tokens.scope}))  # fmt: skip


def _decrypt(acct: ProviderAccount) -> tidal.UserTokens:
    data = json.loads(decrypt_secret(acct.credentials_encrypted))
    return tidal.UserTokens(data["access_token"], data.get("refresh_token", ""), float(data["expires_at"]),
                            data.get("scope", ""))  # fmt: skip


def complete_authorization(db: Session, user: User, *, code: str | None, state: str | None, error: str | None,
                           ip: str | None) -> ProviderAccount:  # fmt: skip
    if error:
        raise BadRequest(
            "TIDAL sign-in was cancelled." if error == "access_denied" else f"TIDAL sign-in failed: {error}"
        )
    if not code or not state:
        raise BadRequest("The TIDAL address is missing its code; copy the full address from your browser.")
    raw = get_redis().getdel(_STATE_PREFIX + state)
    if not raw:
        raise BadRequest("This TIDAL sign-in link has expired. Start again.")
    data = json.loads(str(raw))
    if data.get("user_id") != str(user.id):
        raise Forbidden("This TIDAL sign-in was started by a different user.")
    tokens = tidal.exchange_code(code, data["redirect"], data["verifier"])
    me = tidal.Tidal(user_token=lambda _force: tokens.access_token).me()
    row = account(db, user)
    if row is None:
        row = ProviderAccount(
            provider=PROVIDER, user_id=user.id, external_user_id="", credentials_encrypted=b""
        )
        db.add(row)
    row.external_user_id = me["id"][:200]
    row.display_name = (me["name"] or me["id"])[:200]
    row.credentials_encrypted = _encrypt(tokens)
    asked = [str(s) for s in data.get("scopes") or tidal.USER_SCOPES]
    row.scopes = tokens.scope.split() if tokens.scope else asked
    row.status, row.last_error = "connected", None
    db.flush()
    audit.record(db, "integration.tidal_connect", actor=user, target_type="provider_account", target_id=row.id,
                 ip_address=ip, details={"tidal_user": row.external_user_id})  # fmt: skip
    return row


def disconnect(db: Session, user: User, ip: str | None) -> None:
    row = account(db, user)
    if row is None:
        raise NotFound("No TIDAL account is connected.")
    db.execute(delete(ProviderAccount).where(ProviderAccount.id == row.id))
    audit.record(
        db, "integration.tidal_disconnect", actor=user, target_type="provider_account", ip_address=ip
    )


def mark_broken(user_id: uuid.UUID, message: str) -> None:
    with get_sessionmaker()() as session:
        row = account(session, user_id)
        if row is not None:
            row.status, row.last_error = "expired", message[:500]
            session.commit()


def _client(row: ProviderAccount) -> tidal.Tidal:
    tokens = _decrypt(row)
    account_id, user_id = row.id, row.user_id

    def token(force: bool) -> str:
        nonlocal tokens
        if force or tokens.expired():
            try:
                tokens = tidal.refresh_user(tokens)
            except AuthRequired as exc:
                mark_broken(user_id, str(exc))
                raise
            with get_sessionmaker()() as session:
                stored = session.get(ProviderAccount, account_id)
                if stored is not None:
                    stored.credentials_encrypted = _encrypt(tokens)
                    session.commit()
        return tokens.access_token

    return tidal.Tidal(user_token=token)


def provider_for(db: Session, user: User) -> tidal.Tidal | None:
    """A TIDAL provider that reads with ``user``'s account, or None when they haven't connected one."""
    row = account(db, user)
    return _client(row) if row is not None and row.status == "connected" and configured() else None


def client_for(db: Session, user: User) -> tidal.Tidal:
    _require_configured()
    row = account(db, user)
    if row is None:
        raise ValidationFailed({"tidal": ["connect your TIDAL account first (Settings → Integrations)"]})
    if row.status != "connected":
        raise ValidationFailed(
            {"tidal": ["your TIDAL connection needs to be renewed (Settings → Integrations)"]}
        )
    return _client(row)
