"""What the lights hear in tests (Phase 44): a player and an analysis that do what ``services/visualizer/lights/feed.py`` expects of
the live hub and of the stored analysis, without either.

* ``Player``: plays ``track`` at 120 beats a minute from now on (``clock``: by which time; a test may drive its own). ``live`` False: it says where it is, but sends no frames (another
  app, a hidden page). ``pause()``, ``go()``, ``leave()`` (nobody hears of it any more), ``come_back()``.
* ``Analyses``: ``songs`` have one (at once, or after ``late`` answers), the others never get one.
* ``the_music``: the fixture that puts them where ``lights/wiring.py`` would reach for the real ones, and ends every session afterwards.
"""

from __future__ import annotations

import math
import time
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest

from sonara.services.visualizer.lights import runtime, wiring
from sonara.services.visualizer.lights.feed import Stored, Wait

BEAT_S = 0.5
SONG_COLORS = ("#1f7a6d", "#e0a030")


@dataclass
class Playback:
    track_id: uuid.UUID | None
    playing: bool
    at: float

    def position(self) -> float:
        return self.at


@dataclass
class Frame:
    n: int
    basis: str
    levels: dict[str, float] | None
    bands: tuple[float, ...] | None
    beats: int


@dataclass
class Palette:
    colors: Sequence[str]


@dataclass
class Player:
    """See the module docstring. One object is every tap on it, so tests change it while a session listens."""

    session: uuid.UUID | None = field(default_factory=uuid.uuid4)
    track: uuid.UUID | None = field(default_factory=uuid.uuid4)
    live: bool = True
    playing: bool = True
    basis: str = "measured"
    colors: Sequence[str] = SONG_COLORS
    quiet: bool = False  # no beats, no change
    asked_for: list[tuple[uuid.UUID, uuid.UUID | None]] = field(default_factory=list)
    closed: int = 0
    clock: Callable[[], float] = time.monotonic
    _began: float | None = None
    _left: float | None = None

    def __post_init__(self) -> None:
        self._began = self.clock() if self._began is None else self._began

    @property
    def _at(self) -> float:
        """Seconds into the song."""
        assert self._began is not None
        return self.clock() - self._began

    @property
    def absent_s(self) -> float:
        return self.clock() - self._left if self._left is not None else 0.0

    @property
    def playback(self) -> Playback | None:
        if self.track is None:
            return None
        return Playback(self.track, self.playing and self._left is None, self._at)

    @property
    def frame(self) -> Frame | None:
        if not self.live or not self.playing or self._left is not None:
            return None
        at = self._at
        kick = 0.4 if self.quiet else math.exp(-(at % BEAT_S) * 8)
        levels = {"energy": 0.5 + 0.3 * kick, "bass": kick, "mid": 0.4, "treble": 0.3, "balance": 0.0}
        return Frame(
            int(at * 15), self.basis, levels, tuple([kick] * 8 + [0.4] * 16 + [0.3] * 8), int(at / BEAT_S)
        )

    @property
    def palette(self) -> Palette | None:
        return Palette(self.colors) if self.live and self.colors else None

    def close(self) -> None:
        self.closed += 1

    def pause(self) -> None:
        self.playing = False

    def go(self) -> None:
        self.playing = True

    def leave(self) -> None:
        self._left = self.clock()

    def come_back(self) -> None:
        self._left = None


@dataclass
class Moment:
    bands: Sequence[float]
    rms: float
    balance: float
    beat_index: int
    section_index: int


class Song:
    """A stored analysis: a kick every half second, for three minutes."""

    def at(self, seconds: float) -> Moment | None:
        if not 0 <= seconds < 180:
            return None
        kick = math.exp(-(seconds % BEAT_S) * 8)
        return Moment(
            [0.3 + 0.6 * kick] * 4 + [0.5] * 8 + [0.3] * 4,
            0.1 + 0.1 * kick,
            0.0,
            int(seconds / BEAT_S),
            int(seconds / 30),
        )


@dataclass
class Analyses:
    songs: set[uuid.UUID] = field(default_factory=set)
    late: int = 0
    covers: dict[uuid.UUID, Sequence[str]] = field(default_factory=dict)
    asked: list[uuid.UUID] = field(default_factory=list)

    def sound(self, user_id: uuid.UUID, track_id: uuid.UUID) -> Stored | Wait:
        self.asked.append(track_id)
        if track_id not in self.songs:
            return Wait(None)
        if self.late > 0:
            self.late -= 1
            return Wait(0.01)
        return Song()

    def colors(self, user_id: uuid.UUID, track_id: uuid.UUID) -> Sequence[str]:
        return self.covers.get(track_id, ())


@dataclass
class Music:
    player: Player
    analyses: Analyses
    players: dict[uuid.UUID, Player] = field(
        default_factory=dict
    )  # of others than the one person most tests have

    def tap(self, user_id: uuid.UUID, device_id: uuid.UUID | None) -> Any:
        player = self.players.get(user_id, self.player)
        player.asked_for.append((user_id, device_id))
        return player


@pytest.fixture
def the_music(monkeypatch: pytest.MonkeyPatch) -> Iterator[Music]:
    music = Music(Player(), Analyses())
    monkeypatch.setattr(wiring, "tap", music.tap)
    monkeypatch.setattr(wiring, "SongAnalyses", lambda: music.analyses)
    try:
        yield music
    finally:
        runtime.finish()
