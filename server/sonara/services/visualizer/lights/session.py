"""Somebody's lights while they follow the music.

:class:`Session` thinks: every 40 ms it asks the feed how the music is, works out what each zone shows, and leaves the newest
picture with each :class:`Driver`. A driver looks after one device at its own pace: connect, remember how the lamps look, show the
newest picture, and put everything back. A device that is slow, or gone, holds up nobody: it misses pictures.

**When a device fails** it's closed, left alone for 1, 2, 4, 8, 16 seconds, and tried again; after five failures in a row it's
paused: administrators are told once, and it's asked again every minute. What trying again can't change (a refused key, a
strange certificate) isn't tried again at all, because some devices lock out who asks too often. While another program sends
colors to it, it's left alone.

**How a session ends**: its person ends it, its player hasn't been heard of for a minute (a closed tab, a phone out of reach), nothing
played for a quarter of an hour, or somebody took away what it needs (the server's switch, the light, the account). Every
end puts the lamps back.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import time
import uuid
from collections.abc import Callable
from datetime import datetime
from typing import Any, Protocol

from sonara.core.errors import SonaraError
from sonara.core.ids import uuid7
from sonara.core.timeutil import utcnow
from sonara.services.visualizer.lights import adapters, color
from sonara.services.visualizer.lights.adapters.base import Frame, Snapshot
from sonara.services.visualizer.lights.errors import CODES, LightError, status_of
from sonara.services.visualizer.lights.feed import Feed
from sonara.services.visualizer.lights.guard import FlashGuard
from sonara.services.visualizer.lights.mapping import MAX_STOPS, Mapper, Scene, ZoneInfo
from sonara.services.visualizer.lights.store import LampPlan, Plan, Request

logger = logging.getLogger("sonara.visualizer.lights")

__all__ = ["Desk", "Driver", "Session"]

TICK_S, SLOW_TICK_S = 0.04, 0.1
OPEN_S, APPLY_S, RESTORE_S = 10.0, 10.0, 8.0
STEADY_S = 3.0  # works for so long: it's well again
MAX_FAILURES = 5
PAUSED_S = 60.0
ELSEWHERE_S = 30.0  # while another program uses it
GONE_S = 60.0  # without its player
IDLE_S = 15 * 60.0  # nothing played
REST_S = 5.0  # paused for so long: "as they were before"
WATCH_S = 1.0
CHECK_S = 15.0  # what may have changed: the account, the light, the settings


class Desk(Protocol):
    """What a session leaves to others: the database, and telling people."""

    async def keep(self, light_id: uuid.UUID, snapshot: Snapshot) -> None: ...
    async def put_back(self, light_id: uuid.UUID) -> None: ...
    async def outcome(
        self, light_id: uuid.UUID, code: str | None, failures: int, *, paused: bool
    ) -> None: ...
    async def plan(self, request: Request) -> Plan: ...
    async def hold(self, light_ids: list[uuid.UUID]) -> dict[uuid.UUID, Snapshot | None]:
        """Take these for this session: those that weren't in somebody else's hands, each with how its lamps looked when an
        earlier session couldn't put them back."""
        ...

    async def let_go(self, light_ids: list[uuid.UUID]) -> None: ...
    def left(self, light_id: uuid.UUID) -> None:
        """The lamps couldn't be put back: somebody has to try again later."""
        ...

    def changed(self, session: Session) -> None:
        """Something people see changed."""
        ...


