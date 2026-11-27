"""Signal analysis on synthesized audio with known answers."""

from __future__ import annotations

import time

import numpy as np
import pytest

from sonara.services.analysis.features import RATE, Analyzer

pytestmark = pytest.mark.filterwarnings("ignore::RuntimeWarning")


def pcm(signal: np.ndarray) -> bytes:
    """Float samples (frames x channels, -1..1) to interleaved little-endian int16."""
    return (np.clip(signal, -1, 1) * 32767).astype("<i2").tobytes()


def tone(freqs: list[float], seconds: float, amplitude: float, channels: int = 2) -> np.ndarray:
    t = np.arange(int(seconds * RATE)) / RATE
    mono = sum(np.sin(2 * np.pi * f * t) for f in freqs) * amplitude / len(freqs)
    return np.repeat(mono[:, None], channels, axis=1)


def analyze(signal: np.ndarray, channels: int = 2, chunk: int = 65536) -> object:
    analyzer = Analyzer(channels=channels)
    data = pcm(signal)
    for start in range(0, len(data), chunk):  # feed like a pipe, in odd-sized pieces
        analyzer.feed(data[start : start + chunk])
    return analyzer.finish()


def test_ebu_reference_tone_reads_minus_23_lufs() -> None:
    # EBU Tech 3341: a 1 kHz sine at -23 dBFS in both channels measures -23.0 LUFS.
    features = analyze(tone([1000.0], 20, 10 ** (-23 / 20)))
    assert features.loudness_lufs == pytest.approx(-23.0, abs=0.1)
    assert features.peak_dbfs == pytest.approx(-23.0, abs=0.1)
    assert features.loudness_range_lu == pytest.approx(0.0, abs=0.2)
    quieter = analyze(tone([1000.0], 20, 10 ** (-29 / 20)))
    assert quieter.loudness_lufs == pytest.approx(-29.0, abs=0.1)


def test_mono_counts_one_channel() -> None:
    features = analyze(tone([1000.0], 10, 10 ** (-23 / 20), channels=1), channels=1)
    assert features.loudness_lufs == pytest.approx(-26.0, abs=0.1)  # one channel instead of two


def test_click_track_tempo() -> None:
    seconds, bpm = 30, 120.0
    signal = np.zeros((int(seconds * RATE), 2))
    rng = np.random.default_rng(1)
    burst = rng.normal(0, 0.5, int(0.03 * RATE)) * np.exp(-np.linspace(0, 6, int(0.03 * RATE)))
    for beat in np.arange(0, seconds, 60.0 / bpm):
        start = int(beat * RATE)
        signal[start : start + burst.size, :] += burst[
            : max(0, min(burst.size, signal.shape[0] - start)), None
        ]
    features = analyze(signal)
    assert features.bpm == pytest.approx(bpm, abs=2.0)
    assert features.bpm_confidence is not None and features.bpm_confidence > 0.3
    assert features.danceability is not None and features.danceability > 0.6


@pytest.mark.parametrize(
    ("notes", "key", "mode", "camelot"),
    [
        ([220.0, 261.63, 329.63], "A", "minor", "8A"),  # A C E
        ([261.63, 329.63, 392.0], "C", "major", "8B"),  # C E G
    ],
)
def test_key_from_triads(notes: list[float], key: str, mode: str, camelot: str) -> None:
    features = analyze(tone(notes, 20, 0.3))
    assert (features.key, features.mode, features.camelot) == (key, mode, camelot)
    assert features.key_confidence is not None and features.key_confidence > 0.4


def test_silence_at_both_ends() -> None:
    signal = np.vstack([np.zeros((RATE, 2)), tone([440.0], 8, 0.3), np.zeros((2 * RATE, 2))])
    features = analyze(signal)
    assert features.leading_silence_ms == 1000
    assert features.trailing_silence_ms == 2000
    assert features.duration_ms == 11000
    silent = analyze(np.zeros((3 * RATE, 2)))
    assert silent.loudness_lufs is None and silent.bpm is None
    assert (silent.leading_silence_ms, silent.trailing_silence_ms) == (3000, 0)


def test_long_track_is_fast_enough() -> None:
    signal = tone([110.0, 220.0, 330.0], 240, 0.3)  # four minutes
    started = time.monotonic()
    features = analyze(signal)
    assert features.duration_ms == 240000
    assert time.monotonic() - started < 30
