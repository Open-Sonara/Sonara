"""What a lighting session knows about the music. Three sources, taken by themselves in this order, and the status says which:

1. ``live``: the newest frame of the player that is followed (``/ws/visualizer``, builder S3's hub);
2. ``stored``: the analysis kept on the server, read at the position the player last told (builder S2's envelope), when no
   frames come: another app plays, the page is hidden, an iPhone, an embedded player;
3. ``calm``: neither is there. The lights then only show the song's colors, moving slowly; nothing is made up about the sound.

:class:`Feed` is all a session sees. It needs two things from elsewhere, described here as :class:`Tap` and :class:`Analyses`;
``wiring.py`` connects them.
"""

from __future__ import annotations

import asyncio
import math
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal, Protocol

from sonara.services.visualizer.lights import color
from sonara.services.visualizer.lights.color import RGB
from sonara.services.visualizer.lights.mapping import Sound

__all__ = [
    "Analyses",
    "Basis",
    "Feed",
    "LiveFrame",
    "LivePalette",
    "Moment",
    "NowPlaying",
    "Stored",
    "StoredSound",
    "Tap",
    "Wait",
]

Basis = Literal["live", "stored", "calm"]


class NowPlaying(Protocol):
    @property
    def track_id(self) -> uuid.UUID | None: ...
    @property
    def playing(self) -> bool: ...
    def position(self) -> float: ...


class LiveFrame(Protocol):
    @property
    def n(self) -> int: ...
    @property
    def basis(self) -> str: ...
    @property
    def levels(self) -> dict[str, float] | None: ...
    @property
    def bands(self) -> tuple[float, ...] | None: ...
    @property
    def beats(self) -> int: ...


class LivePalette(Protocol):
    @property
    def colors(self) -> Sequence[str]: ...


class Tap(Protocol):
    """Somebody's player as the live hub sees it (contracts-live.md §10). Reading never waits."""

    @property
    def session(self) -> uuid.UUID | None: ...
    @property
    def absent_s(self) -> float: ...
    @property
    def playback(self) -> NowPlaying | None: ...
    @property
    def frame(self) -> LiveFrame | None: ...
    @property
    def palette(self) -> LivePalette | None: ...
    def close(self) -> None: ...


class Moment(Protocol):
    """The stored analysis at one position (contracts-envelope.md §4)."""

    @property
    def bands(self) -> Sequence[float]: ...
    @property
    def rms(self) -> float: ...
    @property
    def balance(self) -> float: ...
    @property
    def beat_index(self) -> int: ...
    @property
    def section_index(self) -> int: ...


class Stored(Protocol):
    def at(self, seconds: float) -> Moment | None: ...


@dataclass(frozen=True, slots=True)
class Wait:
    """No analysis yet. ``seconds``: ask again after so long; None: there will be none for this song."""

    seconds: float | None


class Analyses(Protocol):
    """What the server knows about a song. Both ask the database: not in an event loop."""

    def sound(self, user_id: uuid.UUID, track_id: uuid.UUID) -> Stored | Wait: ...
    def colors(self, user_id: uuid.UUID, track_id: uuid.UUID) -> Sequence[str]: ...


class _Lift:
    """A value next to the loudest it has been lately, so quiet songs move the lights too."""

    def __init__(self, floor: float) -> None:
        self.floor, self.top = floor, floor

    def __call__(self, value: float, dt: float) -> float:
        self.top = max(value, self.floor, self.top * math.exp(-dt / 15))
        return float(min(1.0, max(0.0, value / self.top)) ** 1.5)


