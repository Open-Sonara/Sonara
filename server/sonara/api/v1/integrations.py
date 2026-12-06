"""Spotify account connection (OAuth with PKCE) and Spotify playlist access (metadata only)."""

from __future__ import annotations

import uuid
from typing import Annotated, Literal
from urllib.parse import quote

from fastapi import APIRouter, Depends, Query, Request, Response, status
from fastapi.responses import RedirectResponse
from pydantic import Field

from sonara.api.deps import DB, ClientIP, CurrentUser, OptionalAuth, no_demo, require
from sonara.core.errors import SonaraError, ValidationFailed
from sonara.models import User
from sonara.providers import spotify
from sonara.schemas.common import Items, Schema
from sonara.services import spotify as svc
from sonara.services.imports import in_sonara

router = APIRouter(prefix="/integrations/spotify", tags=["integrations"])
Importer = Annotated[User, Depends(require("imports.create"))]


class SpotifyAccountOut(Schema):
    display_name: str
    external_user_id: str
    status: str
    last_error: str | None


class SpotifyStatusOut(Schema):
    configured: bool
    redirect_uri: str | None
    connected: bool
    account: SpotifyAccountOut | None
    scopes: list[str]


class AuthorizeOut(Schema):
    authorize_url: str


class CompleteIn(Schema):
    url: str = Field(min_length=10, max_length=4096)


class InSonaraOut(Schema):
    """A listed playlist this person already brought into Sonara (see ``services/imports/in_sonara.py``)."""

    status: Literal["monitored", "imported", "importing"]
    # The Sonara playlist's name; without a playlist yet (or any more), the import's or the subscription's name.
    name: str
    playlist_id: uuid.UUID | None
    import_id: uuid.UUID | None
    subscription_id: uuid.UUID | None

    @classmethod
    def of(cls, found: in_sonara.InSonara | None) -> InSonaraOut | None:
        if found is None:
            return None
        return cls(status=found.status, name=found.name, playlist_id=found.playlist_id, import_id=found.import_id,
                   subscription_id=found.subscription_id)  # fmt: skip


class SpotifyPlaylistOut(Schema):
    id: str
    name: str
    owner_name: str
    is_owner: bool
    collaborative: bool
    track_count: int | None
    image_url: str | None
    url: str
    can_monitor: bool
    in_sonara: InSonaraOut | None = None


def _status(db: DB, user: User) -> SpotifyStatusOut:
    cfg = svc.config(db)
    acct = svc.account(db, user)
    return SpotifyStatusOut(
        configured=cfg is not None,
        redirect_uri=cfg.redirect_uri if cfg else None,
        connected=acct is not None and acct.status == "connected",
        account=SpotifyAccountOut(
            display_name=acct.display_name,
            external_user_id=acct.external_user_id,
            status=acct.status,
            last_error=acct.last_error,
        )
        if acct
        else None,
        scopes=list(spotify.SCOPES),
    )


@router.get("", response_model=SpotifyStatusOut)
def spotify_status(db: DB, user: CurrentUser) -> SpotifyStatusOut:
    return _status(db, user)


@router.post("/authorize", response_model=AuthorizeOut, dependencies=[Depends(no_demo("account"))])
def authorize(db: DB, user: Importer) -> AuthorizeOut:
    return AuthorizeOut(authorize_url=svc.start_authorization(db, user))


@router.get("/callback", include_in_schema=False)
def callback(
    request: Request,
    db: DB,
    ctx: OptionalAuth,
    ip: ClientIP,
    code: Annotated[str | None, Query(max_length=2048)] = None,
    state: Annotated[str | None, Query(max_length=256)] = None,
    error: Annotated[str | None, Query(max_length=256)] = None,
) -> Response:
    """Where Spotify sends the browser back. Completes the connection and returns to the settings page, or to the
    Migration center page the sign-in was started from (its ``return_to``)."""
    del request
    back = svc.pending_return_to(state) or "/settings/integrations"
    joiner = "&" if "?" in back else "?"
    if ctx is None:
        return RedirectResponse(f"/login?next={quote(back)}", status_code=status.HTTP_303_SEE_OTHER)
    try:
        svc.complete_authorization(db, ctx.user, code=code, state=state, error=error, ip=ip)
    except (SonaraError, spotify.SpotifyError) as exc:
        message = getattr(exc, "message", None) or str(exc)
        return RedirectResponse(
            f"{back}{joiner}spotify=error&message={quote(message[:300])}",
            status_code=status.HTTP_303_SEE_OTHER,
        )
    return RedirectResponse(f"{back}{joiner}spotify=connected", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/complete", response_model=SpotifyStatusOut, dependencies=[Depends(no_demo("account"))])
def complete(body: CompleteIn, db: DB, user: Importer, ip: ClientIP) -> SpotifyStatusOut:
    """Paste flow: the browser couldn't reach the redirect address, so the user pastes it here."""
    code, state, error = spotify.parse_redirect(body.url)
    try:
        svc.complete_authorization(db, user, code=code, state=state, error=error, ip=ip)
    except spotify.SpotifyError as exc:
        raise ValidationFailed({"url": [str(exc)]}) from exc
    return _status(db, user)


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
def disconnect(db: DB, user: CurrentUser, ip: ClientIP) -> Response:
    svc.disconnect(db, user, ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/playlists", response_model=Items[SpotifyPlaylistOut])
def my_playlists(db: DB, user: Importer) -> Items[SpotifyPlaylistOut]:
    client = svc.client_for(db, user.id)
    try:
        me_id = str(client.me().get("id", ""))
        playlists = client.my_playlists()
    except spotify.SpotifyAuthError as exc:
        svc.mark_broken(user.id, str(exc))
        raise ValidationFailed({"spotify": [str(exc)]}) from exc
    except spotify.SpotifyError as exc:
        raise ValidationFailed({"spotify": [str(exc)]}) from exc
    known = in_sonara.find(db, user, "spotify", [p.id for p in playlists])
    return Items(
        items=[
            SpotifyPlaylistOut(
                id=p.id,
                name=p.name,
                owner_name=p.owner_name,
                is_owner=p.owner_id == me_id,
                collaborative=p.collaborative,
                track_count=p.track_count,
                image_url=p.image_url,
                url=p.url,
                can_monitor=p.owner_id == me_id or p.collaborative,
                in_sonara=InSonaraOut.of(known.get(p.id)),
            )
            for p in playlists
        ]
    )
