"""From sound and colors to what lamps show, and what is never shown: more than three noticeable changes a second (Phase 44)."""

from __future__ import annotations

import asyncio
import math
import random
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import pytest

from sonara.services.visualizer.lights import color
from sonara.services.visualizer.lights.adapters.base import Shade
from sonara.services.visualizer.lights.feed import Feed, StoredSound, Wait, from_frame
from sonara.services.visualizer.lights.guard import MAX_CHANGES, FlashGuard
from sonara.services.visualizer.lights.mapping import Mapper, Scene, Sound, ZoneInfo
from sonara.services.visualizer.lights.options import LightChoices, LightConfig, LightZone

WHITE = (1.0, 1.0, 1.0)

# --- colors ---------------------------------------------------------------------------------------------------------------


def test_colors_of_a_cover_as_a_lamp_shows_them() -> None:
    assert color.lamp_color("#000000") == color.lamp_color("#808080") == color.WARM_WHITE
    green = color.lamp_color("#1f7a6d")
    assert max(green) == pytest.approx(1.0)
    assert green[1] == max(green)
    red = color.lamp_color("#ff0000")
    assert red[0] / sum(red) < 0.8  # never a saturated red
    assert color.palette(["#112233", "#112234", "#ff8800"])[1:] == (color.lamp_color("#ff8800"),)
    assert color.palette([]) == ()
    assert (
        len(color.palette([f"#{r:02x}{g:02x}00" for r in range(0, 256, 40) for g in range(0, 256, 40)])) <= 6
    )


def test_colors_move_around_the_ring_without_getting_darker() -> None:
    ring = color.palette(["#ff0000", "#00ff00", "#0000ff"])
    before = None
    for step in range(301):
        now = color.sample(ring, step / 100)
        assert max(now) == pytest.approx(1.0)
        if before is not None:
            assert color.distance(before, now) < 0.05
        before = now
    assert color.sample(ring, 0) == pytest.approx(color.sample(ring, 3))


def test_xy_stays_where_a_lamp_can_go() -> None:
    gamut = ((0.6915, 0.3083), (0.17, 0.7), (0.1532, 0.0475))
    assert color.xy(WHITE) == (0.3127, 0.329)
    for rgb in ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)):
        x, y = color.xy(rgb, gamut)
        assert 0.15 <= x <= 0.6916
        assert 0.0474 <= y <= 0.7001


# --- the guard ------------------------------------------------------------------------------------------------------------


def most_in_a_second(times: Sequence[float]) -> int:
    times = sorted(times)
    return max((sum(a <= t < a + 1.0 for t in times) for a in times), default=0)


def opposing(series: Sequence[tuple[float, float]], size: float) -> int:
    """The most changes against each other of ``size`` or more that lie within one second. Seeing fewer of the values can only
    make this smaller."""
    most = 0
    for begin in range(len(series)):
        count, direction = 0, 0
        low = high = series[begin][1]
        for at, value in series[begin + 1 :]:
            if at - series[begin][0] >= 1.0:
                break
            if direction <= 0 and value - low >= size:
                count, direction, low, high = count + 1, 1, value, value
            elif direction >= 0 and high - value >= size:
                count, direction, low, high = count + 1, -1, value, value
            low = value if direction == 1 and value > high else min(low, value)
            high = value if direction == -1 and value < low else max(high, value)
        most = max(most, count)
    return most


def light_of(shade: Shade, index: int) -> float:
    r, g, b = shade.colors[index]
    return (0.2126 * r + 0.7152 * g + 0.0722 * b) * shade.level**2


def red_of(shade: Shade, index: int) -> float:
    r, g, b = (c * shade.level**2 for c in shade.colors[index])
    return r - g - b if r > 0 and r / (r + g + b) >= 0.8 else 0.0


