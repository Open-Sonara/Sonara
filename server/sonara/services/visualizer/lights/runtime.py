"""The lighting sessions of this process, and how other processes reach them.

They run in a thread with an event loop of its own, in the API process: requests and lamps don't wait for each other. The thread
begins with the first session, or with the process when lights are turned on (:func:`begin`: lamps a stopped server left in
the wrong colors are put back), so a server without lights has no more to do than ask once.

**In Redis**, each with a time to live, so nothing outlives the process that wrote it:

* ``visualizer:lights:session:<person>``: what people see of a session (:func:`current`);
* ``visualizer:lights:ended:<person>``: why the last one ended;
* ``visualizer:lights:held:<light>``: who drives this device. One session at a time, whichever process it's in.

**Messages** (channel ``visualizer:lights``): a workflow runs in the worker and an administrator may be at another API process, so what
they want goes to whoever has the session, and one answer comes back (:func:`ask`). When nobody listens, that is said, not hidden.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import threading
import time
import uuid
from collections.abc import Coroutine
from typing import Any

import redis

from sonara.core.errors import Conflict, IntegrationError, ServiceUnavailable, SonaraError
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.services.visualizer.lights import adapters, store, wiring
from sonara.services.visualizer.lights.adapters.base import Link, Snapshot
from sonara.services.visualizer.lights.errors import LightError
from sonara.services.visualizer.lights.feed import Feed
from sonara.services.visualizer.lights.session import Session
from sonara.services.visualizer.lights.store import Plan, Request

logger = logging.getLogger("sonara.visualizer.lights")

__all__ = [
    "Holding",
    "ask",
    "begin",
    "current",
    "ended",
    "finish",
    "held",
    "listen",
    "recheck",
    "running",
    "settle",
    "start",
    "stop",
]

CHANNEL = "visualizer:lights"
_SESSION, _ENDED, _HELD, _REPLY, _CLAIM = (
    f"{CHANNEL}:{name}:" for name in ("session", "ended", "held", "reply", "claim")
)
ALIVE_S = 30  # how long what a process wrote is believed
REFRESH_S = 6.0
BEAT_S = 60.0
FIRST_ANSWERS_S = 3.0  # how long "on" waits for the devices to say something
ANSWER_S = 12.0
STOP_S = 12.0
SHUTDOWN_S = 8.0  # less than uvicorn's twenty seconds and Compose's thirty
PUT_BACK_AFTER_S = (0.0, 35.0, 60.0, 300.0)  # the second one: when what a crashed process held has run out

IN_USE = "Somebody else's music has these lights now."
BUSY = "Still switching the lights. Try again in a moment."
NOBODY = "The part of Sonara that switches lights can't be reached now. Try again shortly."


# --- who drives a device --------------------------------------------------------------------------------------------------


class Holding:
    """Devices somebody drives. ``name`` tells holders apart: ``<process>:<whose>``. ``person``: a session, whose person may take over what
    they held in a process that is gone (they only have one session, and the one before was asked to end)."""

    def __init__(self, name: str, *, person: bool = False) -> None:
        self.name, self._whose = name, name.partition(":")[2] if person else None

    def take(self, light_ids: list[uuid.UUID]) -> set[uuid.UUID]:
        return {i for i in light_ids if self._take(f"{_HELD}{i}")}

    def _take(self, key: str) -> bool:
        client = get_redis()
        if client.set(key, self.name, nx=True, ex=ALIVE_S):
            return True
        holder = str(client.get(key) or "")
        if holder != self.name and (self._whose is None or holder.partition(":")[2] != self._whose):
            return False
        return bool(client.set(key, self.name, ex=ALIVE_S))

    def _mine(self, light_id: uuid.UUID) -> bool:
        return bool(get_redis().get(f"{_HELD}{light_id}") == self.name)

    def refresh(self, light_ids: list[uuid.UUID]) -> None:
        for light_id in light_ids:
            if self._mine(light_id):
                get_redis().expire(f"{_HELD}{light_id}", ALIVE_S)
            else:
                get_redis().set(f"{_HELD}{light_id}", self.name, nx=True, ex=ALIVE_S)

    def let_go(self, light_ids: list[uuid.UUID]) -> None:
        for light_id in light_ids:
            if self._mine(light_id):
                get_redis().delete(f"{_HELD}{light_id}")


def held(light_ids: list[uuid.UUID]) -> set[uuid.UUID]:
    """Which of these somebody drives now."""
    if not light_ids:
        return set()
    try:
        values = get_redis().mget([f"{_HELD}{i}" for i in light_ids])
    except redis.RedisError:
        return set()
    return {i for i, value in zip(light_ids, values, strict=True) if value}


# --- the sessions of this process -----------------------------------------------------------------------------------------


class _Desk:
    """What a session leaves to others (``session.Desk``)."""

    def __init__(self, runtime: Runtime, name: str) -> None:
        self._runtime, self.holding = runtime, Holding(name, person=True)

    async def keep(self, light_id: uuid.UUID, snapshot: Snapshot) -> None:
        await asyncio.to_thread(store.keep, light_id, snapshot)

    async def put_back(self, light_id: uuid.UUID) -> None:
        await asyncio.to_thread(store.put_back, light_id)

    async def outcome(self, light_id: uuid.UUID, code: str | None, failures: int, *, paused: bool) -> None:
        try:
            await asyncio.to_thread(store.outcome, light_id, code, failures, paused=paused)
        except Exception:  # how it's doing is worth less than that it goes on
            logger.exception("a light's state couldn't be noted", extra={"light_id": str(light_id)})

    async def plan(self, request: Request) -> Plan:
        return await asyncio.to_thread(store.plan_now, request)

    async def hold(self, light_ids: list[uuid.UUID]) -> dict[uuid.UUID, Snapshot | None]:
        def take() -> dict[uuid.UUID, Snapshot | None]:
            taken = self.holding.take(light_ids)
            try:
                return store.snapshots(taken) if taken else {}
            except Exception:
                self.holding.let_go(list(taken))
                raise

        return await asyncio.to_thread(take)

    async def let_go(self, light_ids: list[uuid.UUID]) -> None:
        with contextlib.suppress(redis.RedisError):  # it runs out by itself
            await asyncio.to_thread(self.holding.let_go, light_ids)

    def left(self, light_id: uuid.UUID) -> None:
        del light_id
        self._runtime.put_back_later()

    def changed(self, session: Session) -> None:
        self._runtime.changed(session)


class Runtime:
    """The thread. What begins with an underscore and waits runs in its loop."""

    def __init__(self) -> None:
        self.process = uuid.uuid4().hex[:12]
        self.loop = asyncio.new_event_loop()
        self.listening = threading.Event()
        self._sessions: dict[uuid.UUID, tuple[Session, _Desk, asyncio.Task[str]]] = {}
        self._locks: dict[uuid.UUID, asyncio.Lock] = {}
        self._dirty: set[uuid.UUID] = set()
        self._wake = asyncio.Event()
        self._closing = False
        self._keeper: asyncio.Task[None] | None = None
        self._later: asyncio.Task[None] | None = None
        self._pen = threading.Lock()  # what is written about a session, one after another
        self._ending = threading.Event()
        self._thread = threading.Thread(target=self._run, name="lights", daemon=True)
        self._ears = threading.Thread(target=self._listen, name="lights-messages", daemon=True)
        self._thread.start()
        self._ears.start()

    def _run(self) -> None:
        asyncio.set_event_loop(self.loop)
        self._keeper = self.loop.create_task(self._look_after())
        self.loop.run_forever()
        self.loop.close()

    def call[T](self, what: Coroutine[Any, Any, T], seconds: float) -> T:
        """Run this in the loop and wait for it. From any other thread."""
        future = asyncio.run_coroutine_threadsafe(what, self.loop)
        try:
            return future.result(seconds)
        except TimeoutError:
            future.cancel()
            raise ServiceUnavailable("The lights didn't answer in time.") from None

    def shutdown(self, seconds: float = SHUTDOWN_S) -> None:
        """End every session, put the lamps back, stop the threads."""
        with contextlib.suppress(SonaraError):
            self.call(self._end_all("server"), seconds)
        self._ending.set()
        self.loop.call_soon_threadsafe(self.loop.stop)
        self._thread.join(2)
        self._ears.join(3)

    async def _end_all(self, reason: str) -> None:
        self._closing = True
        tasks = [task for _, _, task in self._sessions.values()]
        for session, _, _ in self._sessions.values():
            session.end(reason)
        if tasks:
            await asyncio.wait(tasks)
        jobs = [j for j in (self._keeper, self._later) if j is not None]
        for job in jobs:
            job.cancel()
        await asyncio.gather(*jobs, return_exceptions=True)

    # --- starting and stopping --------------------------------------------------------------------------------------------

    def has(self, user_id: uuid.UUID) -> bool:
        return user_id in self._sessions

    async def _start(self, request: Request) -> dict[str, Any]:
        lock = self._locks.setdefault(request.user_id, asyncio.Lock())
        # One switch at a time per person, and nobody waits behind it: a request that waited would hold one of the
        # server's threads for as long as slow lamps take.
        if lock.locked():
            raise Conflict(BUSY, details={"reason": "busy"})
        async with lock:
            plan = await asyncio.to_thread(store.plan_now, request)
            entry = self._sessions.get(request.user_id)
            if entry is not None and entry[0].request.device_id != request.device_id:
                entry[0].end("restarted")  # another player: the feed is another one
                await asyncio.wait([entry[2]])
                entry = self._sessions.get(request.user_id)
            if entry is None:
                entry = self._begin(request, plan)
            else:
                entry[0].request = request
                await entry[0].adopt(plan)
            session, _, task = entry
            until = time.monotonic() + FIRST_ANSWERS_S
            while time.monotonic() < until and not task.done() and not (session.ready and session.settled):
                await asyncio.sleep(0.05)
            if task.done():
                if (reason := task.result()) == "failed":
                    raise ServiceUnavailable("The lights couldn't be switched on now. Try again shortly.")
                raise Conflict("The lights went off again meanwhile.", details={"reason": reason})
            if session.ready and not session.light_ids:  # all of them are in use
                session.end("in_use")
                await asyncio.wait([task])
                raise Conflict(IN_USE, details={"reason": "in_use"})
            doc = session.doc()
            await asyncio.to_thread(self._write, session, doc, False)  # who asks next sees it
            return doc

    def _begin(self, request: Request, plan: Plan) -> tuple[Session, _Desk, asyncio.Task[str]]:
        desk = _Desk(self, f"{self.process}:{request.user_id}")
        feed = Feed(request.user_id, wiring.tap(request.user_id, request.device_id), wiring.SongAnalyses())
        session = Session(request, plan, feed, desk)
        entry = (session, desk, self.loop.create_task(self._live(session)))
        self._sessions[request.user_id] = entry
        return entry

    async def _live(self, session: Session) -> str:
        """A session from its first color until everybody was told that it's over, and why."""
        reason = "failed"
        try:
            reason = await session.run()
        except Exception:
            logger.exception("a lighting session broke", extra={"session_id": str(session.id)})
        if self._is_current(session):
            del self._sessions[session.request.user_id]
        await asyncio.to_thread(self._write_end, session, reason)
        return reason

    async def _stop(self, user_id: uuid.UUID, reason: str = "stopped") -> dict[str, Any]:
        """Ends it, and waits until the lamps are back."""
        entry = self._sessions.get(user_id)
        if entry is None:
            return {"lights": [], "put_back": True}
        lights = [str(i) for i in entry[0].light_ids]
        entry[0].end(reason)
        await asyncio.wait([entry[2]])
        return {"lights": lights, "put_back": entry[0].put_back}

    async def _recheck(self, user_id: uuid.UUID | None) -> None:
        """Something that sessions were planned with changed."""
        entries = [e for u, e in self._sessions.items() if user_id is None or u == user_id]
        await asyncio.gather(*(session.check() for session, _, _ in entries))

    # --- what people see --------------------------------------------------------------------------------------------------

    def changed(self, session: Session) -> None:
        self._dirty.add(session.request.user_id)
        self._wake.set()

    async def _look_after(self) -> None:
        """Keeps what is in Redis and in the database true, a few times a minute and when something changed."""
        beat_at = refresh_at = time.monotonic()
        while True:
            self._wake.clear()
            with contextlib.suppress(TimeoutError):
                async with asyncio.timeout(REFRESH_S):
                    await self._wake.wait()
            await asyncio.sleep(0.05)  # what changes together is told once
            told, self._dirty = self._dirty, set()
            now = time.monotonic()
            entries = [(session, desk) for session, desk, _ in self._sessions.values()]
            try:
                for session, _ in entries:
                    await asyncio.to_thread(
                        self._write, session, session.doc(), session.request.user_id in told
                    )
                if now >= refresh_at:
                    refresh_at = now + REFRESH_S
                    for session, desk in entries:
                        await asyncio.to_thread(desk.holding.refresh, session.light_ids)
                if now >= beat_at and entries:
                    beat_at = now + BEAT_S
                    await asyncio.to_thread(
                        store.beat, [i for session, _ in entries for i in session.light_ids]
                    )
            except Exception:
                logger.warning("what the lights do couldn't be written down", exc_info=True)

    def _is_current(self, session: Session) -> bool:
        entry = self._sessions.get(session.request.user_id)
        return entry is not None and entry[0] is session

    def _write(self, session: Session, doc: dict[str, Any], tell: bool) -> None:
        user_id = session.request.user_id
        with self._pen:
            if not self._is_current(session):
                return
            get_redis().set(f"{_SESSION}{user_id}", json.dumps({**doc, "process": self.process}), ex=ALIVE_S)
        if tell:
            _tell(user_id)

    def _write_end(self, session: Session, reason: str) -> None:
        user_id = session.request.user_id
        with contextlib.suppress(redis.RedisError), self._pen:
            if user_id not in self._sessions:
                get_redis().delete(f"{_SESSION}{user_id}")
                end = {"reason": reason, "at": utcnow().isoformat(), "put_back": session.put_back}
                get_redis().set(f"{_ENDED}{user_id}", json.dumps(end), ex=3600)
        _tell(user_id)

    # --- lamps that wait to be put back -----------------------------------------------------------------------------------

    def put_back_later(self) -> None:
        if not self._closing and (self._later is None or self._later.done()):
            self._later = self.loop.create_task(self._put_back())

    async def _put_back(self) -> None:
        holding = Holding(f"{self.process}:restore")
        for delay in PUT_BACK_AFTER_S:
            await asyncio.sleep(delay)
            left = await asyncio.to_thread(store.left_behind)
            if not left:
                return
            for light_id, link, snapshot in left:
                if not await asyncio.to_thread(holding.take, [light_id]):
                    continue  # somebody uses it: it goes back at the end of that
                try:
                    if await self._put_back_one(link, snapshot):
                        await asyncio.to_thread(store.put_back, light_id)
                finally:
                    await asyncio.to_thread(holding.let_go, [light_id])

    @staticmethod
    async def _put_back_one(link: Link, snapshot: Snapshot) -> bool:
        lamp = adapters.adapter(link)
        try:
            async with asyncio.timeout(15):
                await lamp.open()
                await lamp.restore(snapshot)
            return True
        except LightError as exc:
            logger.info("lamps couldn't be put back yet", extra={"kind": link.address_kind, "code": exc.code})
        except Exception:
            logger.warning("lamps couldn't be put back yet", exc_info=True, extra={"kind": link.address_kind})
        finally:
            await lamp.close()
        return False

    # --- messages ---------------------------------------------------------------------------------------------------------

    def _listen(self) -> None:
        while not self._ending.is_set():
            try:
                with get_redis().pubsub(ignore_subscribe_messages=True) as ears:
                    ears.subscribe(CHANNEL)
                    ears.get_message(timeout=0.5)  # Redis said yes
                    self.listening.set()
                    while not self._ending.is_set():
                        message = ears.get_message(timeout=0.5)
                        if message is not None:
                            self._hear(message.get("data"))
            except (redis.RedisError, OSError, ValueError):
                self._ending.wait(2)

    def _hear(self, data: Any) -> None:
        try:
            message = json.loads(data)
            op = str(message["op"])
            if message.get("from") == self.process:
                return
            request = Request.from_json(message["request"]) if message.get("request") else None
        except Exception:  # anybody who reaches Redis can say anything here: what isn't ours is ignored
            return
        asyncio.run_coroutine_threadsafe(self._do(op, request, str(message.get("id") or "")), self.loop)

    async def _do(self, op: str, request: Request | None, ident: str) -> None:
        if op == "recheck":
            await self._recheck(request.user_id if request is not None else None)
            return
        if request is None or op not in ("start", "stop") or (op == "stop" and not self.has(request.user_id)):
            return
        if op == "start" and not await asyncio.to_thread(self._claim, ident):
            return  # another process was quicker
        try:
            done = await (self._start(request) if op == "start" else self._stop(request.user_id))
            answer: dict[str, Any] = {"ok": done}
        except SonaraError as exc:
            answer = {
                "error": {
                    "code": exc.code,
                    "status": exc.status_code,
                    "message": exc.message,
                    "details": exc.details,
                }
            }
        except Exception:
            logger.exception("a message to the lights failed")
            answer = {
                "error": {"code": "service_unavailable", "status": 503, "message": NOBODY, "details": None}
            }
        await asyncio.to_thread(_answer, ident, answer)

    def _claim(self, ident: str) -> bool:
        return bool(get_redis().set(f"{_CLAIM}{ident}", self.process, nx=True, ex=ALIVE_S))


