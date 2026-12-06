"""The export-file history adapters (builder MH): Spotify data export, Apple Music data export, Google Takeout.

Recorded fixtures in ``tests/fixtures/migrate/{spotify,apple,takeout}`` (small text files in the documented and
community-documented layouts) are zipped at test time; nothing touches the database or the network.
"""

from __future__ import annotations

import dataclasses
import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from sonara.services.migrate import records as rec
from sonara.services.migrate.adapters import registry
from sonara.services.migrate.adapters.base import AdapterContext, Page
from sonara.services.migrate.adapters.history_common import SkippedItem
from sonara.services.settings import MigrationSettings

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "migrate"
PERSONAL = (
    "203.0.113.7",
    "private-user-name-123",
    "SecretAgent/1.0",
    "198.51.100.4",
    "Stockholm",
    "ABCDEF-123",
)


def _zip(tmp_path: Path, name: str, members: dict[str, bytes]) -> Path:
    path = tmp_path / name
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
        for member, data in members.items():
            archive.writestr(member, data)
    return path


def _fixture(kind: str, name: str) -> bytes:
    return (FIXTURES / kind / name).read_bytes()


def _ctx(uploads: list[Path], kinds: list[str] | None = None) -> AdapterContext:
    source = SimpleNamespace(upload_ids=[], settings={}, detected_version=None, capabilities=None)
    return AdapterContext(db=None, source=source, settings=MigrationSettings(), uploads=uploads,  # type: ignore[arg-type]
                          upload_kinds=kinds if kinds is not None else ["zip"] * len(uploads))  # fmt: skip


def _items(adapter: Any, ctx: AdapterContext, category: str) -> list[Any]:
    found: list[Any] = []
    for page in adapter.iter_records(ctx, category, None):
        found.extend(page.records)
    return found


def _strings(value: Any) -> list[str]:
    """Every text value inside a record (dataclasses, dicts and lists walked)."""
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return _strings(dataclasses.asdict(value))
    if isinstance(value, dict):
        return [s for k, v in value.items() for s in (*_strings(k), *_strings(v))]
    if isinstance(value, (list, tuple)):
        return [s for v in value for s in _strings(v)]
    return [value] if isinstance(value, str) else []


def _no_personal_data(records: list[Any]) -> None:
    for record in records:
        texts = " ".join(_strings(record))
        for secret in PERSONAL:
            assert secret not in texts, (secret, record)
        assert "SE" not in _strings(record)  # the country isn't kept either


# --- Spotify ----------------------------------------------------------------------------------------------------


@pytest.fixture
def spotify() -> Any:
    return registry.get("spotify_export")


def _spotify_zip(tmp_path: Path, *names: str, prefix: str = "my_spotify_data/") -> Path:
    return _zip(tmp_path, "spotify.zip", {f"{prefix}{n}": _fixture("spotify", n) for n in names})


def test_spotify_extended_history_starts_are_the_end_minus_ms_played(spotify: Any, tmp_path: Path) -> None:
    ctx = _ctx([_spotify_zip(tmp_path, "Streaming_History_Audio_2021_0.json")])
    items = _items(spotify, ctx, "history")
    listens = [i for i in items if isinstance(i, rec.ListenRecord)]
    skipped = {i.reason for i in items if isinstance(i, SkippedItem)}
    assert [listen.track.title for listen in listens] == ["Dancing Queen", "Waterloo"]
    first, second = listens
    assert first.started_at == datetime(2021, 3, 1, 12, 0, 0, tzinfo=UTC)  # 12:03:30 - 210 s
    assert first.played_ms == 210000 and first.time_precision == "second"
    assert first.counted is None and first.skipped is None
    assert first.track.provider_ids == {"spotify": "0GjEhVFGZW8afUYGChu3Rr"}
    assert first.track.source_id == "spotify:track:0GjEhVFGZW8afUYGChu3Rr"
    assert first.track.artists == ["ABBA"] and first.track.album == "Arrival"
    assert first.device_label == "Android OS 11 API 30 (Google, Pixel 5)"
    assert second.started_at == datetime(2021, 3, 1, 12, 4, 0, tzinfo=UTC) - timedelta(milliseconds=4512)
    assert second.skipped is True and second.played_ms == 4512
    assert skipped == {"episode", "audiobook", "no_metadata"}
    _no_personal_data(listens)
    # the same play read again gets the same source event id
    again = [i for i in _items(spotify, ctx, "history") if isinstance(i, rec.ListenRecord)]
    assert [a.source_event_id for a in again] == [listen.source_event_id for listen in listens]


