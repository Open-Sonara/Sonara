"""Waveform bars from the streaming analyzer (analyzer version 2)."""

from __future__ import annotations

import numpy as np

from sonara.services.analysis import features


def test_waveform_bars_follow_loudness() -> None:
    quiet, loud = [-40.0] * 800, [-6.0] * 800
    bars = features.waveform(quiet + loud)
    assert bars is not None and len(bars) == features.WAVEFORM_BARS
    assert max(bars) == 255 and bars[-1] == 255 and 0 < bars[0] < 60  # square-root scaled: quiet still shows
    assert features.waveform([-200.0] * 400) is None  # silence draws nothing
    assert features.waveform([-10.0] * 10) is None  # too short


def test_the_analyzer_returns_a_waveform() -> None:
    rate = features.RATE
    t = np.arange(rate * 20) / rate
    envelope = np.linspace(0.05, 0.9, t.size)
    left = (np.sin(2 * np.pi * 440 * t) * envelope * 32767).astype("<i2")
    pcm = np.column_stack([left, left]).tobytes()
    analyzer = features.Analyzer(channels=2)
    for start in range(0, len(pcm), 65536):
        analyzer.feed(pcm[start : start + 65536])
    result = analyzer.finish()
    assert result.waveform is not None and len(result.waveform) == features.WAVEFORM_BARS
    assert result.waveform[0] < result.waveform[-1] == 255  # rising volume, rising bars
    assert result.as_dict()["waveform"] == result.waveform
