"""``/ws/visualizer`` (Phase 44): sound, colors and state of a player, live, for the person's other screens, for overlays in
streaming software and for programs with a key. ``docs/API.md`` ("Visualizer, live") describes every message.

The first message says who is there; nothing secret ever stands in the address. After it, one task sends (messages first, then
at most the newest frame), one receives, and one looks at the rights again: when the track changes, when something about them
changes and once a minute (``live.access``). What goes from whom to whom is ``live.hub``.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
import uuid
from collections import Counter
from collections.abc import Callable, Coroutine
from datetime import datetime
from typing import Any

import anyio
from fastapi import APIRouter, WebSocket, WebSocketDisconnect
from starlette.concurrency import run_in_threadpool

from sonara.api.connect_ws import origin_allowed
from sonara.api.deps import extract_token
from sonara.core.errors import RateLimited, ValidationFailed
from sonara.core.net import client_ip
from sonara.core.ratelimit import Limit, RateLimiter
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.services.visualizer import documents, live
from sonara.services.visualizer.live import access, reports
from sonara.services.visualizer.live import messages as m
from sonara.services.visualizer.live.hub import Close, Connection, Page, Receiver
from sonara.services.visualizer.live.world import tell

router = APIRouter()

PER_IP = 120  # connections a minute from one address
MAX_WAITING = 20  # connections from one address that haven't said who they are
WINDOW_S, MAX_MESSAGES, FLOOD_MESSAGES, FLOOD_FRAMES = 10.0, 60, 300, 1000
MAX_REPORTS = 30  # a minute, of one player
PALETTE_S = 10.0  # other colors are told to the person's other pages at most this often
_waiting: Counter[str] = Counter()

Handler = Callable[[dict[str, Any]], Coroutine[Any, Any, None]]


# --- the first message ----------------------------------------------------------------------------------------------------


async def _bye(websocket: WebSocket, code: int, reason: str) -> None:
    with contextlib.suppress(WebSocketDisconnect, RuntimeError, TimeoutError):
        async with asyncio.timeout(2):
            await websocket.send_text(m.dumps({"type": "bye", "reason": reason}))
    with contextlib.suppress(WebSocketDisconnect, RuntimeError):
        await websocket.close(code=code)


async def _hello(websocket: WebSocket, address: str) -> m.Hello | None:
    """Who is there. None: the connection was ended."""
    if _waiting[address] >= MAX_WAITING:
        await _bye(websocket, m.TOO_MANY, "too_many")
        return None
    _waiting[address] += 1
    try:
        async with asyncio.timeout(m.HELLO_S):
            message = await websocket.receive()
    except TimeoutError:
        await _bye(websocket, m.NO_HELLO, "no_hello")
        return None
    finally:
        _waiting[address] -= 1
        if _waiting[address] <= 0:
            del _waiting[address]
    if message["type"] == "websocket.disconnect":
        return None
    try:
        text = message.get("text")
        if text is None or len(text) > m.MAX_MESSAGE:
            raise m.Unreadable("The first message has to be a hello as JSON text.")
        return m.hello(m.message_of(text))
    except m.Unreadable as problem:
        with contextlib.suppress(WebSocketDisconnect, RuntimeError):
            await websocket.send_text(
                m.dumps({"type": "error", "code": "bad_hello", "message": str(problem)})
            )
        await _bye(websocket, m.BAD_HELLO, "bad_hello")
        return None


def _may_try(address: str) -> bool:
    try:
        RateLimiter(get_redis()).consume(Limit(f"visualizer-ws:{address}", PER_IP, 60))
    except RateLimited:
        return False
    return True


@router.websocket(m.PATH)
async def visualizer_socket(websocket: WebSocket) -> None:
    ip = client_ip(websocket)
    address = ip or "unknown"
    may_try = await run_in_threadpool(_may_try, address)
    await websocket.accept()
    if not may_try:
        await _bye(websocket, m.TOO_MANY, "too_many")
        return
    hello = await _hello(websocket, address)
    if hello is None:
        return
    token, via_cookie = extract_token(websocket)
    if via_cookie and not origin_allowed(websocket):
        token = None  # another website opened this with the person's cookie
    who = await run_in_threadpool(access.identify, hello, token=token, via_cookie=via_cookie, ip=ip)
    if isinstance(who, access.Denied):
        await _bye(websocket, who.code, who.reason)
        return
    socket = _Player(websocket, who, hello) if who.role == m.SOURCE else _Follower(websocket, who, hello)
    await socket.run()


# --- one connection -------------------------------------------------------------------------------------------------------


class _Socket:
    conn: Connection

    def __init__(self, websocket: WebSocket, who: access.Identity, hello: m.Hello) -> None:
        self.websocket, self.who, self.hello = websocket, who, hello
        self.handlers: dict[str, Handler] = {"ping": self._ping}
        self._since, self._messages, self._frames = time.monotonic(), 0, 0

    async def begin(self) -> bool:
        """Register it. False: it was refused, and the connection ended."""
        raise NotImplementedError

    async def end(self) -> None:
        raise NotImplementedError

    async def review(self) -> datetime | None:
        """Look at its rights. Returns when to do it again at the latest, None for the usual time."""
        raise NotImplementedError

    async def run(self) -> None:
        tasks: list[asyncio.Task[None]] = []
        try:
            if not await self.begin():
                return
            tasks = [asyncio.create_task(task) for task in (self._send(), self._receive(), self._watch())]
            done, _ = await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
            for task in done:
                with contextlib.suppress(WebSocketDisconnect, RuntimeError, TimeoutError):
                    task.result()
        except (WebSocketDisconnect, RuntimeError):
            pass  # it was gone before it began
        finally:
            for task in tasks:
                task.cancel()
            # also when the server cancels the handler (shutdown, a connection that broke off)
            with anyio.CancelScope(shield=True), contextlib.suppress(Exception):
                await self.end()
            with contextlib.suppress(Exception):
                await self.websocket.close()

    async def _send(self) -> None:
        while True:
            item = await self.conn.out.next()
            if isinstance(item, Close):
                await _bye(self.websocket, item.code, item.reason)
                return
            async with asyncio.timeout(m.SEND_S):  # after that nobody takes anything any more
                await self.websocket.send_text(item)

    async def _watch(self) -> None:
        wait = m.RECHECK_S
        while True:
            await self.conn.look.wait(wait)
            self.conn.look.clear()
            until = await self.review()
            wait = m.RECHECK_S
            if until is not None:
                wait = min(wait, max(0.05, (until - utcnow()).total_seconds() + 0.05))

    def error(self, code: str, message: str) -> None:
        self.conn.out.put({"type": "error", "code": code, "message": message})

    def frame(self, message: dict[str, Any]) -> None:
        """Only a player's page sends any."""

    async def _receive(self) -> None:
        while await self._take_in(await self.websocket.receive()):
            pass
        self.conn.out.close(m.FLOOD, "too_many")
        await asyncio.sleep(3)  # the sending task says goodbye, which ends this one

    async def _take_in(self, message: Any) -> bool:
        """One message. False when it's a flood."""
        if message["type"] == "websocket.disconnect":
            raise WebSocketDisconnect(message.get("code", 1000))
        now = time.monotonic()
        if now - self._since > WINDOW_S:
            self._since, self._messages, self._frames = now, 0, 0
        value, problem = None, "bad_message"
        try:
            if message.get("text") is not None:
                value = m.message_of(message["text"])
        except m.Unreadable as reason:
            problem = str(reason)
        if value is not None and value.get("type") == "frame" and self.who.role == m.SOURCE:
            self._frames += 1
            self.frame(value)
            return self._frames <= FLOOD_FRAMES
        self._messages += 1
        if self._messages > MAX_MESSAGES:
            if self._messages == MAX_MESSAGES + 1:
                self.error("too_many", f"At most {MAX_MESSAGES} messages in {WINDOW_S:.0f} seconds.")
            return self._messages <= FLOOD_MESSAGES
        if value is None:
            self.error(
                problem,
                "That message is too large."
                if problem == "too_large"
                else "Messages are JSON objects as text.",
            )
            return True
        handler = self.handlers.get(str(value.get("type")))
        if handler is None:
            self.error("unknown_type", "Unknown message type.")
            return True
        try:
            await handler(value)
        except m.Unreadable as reason:
            self.error("bad_message", str(reason))
        return True

    async def _ping(self, message: dict[str, Any]) -> None:
        self.conn.out.put(
            {"type": "pong", "t": m.number(message.get("t"), -1e15, 1e15), "server": m.now_ms()}
        )