def _hostile(kind: str, rng: random.Random) -> Any:
    def anything() -> tuple[float, float, float]:
        return rng.random(), rng.random(), rng.random()

    colors = [(1.0, 0.0, 0.0), (0.0, 0.0, 1.0), WHITE, (0.0, 0.0, 0.0), (0.0, 1.0, 1.0)]
    return {
        "strobe": lambda n, z, c: ((WHITE,) * c, float(n % 2)),
        "taking turns": lambda n, z, c: ((WHITE,) * c, float((n + z) % 3 == 0)),
        "red and blue": lambda n, z, c: ((colors[n % 2],) * c, 1.0),
        "a running light": lambda n, z, c: (
            tuple(WHITE if i == n % c else (0.0, 0.0, 0.0) for i in range(c)),
            1.0,
        ),
        "noise": lambda n, z, c: (tuple(anything() for _ in range(c)), rng.random()),
        "small steps": lambda n, z, c: ((WHITE,) * c, 0.5 + 0.5 * math.sin(n * 1.3)),
        "beats": lambda n, z, c: ((rng.choice(colors),) * c, 1.0 if n % 5 == 0 else 0.2),
    }[kind]


@pytest.mark.parametrize(
    "kind", ["strobe", "taking turns", "red and blue", "a running light", "noise", "small steps", "beats"]
)
@pytest.mark.parametrize("seed", range(6))
def test_never_more_than_three_changes_a_second(kind: str, seed: int) -> None:
    rng = random.Random(f"{kind} {seed}")
    guard, zones, stops = FlashGuard(), 3, rng.choice((1, 4))
    make, now = _hostile(kind, rng), 100.0
    shown: list[tuple[float, list[Shade]]] = []
    for n in range(900):
        shades = []
        for zone in range(zones):
            colors, level = make(n, zone, stops)
            shades.append(guard.limit(f"z{zone}", Shade(colors, level), now))
        shown.append((now, shades))
        now += rng.choice((0.04, 0.04, 0.04, 0.05, 0.1, 0.001))
    for pace in (0.0, 0.04, 0.066):  # as devices that take fewer see it
        taken, due = [], 0.0
        for at, shades in shown:
            if at >= due:
                taken.append((at, shades))
                due = at + pace
        for zone in range(zones):
            for index in range(stops):
                for what, size in ((light_of, 0.1), (red_of, 0.2)):
                    series = [(at, what(s[zone], index)) for at, s in taken]
                    # one that began earlier may still be under way; WCAG allows three pairs, which is six
                    assert opposing(series, size) <= MAX_CHANGES + 1, (kind, pace, what.__name__)


