"""ASGI application factory."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from starlette.types import Receive, Scope, Send

from sonara import __version__
from sonara.api.connect_ws import router as connect_router
from sonara.api.events_api import router as events_router
from sonara.api.subsonic import router as subsonic_router
from sonara.api.v1 import router as v1_router
from sonara.api.visualizer_ws import router as visualizer_socket_router
from sonara.core import garbage
from sonara.core.config import get_settings
from sonara.core.errors import install_error_handlers
from sonara.core.ids import uuid7
from sonara.core.logging import configure_logging, request_id_var
from sonara.core.timeutil import utcnow
from sonara.services.visualizer.lights import runtime as lights

logger = logging.getLogger("sonara.api")


def _system_started() -> None:
    """Tell modules and webhooks that Sonara started (once per minute across API processes; best effort)."""
    try:
        from sonara.core.redis import get_redis
        from sonara.db.session import session_scope
        from sonara.services import hooks

        if not get_redis().set("hooks:system.started", "1", nx=True, ex=60):
            return
        with session_scope() as db:
            hooks.emit(db, "system.started", {"version": __version__})
    except Exception:
        logger.debug("system.started was not announced", exc_info=True)


class _ApiCORSMiddleware(CORSMiddleware):
    """``SONARA_CORS_ORIGINS`` for Sonara's own API. ``/rest`` (Subsonic apps, which run on any origin and never use
    cookies there) answers CORS itself with ``Access-Control-Allow-Origin: *``."""

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and (scope["path"] == "/rest" or scope["path"].startswith("/rest/")):
            await self.app(scope, receive, send)
            return
        await super().__call__(scope, receive, send)


def create_app() -> FastAPI:
    settings = get_settings()
    configure_logging(settings.log_level, settings.log_format)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        _system_started()
        garbage.settle()
        lights.begin()  # lamps that follow the music (Visualizer)
        yield
        await asyncio.to_thread(lights.finish)

    app = FastAPI(
        lifespan=lifespan,
        title="Sonara API",
        version=__version__,
        description="Self-hosted music streaming and library management. Your music. Your server. Your rules.",
        docs_url="/api/docs",
        redoc_url=None,
        openapi_url="/api/openapi.json",
    )
    app.state.started_at = utcnow()
    install_error_handlers(app)

    if settings.cors_origins:
        app.add_middleware(
            _ApiCORSMiddleware,
            allow_origins=settings.cors_origins,
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
            allow_headers=["Content-Type", "X-CSRF-Token", "Authorization", "Range"],
        )

    @app.middleware("http")
    async def request_context(
        request: Request, call_next: Callable[[Request], Awaitable[Response]]
    ) -> Response:
        incoming = request.headers.get("x-request-id", "")
        rid = incoming if 8 <= len(incoming) <= 64 and incoming.isascii() else str(uuid7())
        request.state.request_id = rid
        token = request_id_var.set(rid)
        try:
            response = await call_next(request)
        finally:
            request_id_var.reset(token)
        response.headers["X-Request-ID"] = rid
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        if request.url.path.startswith("/api/v1/") and "cache-control" not in response.headers:
            response.headers["Cache-Control"] = "no-store"
        return response

    app.include_router(v1_router)
    app.include_router(connect_router)  # /ws/connect
    app.include_router(visualizer_socket_router)  # /ws/visualizer
    app.include_router(events_router)  # /api/v1/ws and /api/v1/events
    app.include_router(subsonic_router)  # /rest (Subsonic apps, Phase 39)
    return app