class _Player(_Socket):
    """The page of a device that plays."""

    conn: Page

    def __init__(self, websocket: WebSocket, who: access.Identity, hello: m.Hello) -> None:
        super().__init__(websocket, who, hello)
        assert who.device_id is not None
        self.conn = Page(who.user_id, who.device_id, asyncio.get_running_loop(), client=hello.client)
        self.handlers |= {"state": self._state, "preset": self._preset, "palette": self._palette,
                          "performance": self._performance, "companions": self._companions,
                          "report": self._report}  # fmt: skip
        self._reports: list[float] = []
        self._colored: tuple[str | None, float] = (None, 0.0)

    async def begin(self) -> bool:
        rights = await run_in_threadpool(access.review, self.who, None, looking=False)
        if isinstance(rights, access.Denied):
            await _bye(self.websocket, rights.code, rights.reason)
            return False
        await self.websocket.send_text(m.dumps({
            "type": "hello", "version": m.VERSION, "role": m.SOURCE, "id": str(self.hello.id),
            "session": str(self.who.device_id), "server_time": m.now_ms(), "max_hz": rights.max_hz, "ping_s": m.PING_S,
        }))  # fmt: skip
        await run_in_threadpool(live.hub.connect, self.conn)
        return True

    async def end(self) -> None:
        if await run_in_threadpool(live.hub.disconnect, self.conn):
            await run_in_threadpool(reports.left, live.hub, self.who.user_id, self.conn.device_id)

    async def review(self) -> None:
        rights = await run_in_threadpool(access.review, self.who, None, looking=False)
        if isinstance(rights, access.Denied):
            self.conn.out.close(rights.code, rights.reason)

    def frame(self, message: dict[str, Any]) -> None:
        if self.conn.may_send_frame():
            live.hub.frame(self.conn, message)

    async def _state(self, message: dict[str, Any]) -> None:
        before = self.conn.player.said if self.conn.player is not None else None
        state = m.state(message.get("state"))
        live.hub.say(self.conn, "state", state)
        if (
            before is not None and before["mode"] != "off" and state["mode"] == "off"
        ):  # closed, perhaps without a report
            await self._told(m.report({"event": "ended"}))

    async def _palette(self, message: dict[str, Any]) -> None:
        palette, now = m.palette(message), time.monotonic()
        live.hub.say(self.conn, "palette", palette)
        # Pages that don't follow it hear that much: not every step of a palette that moves
        if palette["source"] != self._colored[0] or now - self._colored[1] >= PALETTE_S:
            self._colored = (palette["source"], now)
            payload = {"device_id": self.conn.device_id, "source": palette["source"]}
            await run_in_threadpool(tell, self.who.user_id, "visualizer.palette.changed", payload)

    async def _performance(self, message: dict[str, Any]) -> None:
        live.hub.say(self.conn, "performance", m.performance(message))

    async def _companions(self, message: dict[str, Any]) -> None:
        live.hub.say(self.conn, "companions", m.companions(message.get("items")))

    async def _preset(self, message: dict[str, Any]) -> None:
        ref, document = m.preset_ref(message.get("ref")), message.get("document")
        if message.get("ref") is not None and ref is None:
            raise m.Unreadable("ref: a preset reference")
        if document is not None:
            try:
                document = (await run_in_threadpool(documents.check, document)).document
            except ValidationFailed:
                self.error(
                    "bad_document", "This server doesn't take that preset. Saving it says what is wrong."
                )
                return
        live.hub.say(self.conn, "preset",
                     {"ref": ref, "controls": m.controls(message.get("controls")), "document": document})  # fmt: skip

    async def _report(self, message: dict[str, Any]) -> None:
        report, now = m.report(message), time.monotonic()
        self._reports = [t for t in self._reports if now - t < 60]
        if len(self._reports) >= MAX_REPORTS:
            self.error("too_many", f"At most {MAX_REPORTS} reports a minute.")
            return
        self._reports.append(now)
        await self._told(report)

    async def _told(self, report: dict[str, Any]) -> None:
        await run_in_threadpool(
            reports.take, self.who.user_id, self.conn.device_id, self.hello.client, report
        )


