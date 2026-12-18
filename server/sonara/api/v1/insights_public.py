"""Sonara Insights without an account (Phase 43, builder IF): what a link opens, and cards on other websites
(``/public/insights``). The public profile is ``GET /public/users/{handle}/statistics`` (``api/v1/public.py``).

Every route counts the request against its address before it looks anything up, and asks the owner's switches, permission and
hidden things anew. Whatever is wrong is the same 404: that includes Insights being off, or the answer would tell that the link
was right. Nothing is kept by browsers or proxies, so a link that was taken back is gone at once.
"""

from __future__ import annotations

from typing import Annotated, Any, Literal

from fastapi import APIRouter, Header, Path, Request, Response
from fastapi.responses import HTMLResponse, JSONResponse

from sonara.api.deps import DB, ClientIP, Limiter
from sonara.api.insights_common import limit_public
from sonara.api.v1.public import _api_base as api_base
from sonara.api.v1.public import _cors as cors
from sonara.schemas.insights_sharing import EmbedCard, SharedLinkPage
from sonara.services import widgets
from sonara.services.insights import cards, embeds, links

router = APIRouter(prefix="/public/insights", tags=["insights"])

#: The token stands after ``#`` in the address of the page, which sends it here: no log of any server has it.
Token = Annotated[str | None, Header(alias=links.HEADER)]
Image = Literal["png", "svg"]
EmbedToken = Annotated[str, Path(max_length=200)]

HEADERS = {
    "Cache-Control": "no-store", "Referrer-Policy": "no-referrer", "X-Robots-Tag": "noindex, nofollow",
    "X-Content-Type-Options": "nosniff",
}  # fmt: skip
PICTURE = {**HEADERS, "Content-Security-Policy": "default-src 'none'; img-src data:; style-src 'unsafe-inline'; sandbox"}  # fmt: skip


def _picture(made: cards.Picture) -> Response:
    return Response(made.data, media_type=made.media_type, headers=PICTURE)


@router.get("/link")
def insights_link_open(db: DB, limiter: Limiter, ip: ClientIP, response: Response, token: Token = None) -> SharedLinkPage:  # fmt: skip
    """What the link shows: ``kind`` says which of ``profile``, ``card`` and ``report`` is there."""
    limit_public(limiter, ip)
    page = links.opened(db, token)
    response.headers.update(HEADERS)
    return SharedLinkPage.model_validate(page)


@router.get("/link/card.{image}", response_class=Response)
def insights_link_card(image: Image, db: DB, limiter: Limiter, ip: ClientIP, token: Token = None) -> Response:
    """The picture of the card behind a link."""
    limit_public(limiter, ip)
    return _picture(links.card_picture(db, token, image))


@router.get("/link/charts/{number}.{image}", response_class=Response)
def insights_link_chart(number: int, image: Image, db: DB, limiter: Limiter, ip: ClientIP, dark: bool = False,
                        token: Token = None) -> Response:  # fmt: skip
    """One chart of the report behind a link: ``number`` is its place among all blocks of the report, from 0."""
    limit_public(limiter, ip)
    return _picture(links.chart_picture(db, token, number, image, dark=dark))


# --- cards on other websites ------------------------------------------------------------------------------------------------


@router.get("/embeds/{token}.json", response_model=EmbedCard)
def insights_embed_json(token: EmbedToken, request: Request, db: DB, limiter: Limiter, ip: ClientIP) -> Any:
    """The card as data, for sites that draw it themselves (other sites than the allowed ones can't read it)."""
    limit_public(limiter, ip)
    row, card = embeds.data(db, token)
    response = JSONResponse(EmbedCard.model_validate(card).model_dump(mode="json"), headers=HEADERS)
    cors(response, row, request.headers.get("origin"))
    return response


@router.get("/embeds/{token}.html", response_class=HTMLResponse)
def insights_embed_page(token: EmbedToken, db: DB, limiter: Limiter, ip: ClientIP) -> HTMLResponse:
    """A small page for a frame."""
    limit_public(limiter, ip)
    row, page = embeds.html_page(db, token)
    csp = f"default-src 'none'; img-src 'self'; style-src 'unsafe-inline'; {widgets.frame_ancestors(row)}"
    return HTMLResponse(page, headers={**HEADERS, "Content-Security-Policy": csp})


@router.get("/embeds/{token}.js", response_class=Response)
def insights_embed_script(token: EmbedToken, request: Request, db: DB, limiter: Limiter, ip: ClientIP) -> Response:  # fmt: skip
    """Puts the frame where the script stands."""
    limit_public(limiter, ip)
    return Response(
        embeds.script(db, token, api_base=api_base(request)), media_type="text/javascript", headers=HEADERS
    )


@router.get("/embeds/{token}.{image}", response_class=Response)
def insights_embed_picture(token: EmbedToken, image: Image, db: DB, limiter: Limiter, ip: ClientIP) -> Response:  # fmt: skip
    """The picture (``png`` or ``svg``)."""
    limit_public(limiter, ip)
    return _picture(embeds.picture(db, token, image))
