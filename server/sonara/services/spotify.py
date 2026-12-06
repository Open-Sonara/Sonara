"""Spotify account connections (per user) and authenticated clients."""

from __future__ import annotations

import json
import secrets
import uuid
from dataclasses import dataclass

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.crypto import decrypt_secret, encrypt_secret
from sonara.core.errors import BadRequest, Forbidden, NotFound, ValidationFailed
from sonara.core.net import same_site_path
from sonara.core.redis import get_redis
from sonara.db.session import get_sessionmaker
from sonara.models import ProviderAccount, User
from sonara.providers import spotify
from sonara.services import audit
from sonara.services.settings import IntegrationSettings, get_group

PROVIDER = "spotify"
_STATE_PREFIX = "sonara:spotify:oauth:"
_STATE_TTL_S = 600
CALLBACK_PATH = "/api/v1/integrations/spotify/callback"
RETURN_PREFIX = "/migration"  # the only pages a sign-in returns to besides the Integrations page


@dataclass(frozen=True, slots=True)
class SpotifyConfig:
    client_id: str
    redirect_uri: str


def redirect_uri(cfg: IntegrationSettings) -> str:
    if cfg.spotify_redirect_uri:
        return cfg.spotify_redirect_uri
    public = (get_settings().public_url or "").rstrip("/")
    if public.startswith("https://"):
        return public + CALLBACK_PATH
    return f"http://127.0.0.1:8080{CALLBACK_PATH}"


def config(db: Session) -> SpotifyConfig | None:
    cfg = get_group(db, "integrations", IntegrationSettings)
    if not cfg.spotify_client_id:
        return None
    return SpotifyConfig(cfg.spotify_client_id, redirect_uri(cfg))


def require_config(db: Session) -> SpotifyConfig:
    cfg = config(db)
    if cfg is None:
        raise ValidationFailed(
            {
                "spotify_client_id": [
                    "an administrator must add a Spotify client ID under Settings → Integrations"
                ]
            }
        )
    return cfg


def account(db: Session, user: User) -> ProviderAccount | None:
    return db.scalar(
        select(ProviderAccount).where(
            ProviderAccount.user_id == user.id, ProviderAccount.provider == PROVIDER
        )
    )


# --- OAuth -----------------------------------------------------------------------------------------------------


def requested_scopes(existing: ProviderAccount | None, *, library: bool = False) -> tuple[str, ...]:
    """What a sign-in asks for: the playlist scopes, plus the library scopes when a migration asks for them
    (``library``) or the connection already has them (reconnecting never drops what a person allowed)."""
    granted = set(existing.scopes or []) if existing is not None else set()
    if library or any(s in granted for s in spotify.LIBRARY_SCOPES):
        return (*spotify.SCOPES, *spotify.LIBRARY_SCOPES)
    return spotify.SCOPES


def missing_library_scopes(existing: ProviderAccount | None) -> list[str]:
    """The library scopes a connection hasn't been given yet (all of them without a connection)."""
    granted = set(existing.scopes or []) if existing is not None else set()
    return [s for s in spotify.LIBRARY_SCOPES if s not in granted]


def start_authorization(
    db: Session, user: User, *, library: bool = False, return_to: str | None = None
) -> str:
    """The Spotify sign-in address. ``library`` also asks to read saved tracks and albums, followed artists and recent
    plays (Sonara Migration's incremental consent; a regular connection asks for playlists only). ``return_to`` (a
    Migration center page) is where the callback sends the browser afterwards instead of the Integrations page."""
    cfg = require_config(db)
    verifier, challenge = spotify.pkce_pair()
    state = secrets.token_urlsafe(24)
    scopes = requested_scopes(account(db, user), library=library)
    get_redis().set(_STATE_PREFIX + state, json.dumps({"user_id": str(user.id), "verifier": verifier,
                                                       "scopes": list(scopes),
                                                       "return_to": same_site_path(return_to, RETURN_PREFIX)}),
                    ex=_STATE_TTL_S)  # fmt: skip
    return spotify.authorize_url(cfg.client_id, cfg.redirect_uri, state, challenge, scopes)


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