class _Follower(_Socket):
    """A display, an overlay or a program."""

    conn: Receiver

    def __init__(self, websocket: WebSocket, who: access.Identity, hello: m.Hello) -> None:
        super().__init__(websocket, who, hello)
        self.handlers |= {"follow": self._follow, "subscribe": self._subscribe, "status": self._status,
                          "report": self._report}  # fmt: skip
        self.asked = hello.streams if hello.streams is not None else m.DEFAULT_STREAMS
        self.named = hello.streams is not None  # it said which streams it wants
        self.hz, self.budget = hello.hz, hello.max_bytes_per_s
        self.rights = access.Rights()
        self.joined = False

    async def begin(self) -> bool:
        rights = await run_in_threadpool(access.review, self.who, None)
        if isinstance(rights, access.Denied):
            await _bye(self.websocket, rights.code, rights.reason)
            return False
        self.rights = rights
        session = self.hello.session if rights.overlay is None else rights.overlay.options.player
        self.conn = Receiver(self.who.user_id, self.who.role, self.hello.id, asyncio.get_running_loop(),
                             name=self.who.name, session=session, streams=self.asked & rights.streams,
                             hz=min(self.hz, rights.max_hz), max_bytes_per_s=self.budget,
                             credential=self.who.credential, account=self.who.account_id)  # fmt: skip
        await self.websocket.send_text(m.dumps({
            "type": "hello", "version": m.VERSION, "role": self.who.role, "id": str(self.hello.id),
            "server_time": m.now_ms(), **self._pace(), "ping_s": m.PING_S,
        }))  # fmt: skip
        self.joined = True  # also when this is cancelled half-way: ``end`` takes it out again
        if not await run_in_threadpool(live.hub.join, self.conn):
            self.joined = False
            await _bye(self.websocket, m.TOO_MANY, "too_many")
            return False
        return True

    def _pace(self) -> dict[str, Any]:
        # what it didn't name isn't refused to it: it just doesn't have it
        denied = sorted(self.asked - self.rights.streams) if self.named else []
        return {"streams": sorted(self.asked & self.rights.streams), "denied": denied, "hz": self.conn.hz,
                "max_bytes_per_s": self.budget}  # fmt: skip

    async def end(self) -> None:
        if self.joined:
            await run_in_threadpool(live.hub.leave, self.conn)

    def _playing(self) -> uuid.UUID | None:
        state = self.conn.player.now() if self.conn.player is not None else None
        return m.ident(state["track_id"]) if state is not None else None

    async def review(self) -> datetime | None:
        rights = await run_in_threadpool(access.review, self.who, self._playing())
        if isinstance(rights, access.Denied):
            self.conn.out.close(rights.code, rights.reason)
            return None
        before, self.rights = self.rights, rights
        assert rights.view is not None
        changed = self.conn.show(rights.view)
        if rights.streams != before.streams or rights.max_hz != before.max_hz:
            self._apply()
        elif changed:
            live.hub.wants_changed(self.conn)
        if rights.overlay is not None and rights.overlay.options.player != self.conn.chosen:
            await run_in_threadpool(live.hub.choose, self.conn, rights.overlay.options.player)
        return rights.again

    def _apply(self) -> None:
        self.conn.want(streams=self.asked & self.rights.streams, hz=min(self.hz, self.rights.max_hz),
                       max_bytes_per_s=self.budget)  # fmt: skip
        self.conn.send({"type": "subscribed", **self._pace()})
        live.hub.wants_changed(self.conn)
        live.hub.note(self.conn)

    async def _follow(self, message: dict[str, Any]) -> None:
        session = m.ident(message.get("session"))
        if message.get("session") is not None and session is None:
            raise m.Unreadable("session: the id of a device, or null")
        if self.who.role == m.OVERLAY:
            self.error("not_allowed", "Its owner chooses whom an overlay follows.")
        elif not await run_in_threadpool(live.hub.choose, self.conn, session):
            self.error("unknown_session", "There is no such player.")

    async def _subscribe(self, message: dict[str, Any]) -> None:
        streams = m.streams(message.get("streams"))
        if streams is not None:
            self.asked, self.named = streams, True
        self.hz, self.budget = m.pace(message, self.hz, self.budget)
        before = self.conn.streams
        self._apply()
        for stream, repeat in (("state", self.conn.repeat_state), ("preset", self.conn.on_preset),
                               ("palette", self.conn.on_palette), ("performance", self.conn.on_performance)):  # fmt: skip
            if stream in self.conn.streams - before:
                repeat()

    async def _status(self, message: dict[str, Any]) -> None:
        status = {"preset_ref": m.preset_ref(message.get("preset_ref")),
                  "basis": m.one_of(message.get("basis"), m.BASES, "none")}  # fmt: skip
        if status != self.conn.status:
            self.conn.status = status
            live.hub.note(self.conn)

    async def _report(self, message: dict[str, Any]) -> None:
        report = m.report(message)
        if self.who.role == m.READER:
            self.error("not_allowed", "Programs don't draw presets.")
            return
        await run_in_threadpool(reports.count, self.hello.client, report)
