"""Boundaries from the sound: transitions between songs and acoustic changes, found in decoded audio."""

from __future__ import annotations

import itertools
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from sonara.providers.catalog.base import Capability, NotFoundError, Unsupported
from sonara.providers.catalog.module import ModuleProvider
from sonara.services.compilations import transitions as tr

RATE = tr.RATE
rng = np.random.default_rng(7)


def tone(freq: float, seconds: float, amp: float = 0.3) -> np.ndarray:
    t = np.arange(int(RATE * seconds)) / RATE
    return amp * np.sin(2 * np.pi * freq * t) + amp * 0.5 * np.sin(2 * np.pi * freq * 2.01 * t)


def noise(seconds: float, amp: float = 0.2) -> np.ndarray:
    return amp * rng.standard_normal(int(RATE * seconds))


def chunks(signal: np.ndarray, seconds: int = 30) -> list[np.ndarray]:
    step = RATE * seconds
    return [signal[i : i + step].astype(np.float32) for i in range(0, len(signal), step)]


def test_features_shape_and_loudness() -> None:
    feats = tr.features(chunks(np.concatenate([tone(440, 10), np.zeros(RATE * 10)])))
    assert feats.shape == (40, tr.BANDS + 1)  # half-second frames: loudness + spectral shape
    assert feats[:20, 0].mean() > feats[20:, 0].mean() + 40  # silence is far quieter
    assert tr.features([]).shape == (0, tr.BANDS + 1)


def test_transitions_and_pauses_are_found() -> None:
    # Four "songs": a low tone, noise, a high tone, and a song with a two-second gap in it.
    song4 = np.concatenate([tone(440, 60), np.zeros(RATE * 2), tone(440, 40)])
    signal = np.concatenate([tone(220, 70), noise(80), tone(1200, 75, 0.2), song4])
    result = tr.boundaries(tr.features(chunks(signal)), min_gap_s=30)
    expected = [70_000, 150_000, 225_000, 285_000]
    assert len(result.boundaries_ms) == len(expected)
    assert all(abs(a - b) <= 2_000 for a, b in zip(result.boundaries_ms, expected, strict=True))
    assert result.at_pause >= 1  # the gap
    # Never closer together than the shortest song, never at the very start or end.
    strict = tr.boundaries(tr.features(chunks(signal)), min_gap_s=100)
    ms = strict.boundaries_ms
    assert all(b - a >= 100_000 for a, b in itertools.pairwise(ms))
    assert all(100_000 <= x <= len(signal) / RATE * 1000 - 100_000 for x in ms)


def test_a_continuous_mix_is_reported() -> None:
    # Two songs crossfading for ten seconds: a change is found, but not at a pause.
    a, b = tone(300, 90), noise(90, 0.1)
    fade = np.linspace(0, 1, RATE * 10)
    mix = np.concatenate(
        [a[: -RATE * 10], a[-RATE * 10 :] * (1 - fade) + b[: RATE * 10] * fade, b[RATE * 10 :]]
    )
    result = tr.boundaries(tr.features(chunks(mix)), min_gap_s=30)
    assert len(result.boundaries_ms) == 1 and 75_000 <= result.boundaries_ms[0] <= 90_000
    assert result.at_pause == 0 and result.continuous is True


def test_short_or_flat_recordings() -> None:
    assert tr.boundaries(tr.features(chunks(tone(440, 20))), min_gap_s=30).boundaries_ms == []
    flat = tr.boundaries(tr.features(chunks(tone(440, 300))), min_gap_s=30)
    assert flat.boundaries_ms == [] and flat.continuous is False
    assert tr.boundaries(np.zeros((0, tr.BANDS + 1))).boundaries_ms == []


def test_decode_needs_ffmpeg(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(tr.shutil, "which", lambda name: None)
    with pytest.raises(FileNotFoundError):
        list(tr.decode(tmp_path / "x.mp3"))


def test_module_tracklist_operation(monkeypatch: pytest.MonkeyPatch) -> None:
    spec = {"name": "Tracklists", "capabilities": ["tracklists"]}
    provider = ModuleProvider("community.example.tracklists", "Tracklists", spec)
    assert Capability.TRACKLISTS in provider.capabilities
    calls: list[tuple[str, dict[str, Any]]] = []
    answer: dict[str, Any] = {
        "chapters": [{"start_ms": 0, "title": "A"}, "junk", {"start": "1:00", "title": "B"}]
    }

    def call(operation: str, body: dict[str, Any]) -> dict[str, Any]:
        calls.append((operation, body))
        return answer

    monkeypatch.setattr(provider, "_call", call)
    chapters = provider.get_tracklist(url="https://www.youtube.com/watch?v=x", title="Mix", duration_ms=1000,
                                      artist=None)  # fmt: skip
    assert chapters == [{"start_ms": 0, "title": "A"}, {"start": "1:00", "title": "B"}]
    assert calls == [("get_tracklist", {"url": "https://www.youtube.com/watch?v=x", "title": "Mix",
                                        "duration_ms": 1000, "artist": None})]  # fmt: skip
    provider.get_tracklist(url="javascript:alert(1)", title="Mix", duration_ms=None, artist="DJ")
    assert calls[-1][1]["url"] is None and calls[-1][1]["artist"] == "DJ"  # only https links are passed on
    answer = {}
    with pytest.raises(NotFoundError):
        provider.get_tracklist(url=None, title="Mix", duration_ms=None, artist=None)
    other = ModuleProvider("community.example.search", "Search", {"capabilities": ["track_search"]})
    with pytest.raises(Unsupported):
        other.get_tracklist(url=None, title="Mix", duration_ms=None, artist=None)