def complete_authorization(
    db: Session, user: User, *, code: str | None, state: str | None, error: str | None, ip: str | None
) -> ProviderAccount:
    if error:
        raise BadRequest(
            "Spotify sign-in was cancelled."
            if error == "access_denied"
            else f"Spotify sign-in failed: {error}"
        )
    if not code or not state:
        raise BadRequest("The Spotify address is missing its code; copy the full address from your browser.")
    raw = get_redis().getdel(_STATE_PREFIX + state)
    if not raw:
        raise BadRequest("This Spotify sign-in link has expired. Start again.")
    data = json.loads(str(raw))
    if data.get("user_id") != str(user.id):
        raise Forbidden("This Spotify sign-in was started by a different user.")
    cfg = require_config(db)
    tokens = spotify.exchange_code(cfg.client_id, cfg.redirect_uri, code, data["verifier"])
    me = spotify.SpotifyClient(cfg.client_id, tokens).me()
    existing = account(db, user)
    if existing is None:
        existing = ProviderAccount(
            provider=PROVIDER, user_id=user.id, external_user_id="", credentials_encrypted=b""
        )
        db.add(existing)
    existing.external_user_id = str(me.get("id", ""))[:200]
    existing.display_name = str(me.get("display_name") or me.get("id") or "")[:200]
    existing.credentials_encrypted = _encrypt(tokens)
    asked = [str(s) for s in data.get("scopes") or spotify.SCOPES]
    existing.scopes = tokens.scope.split() if tokens.scope else asked
    existing.status, existing.last_error = "connected", None
    db.flush()
    audit.record(db, "integration.spotify_connect", actor=user, target_type="provider_account", target_id=existing.id,
                 ip_address=ip, details={"spotify_user": existing.external_user_id})  # fmt: skip
    return existing


def disconnect(db: Session, user: User, ip: str | None) -> None:
    acct = account(db, user)
    if acct is None:
        raise NotFound("No Spotify account is connected.")
    db.execute(delete(ProviderAccount).where(ProviderAccount.id == acct.id))
    audit.record(
        db, "integration.spotify_disconnect", actor=user, target_type="provider_account", ip_address=ip
    )


def _encrypt(tokens: spotify.Tokens) -> bytes:
    payload = {"access_token": tokens.access_token, "refresh_token": tokens.refresh_token,
               "expires_at": tokens.expires_at, "scope": tokens.scope}  # fmt: skip
    return encrypt_secret(json.dumps(payload))


def _decrypt(acct: ProviderAccount) -> spotify.Tokens:
    data = json.loads(decrypt_secret(acct.credentials_encrypted))
    return spotify.Tokens(
        data["access_token"], data["refresh_token"], float(data["expires_at"]), data.get("scope", "")
    )


def client_for(db: Session, user_id: uuid.UUID) -> spotify.SpotifyClient:
    """An API client for ``user_id`` that persists refreshed tokens in its own short transaction."""
    cfg = require_config(db)
    acct = db.scalar(
        select(ProviderAccount).where(
            ProviderAccount.user_id == user_id, ProviderAccount.provider == PROVIDER
        )
    )
    if acct is None:
        raise ValidationFailed({"spotify": ["connect your Spotify account first (Settings → Integrations)"]})
    if acct.status != "connected":
        raise ValidationFailed(
            {"spotify": ["your Spotify connection needs to be renewed (Settings → Integrations)"]}
        )
    account_id = acct.id

    def persist(tokens: spotify.Tokens) -> None:
        with get_sessionmaker()() as session:
            row = session.get(ProviderAccount, account_id)
            if row is not None:
                row.credentials_encrypted = _encrypt(tokens)
                session.commit()

    return spotify.SpotifyClient(cfg.client_id, _decrypt(acct), on_refresh=persist)


def mark_broken(user_id: uuid.UUID, message: str) -> None:
    with get_sessionmaker()() as session:
        row = session.scalar(
            select(ProviderAccount).where(
                ProviderAccount.user_id == user_id, ProviderAccount.provider == PROVIDER
            )
        )
        if row is not None:
            row.status, row.last_error = "expired", message[:500]
            session.commit()