# --- from other threads and processes -------------------------------------------------------------------------------------

_lock = threading.Lock()
_runtime: Runtime | None = None
_serving = False  # this is an API process


def running() -> Runtime | None:
    return _runtime


def _here() -> Runtime:
    global _runtime
    with _lock:
        if _runtime is None:
            _runtime = Runtime()
        return _runtime


def begin() -> None:
    """The API process starts. A thread only when lights are turned on, or when lamps wait to be put back."""
    global _serving
    _serving = True
    try:
        with session_scope() as db:
            wanted = store.wanted(db)
    except Exception:
        logger.warning("the lights couldn't be looked at", exc_info=True)
        return
    if wanted:
        runtime = _here()
        runtime.loop.call_soon_threadsafe(runtime.put_back_later)


def settle() -> None:
    """Some lamps couldn't be put back: try again, later and a few times."""
    if _serving or _runtime is not None:
        runtime = _here()
        runtime.loop.call_soon_threadsafe(runtime.put_back_later)


def listen() -> None:
    """Lights are turned on: from now on this process hears messages about them (nothing in a worker)."""
    if _serving:
        _here()


def finish(seconds: float = SHUTDOWN_S) -> None:
    """The API process ends: every lamp goes back to how it was."""
    global _runtime, _serving
    with _lock:
        runtime, _runtime, _serving = _runtime, None, False
    if runtime is not None:
        runtime.shutdown(seconds)