class Driver:
    """One device of a session."""

    def __init__(
        self, lamp: LampPlan, before: Snapshot | None, desk: Desk, changed: Callable[[], None]
    ) -> None:
        self.lamp = lamp
        self.adapter = adapters.adapter(lamp.link)
        self.state = "starting"  # on, retrying, paused, resting
        self.code: str | None = None
        self.failures = 0
        self.frame: Frame | None = None  # the newest picture
        self._desk, self._changed = desk, changed
        self._before = before
        self._touched = before is not None  # there is something to put back
        self._open = False
        self._resting = False
        self._given_up = False
        self._wake = asyncio.Event()
        self._known: str | None = "?"  # the outcome that is in the database
        self._task = asyncio.create_task(self._run())

    @property
    def fast(self) -> bool:
        return self.adapter.interval_s < 0.1

    def rest(self, on: bool) -> None:
        if on != self._resting:
            self._resting = on
            self._wake.set()

    def _say(self, state: str, code: str | None) -> None:
        if (state, code) != (self.state, self.code):
            self.state, self.code = state, code
            self._changed()

    # --- going ------------------------------------------------------------------------------------------------------------

    async def _run(self) -> None:
        while True:
            if self._resting or self._given_up:
                self._say(*(("paused", self.code) if self._given_up else ("resting", None)))
                await self._sleep(None)
                continue
            try:
                await self._drive()
            except Exception as exc:
                if seconds := await self._failed(self._code(exc)):
                    await self._sleep(seconds)

    async def _drive(self) -> None:
        """Until it has to rest. Raises whatever goes wrong."""
        async with asyncio.timeout(OPEN_S):
            self._open = True
            await self.adapter.open()
            if not self._touched:
                before = await self.adapter.snapshot()
                if before is not None:
                    await self._desk.keep(self.lamp.id, before)  # before the first change
                self._before, self._touched = before, True
        begin = time.monotonic()
        while not self._resting:
            if self.frame is None:
                await asyncio.sleep(0.02)
                continue
            async with asyncio.timeout(APPLY_S):
                delay = await self.adapter.apply(self.frame)
            if not self.failures:
                self._say("on", None)
            if self._known is not None and time.monotonic() - begin >= STEADY_S:
                self.failures, self._known = 0, None
                self._say("on", None)
                await self._desk.outcome(self.lamp.id, None, 0, paused=False)
            await asyncio.sleep(delay)
        async with asyncio.timeout(RESTORE_S):
            await self._restore()
        await self._close()

    def _code(self, exc: BaseException) -> str:
        if isinstance(exc, LightError):
            return exc.code
        if isinstance(exc, TimeoutError):
            return "timeout"
        logger.error(
            "a light failed",
            exc_info=exc,
            extra={"light_id": str(self.lamp.id), "kind": self.lamp.link.address_kind},
        )
        return "failed"

    async def _failed(self, code: str) -> float:
        """Seconds until the next try."""
        await self._close()
        if code == "in_use_elsewhere":
            self._say("retrying", code)
            await self._note(code, paused=False)
            return ELSEWHERE_S
        self.failures += 1
        refused = status_of(code) == "refused"
        paused = refused or self.failures >= MAX_FAILURES
        self._say("paused" if paused else "retrying", code)
        await self._note(code, paused=paused)
        self._given_up = refused
        return 0 if refused else PAUSED_S if paused else float(min(16, 2 ** (self.failures - 1)))

    async def _note(self, code: str, *, paused: bool) -> None:
        known = f"{code}{' paused' if paused else ''}"
        if known != self._known:
            self._known = known
            await self._desk.outcome(self.lamp.id, code, self.failures, paused=paused)

    async def _sleep(self, seconds: float | None) -> None:
        """Until then, or until it has to rest or goes on."""
        self._wake.clear()
        with contextlib.suppress(TimeoutError):
            async with asyncio.timeout(seconds):
                await self._wake.wait()

    # --- back to how it was -----------------------------------------------------------------------------------------------

    async def _restore(self) -> None:
        if self._touched:
            await self.adapter.restore(self._before)
            if self._before is not None:
                await self._desk.put_back(self.lamp.id)
            self._before, self._touched = None, False

    async def _close(self) -> None:
        if self._open:
            self._open = False
            with contextlib.suppress(Exception):
                async with asyncio.timeout(3):
                    await self.adapter.close()

    async def finish(self) -> bool:
        """Stop, and put the lamps back. False: it couldn't be done now."""
        self._task.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await self._task
        for _ in range(2):  # once on the connection there is, once on a new one
            if not self._touched or (self._before is None and not self._open):
                break
            try:
                async with asyncio.timeout(RESTORE_S):
                    if not self._open:
                        self._open = True
                        await self.adapter.open()
                    await self._restore()
            except Exception as exc:
                self._code(exc)
                await self._close()
        await self._close()
        if self._touched and self._before is not None:
            self._desk.left(self.lamp.id)
            return False
        return True

    def doc(self) -> dict[str, Any]:
        return {"id": str(self.lamp.id), "status": self.state, "code": self.code,
                "message": CODES[self.code][1] if self.code else None}  # fmt: skip


