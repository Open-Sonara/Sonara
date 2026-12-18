"""Public, unauthenticated endpoints: shared Now Playing by handle, widgets and signed artwork.

Everything here is off until a user turns it on, rate limited per address, and shows only what the user chose
to share: no device details, file paths or server internals.
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import AsyncIterator
from typing import Annotated, Any

from fastapi import APIRouter, Query, Request, Response
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, StreamingResponse
from starlette.concurrency import run_in_threadpool

from sonara.api.deps import DB, ClientIP, Limiter
from sonara.core.config import get_settings
from sonara.core.errors import NotFound
from sonara.core.ratelimit import Limit
from sonara.db.session import get_sessionmaker
from sonara.models import Artwork
from sonara.schemas.insights_sharing import PublicStatisticsOut
from sonara.services import now_playing, widgets

router = APIRouter(prefix="/public", tags=["public"])
PER_IP = 240  # requests per minute from one address
SSE_HEARTBEAT_S = 25


def _limit(limiter: Limiter, ip: str | None, scope: str) -> None:
    limiter.consume(Limit(f"public:{scope}:{ip or 'unknown'}", PER_IP, 60))


def _api_base(request: Request) -> str:
    base = (get_settings().public_url or "").rstrip("/")
    return f"{base}/api/v1" if base else "/api/v1"


@router.get("/users/{handle}/now-playing")
def user_now_playing(handle: str, db: DB, limiter: Limiter, ip: ClientIP) -> dict[str, Any]:
    _limit(limiter, ip, "user")
    user, row = now_playing.by_handle(db, handle)
    return now_playing.now_playing(db, user, public=True, row=row)


@router.get("/users/{handle}/recently-played")
def user_recently_played(handle: str, db: DB, limiter: Limiter, ip: ClientIP,
                         limit: Annotated[int, Query(ge=1, le=50)] = 20) -> dict[str, Any]:  # fmt: skip
    _limit(limiter, ip, "user")
    user, row = now_playing.by_handle(db, handle)
    if not row.history:
        raise NotFound("This listener doesn't share their history.")
    return {"items": now_playing.recently_played(db, user, public=True, row=row, limit=limit)}


@router.get("/users/{handle}/statistics")
def user_statistics(
    handle: str, db: DB, limiter: Limiter, ip: ClientIP, response: Response
) -> PublicStatisticsOut:
    """What a listener shares of their statistics: the last 30 days (Settings > Public profile), and in ``insights`` what they
    turned on for their Insights profile."""
    _limit(limiter, ip, "user")
    user, row = now_playing.by_handle(db, handle)
    found = now_playing.shared_statistics(db, user, row)
    response.headers["Cache-Control"] = "no-store"
    return PublicStatisticsOut.model_validate(found)


@router.get("/users/{handle}/now-playing.svg")
def user_now_playing_svg(handle: str, db: DB, limiter: Limiter, ip: ClientIP) -> Response:
    _limit(limiter, ip, "user")
    user, row = now_playing.by_handle(db, handle)
    current = now_playing.now_playing(db, user, public=True, row=row)
    payload = {"now_playing": current, "last_played": None, "options": widgets.WidgetOptions().model_dump()}
    return Response(widgets.svg(db, payload), media_type="image/svg+xml",
                    headers={"Cache-Control": "no-cache, max-age=0", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:"})  # fmt: skip


@router.get("/artwork/{artwork_id}", response_class=FileResponse)
def signed_artwork(artwork_id: uuid.UUID, db: DB, limiter: Limiter, ip: ClientIP,
                   sig: Annotated[str, Query(max_length=64)], size: Annotated[int | None, Query(ge=16, le=1024)] = 300) -> FileResponse:  # fmt: skip
    """Artwork for public pages and widgets; links are signed, so only covers Sonara handed out can be fetched."""
    from sonara.services.library import artwork as artwork_service

    _limit(limiter, ip, "artwork")
    art = db.get(Artwork, artwork_id) if now_playing.verify_artwork(artwork_id, sig) else None
    if art is None:
        raise NotFound("Artwork not found.")
    path, media_type = artwork_service.resolve_file(art, size)
    if not path.is_file():
        raise NotFound("Artwork not found.")
    return FileResponse(path, media_type=media_type, headers={"Cache-Control": "public, max-age=86400"})


# --- widgets ---------------------------------------------------------------------------------------------------------


def _cors(response: Response, widget: Any, origin: str | None) -> None:
    if not widget.allowed_domains:
        response.headers["Access-Control-Allow-Origin"] = "*"
    elif origin and widgets.origin_allowed(widget, origin):
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"


@router.get("/calendar/{token}.ics")
def calendar_feed(token: str, db: DB, limiter: Limiter, ip: ClientIP) -> Response:
    """Sonara Watch (Phase 37, WN): a person's private release calendar (all-day events of releases with a known
    day; no artwork and no stream, download or storage links). Unknown and revoked tokens answer 404 alike."""
    _limit(limiter, ip, "calendar")
    from sonara.services.watch import calendar_feeds

    body = calendar_feeds.ics(db, token)
    return Response(body, media_type="text/calendar; charset=utf-8",
                    headers={"Cache-Control": "private, max-age=900", "X-Content-Type-Options": "nosniff",
                             "Referrer-Policy": "no-referrer"})  # fmt: skip


@router.get("/widgets/{token}.json")
def widget_json(token: str, request: Request, db: DB, limiter: Limiter, ip: ClientIP) -> JSONResponse:
    _limit(limiter, ip, "widget")
    widget = widgets.resolve(db, token)
    response = JSONResponse(widgets.data(db, widget), headers={"Cache-Control": "no-store"})
    _cors(response, widget, request.headers.get("origin"))
    return response


@router.get("/widgets/{token}.svg")
def widget_svg(token: str, db: DB, limiter: Limiter, ip: ClientIP) -> Response:
    _limit(limiter, ip, "widget")
    widget = widgets.resolve(db, token)
    return Response(widgets.svg(db, widgets.data(db, widget)), media_type="image/svg+xml",
                    headers={"Cache-Control": "no-cache, max-age=0", "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; img-src data:"})  # fmt: skip


@router.get("/widgets/{token}.png")
def widget_png(token: str, db: DB, limiter: Limiter, ip: ClientIP) -> Response:
    _limit(limiter, ip, "widget")
    widget = widgets.resolve(db, token)
    return Response(widgets.png(db, widgets.data(db, widget)), media_type="image/png",
                    headers={"Cache-Control": "no-cache, max-age=0"})  # fmt: skip


@router.get("/widgets/{token}.html", response_class=HTMLResponse)
def widget_html(token: str, request: Request, db: DB, limiter: Limiter, ip: ClientIP) -> HTMLResponse:
    """For iframes and OBS browser sources."""
    _limit(limiter, ip, "widget")
    widget = widgets.resolve(db, token)
    page = widgets.html_page(token, widgets.data(db, widget), api_base=_api_base(request))
    csp = (f"default-src 'none'; img-src 'self' data:; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
           f"connect-src 'self'; {widgets.frame_ancestors(widget)}")  # fmt: skip
    return HTMLResponse(page, headers={"Content-Security-Policy": csp, "Cache-Control": "no-cache",
                                       "Referrer-Policy": "no-referrer"})  # fmt: skip


@router.get("/widgets/{token}.js")
def widget_js(token: str, request: Request, db: DB, limiter: Limiter, ip: ClientIP) -> Response:
    _limit(limiter, ip, "widget")
    widgets.resolve(db, token)
    return Response(widgets.script(token, api_base=_api_base(request)), media_type="text/javascript",
                    headers={"Cache-Control": "public, max-age=300"})  # fmt: skip


@router.get("/widgets/{token}/events")
async def widget_events(token: str, request: Request, limiter: Limiter, ip: ClientIP) -> StreamingResponse:
    """Server-sent events with the widget's public Now Playing whenever playback changes (plus heartbeats)."""
    from sonara.services import events

    def load() -> tuple[uuid.UUID, Any, dict[str, Any]]:
        with get_sessionmaker()() as db:
            widget = widgets.resolve(db, token)
            snapshot = widgets.data(db, widget)
            db.commit()
            return widget.user_id, widget, snapshot

    _limit(limiter, ip, "widget-events")
    user_id, widget, snapshot = await run_in_threadpool(load)
    sub = events.Subscriber(user_id=user_id, loop=asyncio.get_running_loop(), channels={"playback"})
    events.bus.add(sub)

    async def stream() -> AsyncIterator[str]:
        try:
            yield "retry: 5000\n\n"
            yield f"event: snapshot\ndata: {json.dumps(snapshot, default=str)}\n\n"
            while not await request.is_disconnected():
                try:
                    await asyncio.wait_for(sub.queue.get(), timeout=SSE_HEARTBEAT_S)
                except TimeoutError:
                    yield ": heartbeat\n\n"
                    continue
                data = await run_in_threadpool(_fresh, token)
                if data is None:
                    break
                yield f"event: now_playing\ndata: {json.dumps(data, default=str)}\n\n"
        finally:
            events.bus.remove(sub)

    headers = {"Cache-Control": "no-store", "X-Accel-Buffering": "no"}
    response = StreamingResponse(stream(), media_type="text/event-stream", headers=headers)
    _cors(response, widget, request.headers.get("origin"))
    return response


def _fresh(token: str) -> dict[str, Any] | None:
    with get_sessionmaker()() as db:
        try:
            widget = widgets.resolve(db, token)
        except NotFound:
            return None
        data = widgets.data(db, widget)
        db.commit()
        return data