def _tell(user_id: uuid.UUID) -> None:
    from sonara.services import events

    events.publish(user_id, "visualizer.settings.updated", {"what": "lights"})


def _answer(ident: str, answer: dict[str, Any]) -> None:
    with contextlib.suppress(redis.RedisError):
        pipe = get_redis().pipeline()
        pipe.lpush(f"{_REPLY}{ident}", json.dumps(answer))
        pipe.expire(f"{_REPLY}{ident}", 60)
        pipe.execute()


def ask(op: str, request: Request, seconds: float = ANSWER_S) -> dict[str, Any]:
    """Have another process do it, and wait for its answer. ServiceUnavailable when nobody answers."""
    ident = uuid.uuid4().hex
    try:
        client = get_redis()
        if not client.publish(CHANNEL, json.dumps({"op": op, "request": request.to_json(), "id": ident})):
            raise ServiceUnavailable(NOBODY, details={"reason": "nobody"})
        until = time.monotonic() + seconds
        while time.monotonic() < until:
            found = client.blpop([f"{_REPLY}{ident}"], timeout=1)
            if found:
                answer = json.loads(found[1])
                if error := answer.get("error"):
                    raise IntegrationError(error["message"], code=error["code"], status_code=error["status"],
                                           details=error["details"])  # fmt: skip
                return dict(answer["ok"])
    except redis.RedisError as exc:
        raise ServiceUnavailable(NOBODY, details={"reason": "nobody"}) from exc
    raise ServiceUnavailable("The lights didn't answer in time.", details={"reason": "nobody"})


