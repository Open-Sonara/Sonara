"""Shared pieces of the Visualizer's routers (``api/v1/visualizer*.py``; Phase 44): who may call, how large a body may be, rate
limits and what answers look like. Foundation-owned; builders import, never edit.

**Who.** Take one of these as a parameter; the first two answer 409 ``visualizer_disabled`` while the Visualizer is off for the
server or for the person (``details.reason``: ``server``, ``person``):

* :data:`VizUser`: anyone who may play music (``library.stream``): looking, choosing, their own settings.
* :data:`VizEditor`: who may also make things (``visualizer.use``): presets, collections, rules, timelines, overlays.
* :data:`VizPerson`: like the first, but also while it's off (settings, so somebody can turn it on again).
* :data:`VizManager`: an administrator (``system.manage``), signed in, never by an API key: lights. Also while it's off.

Demo guests can make presets and look at everything, but upload, share and connect nothing: ``refuse_demo(user, feature)``
with ``uploads``, ``public_sharing`` or ``lights`` first in such a route.

**Bodies.** Every route of :func:`visualizer_router` reads at most ``registry.BODY_SMALL`` bytes (413 ``payload_too_large``)
and refuses lists in lists without end (422) before anything is parsed. One that takes more says so, under the route's own
decorator::

    @router.post("/presets")
    @body_limit(registry.BODY_DOCUMENT)
    def visualizer_preset_create(…): …

**Limits**, all per person: :func:`limit_reads` (120 a minute: what works something out), :func:`limit_writes` (60 a minute),
:func:`limit_imports` (30 an hour), :func:`limit_images` (60 an hour).

**API keys** reach only what ``services/api_keys.py`` lists: GET of presets, collections, palette and analysis.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Coroutine
from typing import Annotated, Any

from fastapi import APIRouter, Depends, Request, Response
from fastapi.routing import APIRoute
from sqlalchemy.orm import Session

from sonara.api.deps import DB, Auth, Limiter, require
from sonara.api.timemachine_common import next_time_cursor, obj, out, time_cursor
from sonara.core.errors import Forbidden, PayloadTooLarge, ValidationFailed, VisualizerDisabled
from sonara.core.ratelimit import Limit, RateLimiter
from sonara.models import User
from sonara.services import demo
from sonara.services.visualizer import config, preferences, registry

__all__ = [
    "MAX_DEPTH",
    "OFF_PERSON",
    "OFF_SERVER",
    "VizEditor",
    "VizManager",
    "VizPerson",
    "VizReader",
    "VizUser",
    "body_limit",
    "check_enabled",
    "limit_images",
    "limit_imports",
    "limit_reads",
    "limit_writes",
    "next_time_cursor",
    "obj",
    "out",
    "refuse_demo",
    "time_cursor",
    "visualizer_router",
]

OFF_SERVER = "The Visualizer is turned off on this server."
OFF_PERSON = "You turned the Visualizer off. You can turn it on again in your settings."
MAX_DEPTH = 40  # of objects and lists in a body; a real document has about ten

# Strings are taken out whole (a broken one to its end), so brackets inside them don't count
_STRINGS = re.compile(
    rb'"(?:[^"\\]++|\\.)*+"?', re.DOTALL
)  # an unclosed string runs to the end, as for the parser
_NOT_BRACKETS = bytes(code for code in range(256) if code not in b"[]{}")
_LIMIT = "_visualizer_body_limit"


# --- bodies ---------------------------------------------------------------------------------------------------------------


def body_limit[F: Callable[..., Any]](size: int) -> Callable[[F], F]:
    """The largest body of a route, in bytes (without it: ``registry.BODY_SMALL``)."""

    def mark(endpoint: F) -> F:
        setattr(endpoint, _LIMIT, size)
        return endpoint

    return mark


def too_deep(body: bytes) -> bool:
    """Whether JSON goes deeper than :data:`MAX_DEPTH`: Python's parser would run out of stack on it.

    It runs on the event loop for every body, so no step goes through Python byte by byte (a loop over 3 MB of ``{}``
    took seconds): strings go in one ``re.sub``, everything but brackets in one ``translate``, the depth is a sum."""
    import numpy as np

    brackets = _STRINGS.sub(b"", body).translate(None, _NOT_BRACKETS)
    if len(brackets) <= MAX_DEPTH:
        return False
    codes = np.frombuffer(brackets, dtype=np.uint8)
    steps = np.where((codes == 0x5B) | (codes == 0x7B), 1, -1).astype(np.int32)
    return bool(np.cumsum(steps).max() > MAX_DEPTH)


class _GuardedRoute(APIRoute):
    """Checks size and depth of a body before it's parsed. Whether the caller may call at all is asked afterwards, as
    everywhere, so what is read here has to be small enough for anybody to send."""

    def get_route_handler(self) -> Callable[[Request], Coroutine[Any, Any, Response]]:
        handle = super().get_route_handler()
        most = int(getattr(self.endpoint, _LIMIT, registry.BODY_SMALL))

        async def guarded(request: Request) -> Response:
            if request.method in ("GET", "HEAD", "DELETE"):
                return await handle(request)
            too_large = PayloadTooLarge("This is too large.", details={"max_bytes": most})
            declared = request.headers.get("content-length", "")
            if declared.isdigit() and int(declared) > most:
                raise too_large
            chunks, size = [], 0
            async for chunk in request.stream():
                size += len(chunk)
                if size > most:
                    raise too_large
                chunks.append(chunk)
            body = b"".join(chunks)
            kind = request.headers.get("content-type", "").lower()
            if not kind.startswith(("multipart/", "image/")) and too_deep(body):
                raise ValidationFailed({"body": ["has lists or objects in each other without end"]})
            request._body = body  # what ``Request.body`` and the route's own parsing return
            return await handle(request)

        return guarded


def visualizer_router() -> APIRouter:
    """An ``APIRouter`` under ``/visualizer`` (tag ``visualizer``) whose bodies are guarded."""
    return APIRouter(prefix="/visualizer", tags=["visualizer"], route_class=_GuardedRoute)


# --- who may call ---------------------------------------------------------------------------------------------------------


def check_enabled(db: Session, user: User | None = None) -> None:
    """Raise VisualizerDisabled (409) while the Visualizer is off for the server or for ``user``. Pages without an account
    (overlays) call it themselves, with the owner of what they show."""
    if not config.enabled(db):
        raise VisualizerDisabled(OFF_SERVER, details={"reason": "server"})
    if user is not None and not preferences.get(db, user).enabled:
        raise VisualizerDisabled(OFF_PERSON, details={"reason": "person"})


def _reader(db: DB, user: Annotated[User, Depends(require(registry.READ))]) -> User:
    check_enabled(db, user)
    return user


def _editor(db: DB, user: Annotated[User, Depends(require(registry.READ, registry.USE))]) -> User:
    check_enabled(db, user)
    return user


def _manager(ctx: Auth) -> User:
    if ctx.api_key is not None:
        raise Forbidden("API keys can't do this. Sign in instead.", details={"api_key": True})
    return require(registry.MANAGE)(ctx)


VizPerson = Annotated[User, Depends(require(registry.READ))]
VizUser = Annotated[User, Depends(_reader)]
VizEditor = Annotated[User, Depends(_editor)]
VizManager = Annotated[User, Depends(_manager)]


def refuse_demo(user: User, feature: str) -> None:
    """403 ``demo_restricted`` for a demo guest: ``uploads``, ``public_sharing`` or ``lights``."""
    demo.refuse(user, feature)


# --- rate limits (decisions §5) -------------------------------------------------------------------------------------------


def limit_reads(limiter: RateLimiter, user: User) -> None:
    """What works something out (lists, picks, palettes): 120 a minute per person."""
    limiter.consume(Limit(f"visualizer-read:{user.id}", 120, 60))


def limit_writes(limiter: RateLimiter, user: User) -> None:
    """Saving something: 60 a minute per person."""
    limiter.consume(Limit(f"visualizer-write:{user.id}", 60, 60))


def limit_imports(limiter: RateLimiter, user: User) -> None:
    """Files of presets, collections and timelines: 30 an hour per person."""
    limiter.consume(Limit(f"visualizer-import:{user.id}", 30, 3600))


def limit_images(limiter: RateLimiter, user: User) -> None:
    """Uploading pictures: 60 an hour per person."""
    limiter.consume(Limit(f"visualizer-image:{user.id}", 60, 3600))


def _limited_reader(user: VizUser, limiter: Limiter) -> User:
    limit_reads(limiter, user)
    return user


#: :data:`VizUser` with :func:`limit_reads` on it
VizReader = Annotated[User, Depends(_limited_reader)]
