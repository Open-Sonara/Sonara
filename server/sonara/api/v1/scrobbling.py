"""Scrobbling (Phase 43): your accounts at ListenBrainz (or a compatible server) and Last.fm that get your plays.

Signed-in sessions only (API keys are refused: ``api_keys.DENIED``), never demo guests, and only ever your own
accounts. Works with Sonara Insights off and with Sonara's own history off. The server's switches are the
``scrobbling`` settings group (``PUT /settings/scrobbling``), Last.fm's API key and shared secret are service keys.
"""

from __future__ import annotations

import uuid
from typing import Annotated
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import RedirectResponse

from sonara.api.deps import DB, ClientIP, Limiter, OptionalAuth, no_demo, require
from sonara.core.errors import SonaraError
from sonara.core.ratelimit import Limit
from sonara.core.timeutil import utcnow
from sonara.models import ScrobbleAccount, User
from sonara.schemas.scrobbling import (
    AccountChangeIn,
    AccountOut,
    AuthorizeOut,
    ConnectIn,
    NotSentOut,
    RetryIn,
    RetryOut,
    ScrobblingChangeIn,
    ScrobblingOut,
    ServiceOut,
)
from sonara.services.insights import preferences as insights_preferences
from sonara.services.scrobble import accounts, config, registry
from sonara.services.scrobble.clients.lastfm import LastfmClient

router = APIRouter(prefix="/scrobbling", tags=["scrobbling"])
Listener = Annotated[User, Depends(require("library.stream"))]
_NO_DEMO = [Depends(no_demo("account"))]
PAGE = "/settings/integrations/scrobbling"


def _services(db: DB, user: User) -> list[ServiceOut]:
    cfg = config.settings(db)
    key = LastfmClient.server_keys() is not None
    return [
        ServiceOut(id=registry.LISTENBRAINZ, name="ListenBrainz", available=cfg.enabled and cfg.listenbrainz,
                   reason=None if cfg.enabled and cfg.listenbrainz else "off"),
        ServiceOut(id="custom", name="Your own server", available=cfg.enabled and cfg.custom_servers,
                   reason=None if cfg.enabled and cfg.custom_servers else "off"),
        ServiceOut(id=registry.LASTFM, name="Last.fm", available=cfg.enabled and cfg.lastfm and key,
                   reason="off" if not (cfg.enabled and cfg.lastfm) else None if key else "no_server_key"),
    ]  # fmt: skip


def _out(db: DB, user: User) -> ScrobblingOut:
    cfg, rows = config.settings(db), accounts.of(db, user)
    counts, now = accounts.counts(db, rows), utcnow()
    return ScrobblingOut(
        enabled=cfg.enabled, services=_services(db, user), max_accounts=registry.MAX_ACCOUNTS,
        history_enabled=user.history_enabled,
        share_while_history_off=insights_preferences.get(db, user).share_plays_with_services,
        accounts=[AccountOut.of(a, accounts.state(a, cfg, now), counts[a.id]) for a in rows],
    )  # fmt: skip


def _account(db: DB, row: ScrobbleAccount) -> AccountOut:
    return AccountOut.of(row, accounts.state(row, config.settings(db)), accounts.counts(db, [row])[row.id])


@router.get("", response_model=ScrobblingOut, dependencies=_NO_DEMO)
def overview(db: DB, user: Listener) -> ScrobblingOut:
    """What this server offers, and your accounts with what was sent, what waits and what is wrong."""
    return _out(db, user)


@router.patch("", response_model=ScrobblingOut, dependencies=_NO_DEMO)
def change_mine(body: ScrobblingChangeIn, db: DB, user: Listener) -> ScrobblingOut:
    """Whether your accounts (and modules) get your plays while Sonara's own history is off."""
    insights_preferences.update(db, user, {"share_plays_with_services": body.share_while_history_off})
    return _out(db, user)


