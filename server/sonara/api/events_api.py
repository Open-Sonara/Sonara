"""Real-time events: WebSocket ``/api/v1/ws`` and server-sent events ``/api/v1/events``.

Authentication: the session cookie (browsers, same origin only), ``Authorization: Bearer`` with a session token or
an API key (channels need the matching ``…:read`` scope), or ``?widget=wgt_…`` for public Now Playing only.

Protocol (WebSocket, JSON text frames):

* server → ``hello`` ``{ version, seq, heartbeat_s, reconnect: { min_ms, max_ms } }`` and ``snapshot``
  ``{ now_playing }``; then events ``{ id, type, version, ts, seq, session_id, payload }``, ``ping`` every
  ``heartbeat_s`` seconds, ``resync`` when events were missed (fetch state again), ``error``.
* client → ``subscribe`` ``{ channels: [playback|library|playlist|download|workspace|collection|quality|watch|migration|
  vault|timemachine|blend|insights|visualizer], since? }`` (replays newer events),
  ``ping``. More than ``RATE_LIMIT`` messages in ``RATE_WINDOW_S`` seconds closes the socket (1008).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import time
import uuid
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Annotated, Any

from fastapi import APIRouter, Header, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from starlette.concurrency import run_in_threadpool

from sonara.api.connect_ws import origin_allowed
from sonara.api.deps import Auth, extract_token
from sonara.core.errors import Forbidden
from sonara.core.net import client_ip
from sonara.db.session import get_sessionmaker
from sonara.models import User
from sonara.services import api_keys, events, now_playing, widgets
from sonara.services import auth as auth_service

router = APIRouter(prefix="/api/v1", tags=["events"])
HEARTBEAT_S = 25
MAX_PER_USER = 10
RATE_WINDOW_S, RATE_LIMIT = 10.0, 60
REVALIDATE_S = 60.0
CHANNEL_PERMISSIONS = {"playback": "library.stream", "library": "library.view", "playlist": "library.view",
                       "download": "acquisition.request", "workspace": "library.view",
                       "collection": "collections.use", "quality": "quality.use",
                       "watch": "library.stream", "migration": "migration.use",
                       "vault": "vault.use", "timemachine": "library.stream",
                       "blend": "library.stream", "insights": "library.stream",
                       "visualizer": "library.stream"}  # fmt: skip
UNAUTHENTICATED, FORBIDDEN, TOO_MANY = 4401, 4403, 4429


@dataclass(slots=True)
class Identity:
    user_id: uuid.UUID
    allowed: set[str] = field(default_factory=set)  # channels this connection may subscribe to
    widget_token: str | None = None
    # What it was opened with, to ask again whether that still holds
    token: str | None = field(default=None, repr=False)
    via_cookie: bool = False


def _channels(permissions: set[str], scopes: list[str] | None) -> set[str]:
    out = set()
    for channel, permission in CHANNEL_PERMISSIONS.items():
        if permission not in permissions:
            continue
        if scopes is not None and events.CHANNEL_SCOPES[channel] not in scopes:
            continue
        out.add(channel)
    return out


def identify(token: str | None, via_cookie: bool, widget: str | None, ip: str | None) -> Identity | None:
    with get_sessionmaker()() as db:
        if widget:
            try:
                w = widgets.resolve(db, widget)
            except Exception:
                return None
            db.commit()
            return Identity(user_id=w.user_id, allowed={"playback"}, widget_token=widget)
        if not token:
            return None
        if not via_cookie and api_keys.is_key(token):
            key = api_keys.resolve(db, token)
            if key is None:
                return None
            user = db.get(User, key.user_id)
            if user is None:
                return None
            db.commit()
            return Identity(
                user_id=user.id, allowed=_channels(set(user.permission_codes), list(key.scopes)), token=token
            )
        session = auth_service.resolve_session(db, token, ip_address=ip)
        if session is None:
            return None
        db.commit()
        return Identity(user_id=session.user.id, allowed=_channels(set(session.user.permission_codes), None),
                        token=token, via_cookie=via_cookie)  # fmt: skip


def _still_valid(identity: Identity, sub: events.Subscriber) -> bool:
    """Whether the session, the key or the widget it was opened with still works. Channels its account may no longer follow
    are taken away."""
    now = identify(identity.token, identity.via_cookie, identity.widget_token, None)
    if now is None or now.user_id != identity.user_id:
        return False
    identity.allowed = now.allowed
    if not sub.channels <= now.allowed:
        sub.channels = sub.channels & now.allowed
    return True


def _snapshot(identity: Identity) -> dict[str, Any]:
    with get_sessionmaker()() as db:
        if identity.widget_token:
            try:
                data = widgets.data(db, widgets.resolve(db, identity.widget_token))
            except Exception:
                return {"now_playing": None}
            db.commit()
            return data
        user = db.get(User, identity.user_id)
        if user is None or "playback" not in identity.allowed:
            return {"now_playing": None}
        return {"now_playing": now_playing.now_playing(db, user, public=False)}


@router.websocket("/ws")
async def events_socket(websocket: WebSocket, widget: str | None = None) -> None:
    token, via_cookie = extract_token(websocket)
    if via_cookie and not widget and not origin_allowed(websocket):
        await websocket.close(code=FORBIDDEN)
        return
    identity = await run_in_threadpool(identify, token, via_cookie, widget, client_ip(websocket))
    if identity is None:
        await websocket.close(code=UNAUTHENTICATED)
        return
    if events.bus.count(identity.user_id) >= MAX_PER_USER:
        await websocket.close(code=TOO_MANY)
        return
    await websocket.accept()
    sub = events.Subscriber(user_id=identity.user_id, loop=asyncio.get_running_loop(), channels=set())
    if identity.widget_token:
        sub.channels = {"playback"}
    events.bus.add(sub)
    try:
        await websocket.send_json({"type": "hello", "version": events.VERSION, "seq": events.current_seq(identity.user_id),
                                   "heartbeat_s": HEARTBEAT_S, "reconnect": {"min_ms": 1000, "max_ms": 30000},
                                   "channels": sorted(identity.allowed)})  # fmt: skip
        await websocket.send_json({"type": "snapshot", **(await run_in_threadpool(_snapshot, identity))})
        tasks = [asyncio.create_task(_send(websocket, sub, identity)), asyncio.create_task(_receive(websocket, sub, identity)),
                 asyncio.create_task(_watch(websocket, sub, identity))]  # fmt: skip
        done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        for task in pending:
            task.cancel()
        for task in done:
            with contextlib.suppress(WebSocketDisconnect, RuntimeError, asyncio.CancelledError):
                task.result()
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        events.bus.remove(sub)
        with contextlib.suppress(RuntimeError, WebSocketDisconnect):  # the client may already be gone
            await websocket.close()


async def _send(websocket: WebSocket, sub: events.Subscriber, identity: Identity) -> None:
    while True:
        try:
            event = await asyncio.wait_for(sub.queue.get(), timeout=HEARTBEAT_S)
        except TimeoutError:
            await websocket.send_json({"type": "ping"})
            continue
        if event["type"] == events.RECHECK:
            if not await run_in_threadpool(_still_valid, identity, sub):
                await websocket.close(code=UNAUTHENTICATED)
                return
            continue
        if events.channel_of(event["type"]) not in sub.channels:
            continue  # it waited while the channel was taken away
        if sub.dropped:
            sub.dropped = False
            await websocket.send_json({"type": "resync", "seq": events.current_seq(identity.user_id)})
        if identity.widget_token:  # public: only the widget's public view, never the raw event
            await websocket.send_json(
                {"type": "now_playing", **(await run_in_threadpool(_snapshot, identity))}
            )
        else:
            await websocket.send_json(event)


async def _watch(websocket: WebSocket, sub: events.Subscriber, identity: Identity) -> None:
    while True:
        await asyncio.sleep(REVALIDATE_S)
        if not await run_in_threadpool(_still_valid, identity, sub):
            await websocket.close(code=UNAUTHENTICATED)
            return


async def _receive(websocket: WebSocket, sub: events.Subscriber, identity: Identity) -> None:
    window, count = time.monotonic(), 0
    while True:
        text = await websocket.receive_text()
        now = time.monotonic()
        if now - window > RATE_WINDOW_S:
            window, count = now, 0
        count += 1
        if count > RATE_LIMIT:
            await websocket.close(code=1008)
            return
        try:
            message = json.loads(text) if len(text) <= 4096 else None
        except ValueError:
            message = None
        if not isinstance(message, dict):
            await websocket.send_json(
                {"type": "error", "code": "bad_message", "message": "Messages are JSON objects."}
            )
            continue
        if message.get("type") == "ping":
            await websocket.send_json({"type": "pong"})
        elif message.get("type") == "subscribe":
            if identity.widget_token:
                await websocket.send_json({"type": "subscribed", "channels": ["playback"], "denied": []})
                continue
            wanted = {str(c) for c in message.get("channels") or [] if isinstance(c, str)}
            granted = wanted & identity.allowed
            sub.channels = granted
            await websocket.send_json(
                {"type": "subscribed", "channels": sorted(granted), "denied": sorted(wanted - granted)}
            )
            since = message.get("since")
            if isinstance(since, int) and not isinstance(since, bool) and since >= 0:
                missed, complete = await run_in_threadpool(events.since, identity.user_id, since)
                if not complete:
                    await websocket.send_json({"type": "resync", "seq": events.current_seq(identity.user_id)})
                for event in missed:
                    if events.channel_of(str(event.get("type", ""))) in granted:
                        await websocket.send_json(event)
        else:
            await websocket.send_json(
                {"type": "error", "code": "unknown_type", "message": "Unknown message type."}
            )


@router.get("/events")
async def event_stream(
    request: Request,
    ctx: Auth,
    channels: Annotated[str, Query(max_length=200)] = "playback",
    since: Annotated[int | None, Query(ge=0)] = None,
    last_event_id: Annotated[str | None, Header(alias="Last-Event-ID")] = None,
) -> StreamingResponse:
    """Server-sent events: the same events as the WebSocket, for clients that only need to listen."""
    scopes = list(ctx.api_key.scopes) if ctx.api_key is not None else None
    allowed = _channels(set(ctx.user.permission_codes), scopes)
    wanted = {c.strip() for c in channels.split(",") if c.strip()}
    granted = wanted & allowed
    if not granted:
        raise Forbidden("None of these channels are available to you.", details={"allowed": sorted(allowed)})
    if since is None and last_event_id and last_event_id.isdigit():
        since = int(last_event_id)
    user_id = ctx.user.id
    token, via_cookie = extract_token(request)
    identity = Identity(user_id, allowed, token=token, via_cookie=via_cookie)
    sub = events.Subscriber(user_id=user_id, loop=asyncio.get_running_loop(), channels=granted)
    events.bus.add(sub)

    def frame(event: dict[str, Any]) -> str:
        return f"id: {event.get('seq', '')}\nevent: {event.get('type', 'message')}\ndata: {json.dumps(event, default=str)}\n\n"

    async def stream() -> AsyncIterator[str]:
        try:
            yield "retry: 5000\n\n"
            if since is not None:
                missed, complete = await run_in_threadpool(events.since, user_id, since)
                if not complete:
                    yield f"event: resync\ndata: {json.dumps({'seq': events.current_seq(user_id)})}\n\n"
                for earlier in missed:
                    if events.channel_of(str(earlier.get("type", ""))) in granted:
                        yield frame(earlier)
            checked = time.monotonic()
            while not await request.is_disconnected():
                event: dict[str, Any] | None = None
                with contextlib.suppress(TimeoutError):
                    event = await asyncio.wait_for(sub.queue.get(), timeout=HEARTBEAT_S)
                about_rights = event is not None and event["type"] == events.RECHECK
                if about_rights or time.monotonic() - checked > REVALIDATE_S:
                    checked = time.monotonic()
                    if not await run_in_threadpool(_still_valid, identity, sub) or not sub.channels:
                        return  # signed out, or the key was revoked
                if event is None:
                    yield ": heartbeat\n\n"
                elif not about_rights and events.channel_of(event["type"]) in sub.channels:
                    yield frame(event)
        finally:
            events.bus.remove(sub)

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"})  # fmt: skip