def test_spotify_account_data_is_minute_precision_and_superseded_by_extended(
    spotify: Any, tmp_path: Path
) -> None:
    alone = _ctx([_spotify_zip(tmp_path, "StreamingHistory_music_0.json", "StreamingHistory_podcast_0.json")])
    items = _items(spotify, alone, "history")
    listens = [i for i in items if isinstance(i, rec.ListenRecord)]
    assert [(listen.track.title, listen.time_precision) for listen in listens] == [
        ("Dancing Queen", "minute"), ("Waterloo", "minute")]  # fmt: skip
    assert listens[0].started_at == datetime(2021, 2, 27, 21, 15, tzinfo=UTC) - timedelta(milliseconds=185000)
    assert listens[0].track.provider_ids == {} and listens[0].track.source_id.startswith("name:")
    assert listens[1].played_ms == 0
    reasons = sorted(i.reason for i in items if isinstance(i, SkippedItem))
    assert reasons == ["episode", "no_metadata"]
    report = spotify.capabilities(alone)
    assert report.categories["history"].level == "partial"
    assert "extended streaming history" in report.categories["history"].reason

    both = _ctx([_zip(tmp_path, "both.zip", {
        "Spotify Account Data/StreamingHistory_music_0.json": _fixture("spotify", "StreamingHistory_music_0.json"),
        "Spotify Extended Streaming History/Streaming_History_Audio_2021_0.json":
            _fixture("spotify", "Streaming_History_Audio_2021_0.json")})])  # fmt: skip
    items = _items(spotify, both, "history")
    assert sum(1 for i in items if isinstance(i, SkippedItem) and i.reason == "superseded") == 3
    assert [i.track.title for i in items if isinstance(i, rec.ListenRecord)] == ["Dancing Queen", "Waterloo"]
    assert all(i.time_precision == "second" for i in items if isinstance(i, rec.ListenRecord))
    assert spotify.detect_version(both) == "Account data and extended streaming history"


def test_spotify_video_history_is_skipped(spotify: Any, tmp_path: Path) -> None:
    ctx = _ctx([_spotify_zip(tmp_path, "Streaming_History_Video_2021.json")])
    items = _items(spotify, ctx, "history")
    assert sorted(i.reason for i in items) == ["episode", "video"]


def test_spotify_estimate_counts_and_says_what_is_skipped(spotify: Any, tmp_path: Path) -> None:
    ctx = _ctx(
        [_spotify_zip(tmp_path, "Streaming_History_Audio_2021_0.json", "StreamingHistory_music_0.json")]
    )
    estimate = spotify.estimate(ctx, "history", {})
    assert estimate.records == 2
    assert estimate.details["skipped"] == {"audiobook": 1, "episode": 1, "no_metadata": 1, "superseded": 3}
    assert any("Podcast episodes" in w for w in estimate.warnings)
    assert len(estimate.details["files"]) == 2


