"""Songs made in a test, whose beats and parts are known (Phase 44, stored analysis). numpy only, always the same for the
same seed.

* ``four_on_the_floor(bpm, seconds)``, ``broken_beat``, ``waltz``, ``rock(bpm, drift=…)``, ``swing``: ``Song`` with ``.beats``.
* ``rubato()``, ``ambient()``, ``speech()``, ``scattered()``: sound with onsets and no beat anybody could tap to.
* ``arranged()``: an intro, a full part, a break, a build-up and a drop, with ``.starts`` (seconds of each part) and ``.kinds``.
* ``sine(hz, db)``, ``noise(db)``, ``silence()``: for the scales.
* ``write_wav(path, samples)`` for what has to be a file.

``Song.samples``: float32, frames x 2, at 44.1 kHz.
"""

from __future__ import annotations

import wave
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

RATE = 44_100


@dataclass
class Song:
    samples: np.ndarray
    beats: np.ndarray = field(default_factory=lambda: np.zeros(0))
    starts: list[float] = field(default_factory=list)
    kinds: list[str] = field(default_factory=list)
    bpm: float | None = None

    @property
    def seconds(self) -> float:
        return self.samples.shape[0] / RATE


def _random(seed: int) -> np.random.Generator:
    return np.random.default_rng(seed)


def _time(seconds: float) -> np.ndarray:
    return np.arange(int(seconds * RATE)) / RATE


def kick() -> np.ndarray:
    t = _time(0.22)
    pitch = 48 + 90 * np.exp(-t * 38)
    return np.sin(2 * np.pi * np.cumsum(pitch) / RATE) * np.exp(-t * 16) * 0.8


def snare(rng: np.random.Generator) -> np.ndarray:
    t = _time(0.16)
    return (rng.normal(size=t.size) * 0.28 + np.sin(2 * np.pi * 185 * t) * 0.3) * np.exp(-t * 26)


def hat(rng: np.random.Generator) -> np.ndarray:
    t = _time(0.05)
    x = rng.normal(size=t.size)
    return np.diff(x, prepend=0.0) * 0.11 * np.exp(-t * 85)


def note(
    hz: float, seconds: float, level: float = 0.15, attack: float = 0.006, fall: float = 3.0
) -> np.ndarray:
    t = _time(seconds)
    tone = sum(np.sin(2 * np.pi * hz * k * t) / k**1.4 for k in range(1, 6) if hz * k < RATE / 2.2)
    shape = np.minimum(1, t / attack) * np.exp(-t * fall) * np.minimum(1, (seconds - t) / 0.01)
    return np.asarray(tone) * shape * level


def pad(frequencies: tuple[float, ...], seconds: float, level: float = 0.05, fade: float = 0.8) -> np.ndarray:
    t = _time(seconds)
    shape = np.minimum(1, t / fade) * np.minimum(1, (seconds - t) / fade)
    return sum(np.sin(2 * np.pi * f * t + k) for k, f in enumerate(frequencies)) * shape * level


def put(target: np.ndarray, at: float, sound: np.ndarray, gain: float = 1.0) -> None:
    start = round(at * RATE)
    if start < 0 or start >= target.size:
        return
    part = sound[: target.size - start]
    target[start : start + part.size] += part * gain


def stereo(left: np.ndarray, right: np.ndarray | None = None) -> np.ndarray:
    both = np.stack([left, left if right is None else right], axis=1)
    top = float(np.abs(both).max())
    return (both / max(1.0, top / 0.95)).astype(np.float32)


CHORDS = ((220.0, 261.6, 329.6), (174.6, 220.0, 261.6), (130.8, 164.8, 196.0), (196.0, 246.9, 293.7))


def _music(target: np.ndarray, beats: np.ndarray, per_bar: int, level: float = 0.05) -> None:
    """Chords, one per bar."""
    for n, start in enumerate(beats[::per_bar]):
        end = beats[min(beats.size - 1, (n + 1) * per_bar)]
        if end - start > 0.3:
            put(target, float(start), pad(CHORDS[n % 4], float(end - start), level, 0.05))


def grid(bpm: float, seconds: float, start: float = 0.4) -> np.ndarray:
    return np.arange(start, seconds - 0.1, 60.0 / bpm)


def four_on_the_floor(bpm: float = 124.0, seconds: float = 60.0, seed: int = 1) -> Song:
    rng, out, beats = _random(seed), np.zeros(int(seconds * RATE)), grid(bpm, seconds)
    for n, at in enumerate(beats):
        put(out, at, kick())
        put(out, at + 30 / bpm, hat(rng))
        if n % 2:
            put(out, at, snare(rng), 0.6)
    _music(out, beats, 4)
    return Song(stereo(out), beats, bpm=bpm)


