"""OpenRGB (https://openrgb.org): keyboards, memory, fans and strips of a PC, through its SDK server (TCP 6742).

The protocol has **no sign-in and no encryption**: whoever reaches the port can change the lights. OpenRGB runs on somebody's PC, so
its server has to listen on that PC's address in the network, and a firewall should let in only this server.

Little-endian packets: ``ORGB``, device, packet id, size, then the body. The version of the protocol is agreed on first (we speak 0 to
5; an old server doesn't answer the question at all). A controller describes its modes, zones and LEDs; we switch it to
its direct mode and send colors per zone, at most 15 times a second and only when the last ones are out of our hands: memory and
mainboards sit on slow buses.

**Never used**: ``SAVEMODE`` (it writes to the device's flash, which wears out), and controllers whose direct mode saves by itself or that
have none.

**Before and after.** The mode each controller had, with its settings and colors, is read before and set again afterwards. OpenRGB only
knows what it set or read itself: what a device showed before OpenRGB was started can't be brought back, and it doesn't
tell whether a device really went back.
"""

from __future__ import annotations

import asyncio
import base64
import contextlib
import hashlib
import struct
import time
from dataclasses import dataclass, field
from typing import Any

import numpy as np

from sonara.services.visualizer.lights import network
from sonara.services.visualizer.lights.adapters.base import (
    MAX_TARGETS,
    Adapter,
    Found,
    Frame,
    Link,
    Snapshot,
    Target,
    clean_name,
    spread,
)
from sonara.services.visualizer.lights.errors import LightError

MAGIC = b"ORGB"
HEADER = struct.Struct("<4sIII")
PROTOCOL = 5
COUNT, DATA, VERSION, CLIENT_NAME, LIST_UPDATED = 0, 1, 40, 50, 100
UPDATE_ZONE, CUSTOM_MODE, UPDATE_MODE, UPDATE_LEDS = 1051, 1100, 1101, 1050
VERSION_WAIT_S, ANSWER_WAIT_S = 1.5, 4.0
MAX_CONTROLLERS, MAX_PACKET = 128, 2 * 1024 * 1024
REFRESH_S = 5.0
HAS_PER_LED, SAVES_BY_ITSELF = 1 << 5, 1 << 9  # flags of a mode
PER_LED = 1  # color mode
# how OpenRGB picks the mode for colors from outside
DIRECT = ("Direct", "Custom", "Static")


def packet(ident: int, device: int = 0, body: bytes = b"") -> bytes:
    return HEADER.pack(MAGIC, device, ident, len(body)) + body


def _sized(body: bytes) -> bytes:
    """A block that begins with its own size."""
    return struct.pack("<I", len(body) + 4) + body