def test_spotify_pages_resume_from_a_cursor_with_the_same_records(spotify: Any, tmp_path: Path) -> None:
    base = datetime(2015, 1, 1, tzinfo=UTC)
    entries = [{"ts": (base + timedelta(minutes=5 * n)).strftime("%Y-%m-%dT%H:%M:%SZ"), "ms_played": 60000 + n,
                "master_metadata_track_name": f"Song {n}", "master_metadata_album_artist_name": "Band",
                "master_metadata_album_album_name": "Album", "spotify_track_uri": None,
                "ip_addr_decrypted": "203.0.113.7"} for n in range(2500)]  # fmt: skip
    archive = _zip(tmp_path, "big.zip", {
        "Streaming_History_Audio_2015_0.json": json.dumps(entries[:1200]).encode(),
        "Streaming_History_Audio_2015_1.json": json.dumps(entries[1200:]).encode()})  # fmt: skip
    ctx = _ctx([archive])
    pages: list[Page] = list(spotify.iter_records(ctx, "history", None))
    assert [len(p.records) for p in pages] == [1000, 1000, 500]
    assert pages[-1].cursor is None
    resumed = next(iter(spotify.iter_records(ctx, "history", pages[0].cursor)))
    assert [r.source_event_id for r in resumed.records] == [r.source_event_id for r in pages[1].records]
    assert resumed.cursor == pages[1].cursor
    assert len({r.source_event_id for p in pages for r in p.records}) == 2500


def test_spotify_playlists_and_library(spotify: Any, tmp_path: Path) -> None:
    ctx = _ctx([_spotify_zip(tmp_path, "Playlist1.json", "YourLibrary.json")])
    playlists = _items(spotify, ctx, "playlists")
    assert [(p.name, p.source_id) for p in playlists] == [("Road trip", "playlist:road trip"),
                                                          ("Road trip", "playlist:road trip#2")]  # fmt: skip
    first = playlists[0]
    assert [i.track.title for i in first.items] == [
        "Dancing Queen",
        "First Song",
        "Dancing Queen",
    ]  # duplicates kept
    assert [i.position for i in first.items] == [0, 1, 2]
    local = first.items[1].track
    assert local.artists == ["Local Band"] and local.album == "Demo Tape" and local.duration_ms == 215000
    assert first.items[0].track.provider_ids == {"spotify": "0GjEhVFGZW8afUYGChu3Rr"}
    assert first.description == "Songs for the car"
    estimate = spotify.estimate(ctx, "playlists", {})
    assert estimate.records == 2 and any("podcast episodes" in w for w in estimate.warnings)

    favorites = _items(spotify, ctx, "favorites")
    assert [(f.kind, f.track.title if f.track else f.name) for f in favorites] == [
        ("track", "Dancing Queen"), ("track", "EARFQUAKE"), ("album", "Arrival")]  # fmt: skip
    assert favorites[1].track is not None and favorites[1].track.artists == ["Tyler, The Creator"]
    assert favorites[2].source_id == "spotify:album:1M4anG49aEs4YimBdj96Oy" and favorites[2].artist == "ABBA"
    follows = _items(spotify, ctx, "follows")
    assert [(f.name, f.provider_ids) for f in follows] == [("ABBA", {"spotify": "0LcJLqbBmaGUft1e9Mm8HV"}),
                                                           ("Local Hero", {})]  # fmt: skip
    assert not any(isinstance(i, SkippedItem) for i in playlists + favorites + follows)


def test_spotify_capabilities_follow_the_uploaded_files(spotify: Any, tmp_path: Path) -> None:
    ctx = _ctx([_spotify_zip(tmp_path, "Streaming_History_Audio_2021_0.json")])
    report = spotify.capabilities(ctx)
    assert report.categories["history"].level == "partial"
    assert report.categories["playlists"].level == "unsupported"
    assert report.categories["favorites"].level == "unsupported"
    assert spotify.test(ctx).ok is True
    empty = _ctx([_zip(tmp_path, "other.zip", {"readme.txt": b"hello"})])
    assert spotify.test(empty).ok is False
    assert spotify.test(_ctx([])).ok is False


def test_spotify_bare_json_upload_is_read_by_its_file_name(spotify: Any, tmp_path: Path) -> None:
    path = tmp_path / "Streaming_History_Audio_2021_0.json"
    path.write_bytes(_fixture("spotify", "Streaming_History_Audio_2021_0.json"))
    items = _items(spotify, _ctx([path], ["json"]), "history")
    assert sum(1 for i in items if isinstance(i, rec.ListenRecord)) == 2