class StoredSound:
    """The stored analysis of a song in the terms of :class:`Sound`."""

    # the spectrum of music falls by about 3 dB per octave; 16 bands cover nine octaves, 80 dB are 1
    TILT = 3 * math.log2(16000 / 30) / 16 / 80

    def __init__(self, stored: Stored) -> None:
        self._stored = stored
        self._lifts = {
            name: _Lift(floor)
            for name, floor in (("energy", 0.3), ("bass", 0.35), ("mid", 0.3), ("treble", 0.25))
        }
        self._last: float | None = None

    def at(self, seconds: float) -> Sound | None:
        """How it sounds at a position; None beyond what was analysed."""
        moment = self._stored.at(seconds)
        if moment is None:
            return None
        dt = 0.0 if self._last is None else min(1.0, abs(seconds - self._last))
        self._last = seconds
        raw = moment.bands
        bands = [b + self.TILT * i if b > 0 else 0.0 for i, b in enumerate(raw)]
        third = max(1, len(bands) // 4)
        parts = {
            "bass": bands[:third],
            "mid": bands[third : third * 3 - 1] or bands,
            "treble": bands[third * 3 - 1 :] or bands,
        }
        loud = 1 + max(-45.0, 20 * math.log10(max(moment.rms, 1e-6))) / 45
        values = {name: self._lifts[name](sum(p) / len(p) if p else 0.0, dt) for name, p in parts.items()}
        top = max(self._lifts["bass"].top, self._lifts["mid"].top)
        return Sound(
            energy=self._lifts["energy"](loud, dt), bass=values["bass"], mid=values["mid"], treble=values["treble"],
            bands=tuple(min(1.0, b / top) ** 1.5 for b in bands), balance=moment.balance, beats=moment.beat_index,
            section=moment.section_index,
        )  # fmt: skip


def from_frame(frame: LiveFrame) -> Sound | None:
    """A player's frame in the terms of :class:`Sound`; None when it holds nothing measured."""
    levels = frame.levels
    if levels is None or frame.basis not in ("measured", "stored"):
        return None  # motion made up by a preset isn't the sound

    def of(name: str) -> float:
        return min(1.0, max(0.0, float(levels.get(name, 0.0))))

    return Sound(energy=of("energy"), bass=of("bass"), mid=of("mid"), treble=of("treble"), bands=frame.bands or (),
                 balance=min(1.0, max(-1.0, float(levels.get("balance", 0.0)))), beats=frame.beats)  # fmt: skip


class Feed:
    """Everything about the music for one session. ``now`` says how it is; :meth:`refresh` does what takes longer (the analysis
    and the colors of a new song) and is called about once a second."""

    def __init__(self, user_id: uuid.UUID, tap: Tap, analyses: Analyses) -> None:
        self.user_id, self._tap, self._analyses = user_id, tap, analyses
        self.basis: Basis = "calm"
        self._track: uuid.UUID | None = None
        self._stored: StoredSound | None = None
        self._colors: tuple[RGB, ...] = ()
        self._ask_at: float | None = None
        self._cover: tuple[RGB, ...] = ()
        self._seen_colors: Sequence[str] = ()

    @property
    def device_id(self) -> uuid.UUID | None:
        return self._tap.session

    @property
    def absent_s(self) -> float:
        """Seconds since the player was last heard of."""
        return self._tap.absent_s

    @property
    def playing(self) -> bool:
        now = self._tap.playback
        return now is not None and now.playing

    def sound(self) -> Sound | None:
        """How it sounds now, from the best source there is (``basis`` says which)."""
        playback = self._tap.playback
        if playback is None:
            self.basis = "calm"
            return None
        frame = self._tap.frame
        found = from_frame(frame) if frame is not None else None
        if found is not None:
            self.basis = "live"
            return found
        if self._stored is not None and playback.track_id == self._track:
            found = self._stored.at(playback.position())
        self.basis = "stored" if found is not None else "calm"
        return found

    def palette(self) -> tuple[RGB, ...]:
        """The colors of the moment: those the player's picture has, else those of the cover, else none."""
        live = self._tap.palette
        if live is not None and live.colors:
            if live.colors != self._seen_colors:
                self._seen_colors, self._colors = live.colors, color.palette(live.colors)
            return self._colors
        return self._cover

    async def refresh(self) -> None:
        """What a new song needs, and an analysis that wasn't ready yet. Nothing here can stop the lights: without it they
        are calm."""
        playback = self._tap.playback
        track = playback.track_id if playback is not None else None
        if track != self._track:
            self._track, self._stored, self._ask_at = track, None, None
            if track is None:
                return
            colors = await asyncio.to_thread(self._analyses.colors, self.user_id, track)
            self._cover = color.palette(colors)
            self._ask_at = 0.0
        if track is None or self._ask_at is None or time.monotonic() < self._ask_at:
            return
        if self._tap.frame is not None:
            return  # live: don't make the server work for nothing
        found = await asyncio.to_thread(self._analyses.sound, self.user_id, track)
        if track != self._track:
            return
        if isinstance(found, Wait):
            self._ask_at = time.monotonic() + found.seconds if found.seconds is not None else None
        else:
            self._stored, self._ask_at = StoredSound(found), None

    def close(self) -> None:
        self._tap.close()
