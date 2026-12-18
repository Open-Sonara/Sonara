"""The library's datasets (``library``, ``usage``, ``files``, ``metadata``, ``growth``), worked out by hand on twelve tracks:
Alpha (rock, 1990s), Beta (electronic, 2010s), Gamma (nothing known), Delta (both genres, 2020s, with Alpha, one explicit)."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy.orm import Session

from sonara.core.errors import Forbidden, ValidationFailed
from sonara.models import Track
from sonara.services.insights import query
from sonara.services.insights.library import datasets as library_datasets
from sonara.services.library import snapshots as days
from tests import insights_helpers as h
from tests import insights_library_helpers as lib

pytestmark = pytest.mark.integration


def _ask(
    db: Session, user: Any, dataset: str, metrics: list[str], dimensions: list[str] | None = None, **more: Any
) -> Any:
    return h.ask(db, user, metrics, dimensions or [], dataset=dataset, **more)


def _check(value: str) -> dict[str, Any]:
    return {"field": "check", "op": "eq", "value": value}


def _titles(db: Session, user: Any, dataset: str, filters: Any, **more: Any) -> set[str]:
    request = query.ItemsRequest(dataset=dataset, filters=filters, **more)
    return {item["title"] for item in h.tracks_behind(db, user, request)["items"]}


# --- the library's tracks ---------------------------------------------------------------------------------------------


def test_tracks_by_what_they_are(db: Session) -> None:
    ana, library = h.make_user(db, "ana"), h.small_library(db)
    genres = _ask(db, ana, "library", ["tracks", "duration_ms"], ["genre"])
    rock, electronic = (str(library.genres[g].id) for g in ("rock", "electronic"))
    assert h.rows(genres, "tracks") == {rock: 6, electronic: 6, None: 3}
    assert h.rows(genres, "duration_ms")[None] == 660_000
    assert h.totals(genres) == {
        "tracks": 12,
        "duration_ms": 2_640_000,
    }  # Delta counts for both, but once in the whole
    decades = h.rows(_ask(db, ana, "library", ["tracks"], ["decade"]), "tracks")
    assert {k: v for k, v in decades.items() if v} == {"1990s": 3, "2010s": 3, "2020s": 3, None: 3}
    assert (
        next(iter(decades)) == "before-1950" and decades["1960s"] == 0
    )  # a decade without music is 0, not missing
    artists = _ask(db, ana, "library", ["tracks"], ["artist"])
    assert {row["keys"]["artist"]["label"]: row["values"]["tracks"]["value"] for row in artists["rows"]} == {"Alpha": 6, "Delta": 3, "Beta": 3, "Gamma": 3}  # fmt: skip
    assert h.totals(_ask(db, ana, "library", ["albums", "artists", "size"])) == {
        "albums": 4,
        "artists": 4,
        "size": 12_000,
    }
    per_genre = _ask(db, ana, "library", ["artists", "albums"], ["genre"])
    assert h.rows(per_genre, "artists") == {rock: 2, electronic: 3, None: 1}  # Delta's songs are Alpha's, too
    assert h.rows(per_genre, "albums") == {rock: 2, electronic: 2, None: 1}
    lengths = h.rows(_ask(db, ana, "library", ["tracks"], ["length"]), "tracks")
    assert {k: v for k, v in lengths.items() if v} == {"3_4": 8, "4_5": 4}  # 200, 220 and 240 s


def test_the_first_rows_come_sorted_from_the_database(db: Session) -> None:
    ana = h.make_user(db, "ana")
    for n in range(1, 8):
        for k in range(n):
            h.song(db, f"{n}-{k}", artist=f"Artist {n}")
    page = _ask(db, ana, "library", ["tracks"], ["artist"], limit=3, offset=2)
    assert [row["values"]["tracks"]["value"] for row in page["rows"]] == [5, 4, 3]
    assert page["total_rows"] == 7 and page["rows"][0]["rank"] == 3
    last = _ask(
        db, ana, "library", ["tracks"], ["artist"], limit=3, sort=[{"by": "tracks", "direction": "asc"}]
    )
    assert [row["keys"]["artist"]["label"] for row in last["rows"]] == ["Artist 1", "Artist 2", "Artist 3"]
    by_name = _ask(
        db, ana, "library", ["tracks"], ["artist"], limit=2, sort=[{"by": "artist", "direction": "desc"}]
    )
    assert [row["keys"]["artist"]["label"] for row in by_name["rows"]] == ["Artist 7", "Artist 6"]
    behind = _ask(db, ana, "library", ["tracks"], ["artist"], limit=3, offset=50)
    assert behind["rows"] == [] and behind["total_rows"] == 7


@pytest.mark.parametrize("dataset", ["library", "usage", "files"])
def test_every_row_opens_its_tracks(db: Session, dataset: str) -> None:
    """The filter of each row leads to exactly the tracks (or files) the row counts, for every dimension there is."""
    ana, library = h.make_user(db, "ana", role="admin"), h.small_library(db)
    lib.set_file(
        db,
        library["Alpha 1"],
        lossless=True,
        sample_rate_hz=96_000,
        bit_depth=24,
        channels=2,
        bitrate_kbps=900,
    )
    lib.set_file(db, library["Beta 1"], codec="mp3", container="mp3", bitrate_kbps=320, size_bytes=3_000_000)
    lib.quality(db, library["Alpha 1"], "preferred", tier_kind="preferred")
    lib.deep_analysis(db, library["Alpha 1"], "no_indicators")
    lib.played(db, ana, {"a": (library["Alpha 1"], 12, h.NOW), "b": (library["Beta 1"], 1, None)})
    library["Alpha 1"].lyrics_status = "synced"
    db.commit()
    metric = "files" if dataset == "files" else "tracks"
    ds = next(
        d
        for d in (library_datasets.Library(), library_datasets.Usage(), library_datasets.Files())
        if d.key == dataset
    )
    for dimension in ds.dimensions:
        answer = _ask(db, ana, dataset, [metric], [dimension.key])
        assert any(row["values"][metric]["value"] for row in answer["rows"]), dimension.key
        for row in answer["rows"]:
            request = query.ItemsRequest(dataset=dataset, filters=row["drill"])
            found = h.tracks_behind(db, ana, request)
            assert found["total"] == row["values"][metric]["value"], (dimension.key, row["keys"])


def test_filters_say_the_same_as_their_opposites(db: Session) -> None:
    ana, library = h.make_user(db, "ana"), h.small_library(db)
    rock = str(library.genres["rock"].id)

    def many(filters: Any) -> int:
        found = h.totals(_ask(db, ana, "library", ["tracks"], filters=filters))["tracks"]
        assert isinstance(found, int)
        return found

    genre: dict[str, Any] = {"field": "genre", "op": "eq", "value": rock}
    assert many(genre) == 6 and many({**genre, "op": "ne"}) == 6 and many({"not": genre}) == 6
    assert many({"field": "genre", "op": "empty"}) == 3 and many({"field": "genre", "op": "not_empty"}) == 9
    assert many(_check("genre")) == 3 and many({**_check("genre"), "op": "ne"}) == 9
    assert many({"any": [_check("genre"), {"field": "year", "op": "lt", "value": 2000}]}) == 6
    assert many({"all": [genre, {"field": "year", "op": "gte", "value": 2000}]}) == 3
    assert many({"field": "title", "op": "contains", "value": "lpha"}) == 3
    assert many({"field": "version", "op": "eq", "value": "remix"}) == 1
    assert many({"field": "explicit", "op": "eq", "value": "yes"}) == 1


def test_who_may_ask_what(db: Session) -> None:
    kid = h.make_user(db, "kid", role="restricted", hide_explicit=True)
    h.small_library(db)
    assert h.totals(_ask(db, kid, "library", ["tracks", "size"])) == {"tracks": 11, "size": 11_000}
    for ask in (
        lambda: _ask(db, kid, "library", ["tracks"], ["compliance"]),
        lambda: _ask(db, kid, "library", ["tracks"],
                     filters={"field": "quality_check", "op": "eq", "value": "below_quality"}),
        lambda: _ask(db, kid, "files", ["files"]),
    ):  # fmt: skip
        with pytest.raises(Forbidden):
            ask()
    ana = h.make_user(db, "ana")
    assert h.totals(_ask(db, ana, "files", ["files"])) == {"files": 12}
    with pytest.raises(Forbidden):  # a key has only what its scope gives it
        _ask(db, ana, "files", ["files"], via_key=True)
    assert h.totals(_ask(db, ana, "library", ["tracks"], via_key=True)) == {"tracks": 12}
    with pytest.raises(ValidationFailed, match="Check is one of"):
        _ask(db, ana, "library", ["tracks"], filters=_check("never_played"))  # that is in "usage"


# --- one's own use ------------------------------------------------------------------------------------------------------


def test_usage_is_the_persons_own(db: Session) -> None:
    ana, ben, library = h.make_user(db, "ana"), h.make_user(db, "ben"), h.small_library(db)
    lib.played(db, ana, {"a": (library["Alpha 1"], 12, h.NOW), "b": (library["Beta 1"], 1, h.NOW)})
    lib.played(db, ben, {"g": (library["Gamma 1"], 5, h.NOW)})
    whole = h.totals(
        _ask(db, ana, "usage", ["tracks", "played", "never_played", "played_share", "all_plays"])
    )
    assert whole == {"tracks": 12, "played": 2, "never_played": 10, "played_share": 16.7, "all_plays": 13}
    by_album = _ask(db, ana, "usage", ["played_share", "played"], ["album"], limit=2)
    assert [row["values"]["played_share"]["value"] for row in by_album["rows"]] == [33.3, 33.3]
    times = h.rows(_ask(db, ana, "usage", ["tracks"], ["played_times"]), "tracks")
    assert times == {"0": 10, "1_2": 1, "3_9": 0, "10_24": 1, "25_99": 0, "100_up": 0}
    assert _titles(db, ana, "usage", _check("frequently_played")) == {"Alpha 1"}
    assert _titles(db, ben, "usage", {"field": "play_count", "op": "gte", "value": 1}) == {"Gamma 1"}
    nobody = h.make_user(db, "cleo")
    assert h.totals(_ask(db, nobody, "usage", ["played", "played_share"])) == {
        "played": 0,
        "played_share": 0.0,
    }


def test_a_play_is_in_the_next_answer(db: Session) -> None:
    ana, library = h.make_user(db, "ana"), h.small_library(db)
    asked = {"dataset": "usage", "fresh": False}
    assert h.totals(h.ask(db, ana, ["played"], **asked)) == {"played": 0}  # type: ignore[arg-type]
    lib.played(db, ana, {"a": (library["Alpha 1"], 1, h.NOW)})
    again = h.ask(db, ana, ["played"], **asked)  # type: ignore[arg-type]
    assert h.totals(again) == {"played": 1} and not again["cached"]


# --- files --------------------------------------------------------------------------------------------------------------


def test_files_are_not_tracks(db: Session) -> None:
    ana, library = h.make_user(db, "ana"), h.small_library(db)
    lib.add_file(db, library["Alpha 1"], bitrate_kbps=320, size_bytes=2000)
    lib.set_file(db, library["Beta 1"], bitrate_kbps=1000)
    lib.set_file(db, library["Beta 2"], status="missing")
    h.song(db, "Part of a compilation")
    codecs = _ask(db, ana, "files", ["files", "size", "average_bitrate", "average_size"], ["codec"])
    assert h.rows(codecs, "files") == {"flac": 11, "mp3": 1}
    assert h.rows(codecs, "size") == {"flac": 11_000, "mp3": 2000}
    assert h.rows(codecs, "average_bitrate") == {"flac": 1000, "mp3": 320}
    (bitrate,) = codecs["coverage"]
    assert (bitrate["known"], bitrate["total"], bitrate["of"]) == (2, 12, "files") and codecs[
        "basis"
    ] == "incomplete"
    assert [row["keys"]["codec"]["label"] for row in codecs["rows"]] == ["FLAC", "MP3"]
    mp3 = {"field": "codec", "op": "eq", "value": "mp3"}
    assert _titles(db, ana, "files", mp3) == {"Alpha 1"}


# --- metadata ------------------------------------------------------------------------------------------------------------


def test_metadata_is_what_was_counted(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.services.insights.library import health
    from sonara.services.insights.library.checks import Reader

    lib.everything_on(monkeypatch, lyrics=False)
    ana = h.make_user(db, "ana")
    h.small_library(db)
    found = health.count(Reader(db))
    days.store(db, {"health": {**found, "at": "2026-03-18T01:00:00Z"}})
    db.commit()
    h.song(db, "Added since")
    answer = _ask(db, ana, "metadata", ["found", "settled", "settled_share"], ["check"])
    assert h.rows(answer, "found")["genre"] == 3 and h.rows(answer, "settled_share")["genre"] == 75.0
    assert h.rows(answer, "settled")["duplicate_files"] is None and answer["data_through"] == "2026-03-18"
    parts = _ask(db, ana, "metadata", ["settled_share"], ["part"])
    assert (
        "lyrics" not in h.rows(parts, "settled_share") and h.rows(parts, "settled_share")["artist"] == 100.0
    )
    whole = h.totals(_ask(db, ana, "metadata", ["score", "found"]))
    assert whole == {"score": found["score"], "found": 12}
    assert h.totals(_ask(db, ana, "metadata", ["found"], filters=_check("genre"))) == {"found": 3}
    several = {"field": "check", "op": "in", "value": ["genre", "date"]}
    assert h.totals(_ask(db, ana, "metadata", ["found"], filters=several)) == {"found": None}  # they overlap
    # what is behind it is read now, so it has the track that was added since
    assert _titles(db, ana, "metadata", _check("genre")) == {"Gamma 1", "Gamma 2", "Gamma 3", "Added since"}


# --- growth ----------------------------------------------------------------------------------------------------------------


def _dated(db: Session, tracks: list[Track], *when: datetime) -> None:
    for track, at in zip(tracks, when, strict=True):
        track.added_at = at
    db.commit()


def test_growth(db: Session) -> None:
    ana = h.make_user(db, "ana", tz="America/New_York")
    tracks = [h.song(db, f"Song {n}", file=True) for n in range(5)]
    _dated(db, tracks, datetime(2025, 11, 5, tzinfo=UTC), datetime(2026, 1, 10, tzinfo=UTC),
           datetime(2026, 2, 1, 3, 0, tzinfo=UTC),  # still January in New York
           datetime(2026, 2, 20, tzinfo=UTC), datetime(2026, 3, 1, 12, 0, tzinfo=UTC))  # fmt: skip
    gone = h.song(db, "Removed", available=False)
    gone.added_at = datetime(2026, 1, 11, tzinfo=UTC)
    for day, size in ((date(2026, 2, 10), 100), (date(2026, 2, 25), 300), (date(2026, 3, 10), 500)):
        days.store(db, {"totals": {"tracks": size // 10}, "files": {"bytes": size, "count": 1}}, day=day)
    days.store(db, {"health": {"score": 61.5}}, day=date(2026, 3, 1))
    db.commit()
    period = (date(2026, 1, 1), date(2026, 3, 18))
    answer = _ask(
        db, ana, "growth", ["added", "still_here", "tracks", "size", "score"], ["month"], period=period
    )
    assert h.rows(answer, "added") == {"2026-01": 2, "2026-02": 1, "2026-03": 1}
    assert h.rows(answer, "still_here") == {"2026-01": 3, "2026-02": 4, "2026-03": 5}
    assert h.rows(answer, "size") == {
        "2026-01": None,
        "2026-02": 300,
        "2026-03": 500,
    }  # nobody counted January
    assert h.rows(answer, "tracks") == {"2026-01": None, "2026-02": 30, "2026-03": 50}
    assert h.rows(answer, "score") == {"2026-01": None, "2026-02": None, "2026-03": 61.5}
    assert h.totals(answer) == {"added": 4, "still_here": 5, "tracks": 50, "size": 500, "score": 61.5}
    assert {c["key"]: (c["known"], c["since"]) for c in answer["coverage"]}["size"] == (3, "2026-02-10")
    assert answer["basis"] == "incomplete"
    january = next(row for row in answer["rows"] if row["keys"]["month"]["id"] == "2026-01")
    assert _titles(db, ana, "growth", january["drill"], period=query.Period(**{"from": period[0], "to": period[1]})) == {
        "Song 1", "Song 2",
    }  # fmt: skip
    only = _ask(db, ana, "growth", ["added", "still_here"], filters=january["drill"], period=period)
    assert h.totals(only) == {"added": 2, "still_here": 3}
    lifetime = _ask(db, ana, "growth", ["added"], ["year"], period="lifetime")
    assert h.rows(lifetime, "added") == {"2025": 1, "2026": 4}


def test_growth_of_a_folder_and_for_restricted_people(db: Session) -> None:
    ana = h.make_user(db, "ana")
    kid = h.make_user(db, "kid", role="restricted", hide_explicit=True)
    here, elsewhere = h.song(db, "Here", file=True), h.song(db, "Elsewhere", file=True, remote=True)
    loud = h.song(db, "Loud", file=True, explicit=True)
    _dated(db, [here, elsewhere, loud], *[h.NOW - timedelta(days=3)] * 3)
    root = str(lib.file_of(db, here).library_root_id)
    days.store(db, {"totals": {"tracks": 3}}, day=h.NOW.date())
    days.store(db, {"totals": {"tracks": 2}}, root_id=lib.file_of(db, here).library_root_id, day=h.NOW.date())
    db.commit()
    metrics = ["added", "still_here", "tracks"]
    assert h.totals(_ask(db, ana, "growth", metrics)) == {"added": 3, "still_here": 3, "tracks": 3}
    folder = {"field": "folder", "op": "eq", "value": root}
    assert h.totals(_ask(db, ana, "growth", metrics, filters=folder)) == {
        "added": 2,
        "still_here": 2,
        "tracks": 2,
    }
    # the number that was counted is the whole library's: somebody who sees a part of it gets none
    assert h.totals(_ask(db, kid, "growth", metrics)) == {"added": 2, "still_here": 2, "tracks": None}
    with pytest.raises(ValidationFailed, match="one library folder"):
        _ask(db, ana, "growth", metrics, filters={"not": folder})