def _read(key: str) -> dict[str, Any] | None:
    try:
        raw = get_redis().get(key)
        value = json.loads(raw) if raw else None
    except (redis.RedisError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def current(user_id: uuid.UUID) -> dict[str, Any] | None:
    """This person's session, whichever process it's in."""
    return _read(f"{_SESSION}{user_id}")


def ended(user_id: uuid.UUID) -> dict[str, Any] | None:
    """Why the last session ended, within the last hour."""
    return _read(f"{_ENDED}{user_id}")


def _elsewhere(user_id: uuid.UUID) -> bool:
    doc, runtime = current(user_id), _runtime
    return doc is not None and (runtime is None or doc.get("process") != runtime.process)


def start(request: Request, *, here: bool) -> dict[str, Any]:
    """Lights on, or on with other devices. ``here``: this is an API process, so they may run in it."""
    if not here and _runtime is None:
        return ask("start", request)
    if _elsewhere(request.user_id):
        with contextlib.suppress(ServiceUnavailable):  # that process is gone; what it wrote runs out
            ask("stop", request, 9.0)
    runtime = _here()
    return runtime.call(runtime._start(request), ANSWER_S)


def stop(user_id: uuid.UUID) -> dict[str, Any]:
    """Lights off, and as they were."""
    runtime = _runtime
    if runtime is not None and runtime.has(user_id):
        return runtime.call(runtime._stop(user_id), STOP_S)
    if _elsewhere(user_id):
        return ask("stop", Request(user_id))
    return {"lights": [], "put_back": True}


def recheck(user_id: uuid.UUID | None = None) -> None:
    """Every session (or one person's) looks at what it may use again, in every process. Best effort: they do every quarter of a
    minute anyway."""
    runtime = _runtime
    if runtime is not None:
        asyncio.run_coroutine_threadsafe(runtime._recheck(user_id), runtime.loop)
    message = {"op": "recheck", "request": Request(user_id).to_json() if user_id is not None else None,
               "from": runtime.process if runtime is not None else None}  # fmt: skip
    with contextlib.suppress(redis.RedisError):
        get_redis().publish(CHANNEL, json.dumps(message))
