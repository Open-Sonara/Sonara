"""The Sonara Connect WebSocket (``/ws/connect?device_id=``).

Authentication is the session cookie (browsers) or ``Authorization: Bearer`` (apps). Browsers must connect from
Sonara's own origin, which stops other websites from opening a socket with the listener's cookie. Messages are
small JSON objects; see docs/API.md (Sonara Connect) for the protocol.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit

import anyio
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from sqlalchemy import select
from starlette.concurrency import run_in_threadpool

from sonara.api.deps import extract_token
from sonara.core.config import get_settings
from sonara.core.net import client_ip
from sonara.core.timeutil import utcnow
from sonara.db.session import get_sessionmaker
from sonara.models import Device
from sonara.services import auth as auth_service
from sonara.services import connect, playback
from sonara.services import devices as device_service
from sonara.services.visualizer import commands as visualizer_commands
from sonara.services.visualizer import live

logger = logging.getLogger(__name__)
router = APIRouter()

MAX_MESSAGE_CHARS = 16_384
RATE_WINDOW_S = 10.0
RATE_LIMIT = 100  # messages per window; more closes the socket
REVALIDATE_S = 60.0
PRESENCE_REFRESH_S = 20.0
# Close codes (4000-4999 are for applications).
UNAUTHENTICATED, FORBIDDEN, UNKNOWN_DEVICE = 4401, 4403, 4404


@dataclass(slots=True)
class _Identity:
    user_id: uuid.UUID
    device_ids: set[uuid.UUID]


def origin_allowed(websocket: WebSocket) -> bool:
    origin = websocket.headers.get("origin")
    if not origin:
        return True  # not a browser
    parts = urlsplit(origin)
    if parts.netloc and parts.netloc.lower() == websocket.headers.get("host", "").lower():
        return True
    settings = get_settings()
    allowed = {o.rstrip("/").lower() for o in settings.cors_origins}
    if settings.public_url:
        public = urlsplit(settings.public_url)
        allowed.add(f"{public.scheme}://{public.netloc}".lower())
    return f"{parts.scheme}://{parts.netloc}".lower() in allowed


def _authenticate(websocket: WebSocket, token: str | None, device_id: uuid.UUID) -> _Identity | int:
    if not token:
        return UNAUTHENTICATED
    with get_sessionmaker()() as db:
        session = auth_service.resolve_session(db, token, ip_address=client_ip(websocket))
        if session is None:
            return UNAUTHENTICATED
        user = session.user
        if "library.stream" not in user.permission_codes:
            return FORBIDDEN
        device = db.get(Device, device_id)
        if device is None or device.user_id != user.id:
            return UNKNOWN_DEVICE
        device_service.used(db, device)
        ids = set(db.scalars(select(Device.id).where(Device.user_id == user.id)))
        db.commit()
        return _Identity(user.id, ids)


def _still_valid(token: str, device_id: uuid.UUID) -> int | None:
    with get_sessionmaker()() as db:
        session = auth_service.resolve_session(db, token)
        if session is None or "library.stream" not in session.user.permission_codes:
            return UNAUTHENTICATED
        device = db.get(Device, device_id)
        if device is None or device.user_id != session.user.id:
            return UNKNOWN_DEVICE
        device.last_active_at = utcnow()
        db.commit()
    return None


def _snapshot(user_id: uuid.UUID) -> dict[str, Any]:
    with get_sessionmaker()() as db:
        return device_service.snapshot(db, user_id)


def _device_ids(user_id: uuid.UUID) -> set[uuid.UUID]:
    with get_sessionmaker()() as db:
        return set(db.scalars(select(Device.id).where(Device.user_id == user_id)))


def _announce(user_id: uuid.UUID) -> None:
    connect.hub.publish(user_id, {"type": "devices", **_snapshot(user_id)})


def _report_state(user_id: uuid.UUID, device_id: uuid.UUID, state: dict[str, Any]) -> None:
    from sonara.services import events

    active = connect.active_device(user_id)
    if active is not None and active != device_id and not state.get("playing"):
        return  # a paused device doesn't overwrite what the active one reports
    previous = connect.get_state(user_id)
    stored = connect.save_state(user_id, device_id, state)
    payload = {k: stored.get(k) for k in ("track_id", "position_ms", "duration_ms", "playing", "shuffle", "repeat",
                                          "updated_at", "device_id")}  # fmt: skip
    changes = events.playback_changes(previous, stored)
    for event_type in changes:
        events.publish(user_id, event_type, payload, session_id=str(device_id))
    playback.announce_state_changes(
        user_id, changes, previous, stored
    )  # hook events (paused, device changed)
    if state.get("playing") and active != device_id:
        connect.set_active(user_id, device_id)  # starting playback on a device makes it the active one
        connect.hub.publish(user_id, {"type": "active", "device_id": str(device_id)})
        _announce(user_id)
    connect.hub.publish(user_id, {"type": "state", "state": stored}, exclude=device_id)
    live.hub.reported(user_id)  # displays and lights that follow this player


async def _send_loop(websocket: WebSocket, conn: connect.Connection) -> None:
    while True:
        event = await conn.queue.get()
        if event.get("type") == "revoked":
            await websocket.close(code=UNKNOWN_DEVICE)
            return
        await websocket.send_json(event)


async def _watch(websocket: WebSocket, conn: connect.Connection, token: str) -> None:
    """Close the socket when the session ends or the device is removed; keep the presence fresh."""
    while True:
        await asyncio.sleep(REVALIDATE_S)
        code = await run_in_threadpool(_still_valid, token, conn.device_id)
        if code is not None:
            await websocket.close(code=code)
            return


def _error(conn: connect.Connection, code: str, message: str) -> None:
    conn.offer({"type": "error", "code": code, "message": message})


async def _receive_loop(websocket: WebSocket, conn: connect.Connection, identity: _Identity) -> None:
    window_start, count = time.monotonic(), 0
    last_presence = time.monotonic()
    while True:
        frame = await websocket.receive()
        if frame["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(frame.get("code", 1000))
        text = frame.get("text")
        now = time.monotonic()
        if now - window_start > RATE_WINDOW_S:
            window_start, count = now, 0
        count += 1
        if count > RATE_LIMIT:
            await websocket.close(code=1008)
            return
        if now - last_presence > PRESENCE_REFRESH_S:
            last_presence = now
            await run_in_threadpool(connect.mark_online, conn.user_id, conn.device_id, conn.id)
        if text is None:
            _error(conn, "bad_message", "Messages are JSON text.")
            continue
        if len(text) > MAX_MESSAGE_CHARS:
            _error(conn, "too_large", "Message too large.")
            continue
        try:
            message = json.loads(text)
        except ValueError:
            message = None
        if not isinstance(message, dict):
            _error(conn, "bad_message", "Messages are JSON objects.")
            continue
        kind = message.get("type")
        if kind == "ping":
            conn.offer({"type": "pong"})
        elif kind == "state":
            state = connect.clean_state(message.get("state"))
            if state is None:
                _error(conn, "bad_state", "The playback state isn't valid.")
                continue
            await run_in_threadpool(_report_state, conn.user_id, conn.device_id, state)
        elif kind == "command":
            await _command(conn, identity, message)
        elif (
            kind == "visualizer"
        ):  # what became of a command for its Visualizer; one nobody waits for is ignored
            await run_in_threadpool(visualizer_commands.answered, conn.user_id, conn.device_id, message)
        else:
            _error(conn, "unknown_type", "Unknown message type.")


async def _command(conn: connect.Connection, identity: _Identity, message: dict[str, Any]) -> None:
    try:
        target = uuid.UUID(str(message.get("target")))
    except ValueError:
        _error(conn, "bad_command", "Name the device to control.")
        return
    command = connect.clean_command(message)
    if command is None:
        _error(conn, "bad_command", "Unknown command or value.")
        return
    if target not in identity.device_ids:
        identity.device_ids = await run_in_threadpool(_device_ids, conn.user_id)
        if target not in identity.device_ids:
            _error(conn, "unknown_device", "That device isn't yours or no longer exists.")
            return
    online = await run_in_threadpool(connect.online_ids, conn.user_id, [target])
    if target not in online:
        _error(conn, "device_offline", "That device isn't connected right now.")
        return
    action, value = command
    connect.hub.publish(conn.user_id, {"type": "command", "from": str(conn.device_id), "action": action,
                                       "value": value}, to=target)  # fmt: skip


@router.websocket("/ws/connect")
async def connect_socket(websocket: WebSocket, device_id: uuid.UUID) -> None:
    if not origin_allowed(websocket):
        await websocket.close(code=FORBIDDEN)  # before accepting: the handshake is refused
        return
    token, _ = extract_token(websocket)
    identity = await run_in_threadpool(_authenticate, websocket, token, device_id)
    await websocket.accept()
    if isinstance(identity, int):
        await websocket.close(code=identity)
        return
    assert token is not None
    conn = connect.Connection(identity.user_id, device_id, asyncio.get_running_loop())
    connect.hub.register(conn)
    tasks: list[asyncio.Task[None]] = []
    try:
        await run_in_threadpool(connect.mark_online, conn.user_id, device_id, conn.id)
        snapshot = await run_in_threadpool(_snapshot, conn.user_id)
        await websocket.send_json({"type": "hello", "device_id": str(device_id), **snapshot})
        connect.hub.publish(conn.user_id, {"type": "devices", **snapshot}, exclude=device_id)
        tasks = [
            asyncio.create_task(_send_loop(websocket, conn)),
            asyncio.create_task(_watch(websocket, conn, token)),
        ]
        receiver = asyncio.create_task(_receive_loop(websocket, conn, identity))
        done, _ = await asyncio.wait([receiver, *tasks], return_when=asyncio.FIRST_COMPLETED)
        tasks.append(receiver)
        for task in done:
            with contextlib.suppress(WebSocketDisconnect, RuntimeError, asyncio.CancelledError):
                task.result()
    except WebSocketDisconnect:
        pass
    finally:
        for task in tasks:
            task.cancel()
        connect.hub.unregister(conn)
        # Finish the cleanup even when the server cancels the handler (shutdown, abrupt disconnects).
        with anyio.CancelScope(shield=True), contextlib.suppress(Exception):
            if await run_in_threadpool(connect.mark_offline, conn.user_id, device_id, conn.id):
                await run_in_threadpool(connect.clear_active_if, conn.user_id, device_id)
                await run_in_threadpool(_announce, conn.user_id)
                await run_in_threadpool(live.gone, conn.user_id, device_id)
        with contextlib.suppress(Exception):
            await websocket.close()