@router.post(
    "/listenbrainz", response_model=AccountOut, status_code=status.HTTP_201_CREATED, dependencies=_NO_DEMO
)
def connect_listenbrainz(
    body: ConnectIn, db: DB, user: Listener, ip: ClientIP, limiter: Limiter, response: Response
) -> AccountOut:
    """Connect ListenBrainz with your user token, or a server that speaks its protocol at ``address``. The token is
    checked there first. 200 when it replaced the token of an account you have already."""
    # every attempt asks another server: not a way to try tokens or addresses out
    limiter.consume(Limit(f"scrobbling:connect:{user.id}", 20, 600))
    row, created = accounts.connect_listenbrainz(
        db, user, token=body.token.get_secret_value(), address=body.address, ip=ip
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    return _account(db, row)


@router.post("/lastfm/authorize", response_model=AuthorizeOut, dependencies=_NO_DEMO)
def authorize_lastfm(request: Request, db: DB, user: Listener) -> AuthorizeOut:
    """Last.fm's sign-in page for this server. The browser comes back to ``GET /scrobbling/lastfm/callback``."""
    return AuthorizeOut(
        authorize_url=accounts.start_lastfm(
            db, user, origin=request.headers.get("origin"), host=request.headers.get("host")
        )
    )


@router.get("/lastfm/callback", include_in_schema=False)
def lastfm_callback(
    db: DB,
    ctx: OptionalAuth,
    ip: ClientIP,
    token: Annotated[str | None, Query(max_length=200)] = None,
    state: Annotated[str | None, Query(max_length=200)] = None,
) -> Response:
    """Where Last.fm sends the browser back: connects the account and returns to the settings page."""
    if ctx is None:
        return RedirectResponse(f"/login?next={quote(PAGE)}", status_code=status.HTTP_303_SEE_OTHER)
    try:
        accounts.complete_lastfm(db, ctx.user, token=token, state=state, ip=ip)
    except SonaraError as exc:
        return RedirectResponse(
            f"{PAGE}?lastfm=error&message={quote(exc.message[:300])}", status_code=status.HTTP_303_SEE_OTHER
        )
    return RedirectResponse(f"{PAGE}?lastfm=connected", status_code=status.HTTP_303_SEE_OTHER)


@router.patch("/accounts/{account_id}", response_model=AccountOut, dependencies=_NO_DEMO)
def change_account(account_id: uuid.UUID, body: AccountChangeIn, db: DB, user: Listener) -> AccountOut:
    """The account's switches. They decide about plays from now on; what waits already is still sent."""
    values = {k: v for k, v in body.model_dump(exclude_unset=True).items() if v is not None}
    return _account(db, accounts.change(db, user, account_id, values))


@router.post("/accounts/{account_id}/check", response_model=AccountOut, dependencies=_NO_DEMO)
def try_again(account_id: uuid.UUID, db: DB, user: Listener, limiter: Limiter) -> AccountOut:
    """Don't wait any longer: check the sign-in and send what waits now."""
    limiter.consume(Limit(f"scrobbling:check:{user.id}", 20, 600))
    return _account(db, accounts.recheck(db, user, account_id))


@router.get("/accounts/{account_id}/not-sent", response_model=list[NotSentOut], dependencies=_NO_DEMO)
def not_sent(
    account_id: uuid.UUID, db: DB, user: Listener, limit: Annotated[int, Query(ge=1, le=200)] = 50
) -> list[NotSentOut]:
    """The latest plays (and loved tracks) the service didn't take, each with the reason. Kept for 30 days."""
    row = accounts.get(db, user, account_id)
    return [NotSentOut.of(item, row) for item in accounts.not_sent(db, row, limit=limit)]


@router.post("/accounts/{account_id}/retry", response_model=RetryOut, dependencies=_NO_DEMO)
def retry(account_id: uuid.UUID, body: RetryIn, db: DB, user: Listener, limiter: Limiter) -> RetryOut:
    """Send once more what wasn't sent: the named ones, or the latest 500."""
    limiter.consume(Limit(f"scrobbling:retry:{user.id}", 20, 600))
    return RetryOut(**accounts.retry(db, user, account_id, body.ids))


@router.delete(
    "/accounts/{account_id}", status_code=status.HTTP_204_NO_CONTENT, response_class=Response,
    dependencies=_NO_DEMO,
)  # fmt: skip
def disconnect(account_id: uuid.UUID, db: DB, user: Listener, ip: ClientIP) -> Response:
    """Forget the account, its sign-in and what waits for it. Plays the service has already stay there."""
    accounts.disconnect(db, user, account_id, ip=ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
