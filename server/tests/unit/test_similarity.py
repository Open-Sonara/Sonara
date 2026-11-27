"""Track similarity used by radio and mixes."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime

from sonara.services.discovery.library_index import TrackInfo, similarity, sound_similarity

HOUSE, ELECTRONIC, JAZZ = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
ARTIST = uuid.uuid4()


def track(**overrides: object) -> TrackInfo:
    base: dict[str, object] = {
        "id": uuid.uuid4(), "artists": (uuid.uuid4(),), "album_id": None, "genres": frozenset({HOUSE, ELECTRONIC}),
        "moods": frozenset(), "year": 2015, "duration_ms": 200000, "added_at": datetime.now(UTC),
        "bpm": 124.0, "energy": 0.8, "danceability": 0.8, "camelot": "8A",
    }  # fmt: skip
    base.update(overrides)
    return TrackInfo(**base)  # type: ignore[arg-type]


def test_same_style_scores_higher_than_different_style() -> None:
    seed = track()
    alike = track(bpm=126.0, year=2017)
    other = track(genres=frozenset({JAZZ}), bpm=80.0, energy=0.2, danceability=0.2, camelot="3B", year=1962)
    assert similarity(seed, alike) > 0.7 > similarity(seed, other)


def test_half_and_double_time_count_as_close() -> None:
    assert sound_similarity(track(bpm=70.0, energy=None, danceability=None, camelot=None),
                            track(bpm=140.0, energy=None, danceability=None, camelot=None)) == 1.0  # fmt: skip


def test_camelot_neighbours_and_missing_features() -> None:
    a = track(bpm=None, energy=None, danceability=None, camelot="8A")
    assert sound_similarity(a, track(bpm=None, energy=None, danceability=None, camelot="9A")) == 0.8
    assert sound_similarity(a, track(bpm=None, energy=None, danceability=None, camelot="8B")) == 0.8
    assert sound_similarity(a, track(bpm=None, energy=None, danceability=None, camelot="2B")) == 0.3
    assert sound_similarity(track(bpm=None, energy=None, danceability=None, camelot=None), a) is None


def test_shared_artist_counts() -> None:
    a, b = track(artists=(ARTIST,)), track(artists=(ARTIST,))
    c = track()
    assert similarity(a, b) > similarity(a, c)