def zone_colors(zone: int, colors: bytes) -> bytes:
    """The body of UPDATEZONELEDS. ``colors``: R G B 0 each."""
    return _sized(struct.pack("<IH", zone, len(colors) // 4) + colors)


def all_colors(colors: bytes) -> bytes:
    return _sized(struct.pack("<H", len(colors) // 4) + colors)


def set_mode(index: int, block: bytes) -> bytes:
    return _sized(struct.pack("<i", index) + block)


class _Reader:
    """Reads a description. LightError ``bad_answer`` when it ends too early."""

    def __init__(self, data: bytes, version: int) -> None:
        self.data, self.at, self.version = data, 0, version

    def take(self, size: int) -> bytes:
        if size < 0 or self.at + size > len(self.data):
            raise LightError("bad_answer")
        part = self.data[self.at : self.at + size]
        self.at += size
        return part

    def u16(self) -> int:
        return int.from_bytes(self.take(2), "little")

    def u32(self) -> int:
        return int.from_bytes(self.take(4), "little")

    def i32(self) -> int:
        return int.from_bytes(self.take(4), "little", signed=True)

    def text(self) -> str:
        return self.take(self.u16()).split(b"\0", 1)[0].decode("utf-8", "replace")


@dataclass(frozen=True, slots=True)
class Mode:
    name: str
    flags: int
    color_mode: int
    block: bytes  # as it came, to be sent back the same


@dataclass(frozen=True, slots=True)
class Part:
    """A zone of a controller."""

    name: str
    leds: int


@dataclass(slots=True)
class Controller:
    name: str
    key: str
    index: int
    active: int
    modes: list[Mode]
    parts: list[Part]
    colors: bytes
    last: dict[int, tuple[bytes, float]] = field(default_factory=dict)

    @property
    def usable(self) -> bool:
        """Whether its direct mode takes single colors without writing them to its memory every time."""
        for name in DIRECT:
            mode = next((m for m in self.modes if m.name == name), None)
            if mode is not None:
                return bool(mode.flags & HAS_PER_LED) and not mode.flags & SAVES_BY_ITSELF
        return False


def _mode(r: _Reader) -> Mode:
    begin = r.at
    name = r.text()
    r.take(4)  # value
    flags = r.u32()
    r.take(8)  # speed from, to
    if r.version >= 3:
        r.take(8)  # brightness from, to
    r.take(8 + 4)  # colors from, to; speed
    if r.version >= 3:
        r.take(4)  # brightness
    r.take(4)  # direction
    color_mode = r.u32()
    r.take(4 * r.u16())
    return Mode(name, flags, color_mode, r.data[begin : r.at])


def _part(r: _Reader) -> Part:
    name = r.text()
    r.take(4 + 8)  # type, LEDs from, to
    leds = r.u32()
    r.take(r.u16())  # where they sit
    if r.version >= 4:
        for _ in range(r.u16()):
            r.text()
            r.take(12)
    if r.version >= 5:
        r.take(4)
    if leds > 4096:
        raise LightError("bad_answer")
    return Part(name, leds)


def parse_controller(data: bytes, version: int, index: int) -> Controller:
    r = _Reader(data, version)
    r.take(4)  # size
    r.take(4)  # type
    name = r.text()
    vendor = r.text() if version >= 1 else ""
    r.text()  # description
    r.text()  # version of its firmware
    serial = r.text()
    r.text()  # location: changes with the socket it's in and with every start for some
    count = r.u16()
    active = r.i32()
    modes = [_mode(r) for _ in range(count)]
    parts = [_part(r) for _ in range(r.u16())]
    for _ in range(r.u16()):  # LEDs
        r.text()
        r.take(4)
    colors = r.take(4 * r.u16())
    key = hashlib.sha256("|".join((name, vendor, serial)).encode()).hexdigest()[:12]
    return Controller(clean_name(name, "Controller"), key, index, active, modes, parts, colors)


class OpenRgb(Adapter):
    interval_s = 1 / 15

    def __init__(self, link: Link) -> None:
        super().__init__(link)
        self.gamma = bool(link.options.get("gamma", True))
        self.version = 0
        self._writer: asyncio.StreamWriter | None = None
        self._listener: asyncio.Task[None] | None = None
        self._waiting: dict[int, asyncio.Future[bytes]] = {}
        self._controllers: dict[str, Controller] = {}
        self._changed = False  # the list of devices, since it was read
        self._lost = False
        self._direct = False  # the controllers were told to take our colors

    async def open(self) -> None:
        reader, self._writer = await network.connect(await self.pinned())
        self._lost = self._changed = self._direct = False
        self._listener = asyncio.create_task(self._listen(reader))
        self._send(VERSION, body=struct.pack("<I", PROTOCOL))
        try:
            answer = await self._wait(VERSION, VERSION_WAIT_S)
            self.version = min(PROTOCOL, int.from_bytes(answer[:4], "little"))
        except LightError as exc:
            if exc.code != "timeout":
                raise
            self.version = 0  # OpenRGB 0.3 doesn't know the question
        self._send(CLIENT_NAME, body=b"Sonara\0")
        await self._load()

    async def _listen(self, reader: asyncio.StreamReader) -> None:
        """Takes in everything the server says, also what nobody asked for."""
        error = LightError("unreachable")
        try:
            while True:
                magic, _, ident, size = HEADER.unpack(await reader.readexactly(HEADER.size))
                if magic != MAGIC or size > MAX_PACKET:
                    error = LightError("wrong_device")
                    break
                body = await reader.readexactly(size) if size else b""
                if ident == LIST_UPDATED:
                    self._changed = True
                waiting = self._waiting.pop(ident, None)
                if waiting is not None and not waiting.done():
                    waiting.set_result(body)
        except (OSError, asyncio.IncompleteReadError):
            pass
        self._lost = True
        for waiting in self._waiting.values():
            if not waiting.done():
                waiting.set_exception(error)
        self._waiting.clear()

    def _send(self, ident: int, device: int = 0, body: bytes = b"") -> None:
        if self._writer is None or self._lost:
            raise LightError("unreachable")
        if ident in (COUNT, DATA, VERSION):
            self._waiting[ident] = asyncio.get_running_loop().create_future()
        self._writer.write(packet(ident, device, body))

    async def _wait(self, ident: int, seconds: float = ANSWER_WAIT_S) -> bytes:
        waiting = self._waiting.get(ident)
        if waiting is None:
            raise LightError("unreachable")
        try:
            return await asyncio.wait_for(waiting, seconds)
        except TimeoutError:
            self._waiting.pop(ident, None)
            raise LightError("timeout") from None

    async def _load(self) -> None:
        """Every controller. When the list changes while it's read, once more from the beginning."""
        for _ in range(3):
            self._changed = False
            self._send(COUNT)
            answer = await self._wait(COUNT)
            count = int.from_bytes(answer[:4], "little")
            if count > MAX_CONTROLLERS:
                raise LightError("bad_answer")
            found: dict[str, Controller] = {}
            for index in range(count):
                self._send(DATA, index, struct.pack("<I", self.version) if self.version else b"")
                data = await self._wait(DATA)
                if self._changed:
                    break
                controller = parse_controller(data, self.version, index)
                same = 1
                while controller.key in found:  # two bars of the same memory
                    same += 1
                    controller.key = f"{controller.key.split('-')[0]}-{same}"
                found[controller.key] = controller
            if not self._changed:
                self._controllers = found
                break
        else:
            raise LightError("overloaded")
        if self.link.zones:
            self.zones_with(
                {f"{c.key}.{n}" for c in self._controllers.values() if c.usable for n in range(len(c.parts))}
            )

    async def probe(self) -> Found:
        targets = [Target(f"{c.key}.{n}", clean_name(f"{c.name}: {p.name}" if len(c.parts) > 1 else c.name, c.name), "part", True, p.leds)
                   for c in self._controllers.values() if c.usable for n, p in enumerate(c.parts) if p.leds]  # fmt: skip
        notes = ["openrgb_open_port", "openrgb_restore"]
        if any(not c.usable for c in self._controllers.values()):
            notes.append("openrgb_left_out")
        if len(targets) > MAX_TARGETS:
            notes.append("too_many_targets")
        return Found("OpenRGB", f"OpenRGB SDK {self.version}", "", tuple(targets[:MAX_TARGETS]), round(1 / self.interval_s, 1),
                     tuple(notes))  # fmt: skip

    def _used(self) -> list[Controller]:
        keys = {t.partition(".")[0] for z in self.link.zones for t in z.targets}
        return [c for c in self._controllers.values() if c.key in keys and c.usable]

    # --- the state before -------------------------------------------------------------------------------------------------

    async def snapshot(self) -> Snapshot | None:
        kept: dict[str, Any] = {}
        for c in self._used():
            if 0 <= c.active < len(c.modes):
                mode = c.modes[c.active]
                kept[c.key] = {"mode": c.active, "name": mode.name, "block": base64.b64encode(mode.block).decode(),
                               "colors": base64.b64encode(c.colors).decode() if mode.color_mode == PER_LED else None}  # fmt: skip
        return {"protocol": self.version, "controllers": kept}

    async def restore(self, before: Snapshot | None) -> None:
        if not before:
            return
        if self._changed:
            await self._load()
        for key, state in (before.get("controllers") or {}).items():
            c = self._controllers.get(key)
            if c is None or not isinstance(state, dict):
                continue
            index = state.get("mode")
            if (before.get("protocol") == self.version and isinstance(index, int) and 0 <= index < len(c.modes)
                    and c.modes[index].name == state.get("name")):  # fmt: skip
                self._send(UPDATE_MODE, c.index, set_mode(index, base64.b64decode(state["block"])))
            if state.get("colors"):
                colors = base64.b64decode(state["colors"])
                if len(colors) == len(c.colors):
                    self._send(UPDATE_LEDS, c.index, all_colors(colors))
        await self._flush()

    async def _flush(self) -> None:
        assert self._writer is not None
        try:
            await asyncio.wait_for(self._writer.drain(), 2.0)
        except (OSError, TimeoutError):
            raise LightError("unreachable") from None
        if self._lost:
            raise LightError("unreachable")

    # --- colors -----------------------------------------------------------------------------------------------------------

    async def apply(self, frame: Frame) -> float:
        if self._lost or self._writer is None:
            raise LightError("unreachable")
        if self._changed:  # numbers of devices mean others now
            await self._load()
            self._direct = False
        if not self._direct:
            for c in self._used():
                self._send(CUSTOM_MODE, c.index)
            self._direct = True
        if self._writer.transport.get_write_buffer_size() > 0:
            return self.interval_s  # the last one isn't out yet: the next call has newer ones
        now = time.monotonic()
        for zone in self.link.zones:
            shade = frame.zones.get(zone.id)
            if shade is None:
                continue
            for target in zone.targets:
                key, _, number = target.partition(".")
                device = self._controllers.get(key)
                if (
                    device is None
                    or not device.usable
                    or not number.isdigit()
                    or int(number) >= len(device.parts)
                ):
                    continue
                leds = device.parts[int(number)].leds
                if not leds:
                    continue
                rgb = spread(shade, leds, gamma=self.gamma)
                colors = np.concatenate([rgb, np.zeros((leds, 1), dtype=np.uint8)], axis=1).tobytes()
                last = device.last.get(int(number))
                if last is not None and last[0] == colors and now - last[1] < REFRESH_S:
                    continue
                device.last[int(number)] = (colors, now)
                self._send(UPDATE_ZONE, device.index, zone_colors(int(number), colors))
        return self.interval_s

    async def close(self) -> None:
        if self._listener is not None:
            self._listener.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._listener
            self._listener = None
        if self._writer is not None:
            self._writer.close()
            with contextlib.suppress(OSError, TimeoutError):
                await asyncio.wait_for(self._writer.wait_closed(), 1.0)
        self._writer = None