def test_all_lamps_together_dont_flash_either() -> None:
    """Lamps that take turns: what counts is the room. Changes within a tenth of a second are one moment."""
    guard, now, times = FlashGuard(), 0.0, []
    before = [0.0] * 6
    for n in range(2000):
        for zone in range(6):
            level = guard.limit(f"z{zone}", Shade((WHITE,), float((n // 2) % 6 == zone)), now).level ** 2
            if abs(level - before[zone]) >= 0.1:
                times.append(now)
                before[zone] = level
        now += 0.04
    moments: list[float] = []
    for at in times:
        if not moments or at - moments[-1] >= 0.1:
            moments.append(at)
    assert most_in_a_second(moments) <= MAX_CHANGES
    assert len(moments) > 50  # and it isn't simply dark


def test_the_guard_leaves_music_alone() -> None:
    """A fade isn't a flash, and a pulse every 0.8 seconds is allowed."""
    guard = FlashGuard()
    for n in range(500):
        level = 0.5 + 0.4 * math.sin(n * 0.04 * 2)  # up and down in three seconds
        assert guard.limit("z", Shade((WHITE,), level), n * 0.04).level == pytest.approx(level)
    assert guard.held == 0


# --- sound to light -------------------------------------------------------------------------------------------------------


def loud(value: float, **more: Any) -> Sound:
    return Sound(value, more.pop("bass", value), more.pop("mid", value), more.pop("treble", value), **more)


def settle(mapper: Mapper, scene: Scene, seconds: float = 6.0, begin: float = 0.0) -> dict[str, Shade]:
    out: dict[str, Shade] = {}
    for n in range(int(seconds / 0.04)):
        out = mapper.step(begin + n * 0.04, scene)
    return out


PALETTE = color.palette(["#ff8800", "#0044ff", "#22cc66"])


def test_brightness_follows_the_sound_within_the_caps() -> None:
    zones = [ZoneInfo("a", cap=1.0), ZoneInfo("b", cap=0.3)]
    mapper = Mapper(zones, LightChoices(brightness=0.6, react="energy", show="whole", intensity=1.0))
    bright = settle(mapper, Scene("playing", loud(1.0), PALETTE))
    assert bright["a"].level == pytest.approx(0.6, abs=0.01)
    assert bright["b"].level == pytest.approx(0.3, abs=0.01)  # an administrator's cap
    dark = settle(mapper, Scene("playing", loud(0.0), PALETTE), begin=10)
    assert 0.05 <= dark["a"].level < 0.15  # darker, never dark


def test_sides_follow_the_balance() -> None:
    zones = [ZoneInfo("l", side="left"), ZoneInfo("r", side="right"), ZoneInfo("c")]
    mapper = Mapper(zones, LightChoices(show="sides", brightness=1.0))
    out = settle(mapper, Scene("playing", loud(0.8, balance=0.6), PALETTE))
    assert out["l"].level < out["c"].level
    assert out["r"].level >= out["c"].level


def test_bands_in_zones_of_their_own() -> None:
    zones = [
        ZoneInfo("low", band="bass"),
        ZoneInfo("high", band="treble"),
        ZoneInfo("x"),
        ZoneInfo("y"),
        ZoneInfo("z"),
    ]
    mapper = Mapper(zones, LightChoices(show="bands", brightness=1.0, intensity=1.0))
    out = settle(mapper, Scene("playing", loud(0.5, bass=1.0, mid=0.4, treble=0.0), PALETTE))
    assert out["low"].level > out["high"].level + 0.4
    assert (
        out["x"].level > out["y"].level > out["z"].level
    )  # those without one are dealt bass, middle, treble


def test_a_strip_alone_shows_the_spectrum() -> None:
    mapper = Mapper([ZoneInfo("strip", stops=12)], LightChoices(show="bands", brightness=1.0, intensity=1.0))
    out = settle(mapper, Scene("playing", loud(0.5, bands=tuple([1.0] * 8 + [0.0] * 8)), PALETTE))
    parts = [color.luminance(c, 1.0) for c in out["strip"].colors]
    assert max(out["strip"].colors[0]) > 5 * max(out["strip"].colors[-1])
    assert len(parts) == 12


def test_a_gradient_lies_over_everything() -> None:
    mapper = Mapper([ZoneInfo("a", stops=6), ZoneInfo("b", stops=6)], LightChoices(show="gradient"))
    out = settle(mapper, Scene("playing", loud(0.5), PALETTE), 0.1)
    assert len(set(out["a"].colors + out["b"].colors)) == 12


def test_pulses_only_where_they_are_wanted() -> None:
    def swing(choices: LightChoices, *, gentle: bool = False, pulse: bool = True) -> float:
        mapper = Mapper([ZoneInfo("z", pulse=pulse)], choices, gentle=gentle)
        levels = []
        for n in range(500):
            out = mapper.step(n * 0.04, Scene("playing", loud(0.4, beats=n // 25), PALETTE))
            levels.append(out["z"].level)
        return max(levels[200:]) - min(levels[200:])

    beat = LightChoices(react="beat", brightness=1.0, intensity=0.8)
    assert swing(beat) > 0.15
    assert swing(beat, pulse=False) < 0.01  # the administrator said no
    assert swing(beat, gentle=True) < 0.01
    assert swing(beat.model_copy(update={"quiet": True})) < 0.01
    assert swing(beat.model_copy(update={"react": "energy"})) < 0.01


def test_gentle_changes_take_their_time() -> None:
    mapper = Mapper([ZoneInfo("z")], LightChoices(brightness=1.0, intensity=1.0, rise_ms=0), gentle=True)
    assert mapper.transition_ms == 400
    before, rng = 0.0, random.Random(1)
    for n in range(1000):
        level = mapper.step(n * 0.04, Scene("playing", loud(rng.random()), PALETTE))["z"].level
        assert abs(level - before) <= 0.25 / 10 + 1e-9  # a quarter in 400 ms
        before = level


def test_pauses() -> None:
    playing, paused = Scene("playing", loud(0.8), PALETTE), Scene("paused", None, PALETTE)
    dim = Mapper([ZoneInfo("z")], LightChoices(brightness=0.8, on_pause="dim"))
    settle(dim, playing)
    assert settle(dim, paused, 10, 10)["z"].level == pytest.approx(0.2, abs=0.01)
    hold = Mapper([ZoneInfo("z")], LightChoices(brightness=0.8, on_pause="hold"))
    kept = settle(hold, playing)
    assert settle(hold, paused, 10, 10) == kept


def test_without_a_sound_only_calm_colors() -> None:
    mapper = Mapper([ZoneInfo("z")], LightChoices(react="beat", brightness=0.5, intensity=1.0))
    settle(mapper, Scene("playing", None, ()))
    levels = {round(mapper.step(10 + n * 0.04, Scene("playing", None, ()))["z"].level, 3) for n in range(500)}
    assert min(levels) > 0.39  # nothing but the end of the fade it began with


def test_the_whole_way_never_flashes() -> None:
    """Mapper and guard together on music made to provoke them."""
    rng = random.Random(4)
    for react in ("energy", "beat"):
        for show in ("whole", "sides", "bands", "gradient"):
            choices = LightChoices(
                react=react, show=show, brightness=1.0, intensity=1.0, rise_ms=0, fall_ms=50
            )
            zones = [ZoneInfo("a", side="left"), ZoneInfo("b", side="right"), ZoneInfo("s", stops=8)]
            mapper, guard = Mapper(zones, choices), FlashGuard()
            series: dict[str, list[tuple[float, float]]] = {z.key: [] for z in zones}
            for n in range(1500):
                now = n * 0.04
                hit = float(n % 4 < 2)
                sound = Sound(
                    hit,
                    hit,
                    rng.random(),
                    1 - hit,
                    tuple(rng.random() for _ in range(32)),
                    hit * 2 - 1,
                    n // 4,
                    n // 40,
                )
                for key, shade in mapper.step(now, Scene("playing", sound, PALETTE)).items():
                    series[key].append((now, light_of(guard.limit(key, shade, now), 0)))
            for values in series.values():
                assert opposing(values, 0.1) <= MAX_CHANGES + 1


# --- what is stored -------------------------------------------------------------------------------------------------------


def test_what_an_administrator_may_say() -> None:
    zone = {"id": "left", "name": " Left  side ", "targets": ["seg:0", "seg:0"], "side": "left"}
    config = LightConfig.model_validate({"zones": [zone]})
    assert config.zones[0].name == "Left side"
    assert config.zones[0].targets == ["seg:0"]
    for wrong in (
        {"zones": [zone, zone]},
        {"zones": [zone, {**zone, "id": "right"}]},  # the same lamp twice
        {"zones": [{**zone, "id": "../x"}]},
        {"zones": [{**zone, "targets": ["a b"]}]},
        {"zones": [{**zone, "name": "\n"}]},
        {"max_brightness": 1.5},
        {"max_brightness": float("nan")},
        {"bridge_id": "nonsense"},
        {"anything": 1},
        {"zones": [{**zone, "id": f"z{n}", "targets": [f"seg:{n}"]} for n in range(17)]},
    ):
        with pytest.raises(ValueError):  # noqa: PT011
            LightConfig.model_validate(wrong)
    assert LightZone.model_validate(zone).band == "all"


# --- where the music comes from -------------------------------------------------------------------------------------------


@dataclass
class Playing:
    track_id: uuid.UUID | None
    playing: bool = True
    at: float = 0.0

    def position(self) -> float:
        return self.at


@dataclass
class Frame:
    levels: dict[str, float] | None
    basis: str = "measured"
    bands: tuple[float, ...] | None = None
    beats: int = 0
    n: int = 1


@dataclass
class Colors:
    colors: Sequence[str]


@dataclass
class Tap:
    playback: Playing | None = None
    frame: Frame | None = None
    palette: Colors | None = None
    session: uuid.UUID | None = None
    absent_s: float = 0.0

    def close(self) -> None: ...


@dataclass
class Moment:
    bands: list[float]
    rms: float = 0.2
    balance: float = 0.0
    beat_index: int = 0
    section_index: int = 0


@dataclass
class Stored:
    loud_from: float = 0.0

    def at(self, seconds: float) -> Moment | None:
        if seconds > 100:
            return None
        on = seconds >= self.loud_from
        return Moment(
            [0.7 - 0.02 * i if on else 0.2 for i in range(16)],
            rms=0.3 if on else 0.01,
            beat_index=int(seconds * 2),
        )


@dataclass
class Analyses:
    answers: list[Any] = field(default_factory=list)
    asked: list[str] = field(default_factory=list)

    def sound(self, user_id: uuid.UUID, track_id: uuid.UUID) -> Any:
        self.asked.append("sound")
        return self.answers.pop(0) if self.answers else Wait(None)

    def colors(self, user_id: uuid.UUID, track_id: uuid.UUID) -> Sequence[str]:
        self.asked.append("colors")
        return ["#ff8800"]


def test_the_best_source_there_is() -> None:
    song, tap = uuid.uuid4(), Tap()
    analyses = Analyses([Wait(0.0), Stored()])
    feed = Feed(uuid.uuid4(), tap, analyses)

    async def go() -> None:
        assert feed.sound() is None
        await feed.refresh()
        assert (feed.basis, analyses.asked) == ("calm", [])
        tap.playback = Playing(song, at=10)
        await feed.refresh()  # being prepared
        assert feed.sound() is None
        assert feed.basis == "calm"
        assert feed.palette() == color.palette(["#ff8800"])
        await feed.refresh()
        found = feed.sound()
        assert found is not None
        assert feed.basis == "stored"
        assert found.beats == 20
        tap.frame = Frame({"energy": 0.5, "bass": 7.0, "balance": -9.0}, beats=3)
        found = feed.sound()
        assert found is not None
        assert feed.basis == "live"
        assert (found.bass, found.balance, found.beats) == (1.0, -1.0, 3)  # whatever a page sends
        tap.palette = Colors(["#0000ff"])
        assert feed.palette() == color.palette(["#0000ff"])
        tap.frame = Frame({"energy": 0.5}, basis="procedural")  # made up: the analysis is better
        assert feed.sound() is not None
        assert feed.basis == "stored"
        tap.playback = Playing(song, at=500)
        assert feed.sound() is None
        asked = len(analyses.asked)
        await feed.refresh()
        assert len(analyses.asked) == asked  # once a song
        tap.playback = Playing(uuid.uuid4())
        tap.frame = Frame({"energy": 0.5})
        await feed.refresh()
        assert analyses.asked[asked:] == ["colors"]  # live: the server needn't work

    asyncio.run(go())


def test_a_stored_song_moves_the_lights() -> None:
    sound = StoredSound(Stored(loud_from=5))
    quiet = [sound.at(t / 10) for t in range(50)][-1]
    loud_ = [sound.at(5 + t / 10) for t in range(50)][-1]
    assert quiet is not None
    assert loud_ is not None
    for name in ("energy", "bass", "mid", "treble"):
        assert 0 <= getattr(quiet, name) <= getattr(loud_, name) <= 1
    assert quiet.energy < 0.3 < loud_.energy
    assert quiet.bass < loud_.bass
    assert all(0 <= b <= 1 for b in loud_.bands)


def test_frames_without_levels() -> None:
    assert from_frame(Frame(None)) is None
    assert from_frame(Frame({"energy": 1}, basis="none")) is None