def test_spotify_malformed_member_is_an_item_failure(spotify: Any, tmp_path: Path) -> None:
    archive = _zip(tmp_path, "broken.zip", {
        "Streaming_History_Audio_2021_0.json": _fixture("spotify", "Streaming_History_Audio_2021_0.json"),
        "Streaming_History_Audio_2021_1.json": b'[{"ts": "2021-01-01T00:00:00Z", "ms_played": 1'})  # fmt: skip
    items = _items(spotify, _ctx([archive]), "history")
    failures = [i for i in items if isinstance(i, BaseException)]
    assert len(failures) == 1 and "isn't valid JSON" in str(failures[0])
    assert sum(1 for i in items if isinstance(i, rec.ListenRecord)) == 2


# --- Apple Music ------------------------------------------------------------------------------------------------


@pytest.fixture
def apple() -> Any:
    return registry.get("apple_export")


def _apple_zip(tmp_path: Path, *names: str) -> Path:
    folder = "Apple_Media_Services/Apple Music Activity/"
    return _zip(tmp_path, "apple.zip", {folder + n: _fixture("apple", n) for n in names})


def test_apple_play_activity_rows_become_listens(apple: Any, tmp_path: Path) -> None:
    ctx = _ctx([_apple_zip(tmp_path, "Apple Music Play Activity.csv")])
    items = _items(apple, ctx, "history")
    listens = [i for i in items if isinstance(i, rec.ListenRecord)]
    assert [listen.track.title for listen in listens] == ["One More Time", "Aerodynamic", "Digital Love"]
    natural, skipped, from_end = listens
    assert natural.started_at == datetime(2020, 1, 15, 18, 20, tzinfo=UTC)
    assert natural.played_ms == 320357 and natural.duration_ms == 320357 and natural.skipped is None
    assert natural.track.artists == ["Daft Punk"] and natural.track.album == "Discovery"
    assert skipped.skipped is True and skipped.played_ms == 11100
    assert from_end.started_at == datetime(2020, 1, 15, 19, 9, tzinfo=UTC)  # end minus the play duration
    assert [i.reason for i in items if isinstance(i, SkippedItem)] == ["no_metadata"]
    _no_personal_data(listens)


def test_apple_preview_lists_recognized_and_unrecognized_columns(apple: Any, tmp_path: Path) -> None:
    ctx = _ctx([_apple_zip(tmp_path, "Apple Music Play Activity.csv")])
    estimate = apple.estimate(ctx, "history", {})
    assert estimate.records == 3
    (columns,) = estimate.details["columns"]
    assert columns["name"] == "Apple Music Play Activity.csv"
    assert {"Song Name", "Artist Name", "Event Start Timestamp", "Play Duration Milliseconds",
            "End Reason Type"} <= set(columns["recognized"])  # fmt: skip
    assert {"Client IP Address", "City", "Device Identifier", "Some Future Column", "Genre"} <= set(
        columns["unrecognized"])  # fmt: skip
    assert "Apple doesn't document this format" in estimate.warnings[0]


def test_apple_daily_tracks_become_aggregates_never_events(apple: Any, tmp_path: Path) -> None:
    ctx = _ctx([_apple_zip(tmp_path, "Apple Music - Play History Daily Tracks.csv")])
    items = _items(apple, ctx, "play_counts")
    aggregates = [i for i in items if isinstance(i, rec.AggregateRecord)]
    assert not any(isinstance(i, rec.ListenRecord) for i in items)
    by_title = {a.track.title: a for a in aggregates}
    assert set(by_title) == {"One More Time", "Aerodynamic"}  # Digital Love has neither plays nor skips
    one = by_title["One More Time"]
    assert (one.play_count, one.skip_count, one.listened_ms) == (6, 1, 640714 + 961071 + 320357)
    assert one.first_played_at == datetime(1999, 12, 31, tzinfo=UTC)
    assert one.last_played_at == datetime(2020, 1, 16, tzinfo=UTC)
    assert one.as_of == datetime(2020, 1, 17, tzinfo=UTC)
    assert one.track.artists == ["Daft Punk"] and one.source_key == one.track.source_id
    assert (by_title["Aerodynamic"].play_count, by_title["Aerodynamic"].skip_count) == (0, 1)
    assert [i.reason for i in items if isinstance(i, SkippedItem)] == ["no_metadata"]
    estimate = apple.estimate(ctx, "play_counts", {})
    assert estimate.records == 2 and estimate.details["plays"] == 6
    # resuming at a cursor gives the rest in the same order
    pages = list(apple.iter_records(ctx, "play_counts", {"n": 1}))
    assert [type(r).__name__ for p in pages for r in p.records] == ["AggregateRecord", "AggregateRecord"]


