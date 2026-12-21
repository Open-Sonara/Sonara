"""Phase 44, stored analysis: what ``services/visualizer/sound.py`` finds in songs whose beats, parts and levels are known.

Decisions §7: tempo within 1 %, beats within 40 ms where the server is sure of them, and no beat where nobody could tap one.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Callable
from typing import Any

import numpy as np
import pytest

from sonara.services.visualizer import sound
from tests import visualizer_sound as v


def analysed(samples: np.ndarray, *, chunk: int = 1 << 15) -> sound.Sound:
    collector = sound.Collector(samples.shape[1])
    for i in range(0, samples.shape[0], chunk):
        collector.feed(samples[i : i + chunk])
    return collector.finish()


def near(found: list[float], true: np.ndarray, within: float = 0.04) -> tuple[float, float]:
    """(how many of the found ones are right, how many of the true ones were found)."""
    distance = np.abs(np.array(found)[:, None] - true[None, :])
    return float((distance.min(axis=1) < within).mean()), float((distance.min(axis=0) < within).mean())


def decibels(byte: Any) -> float:
    return -90 + 80 * int(byte) / 255


def lufs(byte: Any) -> float:
    return int(byte) / 255 * 70 - 70


# --- tempo and beats --------------------------------------------------------------------------------------------------------

STEADY: list[tuple[str, Callable[[], v.Song]]] = [
    ("four on the floor, 90", lambda: v.four_on_the_floor(90)),
    ("four on the floor, 124", lambda: v.four_on_the_floor(124)),
    ("four on the floor, 140", lambda: v.four_on_the_floor(140)),
    ("four on the floor, 174", lambda: v.four_on_the_floor(174)),
    ("broken beat, 174", lambda: v.broken_beat(174)),
    ("waltz, 150", lambda: v.waltz(150)),
    ("rock, 104", lambda: v.rock(104)),
    ("swing, 190", lambda: v.swing(190)),
]


@pytest.mark.parametrize("make", [m for _, m in STEADY], ids=[n for n, _ in STEADY])
def test_a_steady_beat_is_found_within_one_percent_and_40_ms(make: Callable[[], v.Song]) -> None:
    song = make()
    found = analysed(song.samples)
    assert song.bpm is not None and found.bpm is not None
    assert found.bpm == pytest.approx(song.bpm, rel=0.01)
    assert found.bpm_confidence >= 0.5
    right, complete = near(found.beats, song.beats)
    assert right >= 0.97 and complete >= 0.95
    assert found.beats == sorted(found.beats)


def test_beats_follow_a_drummer_who_hurries_and_slows_down() -> None:
    song = v.rock(110, drift=0.05)
    found = analysed(song.samples)
    right, complete = near(found.beats, song.beats)
    assert right >= 0.95 and complete >= 0.9
    gaps = np.diff(found.beats)
    assert gaps.max() - gaps.min() > 0.02  # they bend: no grid with one distance


@pytest.mark.parametrize("make", [
    lambda: v.rubato(), lambda: v.rubato(seed=21), lambda: v.scattered(), lambda: v.speech(), lambda: v.speech(seed=41),
    lambda: v.ambient(), lambda: v.Song(v.noise(seconds=30)), lambda: v.Song(v.silence(30)),
], ids=["rubato", "rubato 2", "scattered", "speech", "speech 2", "ambient", "noise", "silence"])  # fmt: skip
def test_no_beat_where_nobody_could_tap_one(make: Callable[[], v.Song]) -> None:
    found = analysed(make().samples)
    assert found.bpm is None and found.beats == []
    assert found.bpm_confidence < sound.TEMPO_LOCK


def test_free_time_still_has_its_onsets() -> None:
    song = v.scattered()
    found = analysed(song.samples)
    assert len(found.onsets) > 10
    assert found.onset_levels.size == len(found.onsets)
    assert 200 <= int(found.onset_levels.max()) <= 255


def test_beats_stop_where_the_music_stops() -> None:
    song = v.four_on_the_floor(120, 30)
    silent = v.silence(20)
    found = analysed(np.concatenate([song.samples, silent, song.samples]))
    inside = [b for b in found.beats if 32 < b < 48]
    assert inside == []
    assert any(b < 28 for b in found.beats) and any(b > 52 for b in found.beats)


# --- sections ---------------------------------------------------------------------------------------------------------------


def test_the_parts_of_a_song_are_found() -> None:
    song = v.arranged()
    found = analysed(song.samples).sections
    assert len(found) == len(song.starts)
    for one, at, kind in zip(found, song.starts, song.kinds, strict=True):
        assert one.start == pytest.approx(at, abs=3 if kind == "rise" else 0.3)
        # the first full part comes in at once after a soft intro: that is what "drop" says too
        assert one.kind == kind or (one.kind, kind) == ("drop", "section"), at
        assert (one.energy > 0.8) == (one.kind == "drop")
    assert next(s.kind for s in found if s.start > 60) == "drop"


def test_one_loop_is_one_section() -> None:
    found = analysed(v.four_on_the_floor(124).samples).sections
    assert [s.kind for s in found] == ["section"]
    assert found[0].start == 0 and found[0].energy == 1 and found[0].confidence == 1


@pytest.mark.parametrize("make", [
    lambda: v.arranged().samples, lambda: v.speech().samples, lambda: v.silence(30), lambda: v.noise(seconds=2),
    lambda: np.concatenate([v.noise(-20, 20), v.silence(20), v.noise(-30, 20)]),
], ids=["arranged", "speech", "silence", "short", "with a pause"])  # fmt: skip
def test_sections_cover_the_song_without_gaps(make: Callable[[], np.ndarray]) -> None:
    samples = make()
    found = analysed(samples)
    sections = found.sections
    assert 1 <= len(sections) <= sound.MAX_SECTIONS
    assert sections[0].start == 0
    assert sections[-1].end == pytest.approx(samples.shape[0] / v.RATE, abs=0.002)
    for one, following in itertools.pairwise(sections):
        assert one.end == following.start and one.end - one.start > 3
    assert all(s.kind in sound.KINDS and 0 <= s.energy <= 1 and 0 <= s.confidence <= 1 for s in sections)


def test_silence_is_quiet_and_has_no_energy() -> None:
    (only,) = analysed(v.silence(30)).sections
    assert (only.kind, only.energy) == ("quiet", 0)
    parts = analysed(np.concatenate([v.noise(-20, 20), v.silence(20), v.noise(-20, 20)])).sections
    silent = next(s for s in parts if s.start > 15 and s.end < 45)
    assert (silent.kind, silent.energy) == ("quiet", 0)
    assert silent.start == pytest.approx(20, abs=0.3) and silent.end == pytest.approx(40, abs=0.3)


# --- the numbers of a frame ---------------------------------------------------------------------------------------------------


def test_the_bands_are_as_wide_as_each_other_on_a_log_scale() -> None:
    edges = sound.band_edges()
    assert len(edges) == sound.BANDS + 1 and edges[0] == 30 and edges[-1] == 16_000
    ratios = np.diff(np.log(edges))
    assert ratios.max() - ratios.min() < 0.01


@pytest.mark.parametrize("hz", [60, 440, 1000, 5000, 12_000])
def test_a_sine_lands_in_its_band_with_its_level(hz: float) -> None:
    found = analysed(v.sine(hz, -20, 3))
    bands = found.bands.reshape(-1, sound.BANDS)
    edges = sound.band_edges()
    row = bands[30]
    own = next(i for i in range(sound.BANDS) if edges[i] <= hz < edges[i + 1])
    assert int(row.argmax()) == own
    level, peak = (found.levels[30] / 255) ** 2, (found.peaks[30] / 255) ** 2
    assert 20 * math.log10(peak) == pytest.approx(-20, abs=0.3)
    assert peak == pytest.approx(level * math.sqrt(2), rel=0.03)
    # where the weight of the sound lies
    place = math.log(hz / 30) / math.log(16_000 / 30)
    assert found.centroid[30] / 255 == pytest.approx(place, abs=0.03)


def test_the_band_scale_is_80_decibels_over_the_byte() -> None:
    loud = analysed(v.sine(1000, -20, 3)).bands.reshape(-1, sound.BANDS)[30].max()
    soft = analysed(v.sine(1000, -40, 3)).bands.reshape(-1, sound.BANDS)[30].max()
    assert decibels(loud) - decibels(soft) == pytest.approx(20, abs=0.7)


@pytest.mark.parametrize("db", [-14, -23, -33])
def test_loudness_is_lufs(db: float) -> None:
    # EBU Tech 3341: a stereo 1 kHz sine whose peaks reach x dBFS is x LUFS
    found = analysed(v.sine(1000, db, 6))
    assert lufs(found.loudness[100]) == pytest.approx(db, abs=0.3)
    assert found.loudness[2] == 0  # nothing to say in the first 0.4 seconds


def test_silence_has_no_loudness_and_no_side() -> None:
    found = analysed(v.silence(3))
    assert not found.bands.any() and not found.levels.any() and not found.loudness.any()
    assert set(found.balance.tolist()) == {128}
    assert not found.width.any() and not found.flux.any() and found.onsets == []


def test_balance_and_width() -> None:
    tone = v.sine(500, -20, 3)
    left = tone * np.array([1, 0], np.float32)
    right = tone * np.array([0, 1], np.float32)
    against = tone * np.array([1, -1], np.float32)
    assert set(analysed(left).balance[5:50].tolist()) == {1}
    assert set(analysed(right).balance[5:50].tolist()) == {255}
    middle = analysed(tone)
    assert set(middle.balance[5:50].tolist()) == {128} and not middle.width.any()
    assert int(analysed(against).width[30]) == 255


def test_a_hit_is_where_it_is() -> None:
    samples = v.silence(4)
    at = round(2.0 * v.RATE)
    samples[at : at + 2000] = 0.8 * np.random.default_rng(1).uniform(-1, 1, (2000, 2))
    found = analysed(samples)
    assert int(found.levels.argmax()) in (40, 41)  # frame 40 is 1.975 to 2.025 s
    assert not found.levels[:40].any()
    assert int(found.flux.argmax()) in (40, 41)
    assert found.onsets == [pytest.approx(2.0, abs=0.03)]


# --- any sound ----------------------------------------------------------------------------------------------------------------


def _same(one: sound.Sound, other: sound.Sound) -> bool:
    return all(
        np.array_equal(getattr(one, n), getattr(other, n)) if isinstance(getattr(one, n), np.ndarray)
        else getattr(one, n) == getattr(other, n) for n in sound.Sound.__slots__
    )  # fmt: skip


def test_how_the_sound_is_cut_doesnt_matter() -> None:
    song = v.four_on_the_floor(124, 25).samples
    whole = analysed(song, chunk=song.shape[0])
    assert _same(whole, analysed(song, chunk=777))
    assert _same(whole, analysed(song, chunk=sound.FRAME * sound.BATCH))


@pytest.mark.parametrize("samples", [1, 2, 440, 2204, 2205, 2206, 44_100, 441_000])
def test_every_length_works(samples: int) -> None:
    found = analysed(v.noise(-20, 11)[:samples])
    duration = round(samples / v.RATE * 1000)
    assert found.duration_ms == duration
    assert found.frames == samples * sound.FPS // v.RATE + 1
    assert found.bands.size == found.frames * sound.BANDS
    for name in ("levels", "peaks", "balance", "width", "loudness", "flux", "centroid"):
        assert getattr(found, name).size == found.frames, name


def test_mono_is_the_middle() -> None:
    song = v.rock(104, 20).samples[:, :1]
    found = analysed(song)
    assert set(found.balance.tolist()) == {128} and not found.width.any()
    both = analysed(np.repeat(song, 2, axis=1))
    assert np.array_equal(found.bands, both.bands) and np.array_equal(found.levels, both.levels)


def test_broken_samples_spoil_nothing() -> None:
    song = v.four_on_the_floor(124, 20).samples.copy()
    song[40_000:40_050] = np.nan
    song[80_000] = np.inf
    song[90_000] = -np.inf
    song[95_000] = 1e30
    with np.errstate(all="raise", under="ignore"):
        found = analysed(song)
    assert found.bpm is not None and found.bpm == pytest.approx(124, rel=0.01)


def test_nothing_at_all_is_an_error() -> None:
    collector = sound.Collector(2)
    collector.feed(np.zeros((0, 2), np.float32))
    with pytest.raises(ValueError, match="no audio"):
        collector.finish()
    with pytest.raises(ValueError, match="1 or 2"):
        sound.Collector(6)


def test_an_hour_keeps_only_small_numbers() -> None:
    """What stays in memory per minute of music, while it's decoded: under a megabyte (the sound itself is 21)."""
    collector = sound.Collector(2)
    minute = v.noise(-20, 60)
    collector.feed(minute)
    collector.feed(minute)

    def held(value: Any) -> int:
        return sum(a.nbytes for a in value)

    before = sum(held(parts) for parts in collector._frames.values())
    for _ in range(3):
        collector.feed(minute)
    grown = sum(held(parts) for parts in collector._frames.values()) - before
    assert grown / 3 < 1_000_000
    assert held(collector._pending) < 10 * 1_000_000
