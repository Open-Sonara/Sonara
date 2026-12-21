"""WLED (https://kno.wled.ge): LED strips and matrices. No sign-in, so only on private addresses.

Two ways (option ``mode``):

* ``live`` (the usual one): every LED gets its color over UDP, 25 times a second. WLED shows these *instead of* its own state and
  goes back to that by itself two seconds after the last one, also when this server dies. Up to 489 LEDs in one ``DNRGB``
  packet, more as ``DDP``, whose last packet says "show it now".
* ``calm``: one color per segment through the JSON API, about three times a second, faded by WLED. This changes WLED's state, so it is
  read before and written back afterwards. For networks where UDP doesn't get through.

WLED doesn't correct the brightness curve of live colors unless it's told to (its option "Disable realtime gamma correction" is on
by default), so that happens here (option ``gamma``).

The master brightness of WLED stays what it is and counts on top of Sonara's. When another program sends live colors, or somebody
set WLED to ignore them, Sonara says so and doesn't fight.
"""

from __future__ import annotations

import asyncio
import contextlib
import time
from typing import Any

import numpy as np
import numpy.typing as npt

from sonara.services.visualizer.lights import color, network
from sonara.services.visualizer.lights.adapters.base import (
    Adapter,
    Found,
    Frame,
    Link,
    Snapshot,
    Target,
    clean_name,
    integer,
    spread,
)
from sonara.services.visualizer.lights.errors import LightError

UDP_PORT, DDP_PORT = 21324, 4048
DNRGB, TIMEOUT_S = 4, 2  # never 255: that leaves the strip frozen for good when nobody says stop
DNRGB_MAX, DDP_MAX = 489, 480  # LEDs per packet
MAX_LEDS = 8192
CHECK_FIRST_S, CHECK_EVERY_S = 1.5, 10.0
KEEP_ALIVE_S = 0.8  # the same colors again, well before the two seconds are over
# What a segment is made of and may be written back. Its numbers and switches as WLED names them.
SEGMENT_KEYS = ("id", "start", "stop", "startY", "stopY", "grp", "spc", "of", "on", "frz", "bri", "cct", "set", "n", "col", "fx",
                "sx", "ix", "pal", "c1", "c2", "c3", "sel", "rev", "mi", "rY", "mY", "tp", "o1", "o2", "o3", "si", "m12",
                "bm")  # fmt: skip
QUIET = {"nn": True}  # "udpn": don't pass this change on to other WLEDs that are synchronized with this one


def dnrgb(leds: npt.NDArray[np.uint8], start: int = 0, timeout: int = TIMEOUT_S) -> bytes:
    """One ``DNRGB`` packet: protocol, seconds until WLED goes back, first LED (big-endian), then R G B each."""
    return bytes((DNRGB, timeout, start >> 8, start & 0xFF)) + leds.tobytes()


def ddp(leds: npt.NDArray[np.uint8], sequence: int) -> list[bytes]:
    """A frame as ``DDP`` packets: flags (version 1, "show it" on the last), sequence 1 to 15, RGB with 8 bits, the default device,
    offset in bytes and length (big-endian), then the colors."""
    packets = []
    data = leds.tobytes()
    size = DDP_MAX * 3
    for offset in range(0, len(data), size):
        part = data[offset : offset + size]
        flags = 0x41 if offset + size >= len(data) else 0x40
        header = (
            bytes((flags, sequence & 0x0F, 0x0B, 1))
            + offset.to_bytes(4, "big")
            + len(part).to_bytes(2, "big")
        )
        packets.append(header + part)
    return packets


class _Segment:
    """Where a segment's LEDs are: rows of the same length (a strip is one row)."""

    def __init__(self, raw: dict[str, Any], width: int | None, total: int) -> None:
        self.number = integer(raw.get("id"), 0, 255, 0)
        self.id = f"seg:{self.number}"
        self.name = clean_name(raw.get("n"), f"Segment {self.number + 1}")
        start, stop = integer(raw.get("start"), 0, 65535, 0), integer(raw.get("stop"), 0, 65535, 0)
        self.length = max(0, stop - start)
        self.level = (
            (integer(raw.get("bri"), 0, 255, 0) / 255) ** (1 / color.PWM_GAMMA) if raw.get("on") else 0.0
        )
        rows = [start]
        if width:
            top, bottom = integer(raw.get("startY"), 0, 1024, 0), integer(raw.get("stopY"), 0, 1024, 1)
            rows = [y * width + start for y in range(top, max(top + 1, bottom))]
        self.rows = [r for r in rows if self.length and r + self.length <= total]