def test_apple_overlapping_daily_files_dont_count_a_day_twice(apple: Any, tmp_path: Path) -> None:
    daily = _fixture("apple", "Apple Music - Play History Daily Tracks.csv")
    first = _zip(tmp_path, "one.zip", {"Apple Music - Play History Daily Tracks.csv": daily})
    second_dir = tmp_path / "second"
    second_dir.mkdir()
    second = _zip(second_dir, "two.zip", {"Apple Music - Play History Daily Tracks.csv": daily})
    items = _items(apple, _ctx([first, second]), "play_counts")
    one = next(i for i in items if isinstance(i, rec.AggregateRecord) and i.track.title == "One More Time")
    assert one.play_count == 6


def test_apple_nested_archive_and_loved_tracks(apple: Any, tmp_path: Path) -> None:
    inner = _zip(tmp_path, "inner.zip", {
        "Apple_Media_Services/Apple Music Activity/Apple Music Library Tracks.json":
            _fixture("apple", "Apple Music Library Tracks.json"),
        "Apple_Media_Services/Apple Music Activity/Apple Music Play Activity.csv":
            _fixture("apple", "Apple Music Play Activity.csv")})  # fmt: skip
    outer = _zip(tmp_path, "outer.zip", {"Apple Media Services information/Apple_Media_Services.zip":
                                         inner.read_bytes()})  # fmt: skip
    ctx = _ctx([outer])
    favorites = _items(apple, ctx, "favorites")
    assert [(f.track.title, f.created_at) for f in favorites] == [
        ("One More Time", datetime(2019, 5, 1, 10, tzinfo=UTC)),
        ("Around the World", datetime(2018, 2, 1, 10, tzinfo=UTC))]  # fmt: skip
    assert sum(1 for i in _items(apple, ctx, "history") if isinstance(i, rec.ListenRecord)) == 3
    assert apple.test(ctx).ok is True
    report = apple.capabilities(ctx)
    assert report.categories["history"].level == "partial"
    assert report.categories["play_counts"].level == "unsupported"
    # nothing is left behind in the temporary folder
    from sonara.services.migrate import cleanup

    assert not any(cleanup.temp_dir().glob("export-*"))


def test_apple_bare_csv_upload(apple: Any, tmp_path: Path) -> None:
    path = tmp_path / "Apple Music Play Activity.csv"
    path.write_bytes(_fixture("apple", "Apple Music Play Activity.csv"))
    items = _items(apple, _ctx([path], ["csv"]), "history")
    assert sum(1 for i in items if isinstance(i, rec.ListenRecord)) == 3


# --- Google Takeout ---------------------------------------------------------------------------------------------


@pytest.fixture
def takeout() -> Any:
    return registry.get("takeout_youtube")


def _takeout_zip(tmp_path: Path) -> Path:
    root = "Takeout/YouTube and YouTube Music/"
    return _zip(tmp_path, "takeout.zip", {
        root + "history/watch-history.json": _fixture("takeout", "watch-history.json"),
        root + "playlists/Road trip.csv": _fixture("takeout", "Road trip.csv"),
        root + "playlists/Focus-videos.csv": _fixture("takeout", "Focus-videos.csv"),
        root + "playlists/playlists.csv": _fixture("takeout", "playlists.csv"),
        root + "music (library and uploads)/music library songs.csv": _fixture("takeout", "music library songs.csv"),
        root + "subscriptions/subscriptions.csv": b"Channel Id,Channel Url,Channel Title\nUC1,https://x,Someone\n",
    })  # fmt: skip


