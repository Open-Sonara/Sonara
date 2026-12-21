"""What every kind of light can do, and how it's asked to.

A session calls ``open`` (connect, read what is there), ``snapshot`` (how the lamps look now; kept in the database until they're
back), then ``apply`` with the newest colors again and again, and at the end ``restore`` and ``close``. ``apply`` sends what is due
of the frame it's given and says in how many seconds it wants to be called again; it leaves out what didn't change, and never
keeps a frame for later. Everything raises :class:`~..errors.LightError`; after one the session closes the adapter, waits, and
opens it again.

Rules for all of them: a lamp is switched on once, at the start, so one that somebody switches off by hand stays off; nothing is
written to a device's permanent memory; a lamp that can only be on or off isn't used, because it could only blink.
"""

from __future__ import annotations

import asyncio
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import numpy as np
import numpy.typing as npt

from sonara.services.visualizer.lights import color, network
from sonara.services.visualizer.lights.color import RGB
from sonara.services.visualizer.lights.errors import LightError

__all__ = [
    "NOTES",
    "Adapter",
    "Found",
    "Frame",
    "Link",
    "Shade",
    "Target",
    "Zone",
    "clean_name",
    "integer",
    "number",
    "spread",
]

MAX_TARGETS = 400
# What an administrator should know about a device before saving it (``Found.notes``)
NOTES: dict[str, str] = {
    "wled_live": "Every LED gets its own color over the network, up to 25 times a second. WLED goes back to what it showed by "
                 "itself two seconds after the last one.",
    "wled_calm": "Each segment gets one color, about three times a second, faded by WLED. What it showed before is written back "
                 "afterwards.",
    "wled_master_brightness": "WLED's own brightness still counts: Sonara's comes on top of it.",
    "wled_overridden": "WLED is set to ignore live colors right now (\"Override\"). Turn that off, or choose the calm way.",
    "wled_live_now": "Another program is sending live colors to it right now.",
    "wled_main_segment_only": "WLED shows live colors on its main segment only (its setting \"Use main segment only\").",
    "home_assistant_slow": "Lights behind Home Assistant change about once a second, always with a fade: moods and parts of a "
                           "song, not beats.",
    "home_assistant_on_off_left_out": "Lights that can only be on or off aren't offered: they could only blink.",
    "hue_mood_only": "Lamps of a Hue bridge follow the mood of a song with fades, not its beats.",
    "hue_rooms_slow": "A bridge takes one command a second for rooms and zones and about ten for lamps. Up to eight lamps chosen one "
                      "by one move more smoothly than a room.",
    "hue_old_certificate": "This bridge has a certificate it made itself. Sonara remembers it and accepts no other. Compare the "
                           "bridge id with the one on the bottom of the bridge.",
    "openrgb_open_port": "OpenRGB has no password: everybody who reaches this port can change the lights. Let only this server through "
                         "the PC's firewall.",
    "openrgb_restore": "Going back works for what OpenRGB knows about: colors set by other programs before it started are lost.",
    "openrgb_left_out": "Some devices aren't offered: they have no direct mode, or theirs writes to the device's memory each time.",
    "too_many_targets": "There are more lights than Sonara lists. The first ones are shown.",
}  # fmt: skip
Snapshot = dict[str, Any]


@dataclass(frozen=True, slots=True)
class Target:
    """Something of a device that can be lit on its own. ``kind``: segment, light, room, group, part. ``leds``: how many single
    colors it can show in a row."""

    id: str
    name: str
    kind: str
    color: bool = True
    leds: int = 1


@dataclass(frozen=True, slots=True)
class Found:
    """What is at an address. ``identity``: what tells this device from others of its kind (a MAC address, a bridge id), empty
    when it has nothing like that. ``notes``: codes of :data:`NOTES` people should read before they save it."""

    name: str
    model: str
    identity: str
    targets: tuple[Target, ...]
    updates_per_s: float
    notes: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class Zone:
    id: str
    targets: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Shade:
    """What a zone shows: one color or several along it, and how bright (0 to 1, ``color.py``). Colors have their strongest channel
    at 1, less where a part of the zone is darker than the rest."""

    colors: tuple[RGB, ...]
    level: float

    def one(self) -> tuple[RGB, float]:
        """For something that shows a single color."""
        return color.one_of(self.colors, self.level)


@dataclass(frozen=True, slots=True)
class Frame:
    """The newest colors by zone. ``transition_ms``: at least this long from one to the next (0: as fast as the device goes).
    ``max_step``: how far the brightness of a lamp may go with one command (reduced flashing: a quarter)."""

    zones: dict[str, Shade]
    transition_ms: int = 0
    max_step: float = 1.0


