"""Sound and the colors of a song, to what each zone shows (:class:`Mapper`). Pure arithmetic: no clock, no network.

Brightness follows the sound within what may be used: ``cap · (1 - depth · (1 - activity))``, so a quiet part is darker and never dark.
``activity`` is the loudness, a band, or a side, smoothed with the person's rise and fall times; with ``beat`` a soft pulse is added at
beats that are far enough apart. Colors wander along the ring of the song's colors, a little faster when there's more going on, and
move on at a new section; every change of color is a fade. The guard (``guard.py``) comes after all of this.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Literal

from sonara.services.visualizer.lights import color
from sonara.services.visualizer.lights.adapters.base import Shade
from sonara.services.visualizer.lights.color import RGB
from sonara.services.visualizer.lights.options import Band, LightChoices, Side

__all__ = ["MAX_STOPS", "Mapper", "Scene", "Sound", "ZoneInfo"]

MAX_STOPS = 12
# A pulse goes up and down again: two of the three changes a second the guard allows. Closer beats are left out here,
# evenly, instead of being held back there.
PULSE_GAP_S = 0.79
DARKEST = 0.05
BANDS: tuple[Band, ...] = ("bass", "mid", "treble")


@dataclass(frozen=True, slots=True)
class Sound:
    """How it sounds now, each 0 to 1 next to the rest of the song. ``bands``: low to high. ``balance``: -1 left … 1 right. ``beats``: a
    counter; ``section``: the number of the part of the song."""

    energy: float
    bass: float
    mid: float
    treble: float
    bands: tuple[float, ...] = ()
    balance: float = 0.0
    beats: int = 0
    section: int = 0


@dataclass(frozen=True, slots=True)
class Scene:
    """``state``: ``playing``, ``paused``. ``sound`` None: nobody knows how it sounds, so only calm colors."""

    state: Literal["playing", "paused"]
    sound: Sound | None
    palette: tuple[RGB, ...]


@dataclass(frozen=True, slots=True)
class ZoneInfo:
    """A zone of a light in a session. ``cap``: the brightest the administrator allows. ``stops``: how many colors it can show in
    a row."""

    key: str
    side: Side = "center"
    band: Band = "all"
    stops: int = 1
    cap: float = 1.0
    pulse: bool = True


@dataclass(slots=True)
class _Follower:
    value: float = 0.0

    def go(self, target: float, dt: float, rise_s: float, fall_s: float) -> float:
        seconds = rise_s if target > self.value else fall_s
        self.value += (target - self.value) * (1 - math.exp(-dt / seconds) if seconds > 0 else 1.0)
        return self.value


@dataclass(slots=True)
class _Zone:
    info: ZoneInfo
    band: Band
    level: float = 0.0
    hues: list[RGB] = field(default_factory=list)  # fading from one color to the next
    colors: list[RGB] = field(default_factory=list)  # what is shown of them
    parts: list[_Follower] = field(default_factory=list)


class Mapper:
    def __init__(self, zones: Sequence[ZoneInfo], choices: LightChoices, *, gentle: bool = False) -> None:
        self.gentle = gentle
        self.choices = choices
        dealt = [z for z in zones if z.band == "all"]
        self._zones = []
        for info in zones:
            stops = max(1, min(MAX_STOPS, info.stops))
            # one zone alone shows everything; several without a band of their own share the three between them
            band = info.band if info.band != "all" or len(dealt) < 2 else BANDS[dealt.index(info) % 3]
            self._zones.append(
                _Zone(replace(info, stops=stops), band, parts=[_Follower() for _ in range(stops)])
            )
        self._energy, self._balance = _Follower(), _Follower()
        self._band: dict[str, _Follower] = {b: _Follower() for b in BANDS}
        self._pulse = 0.0
        self._pulse_at = -1e9
        self._beats: int | None = None
        self._section: int | None = None
        self._phase = 0.0
        self._ahead = 0.0  # how far the colors still move on because of a new section
        self._last: float | None = None

    @property
    def transition_ms(self) -> int:
        """The shortest fade a device should make from one command to the next."""
        if self.choices.quiet:
            return 2000
        return 400 if self.gentle else 0

    def step(self, now: float, scene: Scene) -> dict[str, Shade]:
        """What every zone shows at ``now`` (seconds of a steady clock)."""
        dt = 0.04 if self._last is None else min(0.5, max(0.0, now - self._last))
        first, self._last = self._last is None, now
        if scene.state == "paused" and self.choices.on_pause == "hold" and not first:
            return {z.info.key: Shade(tuple(z.colors), z.level) for z in self._zones}
        sound = scene.sound if scene.state == "playing" else None
        self._listen(now, dt, sound)
        self._wander(dt, sound)
        ring = scene.palette or color.NEUTRAL
        # a new cover, a new section: always a fade
        color_s = 1.6 if self.choices.quiet else 0.8 if self.gentle else 0.45
        part = 1.0 if first else 1 - math.exp(-dt / color_s)
        out = {}
        stops = sum(z.info.stops for z in self._zones)
        begin = 0
        for number, zone in enumerate(self._zones):
            wanted = self._colors(zone, ring, begin / stops, stops, number)
            begin += zone.info.stops
            zone.hues = (
                wanted
                if not zone.hues
                else [color.mix(a, b, part) for a, b in zip(zone.hues, wanted, strict=True)]
            )
            zone.colors = list(zone.hues)
            self._brightness(zone, scene.state, sound, dt)
            out[zone.info.key] = Shade(tuple(zone.colors), zone.level)
        return out

    # --- the sound --------------------------------------------------------------------------------------------------------

    def _times(self) -> tuple[float, float]:
        rise, fall = self.choices.rise_ms / 1000, self.choices.fall_ms / 1000
        if self.choices.quiet:
            return max(rise, 1.2), max(fall, 2.5)
        if self.gentle:
            return max(rise, 0.5), max(fall, 1.0)
        return rise, fall

    def _listen(self, now: float, dt: float, sound: Sound | None) -> None:
        rise, fall = self._times()
        self._pulse *= math.exp(-dt / max(0.18, min(fall, 0.6)))
        if sound is None:
            self._beats = None
            return
        # the loudness of a song is a slower thing than its bands
        self._energy.go(sound.energy, dt, max(rise, 0.25), max(fall, 0.6))
        self._balance.go(sound.balance, dt, 0.4, 0.4)
        for name, value in (("bass", sound.bass), ("mid", sound.mid), ("treble", sound.treble)):
            self._band[name].go(value, dt, rise, fall)
        if self._beats is not None and sound.beats > self._beats and now - self._pulse_at >= PULSE_GAP_S:
            self._pulse, self._pulse_at = 1.0, now
        self._beats = sound.beats
        if self._section is not None and sound.section != self._section:
            self._ahead += 1.0
        self._section = sound.section

    def _wander(self, dt: float, sound: Sound | None) -> None:
        seconds = (
            40.0 if self.choices.quiet else 24.0 if sound is None or self.choices.react == "calm" else 16.0
        )
        lively = 1.0 if sound is None or self.choices.react == "calm" else 0.5 + self._energy.value
        step = self._ahead * (1 - math.exp(-dt / 1.5))
        self._ahead -= step
        self._phase += dt / seconds * lively + step

    # --- what a zone shows ------------------------------------------------------------------------------------------------

    def _colors(self, zone: _Zone, ring: tuple[RGB, ...], begin: float, stops: int, number: int) -> list[RGB]:
        show, count = self.choices.show, zone.info.stops
        if show == "gradient":
            # once around the ring over everything there is
            return [color.sample(ring, self._phase + (begin + i / stops) * len(ring)) for i in range(count)]
        if show == "sides":
            ahead = {"left": 0.0, "center": 0.5, "right": 1.0}[zone.info.side]
            return [color.sample(ring, self._phase + ahead)] * count
        if show == "bands":
            if zone.band == "all" and count > 2:
                return [color.sample(ring, self._phase * 0.25 + 2 * i / (count - 1)) for i in range(count)]
            index = BANDS.index(zone.band) if zone.band != "all" else number
            return [color.sample(ring, self._phase * 0.25 + index)] * count
        return [color.sample(ring, self._phase)] * count

    def _brightness(self, zone: _Zone, state: str, sound: Sound | None, dt: float) -> None:
        choices = self.choices
        cap = min(choices.brightness, zone.info.cap) * (0.4 if choices.quiet else 1.0)
        fade = 1.5
        if state == "paused":
            wanted = cap * 0.25
        elif sound is None or choices.react == "calm":
            wanted = cap * 0.8
        else:
            wanted, fade = self._activity(zone, sound, cap, dt), 0.0  # it's smooth already
        wanted = min(cap, max(DARKEST, wanted))
        level = zone.level + (wanted - zone.level) * (1 - math.exp(-dt / fade) if fade else 1.0)
        if self.gentle or choices.quiet:
            most = 0.25 / 0.4 * dt  # a quarter in 400 ms
            level = zone.level + min(most, max(-most, level - zone.level))
        zone.level = level

    def _activity(self, zone: _Zone, sound: Sound, cap: float, dt: float) -> float:
        choices = self.choices
        depth = (0.2 + 0.65 * choices.intensity) * (0.6 if choices.quiet or self.gentle else 1.0)
        activity = self._energy.value
        if choices.show == "sides" and zone.info.side != "center":
            sign = 1 if zone.info.side == "right" else -1
            activity *= min(1.0, max(0.0, 1 + sign * self._balance.value))
        elif choices.show == "bands":
            if zone.band == "all" and zone.info.stops > 2:
                self._spectrum(zone, sound, depth, dt)
                return cap
            if zone.band != "all":
                activity = self._band[zone.band].value
        pulses = choices.react == "beat" and zone.info.pulse and not choices.quiet and not self.gentle
        if pulses:
            activity = min(1.0, 0.7 * activity + 0.45 * self._pulse * (0.4 + 0.6 * choices.intensity))
        return cap * (1 - depth * (1 - activity))

    def _spectrum(self, zone: _Zone, sound: Sound, depth: float, dt: float) -> None:
        """A strip on its own with "bands": low sounds at its beginning, high ones at its end, each part as bright as its band."""
        rise, fall = self._times()
        bands = sound.bands or (sound.bass, sound.mid, sound.treble)
        count = zone.info.stops
        for i, follower in enumerate(zone.parts):
            a, b = i * len(bands) // count, max(i * len(bands) // count + 1, (i + 1) * len(bands) // count)
            follower.go(sum(bands[a:b]) / (b - a), dt, max(rise, 0.12), max(fall, 0.8))
            bright = (1 - depth * (1 - follower.value)) ** color.PWM_GAMMA
            r, g, bl = zone.hues[i]
            zone.colors[i] = (r * bright, g * bright, bl * bright)