def test_takeout_music_entries_become_listens(takeout: Any, tmp_path: Path) -> None:
    ctx = _ctx([_takeout_zip(tmp_path)])
    items = _items(takeout, ctx, "history")
    listens = [i for i in items if isinstance(i, rec.ListenRecord)]
    assert len(listens) == 2
    first, link_only = listens
    assert first.track.title == "One More Time" and first.track.artists == ["Daft Punk"]
    assert (
        first.track.provider_ids == {"youtube": "FGBhQbmPwH8"}
        and first.track.source_id == "youtube:FGBhQbmPwH8"
    )
    assert first.started_at == datetime(2022, 6, 1, 8, 15, 30, 123000, tzinfo=UTC)
    assert first.played_ms is None and first.counted is True
    assert link_only.track.title is None and link_only.track.provider_ids == {"youtube": "bbbbbbbbbbb"}
    reasons = sorted(i.reason for i in items if isinstance(i, SkippedItem))
    assert reasons == ["no_metadata", "not_music", "not_music"]  # removed video; a bike video and an advert
    estimate = takeout.estimate(ctx, "history", {})
    assert estimate.records == 2 and estimate.details["files"] == ["watch-history.json"]


def test_takeout_html_history_is_refused_with_a_way_out(takeout: Any, tmp_path: Path) -> None:
    archive = _zip(tmp_path, "html.zip", {"Takeout/YouTube and YouTube Music/history/watch-history.html":
                                          b"<html><body>...</body></html>"})  # fmt: skip
    ctx = _ctx([archive])
    items = _items(takeout, ctx, "history")
    assert len(items) == 1 and isinstance(items[0], BaseException) and "choose JSON" in str(items[0])
    assert takeout.capabilities(ctx).categories["history"].level == "unsupported"
    assert takeout.test(ctx).ok is False


def test_takeout_playlists_and_library_songs(takeout: Any, tmp_path: Path) -> None:
    ctx = _ctx([_takeout_zip(tmp_path)])
    playlists = {p.name: p for p in _items(takeout, ctx, "playlists")}
    assert set(playlists) == {"Road trip", "Focus"}
    road = playlists["Road trip"]
    assert road.source_id == "playlist:PLabc123" and road.visibility == "private"
    assert road.description == "Songs for the car"
    assert [i.track.provider_ids["youtube"] for i in road.items] == ["FGBhQbmPwH8", "dQw4w9WgXcQ"]
    assert road.items[0].added_at == datetime(2021, 5, 1, 10, 5, tzinfo=UTC)
    focus = playlists["Focus"]
    assert focus.source_id == "playlist:PLfocus1" and focus.visibility == "shared"
    assert focus.updated_at == datetime(2023, 2, 1, tzinfo=UTC) and len(focus.items) == 1

    favorites = _items(takeout, ctx, "favorites")
    assert [(f.track.title, f.track.duration_ms, f.track.provider_ids) for f in favorites] == [
        ("One More Time", 320000, {"youtube": "FGBhQbmPwH8"}), ("Around the World", 429000, {})]  # fmt: skip
    report = takeout.capabilities(ctx)
    assert {k: v.level for k, v in report.categories.items()} == {"playlists": "partial", "favorites": "partial",
                                                                  "history": "partial"}  # fmt: skip
    assert "Google documents Takeout" in report.categories["history"].reason


def test_built_flags_and_declarations(spotify: Any, apple: Any, takeout: Any) -> None:
    for adapter in (spotify, apple, takeout):
        assert adapter.built is True
        for support in adapter.categories.values():
            assert support.level == "full" or support.reason
