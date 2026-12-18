"""The library's numbers, worked out by hand: what it holds, how complete it is, its audio quality
(``services/insights/library`` ``statistics``, ``health``, ``quality``)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import RecordingRelationship
from sonara.services.insights import scope
from sonara.services.insights.library import health, quality, statistics
from sonara.services.insights.library.checks import Reader
from tests import insights_helpers as h
from tests import insights_library_helpers as lib

pytestmark = pytest.mark.integration
MB = 1024 * 1024


def _by(found: dict[str, Any], key: str) -> dict[str | None, int]:
    return {row["id"]: row["count"] for row in found["by"][key]}


def _part(found: dict[str, Any], key: str) -> tuple[int, int]:
    (part,) = (p for p in found["parts"] if p["key"] == key)
    return part["settled"], part["of"]


# --- what there is ----------------------------------------------------------------------------------------------------


def test_what_the_library_holds(db: Session) -> None:
    library = h.small_library(db)
    for name, days in (("Alpha 1", 3), ("Alpha 2", 20), ("Alpha 3", 100)):
        library[name].added_at = utcnow() - timedelta(days=days)
    for name in ("Beta 1", "Beta 2", "Beta 3", *(f"{a} {n}" for a in ("Gamma", "Delta") for n in (1, 2, 3))):
        library[name].added_at = datetime(2020, 1, 1, tzinfo=UTC)
    lib.add_file(db, library["Alpha 1"], size_bytes=500)  # a second file isn't a second track
    gone = h.song(db, "Gone", file=True, available=False)
    lib.set_file(db, gone, status="missing")
    h.song(db, "Part of a compilation", artist="Alpha", album=library["Alpha 1"].album)
    lib.duplicates(db, 1, (library["Alpha 1"], library["Alpha 2"], library["Alpha 3"]))
    lib.duplicates(db, 2, (library["Alpha 3"], library["Beta 1"]))  # overlapping groups are one recording
    lib.duplicates(db, 3, (library["Gamma 1"], library["Gamma 2"]))
    lib.duplicates(db, 4, (library["Delta 1"], library["Delta 2"]))
    song = h.work(db, "A song", library["Alpha 1"], library["Beta 1"])  # a cover: two recordings, one song
    h.work(db, "Another", library["Delta 1"])
    db.add(RecordingRelationship(track_id=library["Gamma 1"].id, kind="recording_of", composition_id=song.id))
    db.commit()

    found = statistics.count(Reader(db))
    assert (found["tracks"], found["albums"], found["artists"]) == (13, 4, 4)
    assert found["duration_ms"] == 4 * (200_000 + 220_000 + 240_000) + 200_000
    assert found["files"] == {"count": 13, "bytes": 12_500, "missing": 1, "unreadable": 0}
    assert found["added"] == {"7": 2, "30": 3, "365": 4}  # the part of a compilation was added now
    assert found["copies"] == 3 and found["different"] == 10
    assert found["works"] == {"count": 2, "tracks": 3, "without": 10}
    assert found["genres"] == 2
    assert found["duplicate_groups"] == {"files": 2, "possible": 1}
    assert found["album_completeness"] == {"complete": 0, "incomplete": 0, "unknown": 0, "pending": 0}

    kid = h.make_user(db, "kid", role="restricted", hide_explicit=True)
    with scope.as_person(db, kid):
        seen = statistics.count(Reader(db, kid))
    assert seen["tracks"] == 12 and seen["files"]["count"] == 12 and seen["files"]["bytes"] == 11_500
    assert seen["duplicate_groups"] is None and seen["album_completeness"] is None


def test_an_empty_library_has_no_score(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    lib.everything_on(monkeypatch)
    assert statistics.count(Reader(db))["tracks"] == 0
    found = health.count(Reader(db))
    assert (
        found["score"] is None
        and found["tracks"] == found["complete"] == 0
        and not any(found["checks"].values())
    )
    empty = quality.count(Reader(db))
    assert empty["files"]["count"] == 0 and empty["files"]["by"]["codec"] == []


# --- how complete it is ----------------------------------------------------------------------------------------------


def test_the_score_by_hand(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    lib.everything_on(monkeypatch)
    h.small_library(db)
    found = health.count(Reader(db))
    # 12 tracks with an artist, an album and a file; nine have a year, a genre and an analysis
    assert {p["key"]: _part(found, p["key"]) for p in found["parts"]} == {
        "artist": (12, 12), "album": (12, 12), "artwork": (0, 12), "date": (9, 12), "genre": (9, 12),
        "identifier": (0, 12), "lyrics": (0, 12), "fingerprint": (0, 12), "analysis": (9, 12),
    }  # fmt: skip
    # (10 x 12 + 10 x 12 + 10 x 9 + 15 x 9 + 10 x 9) / (100 x 12) = 555 / 1200
    assert found["score"] == pytest.approx(46.25, abs=0.06)
    assert found["complete"] == 0 and found["checks"]["genre"] == 3 and found["checks"]["artwork"] == 12

    lib.everything_on(monkeypatch, lyrics=False, fingerprints=False)
    without = health.count(Reader(db))
    assert without["score"] == pytest.approx(555 / (80 * 12) * 100, abs=0.06)
    assert {p["key"] for p in without["parts"] if not p["counted"]} == {"lyrics", "fingerprint"}
    assert set(health.left_out(db)) == {"lyrics", "fingerprint"}
    assert without["checks"]["lyrics"] == 12  # still counted and listed, just not in the score


def test_tracks_that_have_everything(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    lib.everything_on(monkeypatch, fingerprints=False, musicbrainz=False)
    album = h.make_album(db, "Record", "Band")
    tracks = [h.song(db, n, artist="Band", album=album, genres=["Test rock"], year=2000, bpm=100.0)
              for n in ("Whole", "Whole too", "Without words", "Not quite")]  # fmt: skip
    for track, status in zip(tracks, ("synced", "available", "none", "none"), strict=True):
        track.lyrics_status = status
    lib.lock(
        db, "track", tracks[2].id, "lyrics"
    )  # a lock on lyrics is in their own row, this one says nothing
    lib.lock(db, "album", tracks[0].album_id, "artwork")
    part = h.song(db, "Part of a mix", artist="Band", album=tracks[0].album, genres=["Test rock"], year=2000)
    part.lyrics_status = "available"  # no file of its own: nothing to analyze
    db.commit()
    found = health.count(Reader(db))
    assert found["tracks"] == 5 and found["complete"] == 3
    assert _part(found, "analysis") == (4, 4) and _part(found, "lyrics") == (3, 5)
    # left out: identifier (15) and fingerprint (10). 50 + 15 + 10 x 3/5 of 65 + 10 per track, analysis of 4
    assert found["score"] == round(
        100 * (10 * 5 * 4 + 15 * 5 + 10 * 3 + 10 * 4) / (10 * 5 * 4 + 15 * 5 + 10 * 5 + 10 * 4), 1
    )


def test_progress_is_told(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    lib.everything_on(monkeypatch)
    seen: list[float] = []
    health.count(Reader(db), progress=seen.append)
    assert seen == sorted(seen) and seen[0] == 0 and seen[-1] < 100


# --- audio quality ----------------------------------------------------------------------------------------------------


def test_files_and_recordings_apart(db: Session) -> None:
    flac, mp3, strange = (h.song(db, n, file=True) for n in ("Flac", "MP3", "Strange"))
    h.song(db, "Part of a compilation")
    gone = h.song(db, "Gone", file=True, available=False)
    lib.set_file(db, gone, status="missing")
    lib.set_file(db, flac, lossless=True, bitrate_kbps=1000, sample_rate_hz=96_000, bit_depth=24, channels=2,
                 size_bytes=100 * MB, duration_ms=200_000)  # fmt: skip
    lib.set_file(db, mp3, codec="mp3", container="mp3", lossless=False, bitrate_kbps=320, sample_rate_hz=44_100,
                 channels=2, size_bytes=2 * MB - 1, duration_ms=100_000)  # fmt: skip
    lib.set_file(db, strange, codec="opus", container="ogg", lossless=False, size_bytes=3 * MB, channels=1)
    lib.add_file(
        db, flac, lossless=False, bitrate_kbps=319, sample_rate_hz=44_100, channels=2, size_bytes=5 * MB
    )
    found = quality.count(Reader(db))

    recordings, files = found["recordings"], found["files"]
    assert (
        recordings["count"] == 3 and files["count"] == 4
    )  # the missing file and the part without one don't count
    assert files["bytes"] == 100 * MB + 2 * MB - 1 + 3 * MB + 5 * MB
    assert _by(recordings, "codec") == {"flac": 1, "mp3": 1, "opus": 1}
    assert _by(files, "codec") == {"mp3": 2, "flac": 1, "opus": 1} and files["by"]["codec"][0]["id"] == "mp3"
    assert _by(files, "lossless") == {"no": 3, "yes": 1}
    assert list(_by(files, "bitrate").items()) == [
        ("256_319", 1),
        ("320_499", 1),
        ("1000_1999", 1),
        (None, 1),
    ]
    assert _by(files, "sample_rate") == {"44100": 2, "96000": 1, None: 1}
    assert _by(files, "bit_depth") == {"24": 1, None: 3}  # an MP3 has none, and it isn't 0
    assert _by(files, "channels") == {"2": 3, "1": 1}
    assert list(_by(files, "size").items()) == [("under_2", 1), ("2_5", 1), ("5_10", 1), ("100_250", 1)]


def test_what_is_known_about_quality(db: Session) -> None:
    t = {n: h.song(db, n, file=True) for n in ("Real", "Fake", "Not analyzed", "Failed", "Lossy")}
    for n, track in t.items():
        lib.set_file(db, track, lossless=n != "Lossy")
    lib.deep_analysis(db, t["Real"], "no_indicators")
    lib.deep_analysis(db, t["Fake"], "possible_lossy_origin")
    lib.deep_analysis(db, t["Failed"], None, status="failed")
    lib.deep_analysis(db, t["Lossy"], None)
    lib.quality(db, t["Real"], "preferred", tier_kind="preferred", tier_key="lossless")
    lib.quality(db, t["Fake"], "below_minimum", tier_kind="rejected", tier_key="low", upgrade_available=True)
    lib.quality(db, t["Lossy"], "no_profile")
    found = quality.count(Reader(db))
    assert found["authenticity"]["lossless"] == {
        "no_indicators": 1, "possible_lossy_origin": 1, "likely_lossy_origin": 0, "confirmed_by_source": 0,
        "not_assessable": 0, "not_analyzed": 2,
    }  # fmt: skip
    assert found["authenticity"]["lossy"]["not_assessable"] == 1
    assert found["analysis"] == {"analyzed": 3, "not_analyzed": 2, "failed": 1, "scanning": False}
    assert found["compliance"] == {
        "preferred": 1, "acceptable": 0, "temporary": 0, "below_minimum": 1, "not_assessable": 0, "unavailable": 0,
        "no_profile": 1, "unassessed": 2,
    }  # fmt: skip
    assert (
        found["tiers"]["preferred"] == found["tiers"]["rejected"] == 1 and sum(found["tiers"].values()) == 2
    )
    assert found["with_profile"] == 2 and found["upgrades"] == 1
    assert found["checks"] == {
        "below_quality": 1, "temporary_quality": 0, "upgrade_available": 1, "suspected_conversion": 1,
        "quality_not_analyzed": 2, "no_quality_profile": 1, "quality_not_assessed": 2,
    }  # fmt: skip


def test_names_of_formats() -> None:
    from sonara.services.insights.library import formats

    assert [formats.name(*pair) for pair in (
        ("codec", "flac"), ("codec", "pcm_s16le"), ("codec", "vorbis"), ("sample_rate", "44100"),
        ("sample_rate", "192000"), ("bit_depth", "24"), ("channels", "6"), ("channels", "3"), ("bitrate", "320_499"),
        ("size", "250_up"), ("lossless", "yes"), ("codec", None), ("sample_rate", "other"),
    )] == ["FLAC", "PCM", "Vorbis", "44.1 kHz", "192 kHz", "24-bit", "5.1", "3 channels", "320 to 499 kbps",
           "250 MB and more", "Lossless format", "Not known", "Other"]  # fmt: skip
