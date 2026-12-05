"""The PCM test signals Sonara Quality's tests use (Phase 36, ``tests/audio.py``): each has the trait it promises,
measured here with numpy only (no FFmpeg)."""

from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

from tests.audio import (
    clipped,
    lowpassed,
    mono_in_stereo,
    music_like,
    padded_16_to_24,
    read_pcm,
    truncate_file,
    upsampled,
    with_dc_offset,
    with_silence,
    write_pcm,
)

RATE = 44100


def _energy_above(signal: np.ndarray, hz: float, rate: int) -> float:
    """Share of the spectral energy above ``hz``."""
    spectrum = np.abs(np.fft.rfft(signal if signal.ndim == 1 else signal[:, 0])) ** 2
    freqs = np.fft.rfftfreq(signal.shape[0], 1 / rate)
    return float(spectrum[freqs > hz].sum() / spectrum.sum())


def test_music_like_has_energy_across_the_spectrum() -> None:
    signal = music_like(1, seconds=4)
    assert _energy_above(signal, 16_000, RATE) > 1e-4  # the noise bursts reach the top octave


def test_lowpassed_leaves_nothing_above_the_cutoff(tmp_path: Path) -> None:
    signal = lowpassed(music_like(2, seconds=4), 16_000)
    assert _energy_above(signal, 16_100, RATE) < 1e-9
    back, rate, bits = read_pcm(write_pcm(tmp_path / "lp.wav", signal * 0.9))
    assert (rate, bits, back.shape[1]) == (RATE, 16, 1)
    assert _energy_above(back[:, 0], 16_500, RATE) < 1e-6  # 16-bit quantization noise only


def test_upsampled_has_nothing_above_the_original_nyquist(tmp_path: Path) -> None:
    source = music_like(3, seconds=2)
    high = upsampled(source, RATE, 96_000)
    assert abs(high.shape[0] - round(source.shape[0] * 96_000 / RATE)) <= 1
    assert _energy_above(high, RATE / 2 + 50, 96_000) < 1e-9
    _, rate, bits = read_pcm(write_pcm(tmp_path / "up.wav", high * 0.8, 96_000, bits=24))
    assert (rate, bits) == (96_000, 24)


def test_24_bit_round_trip_and_16_bit_padding(tmp_path: Path) -> None:
    signal = music_like(4, seconds=1) * 0.5
    real, _, bits = read_pcm(write_pcm(tmp_path / "real.wav", signal, bits=24))
    assert bits == 24 and np.max(np.abs(real[:, 0] - signal)) < 1e-6
    path = padded_16_to_24(tmp_path / "padded.wav", signal)
    with wave.open(str(path), "rb") as w:
        assert w.getsampwidth() == 3
        raw = np.frombuffer(w.readframes(w.getnframes()), dtype=np.uint8).reshape(-1, 3)
    assert not raw[:, 0].any()  # the low byte is always zero: 16 bits of resolution
    assert raw[:, 1].any()


def test_truncated_file_promises_more_than_it_holds(tmp_path: Path) -> None:
    path = write_pcm(tmp_path / "t.wav", music_like(5, seconds=2))
    with wave.open(str(path), "rb") as w:
        promised = w.getnframes()
    truncate_file(path, 0.5)
    with wave.open(str(path), "rb") as w:
        assert w.getnframes() == promised  # the header is unchanged
        held = len(w.readframes(promised)) // w.getsampwidth()
    assert held < promised * 0.6


def test_clipping_dc_offset_mono_and_silence() -> None:
    signal = music_like(6, seconds=2)
    loud = clipped(signal, 4.0)
    assert np.mean(np.abs(loud) >= 1.0) > 0.05
    shifted = with_dc_offset(signal, 0.1)
    assert abs(float(np.mean(shifted)) - 0.1) < 0.02 and np.max(np.abs(shifted)) <= 1.0
    stereo = mono_in_stereo(signal)
    assert stereo.shape == (signal.shape[0], 2) and np.array_equal(stereo[:, 0], stereo[:, 1])
    inverted = mono_in_stereo(signal, inverted=True)
    assert np.max(np.abs(inverted.sum(axis=1))) == 0
    gapped = with_silence(signal, [(0.5, 0.25)])
    assert not gapped[int(0.5 * RATE) : int(0.75 * RATE)].any() and gapped[: int(0.5 * RATE)].any()