def broken_beat(bpm: float = 174.0, seconds: float = 60.0, seed: int = 2) -> Song:
    """Drum and bass: kick on 1 and the "and" of 3, snare on 2 and 4, hats in eighths."""
    rng, out, beats = _random(seed), np.zeros(int(seconds * RATE)), grid(bpm, seconds)
    gap = 60 / bpm
    for n, at in enumerate(beats):
        place = n % 4
        if place == 0:
            put(out, at, kick())
        if place == 2:
            put(out, at + gap / 2, kick(), 0.8)
        if place in (1, 3):
            put(out, at, snare(rng))
        for k in range(2):
            put(out, at + k * gap / 2, hat(rng))
    _music(out, beats, 8)
    return Song(stereo(out), beats, bpm=bpm)


def waltz(bpm: float = 150.0, seconds: float = 60.0, seed: int = 3) -> Song:
    rng, out, beats = _random(seed), np.zeros(int(seconds * RATE)), grid(bpm, seconds)
    for n, at in enumerate(beats):
        if n % 3 == 0:
            put(out, at, note(65.4, 0.5, 0.4))
        else:
            for f in CHORDS[(n // 3) % 4]:
                put(out, at, note(f, 0.25, 0.09, fall=9))
        put(out, at, hat(rng), 0.6)
    return Song(stereo(out), beats, bpm=bpm)


def rock(
    bpm: float = 104.0, seconds: float = 60.0, drift: float = 0.0, loose: float = 0.006, seed: int = 4
) -> Song:
    """A band without a click: every hit is off by a few milliseconds, and the tempo wanders by ``drift`` (0.04 = 4 %)."""
    rng, out = _random(seed), np.zeros(int(seconds * RATE))
    beats, at = [], 0.5
    while at < seconds - 0.2:
        beats.append(at)
        at += 60 / (bpm * (1 + drift * np.sin(2 * np.pi * at / 37)))
    for n, moment in enumerate(beats):
        off = rng.normal(0, loose)
        put(out, moment + off, kick() if n % 2 == 0 else snare(rng))
        gap = 60 / bpm
        for k in range(2):
            put(out, moment + k * gap / 2 + rng.normal(0, loose), hat(rng))
        put(out, moment + rng.normal(0, loose), note((55.0, 65.4, 73.4, 49.0)[n // 4 % 4], gap * 0.9, 0.22))
        if rng.random() < 0.5:
            put(
                out,
                moment + gap * rng.choice([0.5, 0.75]),
                note(rng.choice([330.0, 392.0, 440.0]), 0.3, 0.12),
            )
    _music(out, np.array(beats), 4)
    return Song(stereo(out), np.array(beats), bpm=bpm)


def swing(bpm: float = 138.0, seconds: float = 60.0, seed: int = 5) -> Song:
    """Walking bass on every beat, ride cymbal with the last triplet, no loud drum."""
    rng, out, beats = _random(seed), np.zeros(int(seconds * RATE)), grid(bpm, seconds)
    gap = 60 / bpm
    for n, at in enumerate(beats):
        put(out, at, note(rng.choice([55.0, 61.7, 65.4, 73.4, 82.4]), gap * 0.9, 0.3, fall=4))
        put(out, at, hat(rng), 1.4)
        if n % 2:
            put(out, at + gap * 2 / 3, hat(rng))
            put(out, at, hat(rng), 1.0)
        if rng.random() < 0.6:
            put(
                out,
                at + gap * rng.choice([0, 2 / 3]),
                note(rng.choice([392.0, 466.0, 523.0, 587.0]), 0.2, 0.1),
            )
    return Song(stereo(out), beats, bpm=bpm)


def rubato(seconds: float = 60.0, seed: int = 6) -> Song:
    """A piano that takes its time: distances from 0.25 to 1.6 seconds, no two alike."""
    rng, out, at = _random(seed), np.zeros(int(seconds * RATE)), 0.5
    while at < seconds - 1:
        for f in rng.choice(
            [196.0, 220.0, 261.6, 293.7, 329.6, 392.0, 440.0, 523.0], size=rng.integers(1, 4)
        ):
            put(out, at + rng.uniform(0, 0.03), note(float(f), 1.4, 0.2, fall=2))
        at += float(np.exp(rng.uniform(np.log(0.25), np.log(1.6))))
    return Song(stereo(out))


def scattered(seconds: float = 60.0, seed: int = 7) -> Song:
    """Drum hits at random moments, six a second or fewer."""
    rng, out, at = _random(seed), np.zeros(int(seconds * RATE)), 0.3
    while at < seconds - 0.3:
        put(out, at, [kick(), snare(rng), hat(rng)][rng.integers(0, 3)])
        at += 0.08 + float(rng.exponential(0.3))
    return Song(stereo(out))


def ambient(seconds: float = 60.0, seed: int = 8) -> Song:
    """Chords that come and go over 6 seconds, and wind."""
    rng, out = _random(seed), np.zeros(int(seconds * RATE))
    for n, start in enumerate(np.arange(0, seconds, 4.0)):
        put(out, float(start), pad(CHORDS[n % 4], 6.0, 0.08, 2.5))
    wind = np.convolve(rng.normal(size=out.size), np.ones(40) / 40, mode="same") * 0.05
    return Song(stereo(out + wind * (1 + 0.5 * np.sin(2 * np.pi * np.arange(out.size) / RATE / 11))))


def speech(seconds: float = 60.0, seed: int = 9) -> Song:
    """Syllables of a voice: 80 to 300 ms each, in sentences with pauses."""
    rng, out, at = _random(seed), np.zeros(int(seconds * RATE)), 0.4
    while at < seconds - 1:
        for _ in range(rng.integers(5, 18)):
            length = float(rng.uniform(0.08, 0.3))
            tone = note(float(rng.uniform(105, 170)), length + 0.02, 0.25, attack=0.02, fall=4)
            put(out, at, tone + np.convolve(rng.normal(size=tone.size), np.ones(8) / 8, "same") * 0.03 * (rng.random() < 0.4))  # fmt: skip
            at += length + float(rng.exponential(0.03))
        at += float(rng.uniform(0.3, 1.2))
    return Song(stereo(out))


def arranged(bpm: float = 128.0, seed: int = 10) -> Song:
    """Intro (pads), full part, break (pads), build-up (gets louder), drop, outro: 16 beats to 32 beats each."""
    rng = _random(seed)
    gap = 60 / bpm
    plan = [("quiet", 32), ("section", 48), ("quiet", 32), ("rise", 32), ("drop", 64), ("quiet", 24)]
    total = sum(n for _, n in plan) * gap
    out = np.zeros(int((total + 0.05) * RATE))
    starts, kinds, beats, at = [], [], [], 0.0
    for part, (kind, length) in enumerate(plan):
        starts.append(at)
        kinds.append(kind)
        for n in range(length):
            moment = at + n * gap
            beats.append(moment)
            full = kind == "drop" or (kind == "section" and part == 1)
            if full:
                loud = 1.0 if kind == "drop" else 0.75
                put(out, moment, kick(), loud)
                put(out, moment + gap / 2, hat(rng), loud)
                put(out, moment + gap / 2, note((55.0, 49.0)[n // 8 % 2], gap * 0.45, 0.35 * loud))
                if n % 2:
                    put(out, moment, snare(rng), loud * 0.7)
            if kind == "rise":
                up = (n / length) ** 1.5
                put(out, moment, snare(rng), 0.05 + 0.4 * up)
                if n >= length // 2:
                    put(out, moment + gap / 2, snare(rng), 0.4 * up)
            if n % 4 == 0:
                chord = CHORDS[(n // 4 + (2 if full else 0)) % 4]
                put(out, moment, pad(chord, 4 * gap, 0.012 if not full else 0.05, 0.15), 1.0 if kind != "rise" else 1 + n / length)  # fmt: skip
        at += length * gap
    return Song(stereo(out), np.array(beats), starts, kinds, bpm)


def sine(hz: float = 1000.0, db: float = -20.0, seconds: float = 5.0) -> np.ndarray:
    """A tone whose *peak* is at ``db`` below full scale, on both sides."""
    return np.repeat((np.sin(2 * np.pi * hz * _time(seconds)) * 10 ** (db / 20))[:, None], 2, axis=1).astype(np.float32)  # fmt: skip


def noise(db: float = -20.0, seconds: float = 5.0, seed: int = 11) -> np.ndarray:
    """White noise with an rms of ``db``, the same on both sides."""
    x = _random(seed).normal(size=int(seconds * RATE)) * 10 ** (db / 20)
    return np.repeat(x[:, None], 2, axis=1).astype(np.float32)


def silence(seconds: float = 5.0) -> np.ndarray:
    return np.zeros((int(seconds * RATE), 2), np.float32)


def write_wav(path: Path, samples: np.ndarray) -> Path:
    data = np.clip(np.atleast_2d(samples.T).T * 32767, -32768, 32767).round().astype("<i2")
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(data.shape[1])
        out.setsampwidth(2)
        out.setframerate(RATE)
        out.writeframes(data.tobytes())
    return path