class Wled(Adapter):
    def __init__(self, link: Link) -> None:
        super().__init__(link)
        self.live = link.options.get("mode", "live") != "calm"
        self.gamma = bool(link.options.get("gamma", True))
        self.interval_s = 0.04 if self.live else 0.34
        self._http: network.Http | None = None
        self._udp: network.Datagrams | None = None
        self._ddp: network.Datagrams | None = None
        self._info: dict[str, Any] = {}
        self._state: dict[str, Any] = {}
        self._segments: dict[str, _Segment] = {}
        self._leds = 0
        self._sequence = 0
        self._last: tuple[bytes, float] | None = None  # what was sent and when
        self._first_sent: float | None = None
        self._next_check = 0.0
        self._sender = ""  # the address WLED sees us at
        self._check: asyncio.Task[None] | None = None
        self._switched_on = (
            False  # once, for as long as this object lives: what somebody switches off stays off
        )
        self._prepared = False  # effect "Solid" chosen on this connection
        self._foreign = False

    # --- what is there ----------------------------------------------------------------------------------------------------

    async def open(self) -> None:
        pinned = await self.pinned()
        self._http = network.Http(self.link.address, pinned)
        info = await self._http.get("/json/info")
        if not isinstance(info, dict) or not isinstance(info.get("leds"), dict) or "ver" not in info:
            raise LightError("wrong_device")
        state = await self._http.get("/json/state")
        if not isinstance(state, dict) or not isinstance(state.get("seg"), list):
            raise LightError("wrong_device")
        self._info, self._state = info, state
        self._last = self._first_sent = None
        self._prepared = self._foreign = False
        self._leds = integer(info["leds"].get("count"), 0, MAX_LEDS, 0)
        matrix = info["leds"].get("matrix")
        width = integer(matrix.get("w"), 1, 1024, 1) if isinstance(matrix, dict) else None
        segments = [_Segment(s, width, self._leds) for s in state["seg"][:64] if isinstance(s, dict)]
        only = integer(info.get("liveseg"), -1, 255, -1)
        if self.live and only >= 0:
            # "Use main segment only": live colors reach that one, counted from its first LED
            segments = [s for s in segments if s.number == only]
            for s in segments:
                s.rows = [0]
                self._leds = s.length
        self._segments = {s.id: s for s in segments if s.rows}
        if not self.link.zones:  # only looking
            return
        self.zones_with(set(self._segments))
        if self.live:
            if state.get("lor"):
                raise LightError("overridden")
            if info.get("live") and not (self._sender and info.get("lip") == self._sender):
                self._foreign = True
                raise LightError("in_use_elsewhere")
            self._udp = await network.Datagrams.open(
                self._port(pinned, integer(info.get("udpport"), 1, 65535, UDP_PORT))
            )
            if self._leds > DNRGB_MAX:
                self._ddp = await network.Datagrams.open(self._port(pinned, DDP_PORT))

    @staticmethod
    def _port(pinned: network.Pinned, port: int) -> network.Pinned:
        """The same checked address, another port."""
        if network.redirect is not None:  # a stand-in on this machine says itself where its ports are
            return network.Pinned(*network.redirect(pinned.ip, port))
        return network.Pinned(pinned.ip, port)

    async def probe(self) -> Found:
        notes = ["wled_master_brightness"]
        if self._state.get("lor"):
            notes.append("wled_overridden")
        if self._info.get("live"):
            notes.append("wled_live_now")
        if integer(self._info.get("liveseg"), -1, 255, -1) >= 0:
            notes.append("wled_main_segment_only")
        notes.append("wled_live" if self.live else "wled_calm")
        return Found(
            name=clean_name(self._info.get("name"), "WLED"),
            model=clean_name(f"WLED {self._info.get('ver')}", "WLED"),
            identity=clean_name(self._info.get("mac"), ""),
            targets=tuple(Target(s.id, s.name, "segment", True, s.length) for s in self._segments.values()),
            updates_per_s=round(1 / self.interval_s, 1),
            notes=tuple(notes),
        )

    # --- the state before -------------------------------------------------------------------------------------------------

    async def snapshot(self) -> Snapshot | None:
        if self.live:
            return None  # WLED keeps its own state while live colors come in
        keep: Snapshot = {k: self._state.get(k) for k in ("on", "bri", "mainseg", "ps", "pl")}
        keep["seg"] = [
            {k: s[k] for k in SEGMENT_KEYS if k in s} for s in self._state["seg"][:64] if isinstance(s, dict)
        ]
        return keep

    async def restore(self, before: Snapshot | None) -> None:
        if self.live:
            self.stop_live()
            return
        if not before or self._http is None:
            return
        now = await self._http.get("/json/state")
        off_by_hand = self._switched_on and isinstance(now, dict) and now.get("on") is False
        body: dict[str, Any] = {"on": bool(before.get("on")) and not off_by_hand, "bri": integer(before.get("bri"), 1, 255, 128),
                                "tt": 10, "udpn": QUIET}  # fmt: skip
        playlist, preset = integer(before.get("pl"), -1, 250, -1), integer(before.get("ps"), -1, 250, -1)
        if playlist > 0:
            body["ps"] = playlist  # a playlist that was running starts again
        else:
            body["seg"] = [s for s in before.get("seg") or [] if isinstance(s, dict)]
            if isinstance(before.get("mainseg"), int):
                body["mainseg"] = before["mainseg"]
            if preset > 0:
                body["pd"] = preset  # and WLED calls it by its preset's name again
        status, _ = await self._http.ask("POST", "/json/state", body)
        self._http.good(status)

    def stop_live(self) -> None:
        """Live colors are over: WLED goes back at once instead of after two seconds. Twice, as UDP may lose one."""
        if self._udp is not None:
            packet = dnrgb(np.zeros((0, 3), dtype=np.uint8), timeout=0)
            self._udp.send(packet)
            self._udp.send(packet)
            self._first_sent = None

    # --- colors -----------------------------------------------------------------------------------------------------------

    async def apply(self, frame: Frame) -> float:
        return await (self._apply_live(frame) if self.live else self._apply_calm(frame))

    async def _apply_live(self, frame: Frame) -> float:
        assert self._udp is not None
        now = time.monotonic()
        self._look(now)
        leds = np.zeros((self._leds, 3), dtype=np.uint8)
        for zone in self.link.zones:
            shade = frame.zones.get(zone.id)
            if shade is None:
                continue
            for target in zone.targets:
                segment = self._segments.get(target)
                if segment is not None:
                    colors = spread(shade, segment.length, gamma=self.gamma)
                    for row in segment.rows:
                        leds[row : row + segment.length] = colors
        data = leds.tobytes()
        if self._last is not None and self._last[0] == data and now - self._last[1] < KEEP_ALIVE_S:
            return self.interval_s
        self._last = (data, now)
        if self._ddp is not None:
            self._sequence = self._sequence % 15 + 1
            for packet in ddp(leds, self._sequence):
                self._ddp.send(packet)
        else:
            self._udp.send(dnrgb(leds))
        if self._first_sent is None:
            self._first_sent = now
            self._next_check = now + CHECK_FIRST_S
        return self.interval_s

    def _look(self, now: float) -> None:
        """UDP says nothing back, so WLED is asked now and then whether it shows what we send. Beside the colors, not
        between them."""
        if self._check is not None:
            if not self._check.done():
                return
            check, self._check = self._check, None
            check.result()  # raises what it found
        if self._first_sent is not None and now >= self._next_check:
            self._next_check = now + CHECK_EVERY_S
            self._check = asyncio.create_task(self._ask_whether_it_works())

    async def _ask_whether_it_works(self) -> None:
        assert self._http is not None
        info = await self._http.get("/json/info")
        if not isinstance(info, dict):
            raise LightError("bad_answer")
        if not info.get("live"):
            state = await self._http.get("/json/state")
            raise LightError(
                "overridden" if isinstance(state, dict) and state.get("lor") else "not_listening"
            )
        sender = str(info.get("lip") or "")
        if self._sender and sender and sender != self._sender:
            self._foreign = True
            raise LightError("in_use_elsewhere")
        self._sender = self._sender or sender

    async def _apply_calm(self, frame: Frame) -> float:
        assert self._http is not None
        wanted: list[tuple[_Segment, tuple[int, int, int], float]] = []
        for zone in self.link.zones:
            shade = frame.zones.get(zone.id)
            if shade is None:
                continue
            for target in zone.targets:
                segment = self._segments.get(target)
                if segment is not None:
                    one, level = shade.one()
                    wanted.append((segment, color.srgb_bytes(one), level))
        now = time.monotonic()
        data = repr([(s.number, rgb, round(level, 2)) for s, rgb, level in wanted]).encode()
        if self._last is not None and self._last[0] == data and now - self._last[1] < CHECK_EVERY_S:
            return self.interval_s
        segments: list[dict[str, Any]] = []
        for segment, rgb, level in wanted:
            self._levels.setdefault(segment.id, segment.level)
            level = self.step(segment.id, level, frame)
            part: dict[str, Any] = {
                "id": segment.number,
                "bri": max(1, round(255 * level**color.PWM_GAMMA)),
                "col": [list(rgb)],
            }
            if not self._prepared:
                part["fx"] = 0
            if not self._switched_on:
                part["on"] = True
            segments.append(part)
        body: dict[str, Any] = {
            "seg": segments,
            "tt": max(2, round(frame.transition_ms / 100)),
            "udpn": QUIET,
        }
        if not self._switched_on:
            body["on"] = True
        status, _ = await self._http.ask("POST", "/json/state", body)
        self._http.good(status)
        self._switched_on = self._prepared = True
        arrived = all(abs(self._levels[s.id] - level) < 0.01 for s, _, level in wanted)
        self._last = (
            (data, now) if arrived else None
        )  # on the way (``Frame.max_step``): the next command goes on
        return self.interval_s

    async def close(self) -> None:
        if self._check is not None:
            self._check.cancel()
            with contextlib.suppress(asyncio.CancelledError, LightError):
                await self._check
            self._check = None
        if self._first_sent is not None and not self._foreign:
            self.stop_live()
        for udp in (self._udp, self._ddp):
            if udp is not None:
                udp.close()
        if self._http is not None:
            await self._http.close()
        self._udp = self._ddp = self._http = None