class Session:
    """See the module docstring. ``run`` returns why it ended."""

    def __init__(self, request: Request, plan: Plan, feed: Feed, desk: Desk) -> None:
        self.id = uuid7()
        self.started_at: datetime = utcnow()
        self.request, self.plan, self.feed = request, plan, feed
        self.put_back = True  # whether every lamp could be, once it's over
        self.ready = False  # it knows which devices it has
        self._desk = desk
        self._drivers: dict[uuid.UUID, Driver] = {}
        self._taken: set[uuid.UUID] = set()  # lights in somebody else's hands
        self._guard = FlashGuard()
        self._mapper = self._new_mapper()
        self._over: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        self._paused_at: float | None = None
        self._state = ""
        self._changing = asyncio.Lock()

    # --- what people see --------------------------------------------------------------------------------------------------

    @property
    def state(self) -> str:
        if self.feed.absent_s > 5:
            return "waiting"  # for its player
        if self.feed.playing:
            return "playing"
        return "resting" if self._resting else "paused"

    def doc(self) -> dict[str, Any]:
        lights = [d.doc() for d in self._drivers.values()]
        lights += [{"id": str(i), "status": "in_use", "code": None, "message": "Somebody else's music has it now."}
                   for i in self._taken]  # fmt: skip
        order = {str(lamp.id): n for n, lamp in enumerate(self.plan.lamps)}
        lights.sort(key=lambda light: order.get(str(light["id"]), 99))
        return {
            "id": str(self.id), "started_at": self.started_at.isoformat(), "origin": self.request.origin,
            "device_id": str(self.feed.device_id) if self.feed.device_id else None,
            "follows": "device" if self.request.device_id else "any", "state": self.state,
            "basis": self.feed.basis if self.feed.playing else None, "lights": lights,
        }  # fmt: skip

    @property
    def settled(self) -> bool:
        """Whether every device has said something about itself."""
        return all(d.state != "starting" for d in self._drivers.values())

    @property
    def light_ids(self) -> list[uuid.UUID]:
        return list(self._drivers)

    # --- one after another ------------------------------------------------------------------------------------------------

    def end(self, reason: str) -> None:
        if not self._over.done():
            self._over.set_result(reason)

    async def run(self) -> str:
        jobs = [asyncio.create_task(self._think()), asyncio.create_task(self._watch())]
        for job in jobs:
            job.add_done_callback(self._stopped)
        try:
            await self.adopt(self.plan)
            self.ready = True
            return await self._over
        finally:
            for job in jobs:
                job.cancel()
            await asyncio.gather(*jobs, return_exceptions=True)
            async with self._changing:
                await self._drop(list(self._drivers))
            self.feed.close()

    def _stopped(self, job: asyncio.Task[None]) -> None:
        """Neither part ever ends by itself: a mistake in one must not leave the lamps as they are."""
        if not job.cancelled() and (exc := job.exception()) is not None:
            logger.error("a lighting session failed", exc_info=exc, extra={"session_id": str(self.id)})
            self.end("failed")

    # --- which devices ----------------------------------------------------------------------------------------------------

    def _new_mapper(self) -> Mapper:
        zones = []
        for lamp in self.plan.lamps:
            strip = lamp.link.address_kind == "openrgb" or (
                lamp.link.address_kind == "wled" and lamp.config.mode == "live"
            )
            for zone in lamp.config.zones:
                zones.append(ZoneInfo(f"{lamp.id}/{zone.id}", zone.side, zone.band, MAX_STOPS if strip else 1,
                                      lamp.config.max_brightness, lamp.config.pulse and strip))  # fmt: skip
        return Mapper(zones, self.plan.choices, gentle=self.plan.gentle)

    async def adopt(self, plan: Plan) -> None:
        """Go on with these devices and choices. What didn't change goes on without a blink."""
        async with self._changing:
            before = {lamp.id: lamp for lamp in self.plan.lamps}
            after = {lamp.id: lamp for lamp in plan.lamps}
            self.plan = plan
            if list(before.values()) != list(after.values()):
                self._mapper = (
                    self._new_mapper()
                )  # with the plan, before anything waits: a picture is of one plan
            else:
                self._mapper.choices, self._mapper.gentle = plan.choices, plan.gentle
            gone = [i for i in self._drivers if after.get(i) != before.get(i)]
            if gone:
                await self._drop(gone)
            self._taken &= set(after)
            new = [i for i in after if i not in self._drivers]
            held = await self._desk.hold(new) if new else {}
            for light_id, snapshot in held.items():
                self._drivers[light_id] = Driver(after[light_id], snapshot, self._desk, self._tell)
            taken = {i for i in new if i not in held}
            if gone or held or taken != self._taken:
                self._taken = taken
                self._tell()

    async def _drop(self, light_ids: list[uuid.UUID]) -> None:
        drivers = [self._drivers.pop(i) for i in light_ids if i in self._drivers]
        if drivers:
            done = await asyncio.gather(*(d.finish() for d in drivers))
            self.put_back = self.put_back and all(done)
            await self._desk.let_go([d.lamp.id for d in drivers])

    def _tell(self) -> None:
        self._desk.changed(self)

    # --- thinking ---------------------------------------------------------------------------------------------------------

    @property
    def _resting(self) -> bool:
        return (self.plan.choices.on_pause == "restore" and self._paused_at is not None
                and time.monotonic() - self._paused_at >= REST_S)  # fmt: skip

    async def _think(self) -> None:
        while True:
            now = time.monotonic()
            playing = self.feed.playing
            self._paused_at = None if playing else self._paused_at or now
            resting = self._resting
            for driver in self._drivers.values():
                driver.rest(resting)
            if not resting:
                frames = self.picture(now)
                for light_id, driver in self._drivers.items():
                    driver.frame = frames.get(light_id, driver.frame)
            await asyncio.sleep(TICK_S if any(d.fast for d in self._drivers.values()) else SLOW_TICK_S)

    def picture(self, now: float) -> dict[uuid.UUID, Frame]:
        """What each device of the plan shows at ``now`` (seconds of a steady clock): the music as it is through the mapping and the
        flash guard. Nothing here waits or looks at a clock, so a test can call it moment by moment."""
        choices, playing = self.plan.choices, self.feed.playing
        own = color.palette(choices.own_colors) if choices.colors == "own" else ()
        scene = Scene(
            "playing" if playing else "paused",
            self.feed.sound() if playing else None,
            own or self.feed.palette(),
        )
        shades = {
            key: self._guard.limit(key, shade, now) for key, shade in self._mapper.step(now, scene).items()
        }
        return {
            lamp.id: Frame({zone.id: shades[f"{lamp.id}/{zone.id}"] for zone in lamp.config.zones},
                           self._mapper.transition_ms, 0.25 if self.plan.gentle else 1.0)
            for lamp in self.plan.lamps
        }  # fmt: skip

    async def _watch(self) -> None:
        check_at = time.monotonic() + CHECK_S
        failed = False
        while True:
            try:
                await self.feed.refresh()
                failed = False
            except Exception:
                if not failed:
                    logger.exception(
                        "the lights couldn't ask about a song", extra={"session_id": str(self.id)}
                    )
                failed = True
            now = time.monotonic()
            if self.feed.absent_s > GONE_S:
                self.end("player_gone")
            elif self._paused_at is not None and now - self._paused_at > IDLE_S:
                self.end("idle")
            if now >= check_at:
                check_at = now + CHECK_S
                await self.check()
            state = f"{self.state} {self.feed.basis} {self.feed.device_id}"
            if state != self._state:
                self._state = state
                self._tell()
            await asyncio.sleep(WATCH_S)

    async def check(self) -> None:
        """Whether everything is still as it was: the account, the devices, the settings. What isn't allowed any more ends."""
        try:
            plan = await self._desk.plan(self.request)
        except SonaraError as exc:
            self.end(str((exc.details or {}).get("reason") or "not_allowed"))
            return
        except Exception:
            logger.exception("a lighting session couldn't be checked", extra={"session_id": str(self.id)})
            return  # the database is away for a moment: go on, ask again
        await self.adopt(plan)