@dataclass(frozen=True, slots=True)
class Link:
    """How to reach a device and what of it is used."""

    address: network.Address
    address_kind: str
    zones: tuple[Zone, ...] = ()
    secret: str = field(default="", repr=False)
    options: dict[str, Any] = field(
        default_factory=dict
    )  # what is special to its kind (``options.LightConfig``)
    key: str = "x"  # names what Sonara leaves on a device while it's used


class Adapter(ABC):
    """See the module docstring. ``interval_s``: how often it takes something new at best. ``clock``: the steady clock every pace is
    measured by (a test drives one of its own, so the pace doesn't depend on how fast the machine is)."""

    interval_s: float = 1.0

    def __init__(self, link: Link) -> None:
        self.link = link
        self.clock: Callable[[], float] = time.monotonic
        self._levels: dict[str, float] = {}  # what each lamp or group was told last, or had before

    async def pinned(self) -> network.Pinned:
        """The checked address of this connection (asks DNS every time it's opened)."""
        return await asyncio.to_thread(
            network.pin, self.link.address, public=not network.private_only(self.link.address_kind)
        )

    @abstractmethod
    async def open(self) -> None:
        """Connect and read what is there. Changes nothing."""

    @abstractmethod
    async def probe(self) -> Found:
        """What can be used (after ``open``)."""

    @abstractmethod
    async def snapshot(self) -> Snapshot | None:
        """How the lamps look now, as JSON; None when the device goes back by itself."""

    @abstractmethod
    async def apply(self, frame: Frame) -> float:
        """Show what is due; seconds until the next call."""

    @abstractmethod
    async def restore(self, before: Snapshot | None) -> None:
        """Back to how it was. Also called on a fresh connection, after a crash."""

    @abstractmethod
    async def close(self) -> None:
        """Give everything back. Never raises."""

    def step(self, lamp: str, level: float, frame: Frame) -> float:
        """The level to send now on the way to ``level`` (``Frame.max_step``). Only for a command that is really sent; the next
        one goes on from there."""
        before = self._levels.get(lamp, 0.0)
        level = min(before + frame.max_step, max(before - frame.max_step, level))
        self._levels[lamp] = level
        return level

    def zones_with(self, known: set[str]) -> list[tuple[Zone, tuple[str, ...]]]:
        """The zones with those of their targets that are there. LightError ``zones_gone`` when nothing is left."""
        found = [(z, tuple(t for t in z.targets if t in known)) for z in self.link.zones]
        found = [(z, targets) for z, targets in found if targets]
        if not found:
            raise LightError("zones_gone")
        return found


def clean_name(value: object, fallback: str) -> str:
    """A name a device gives itself, fit to be shown: one line, at most 80 characters."""
    if not isinstance(value, str):
        return fallback
    text = " ".join("".join(c if c.isprintable() else " " for c in value).split())
    return text[:80] or fallback


def integer(value: object, low: int, high: int, default: int) -> int:
    """A whole number a device sent, or the default for anything else."""
    if isinstance(value, bool) or not isinstance(value, int | float) or value != value:
        return default
    return int(min(high, max(low, value)))


def number(value: object, low: float, high: float) -> float | None:
    if isinstance(value, bool) or not isinstance(value, int | float) or value != value:
        return None
    return float(min(high, max(low, value)))


def spread(shade: Shade, count: int, *, gamma: bool) -> npt.NDArray[np.uint8]:
    """The colors of a zone over ``count`` LEDs (count x 3 bytes). ``gamma``: the LEDs show the numbers as they are, so the
    correction happens here; without it the device corrects a screen's colors itself."""
    if len(shade.colors) == 1 or count == 1:
        one = (
            color.to_pwm(shade.colors[0], shade.level)
            if gamma
            else color.srgb_bytes(shade.colors[0], shade.level)
        )
        return np.tile(np.array(one, dtype=np.uint8), (count, 1))
    stops = np.array(shade.colors, dtype=np.float64)
    at = np.linspace(0, len(stops) - 1, count)
    out = np.stack([np.interp(at, np.arange(len(stops)), stops[:, c]) for c in range(3)], axis=1)
    level = min(1.0, max(0.0, shade.level))
    if gamma:
        out = out * level**color.PWM_GAMMA
    else:
        out = np.where(out <= 0.0031308, out * 12.92, 1.055 * np.maximum(out, 0) ** (1 / 2.4) - 0.055) * level
    result: npt.NDArray[np.uint8] = np.clip(np.rint(out * 255), 0, 255).astype(np.uint8)
    return result
