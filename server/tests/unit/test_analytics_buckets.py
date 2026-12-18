"""Steps of tempo, energy, danceability and loudness for charts (``services/analytics/buckets.py``)."""

from __future__ import annotations

import pytest

from sonara.services.analytics.buckets import HISTOGRAMS, bucket_of, buckets_between


@pytest.mark.parametrize(
    ("feature", "value", "key", "label"),
    [
        ("bpm", 119.9, "110", "110 to 120 BPM"), ("bpm", 120, "120", "120 to 130 BPM"),
        ("bpm", 999, "290", "290 to 300 BPM"), ("energy", 0.3, "0.3", "0.3 to 0.4"),
        ("energy", 0.7, "0.7", "0.7 to 0.8"), ("energy", 1.0, "0.9", "0.9 to 1.0"),
        ("danceability", 0.0, "0.0", "0.0 to 0.1"), ("loudness", -9.5, "-10", "-10 to -8 LUFS"),
        ("loudness", -14, "-14", "-14 to -12 LUFS"), ("loudness", 1.5, "-2", "-2 to 0 LUFS"),
        ("loudness_range", 7.9, "6", "6 to 8 LU"),
    ],
)  # fmt: skip
def test_steps(feature: str, value: float, key: str, label: str) -> None:
    bucket = bucket_of(feature, value)
    assert bucket is not None
    assert (bucket.key, bucket.label) == (key, label)
    assert bucket.high - bucket.low == pytest.approx(HISTOGRAMS[feature].step)


def test_unknown_is_no_step_and_gaps_are_shown() -> None:
    assert (
        bucket_of("bpm", None) is None
        and bucket_of("bpm", 0) is None
        and bucket_of("energy", float("nan")) is None
    )
    assert bucket_of("energy", 0) is not None  # quiet music has no energy, which is known
    assert [b.key for b in buckets_between("bpm", ["120", "90"])] == ["90", "100", "110", "120"]
    assert [b.key for b in buckets_between("energy", ["0.2", "0.5"])] == ["0.2", "0.3", "0.4", "0.5"]
    assert buckets_between("loudness", []) == []
