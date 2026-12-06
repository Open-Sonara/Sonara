"""TIDAL account connection (OAuth with PKCE) and the connected person's own playlists (metadata only)."""

from __future__ import annotations

from typing import Annotated
from urllib.parse import parse_qs, quote, urlsplit

from fastapi import APIRouter, Depends, Query, Response, status
from fastapi.responses import RedirectResponse
from pydantic import Field

from sonara.api.deps import DB, ClientIP, CurrentUser, OptionalAuth, no_demo, require
from sonara.api.v1.integrations import InSonaraOut
from sonara.core.errors import SonaraError, ValidationFailed
from sonara.models import User
from sonara.providers.catalog import tidal
from sonara.providers.catalog.base import AuthRequired, ProviderError
from sonara.schemas.common import Items, Schema
from sonara.services import tidal_account as svc
from sonara.services.imports import in_sonara

router = APIRouter(prefix="/integrations/tidal", tags=["integrations"])
Importer = Annotated[User, Depends(require("imports.create"))]


class TidalAccountOut(Schema):
    display_name: str
    external_user_id: str
    status: str
    last_error: str | None


class TidalStatusOut(Schema):
    configured: bool
    redirect_uri: str
    connected: bool
    account: TidalAccountOut | None
    scopes: list[str]


class AuthorizeOut(Schema):
    authorize_url: str


class CompleteIn(Schema):
    url: str = Field(min_length=10, max_length=4096)


class TidalPlaylistOut(Schema):
    id: str
    name: str
    description: str
    track_count: int | None
    image_url: str | None
    url: str
    in_sonara: InSonaraOut | None = None


def _status(db: DB, user: User) -> TidalStatusOut:
    row = svc.account(db, user)
    return TidalStatusOut(
        configured=svc.configured(), redirect_uri=svc.redirect_uri(db),
        connected=row is not None and row.status == "connected",
        account=TidalAccountOut(display_name=row.display_name, external_user_id=row.external_user_id, status=row.status,
                                last_error=row.last_error) if row else None,
        scopes=list(tidal.USER_SCOPES),
    )  # fmt: skip


@router.get("", response_model=TidalStatusOut)
def tidal_status(db: DB, user: CurrentUser) -> TidalStatusOut:
    return _status(db, user)


@router.post("/authorize", response_model=AuthorizeOut, dependencies=[Depends(no_demo("account"))])
def authorize(db: DB, user: Importer) -> AuthorizeOut:
    return AuthorizeOut(authorize_url=svc.start_authorization(db, user))


def _complete(
    db: DB, user: User, code: str | None, state: str | None, error: str | None, ip: str | None
) -> None:
    try:
        svc.complete_authorization(db, user, code=code, state=state, error=error, ip=ip)
    except ProviderError as exc:
        raise ValidationFailed({"tidal": [str(exc)]}) from exc


@router.get("/callback", include_in_schema=False)
def callback(
    db: DB,
    ctx: OptionalAuth,
    ip: ClientIP,
    code: Annotated[str | None, Query(max_length=2048)] = None,
    state: Annotated[str | None, Query(max_length=256)] = None,
    error: Annotated[str | None, Query(max_length=256)] = None,
) -> Response:
    """Where TIDAL sends the browser back. Completes the connection and returns to the settings page, or to the
    Migration center page the sign-in was started from (its ``return_to``)."""
    back = svc.pending_return_to(state) or "/settings/integrations"
    joiner = "&" if "?" in back else "?"
    if ctx is None:
        return RedirectResponse(f"/login?next={quote(back)}", status_code=status.HTTP_303_SEE_OTHER)
    try:
        _complete(db, ctx.user, code, state, error, ip)
    except SonaraError as exc:
        return RedirectResponse(f"{back}{joiner}tidal=error&message={quote(exc.message[:300])}",
                                status_code=status.HTTP_303_SEE_OTHER)  # fmt: skip
    return RedirectResponse(f"{back}{joiner}tidal=connected", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/complete", response_model=TidalStatusOut, dependencies=[Depends(no_demo("account"))])
def complete(body: CompleteIn, db: DB, user: Importer, ip: ClientIP) -> TidalStatusOut:
    """Paste flow: the browser couldn't reach the redirect address, so the person pastes it here."""
    query = parse_qs(urlsplit(body.url.strip()).query)

    def first(key: str) -> str | None:
        values = query.get(key)
        return values[0] if values else None

    _complete(db, user, first("code"), first("state"), first("error"), ip)
    return _status(db, user)


@router.delete("", status_code=status.HTTP_204_NO_CONTENT)
def disconnect(db: DB, user: CurrentUser, ip: ClientIP) -> Response:
    svc.disconnect(db, user, ip)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/playlists", response_model=Items[TidalPlaylistOut])
def my_playlists(db: DB, user: Importer) -> Items[TidalPlaylistOut]:
    """Your own TIDAL playlists; import one with POST /integrations/import and its url."""
    client = svc.client_for(db, user)
    try:
        playlists = client.my_playlists()
    except AuthRequired as exc:
        svc.mark_broken(user.id, str(exc))
        raise ValidationFailed({"tidal": [str(exc)]}) from exc
    except ProviderError as exc:
        raise ValidationFailed({"tidal": [str(exc)]}) from exc
    known = in_sonara.find(db, user, "tidal", [p.id for p in playlists])
    return Items(items=[TidalPlaylistOut(id=p.id, name=p.name, description=p.description, track_count=p.total,
                                         image_url=p.artwork_url, url=p.url or "",
                                         in_sonara=InSonaraOut.of(known.get(p.id))) for p in playlists])  # fmt: skip
