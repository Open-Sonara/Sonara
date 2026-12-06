"""Sonara Migration (Phase 38, builder ML): playlist file formats, CSV presets, relative paths, the iTunes/Music and
MusicBee library XML, beets exports, rating conversion and the Navidrome smart playlist translator. Pure: no database
(the adapters run on a stand-in context)."""

from __future__ import annotations

import json
import types
from pathlib import Path
from typing import Any

import pytest

from sonara.services.imports import parsers as p
from sonara.services.migrate import records as rec
from sonara.services.migrate import smart
from sonara.services.migrate.adapters.base import AdapterContext
from sonara.services.migrate.adapters.beets import BeetsAdapter
from sonara.services.migrate.adapters.files import FilesAdapter, columns, resolve_location
from sonara.services.migrate.adapters.itunes import ItunesXmlAdapter, file_path
from sonara.services.migrate.adapters.module import InvalidRecord
from sonara.services.migrate.base import UnreadableFile
from sonara.services.migrate.personal import convert_rating

FIXTURES = Path(__file__).resolve().parent.parent / "fixtures"


@pytest.fixture(autouse=True)
def _temp_data(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """The iTunes index lives in the migration temp folder: point it at the test's own folder."""
    monkeypatch.setattr("sonara.services.migrate.cleanup.temp_dir", lambda: tmp_path / "migration-tmp")


def _ctx(paths: list[Path], kinds: list[str], settings: dict[str, Any] | None = None) -> AdapterContext:
    source = types.SimpleNamespace(upload_ids=[], settings=settings or {}, detected_version=None)
    return AdapterContext(db=None, source=source, settings=None, uploads=paths, upload_kinds=kinds)  # type: ignore[arg-type]


def _write(tmp_path: Path, name: str, content: str | bytes) -> Path:
    path = tmp_path / name
    path.write_bytes(content.encode("utf-8") if isinstance(content, str) else content)
    return path


def _records(
    adapter: Any, ctx: AdapterContext, category: str, cursor: dict[str, Any] | None = None
) -> list[Any]:
    return [r for page in adapter.iter_records(ctx, category, cursor) for r in page.records]


def _items(record: rec.PlaylistRecord) -> list[tuple[int, str | None, list[str]]]:
    return [(i.position, i.track.title, i.track.artists) for i in record.items]


# --- playlist files: order and intentional duplicates in every format ------------------------------------------------

M3U = """#EXTM3U
#PLAYLIST:Road Trip
#EXTINF:200,Artist A - First
#EXTALB:Album One
/music/a/first.flac
#EXTINF:180,Artist B - Second
../b/second.mp3
#EXTINF:200,Artist A - First
/music/a/first.flac
"""
PLS = """[playlist]
File2=/music/b/second.mp3
Title2=Artist B - Second
File1=/music/a/first.flac
Title1=Artist A - First
Length1=200
File3=/music/a/first.flac
Title3=Artist A - First
NumberOfEntries=3
Version=2
"""
XSPF = """<?xml version="1.0" encoding="UTF-8"?>
<playlist version="1" xmlns="http://xspf.org/ns/0/">
  <title>Mix</title>
  <creator>zoe</creator>
  <trackList>
    <track><title>First</title><creator>Artist A</creator><album>Album One</album><trackNum>1</trackNum>
      <duration>200000</duration>
      <identifier>https://musicbrainz.org/recording/0b6f4bd2-7d43-4c63-9b52-8d1e2c9a5f11</identifier>
      <location>file:///music/a/first.flac</location></track>
    <track><title>Second</title><creator>Artist B</creator></track>
    <track><title>First</title><creator>Artist A</creator>
      <identifier>https://musicbrainz.org/recording/0b6f4bd2-7d43-4c63-9b52-8d1e2c9a5f11</identifier>
      <location>file:///music/a/first.flac</location></track>
  </trackList>
</playlist>
"""
JSPF = {
    "playlist": {
        "title": "Weekly Jams",
        "creator": "listenbrainz",
        "date": "2026-11-30T00:00:00+00:00",
        "extension": {"https://musicbrainz.org/doc/jspf#playlist": {"public": True, "creator": "zoe"}},
        "track": [
            {"title": "First", "creator": "Artist A",
             "identifier": ["https://musicbrainz.org/recording/0b6f4bd2-7d43-4c63-9b52-8d1e2c9a5f11"],
             "extension": {"https://musicbrainz.org/doc/jspf#track": {
                 "added_at": "2026-11-29T10:00:00+00:00",
                 "artist_identifiers": ["https://musicbrainz.org/artist/1c8e7b0c-7a3b-4b4e-9f0a-2c5d6e7f8a9b"]}}},
            {"title": "Second", "creator": "Artist B"},
            {"title": "First", "creator": "Artist A",
             "identifier": ["https://musicbrainz.org/recording/0b6f4bd2-7d43-4c63-9b52-8d1e2c9a5f11"]},
        ],
    }
}  # fmt: skip
EXPECTED = [(0, "First", ["Artist A"]), (1, "Second", ["Artist B"]), (2, "First", ["Artist A"])]


def test_order_and_intentional_duplicates_survive_every_playlist_format(tmp_path: Path) -> None:
    files = [
        (_write(tmp_path, "trip.m3u8", M3U), "m3u"),
        (_write(tmp_path, "trip.pls", PLS), "pls"),
        (_write(tmp_path, "mix.xspf", XSPF), "xspf"),
        (_write(tmp_path, "jams.jspf", json.dumps(JSPF)), "jspf"),
        (_write(tmp_path, "list.csv", "Title,Artist,Album\nFirst,Artist A,Album One\nSecond,Artist B,\n"
                                      "First,Artist A,Album One\n"), "csv"),
        (_write(tmp_path, "list.tsv", "title\tartist\nFirst\tArtist A\nSecond\tArtist B\nFirst\tArtist A\n"), "tsv"),
        (_write(tmp_path, "sonara.json", json.dumps({"name": "Mine", "tracks": [
            {"title": "First", "artists": ["Artist A"]}, {"title": "Second", "artists": ["Artist B"]},
            {"title": "First", "artists": ["Artist A"]}]})), "json"),
        (_write(tmp_path, "list.txt", "Artist A - First\nArtist B - Second\nArtist A - First\n"), "text"),
    ]  # fmt: skip
    ctx = _ctx([f for f, _ in files], [k for _, k in files], {"playlist_folder": "/music/playlists"})
    found = _records(FilesAdapter(), ctx, "playlists")
    assert len(found) == len(files) and all(isinstance(r, rec.PlaylistRecord) for r in found)
    for record in found:
        assert _items(record) == EXPECTED, record.name
        # the duplicate is the same track twice, not two different ones
        assert record.items[0].track.source_id == record.items[2].track.source_id, record.name
    m3u, pls, xspf, jspf = found[:4]
    assert m3u.name == "Road Trip" and m3u.items[0].track.album == "Album One"
    assert m3u.items[1].track.path == "/music/b/second.mp3"  # relative to the playlist's folder
    assert pls.items[0].track.duration_ms == 200000
    assert (
        xspf.name == "Mix"
        and xspf.items[0].track.musicbrainz_recording_id == "0b6f4bd2-7d43-4c63-9b52-8d1e2c9a5f11"
    )
    assert xspf.items[0].track.track_number == 1 and xspf.items[0].track.path == "/music/a/first.flac"
    assert jspf.name == "Weekly Jams" and jspf.visibility == "public"
    assert jspf.items[0].added_at is not None and jspf.items[0].track.musicbrainz_artist_ids == [
        "1c8e7b0c-7a3b-4b4e-9f0a-2c5d6e7f8a9b"
    ]


@pytest.mark.parametrize(
    ("headers", "row", "preset", "expected"),
    [
        ("Track URI,Track Name,Artist Name(s),Album Name,Track Duration (ms),ISRC,Added At",
         "spotify:track:4uLU6hMCjMI75M1A2tKUQC,First,\"Artist A, Artist C\",Album One,200000,USRC17607839,"
         "2024-01-02T03:04:05Z", "exportify",
         {"title": "First", "artists": ["Artist A", "Artist C"], "duration_ms": 200000, "isrc": "USRC17607839"}),
        ("Track name,Artist name,Album,Playlist name,Type,ISRC,Spotify - id",
         "First,Artist A,Album One,Road,Playlist,USRC17607839,4uLU6hMCjMI75M1A2tKUQC", "tunemymusic",
         {"title": "First", "artists": ["Artist A"], "isrc": "USRC17607839"}),
        ("Title,Artist,Album,ISRC", "First,Artist A,Album One,USRC17607839", "soundiiz",
         {"title": "First", "artists": ["Artist A"], "album": "Album One"}),
        ("Title,Artist,Album,Playlist", "First,Artist A,Album One,Road", "freeyourmusic",
         {"title": "First", "artists": ["Artist A"]}),
        ("Title,Artist,Album,Track #,Length,Played #,Path", "First,Artist A,Album One,3,3:20,12,D:\\Music\\first.flac",
         "mediamonkey", {"title": "First", "duration_ms": 200000, "track_number": 3, "path": "D:\\Music\\first.flac"}),
    ],
)  # fmt: skip
def test_csv_presets_and_header_aliases(tmp_path: Path, headers: str, row: str, preset: str,
                                        expected: dict[str, Any]) -> None:  # fmt: skip
    path = _write(tmp_path, f"{preset}.csv", f"{headers}\n{row}\n")
    ctx = _ctx([path], ["csv"])
    preview = columns(ctx)
    assert preview[0]["preset"]["key"] == preset and not preview[0]["missing_title"]
    [record] = _records(FilesAdapter(), ctx, "playlists")
    track = record.items[0].track
    for key, value in expected.items():
        assert getattr(track, key) == value, key


def test_csv_column_corrections_from_the_source_settings(tmp_path: Path) -> None:
    path = _write(tmp_path, "odd.csv", "Kappale,Esittaja,Jotain\nFirst,Artist A,x\n")
    upload_id = "00000000-0000-0000-0000-000000000001"
    plain = _ctx([path], ["csv"])
    assert columns(plain)[0]["missing_title"] is True
    assert "title" in columns(plain)[0]["known_columns"] and columns(plain)[0]["unused"] == [
        "Kappale",
        "Esittaja",
        "Jotain",
    ]
    # corrections are keyed by the upload's id (the stand-in context has none: see the integration test)
    corrected = _ctx([path], ["csv"], {"csv_columns": {upload_id: {"title": "Kappale"}}})
    assert columns(corrected)[0]["missing_title"] is True


def test_csv_playlist_column_splits_one_file_into_playlists(tmp_path: Path) -> None:
    path = _write(tmp_path, "tmm.csv", "Track name,Artist name,Playlist name\nFirst,Artist A,Road\nSecond,Artist B,Road\n"
                                       "Third,Artist C,Home\nFirst,Artist A,Road\n")  # fmt: skip
    found = _records(FilesAdapter(), _ctx([path], ["csv"]), "playlists")
    by_name = {r.name: [i.track.title for i in r.items] for r in found}
    assert by_name == {"Road": ["First", "Second", "First"], "Home": ["Third"]}


def test_formula_guard_and_latin1_m3u(tmp_path: Path) -> None:
    csv_path = _write(tmp_path, "guard.csv", "Title,Artist\n'=SUM(A1),Artist A\n")
    m3u_path = _write(
        tmp_path,
        "old.m3u",
        "#EXTM3U\n#EXTINF:100,Bj\xf6rk - J\xf3ga\nC:\\Music\\joga.mp3\n".encode("latin-1"),
    )
    found = _records(FilesAdapter(), _ctx([csv_path, m3u_path], ["csv", "unknown"]), "playlists")
    assert found[0].items[0].track.title == "=SUM(A1)"
    assert found[1].items[0].track.title == "Jóga" and found[1].items[0].track.artists == ["Björk"]
    assert found[1].items[0].track.path == "C:\\Music\\joga.mp3"


@pytest.mark.parametrize(
    ("location", "folder", "expected"),
    [
        ("/music/a.flac", None, ("/music/a.flac", None)),
        ("../b/c.mp3", "/home/me/playlists", ("/home/me/b/c.mp3", None)),
        ("sub/c.mp3", None, (None, "sub/c.mp3")),
        ("..\\Music\\c.mp3", "D:\\Lists", ("D:\\Music\\c.mp3", None)),
        ("\\\\nas\\music\\c.mp3", None, ("\\\\nas\\music\\c.mp3", None)),
        ("file:///music/a%20b.flac", None, ("/music/a b.flac", None)),
    ],
)
def test_relative_paths_resolve_against_the_playlist_folder(location: str, folder: str | None,
                                                            expected: tuple[str | None, str | None]) -> None:  # fmt: skip
    assert resolve_location(location, folder) == expected


def test_split_into_parts_over_ten_thousand_entries(tmp_path: Path) -> None:
    lines = ["#EXTM3U"] + [f"/music/{n}.flac" for n in range(10_050)]
    path = _write(tmp_path, "big.m3u", "\n".join(lines))
    adapter = FilesAdapter()
    ctx = _ctx([path], ["m3u"])
    pages = list(adapter.iter_records(ctx, "playlists", None))
    parts = [r for page in pages for r in page.records]
    assert [len(r.items) for r in parts] == [10_000, 50]
    assert [r.extra["part"] for r in parts] == [1, 2]
    assert parts[1].items[0].position == 10_000
    # resuming at the second part reads only it
    resumed = _records(adapter, ctx, "playlists", pages[0].cursor)
    assert [r.extra["part"] for r in resumed] == [2]
    estimate = adapter.estimate(ctx, "playlists", {})
    assert estimate.records == 1 and estimate.details["files"][0]["parts"] == 2


def test_unreadable_files_are_item_failures_and_nsp_goes_to_smart_playlists(tmp_path: Path) -> None:
    nsp = _write(
        tmp_path, "recent.nsp", json.dumps({"name": "Recent", "all": [{"inTheLast": {"dateAdded": 30}}]})
    )
    bad = _write(tmp_path, "bad.json", '{"not": "a playlist"}')
    adapter = FilesAdapter()
    ctx = _ctx([nsp, bad], ["nsp", "json"])
    playlists = _records(adapter, ctx, "playlists")
    assert len(playlists) == 1 and isinstance(playlists[0], InvalidRecord)
    [record] = _records(adapter, ctx, "smart_playlists")
    assert isinstance(record, rec.SmartPlaylistRecord) and record.format == "nsp" and record.name == "Recent"
    assert adapter.estimate(_ctx([bad], ["json"]), "smart_playlists", {}).unavailable


def test_parsers_read_dates_durations_and_identifiers() -> None:
    assert p.duration_ms("3:20") == 200000 and p.duration_ms("1:00:00") == 3_600_000
    assert p.duration_ms("200", unit="s") == 200000 and p.duration_ms(200000, unit="ms") == 200000
    assert p.parse_datetime("2024-01-02T03:04:05Z") is not None
    assert p.parse_datetime(1_700_000_000) is not None and p.parse_datetime(1_700_000_000_000) is not None
    assert p.parse_datetime("not a date") is None
    assert p.detect_csv_preset(["Track URI", "Track Name"]) is not None
    assert p.detect_csv_preset(["foo", "bar"]) is None


# --- rating conversion -------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "low", "high", "stars"),
    [(0, 0, 100, None), (20, 0, 100, 1), (50, 0, 100, 3), (60, 0, 100, 3), (70, 0, 100, 4), (100, 0, 100, 5),
     (10, 0, 100, 1), (0, 0, 10, None), (5, 0, 10, 3), (7, 0, 10, 4), (10, 0, 10, 5), (1, 1, 5, 1), (5, 1, 5, 5),
     (3, 1, 5, 3), (0.5, 0, 1, 3), (-1, 0, 100, None)],
)  # fmt: skip
def test_ratings_convert_to_one_to_five_half_up(
    value: float, low: float, high: float, stars: int | None
) -> None:
    assert convert_rating(value, low, high) == stars


# --- Navidrome smart playlists ------------------------------------------------------------------------------------


def _leaves(tree: dict[str, Any]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in tree.get("rules", []):
        out.extend(_leaves(item) if "rules" in item else [item])
    return out


def test_nsp_documented_examples_translate_completely() -> None:
    recent = smart.translate_nsp({"name": "Recently Played", "comment": "Recently played tracks",
                                  "all": [{"inTheLast": {"lastPlayed": 30}}], "sort": "lastPlayed", "order": "desc",
                                  "limit": 100})  # fmt: skip
    assert recent.complete and recent.rules == {"match": "all", "rules": [
        {"field": "last_played", "op": "in_last", "value": 30}]}  # fmt: skip
    assert (recent.sort, recent.sort_direction, recent.limit_tracks) == ("last_played", "desc", 100)
    assert (recent.name, recent.description) == ("Recently Played", "Recently played tracks")
    eighties = smart.translate_nsp({"all": [{"any": [{"is": {"loved": True}}, {"gt": {"rating": 3}}]},
                                            {"inTheRange": {"year": [1981, 1990]}}],
                                    "sort": "year", "order": "desc", "limit": 25})  # fmt: skip
    assert eighties.complete and eighties.rules == {"match": "all", "rules": [
        {"match": "any", "rules": [{"field": "favorite", "op": "eq", "value": True},
                                   {"field": "rating", "op": "gt", "value": 3}]},
        {"field": "year", "op": "between", "value": 1981, "value2": 1990}]}  # fmt: skip
    multi = smart.translate_nsp(
        {"all": [{"inTheRange": {"year": [2000, 2009]}}], "sort": "-year,-rating,title"}
    )
    assert (multi.sort, multi.sort_direction) == ("year", "desc") and any(
        "first sort" in n for n in multi.notes
    )
    everything = smart.translate_nsp({"all": [{"gt": {"playCount": -1}}], "sort": "random"})
    assert (
        everything.complete
        and everything.rules == {"match": "all", "rules": []}
        and everything.sort == "random"
    )


def test_nsp_keeps_navidrome_semantics_for_unrated_and_unknown_values() -> None:
    low = smart.translate_nsp({"all": [{"lt": {"rating": 3}}]})
    # Navidrome counts an unrated track as 0, so "less than 3" includes it; Sonara keeps no value for it
    assert low.rules == {"match": "any", "rules": [{"field": "rating", "op": "lt", "value": 3},
                                                   {"field": "rating", "op": "empty"}]}  # fmt: skip
    assert _leaves(smart.translate_nsp({"all": [{"is": {"rating": 0}}]}).rules or {}) == [
        {"field": "rating", "op": "empty"}
    ]
    assert _leaves(smart.translate_nsp({"all": [{"gt": {"rating": 0}}]}).rules or {}) == [
        {"field": "rating", "op": "not_empty"}
    ]
    assert _leaves(smart.translate_nsp({"all": [{"isNot": {"year": 0}}]}).rules or {}) == [
        {"field": "year", "op": "not_empty"}
    ]
    # "after" includes its day in Navidrome; Sonara's "after" starts the next day
    after = smart.translate_nsp({"all": [{"after": {"dateAdded": "2024-03-01"}}]})
    assert _leaves(after.rules or {}) == [{"field": "added", "op": "after", "value": "2024-02-29"}]
    before = smart.translate_nsp({"all": [{"before": {"lastPlayed": "2024-03-01"}}]})
    assert _leaves(before.rules or {}) == [{"field": "last_played", "op": "before", "value": "2024-03-01"}]
    ranged = smart.translate_nsp({"all": [{"inTheRange": {"dateAdded": ["2024-01-01", "2024-01-31"]}}]})
    assert _leaves(ranged.rules or {}) == [{"field": "added", "op": "after", "value": "2023-12-31"},
                                           {"field": "added", "op": "before", "value": "2024-01-31"}]  # fmt: skip
    missing = smart.translate_nsp(
        {"any": [{"isMissing": {"lastPlayed": True}}, {"notInTheLast": {"lastPlayed": 90}}]}
    )
    assert missing.complete and _leaves(missing.rules or {}) == [
        {"field": "last_played", "op": "empty"},
        {"field": "last_played", "op": "not_in_last", "value": 90},
    ]
    m4a = smart.translate_nsp({"all": [{"is": {"filetype": "m4a"}}]})
    assert _leaves(m4a.rules or {}) == [{"field": "format", "op": "eq", "value": "aac"},
                                        {"field": "format", "op": "eq", "value": "alac"}]  # fmt: skip
    assert m4a.rules is not None and m4a.rules["match"] == "any" and m4a.notes
    loved = smart.translate_nsp({"all": [{"isNot": {"Loved": True}}, {"contains": {"Title": "live"}}]})
    assert _leaves(loved.rules or {}) == [{"field": "favorite", "op": "eq", "value": False},
                                          {"field": "title", "op": "contains", "value": "live"}]  # fmt: skip


def test_nsp_conditions_sonara_cant_express_are_listed_never_dropped_silently() -> None:
    mixed = smart.translate_nsp({"name": "Mixed", "all": [
        {"is": {"loved": True}}, {"startsWith": {"title": "The"}}, {"contains": {"comment": "live"}},
        {"inPlaylist": {"id": "abc"}}, {"is": {"genre": "Rock"}}], "limitPercent": 10})  # fmt: skip
    assert not mixed.complete and mixed.partial_ok
    assert mixed.conditions == 5 and mixed.translated == 1
    assert len(mixed.untranslated) == 5  # four conditions and the percentage limit
    assert any("starts with" in u for u in mixed.untranslated)
    assert any("genre" in u for u in mixed.untranslated)  # needs the library to look the genre up
    assert mixed.rules == {"match": "all", "rules": [{"field": "favorite", "op": "eq", "value": True}]}
    nothing = smart.translate_nsp({"all": [{"endsWith": {"title": "mix"}}]})
    assert nothing.rules is None and not nothing.partial_ok
    never = smart.translate_nsp({"all": [{"lt": {"playCount": 0}}]})
    assert never.rules is None and never.untranslated
    deep = smart.translate_nsp({"all": [{"any": [{"all": [{"any": [{"all": [{"is": {"loved": True}}]}]}]}]}]})
    assert not deep.complete and "nested" in deep.untranslated[0]
    sort = smart.translate_nsp({"all": [{"is": {"loved": True}}], "sort": "dateLoved", "limit": 10})
    assert not sort.complete and "sorted by dateloved" in sort.untranslated[0]


def test_outcomes_follow_the_untranslatable_option() -> None:
    record = rec.SmartPlaylistRecord(source_id="s1", name="S", format="nsp", rules={})
    with_items = rec.SmartPlaylistRecord(source_id="s2", name="S", format="nsp", rules={},
                                         items=[rec.PlaylistItem(track=rec.TrackRecord(source_id="t"), position=0)])  # fmt: skip
    partial = smart.translate_nsp({"all": [{"is": {"loved": True}}, {"startsWith": {"title": "A"}}]})
    complete = smart.translate_nsp({"all": [{"is": {"loved": True}}]})
    assert smart.outcome(complete, record, "keep", None).kind == "smart"
    assert smart.outcome(partial, record, "keep", None).kind == "review"
    assert smart.outcome(partial, record, "exclude", None).kind == "partial"
    assert smart.outcome(partial, record, "snapshot", None).kind == "review"  # an .nsp file lists no tracks
    assert smart.outcome(partial, with_items, "snapshot", None).kind == "snapshot"
    assert smart.outcome(partial, record, "keep", "confirmed").kind == "partial"
    assert smart.outcome(partial, record, "keep", "skip").kind == "skip"
    assert smart.outcome(None, with_items, "keep", None).kind == "snapshot"
    assert smart.outcome(None, record, "keep", None).kind == "fail"
    replacement = {"rules": {"match": "all", "rules": []}, "sort": "added"}
    assert smart.outcome(partial, record, "keep", "confirmed", replacement).config == replacement


def test_sonara_rules_from_a_bundle_keep_what_this_server_knows() -> None:
    t = smart.translate_sonara({"rules": {"match": "any", "rules": [{"field": "favorite", "op": "eq", "value": True},
                                                                   {"field": "nonsense", "op": "eq", "value": 1}]},
                                "sort": "play_count", "sort_direction": "asc", "limit_tracks": 50})  # fmt: skip
    assert t.rules == {"match": "any", "rules": [{"field": "favorite", "op": "eq", "value": True}]}
    assert t.untranslated and (t.sort, t.sort_direction, t.limit_tracks) == ("play_count", "asc", 50)


# --- iTunes / Music / MusicBee XML -----------------------------------------------------------------------------------


def test_itunes_library_xml_categories() -> None:
    adapter = ItunesXmlAdapter()
    ctx = _ctx([FIXTURES / "itunes_library.xml"], ["plist"])
    assert adapter.test(ctx).ok and adapter.detect_version(ctx) == "1.4.5.7"
    tracks = _records(adapter, ctx, "library")
    assert [t.source_id for t in tracks] == ["A1B2C3D4E5F60001", "A1B2C3D4E5F60002", "A1B2C3D4E5F60003",
                                             "A1B2C3D4E5F60005"]  # the podcast is left out  # fmt: skip
    first, _, cloud, protected = tracks
    assert (
        first.path
        == "/Users/zoe/Music/Music/Media.localized/M83/Hurry Up, We're Dreaming/02 Midnight City.mp3"
    )
    assert (first.title, first.artists, first.album, first.duration_ms, first.year) == (
        "Midnight City",
        ["M83"],
        "Hurry Up, We're Dreaming",
        243000,
        2011,
    )
    # cloud and protected items are references only: no path, never audio
    assert cloud.path is None and cloud.extra["availability"] == "cloud"
    assert protected.path is None and protected.extra["availability"] == "protected"

    # play counts are totals (aggregates), never individual plays
    aggregates = _records(adapter, ctx, "play_counts")
    assert all(isinstance(a, rec.AggregateRecord) for a in aggregates)
    assert [(a.track.source_id, a.play_count, a.skip_count) for a in aggregates] == [
        ("A1B2C3D4E5F60001", 42, 3),
        ("A1B2C3D4E5F60003", 5, 0),
    ]
    assert aggregates[0].last_played_at is not None and aggregates[0].last_played_at.isoformat().startswith(
        "2026-11-20"
    )
    assert aggregates[0].as_of.isoformat().startswith("2026-11-30")

    # ratings 0-100 with the scale kept (converted by the writer); computed ratings left out; album ratings passed on
    ratings = _records(adapter, ctx, "ratings")
    assert [(r.kind, r.value, r.scale_min, r.scale_max) for r in ratings] == [("track", 80.0, 0, 100),
                                                                              ("album", 60.0, 0, 100)]  # fmt: skip
    assert convert_rating(ratings[0].value, ratings[0].scale_min, ratings[0].scale_max) == 4

    favorites = _records(adapter, ctx, "favorites")
    assert [(f.kind, f.track.source_id if f.track else f.name) for f in favorites] == [
        ("track", "A1B2C3D4E5F60001"),
        ("track", "A1B2C3D4E5F60003"),
        ("album", "Hurry Up, We're Dreaming"),
    ]

    [playlist] = _records(adapter, ctx, "playlists")  # the library and the built-in "Music" list are skipped
    assert playlist.name == "Night Drive" and playlist.folder_path == ["Electronic"]
    assert playlist.description == "For the motorway"
    assert [i.track.title for i in playlist.items] == ["Wait", "Midnight City", "Wait", "Cloud Song"]
    [snapshot] = _records(adapter, ctx, "smart_playlists")
    assert snapshot.smart and snapshot.name == "Most Played" and len(snapshot.items) == 2

    estimate = adapter.estimate(ctx, "library", {})
    assert estimate.records == 4 and estimate.details["cloud"] == 1 and estimate.details["not_music"] == 1
    assert adapter.estimate(ctx, "history", {}).unavailable
    assert adapter.estimate(ctx, "favorites", {}).details["disliked"] == 1
    ratings_estimate = adapter.estimate(ctx, "ratings", {})
    assert ratings_estimate.unsupported == 1 and ratings_estimate.details["computed"] == 1


def test_musicbee_itunes_formatted_xml() -> None:
    adapter = ItunesXmlAdapter()
    ctx = _ctx([FIXTURES / "musicbee_library.xml"], ["plist"])
    assert adapter.detect_version(ctx) == "MusicBee 3.5"
    tracks = _records(adapter, ctx, "library")
    assert [t.path for t in tracks] == ["C:/Users/Zoe/Music/Massive Attack/Mezzanine/03 Teardrop.flac",
                                        "//nas/music/Massive Attack/Mezzanine/01 Angel.flac"]  # fmt: skip
    [playlist] = _records(adapter, ctx, "playlists")
    assert [i.track.title for i in playlist.items] == ["Angel", "Teardrop", "Angel"]
    assert [r.value for r in _records(adapter, ctx, "ratings")] == [100.0, 50.0]


def test_itunes_refuses_what_it_cant_read(tmp_path: Path) -> None:
    adapter = ItunesXmlAdapter()
    localized = _write(tmp_path, "de.xml", '<?xml version="1.0"?><plist version="1.0"><dict><key>Titel</key>'
                                            "<dict></dict></dict></plist>")  # fmt: skip
    result = adapter.test(_ctx([localized], ["plist"]))
    assert not result.ok and "English" in (result.detail or "")
    entities = _write(tmp_path, "evil.xml", '<?xml version="1.0"?><!DOCTYPE plist [<!ENTITY x "boom">]>'
                                            "<plist><dict><key>Tracks</key><dict>&x;</dict></dict></plist>")  # fmt: skip
    assert not adapter.test(_ctx([entities], ["plist"])).ok
    binary = _write(tmp_path, "lib.plist", b"bplist00\x00\x01")
    assert not adapter.test(_ctx([binary], ["plist"])).ok
    from sonara.services.migrate.adapters.itunes import read_plist

    with entities.open("rb") as stream, pytest.raises(UnreadableFile):
        list(read_plist(stream))


@pytest.mark.parametrize(
    ("url", "path"),
    [("file:///Users/zoe/Music/a%20b.mp3", "/Users/zoe/Music/a b.mp3"),
     ("file://localhost/C:/Music/a.flac", "C:/Music/a.flac"),
     ("file://nas/share/a.flac", "//nas/share/a.flac"),
     ("http://example.com/stream", None), (None, None)],
)  # fmt: skip
def test_itunes_locations_become_the_old_computers_paths(url: str | None, path: str | None) -> None:
    assert file_path(url) == path


# --- beets --------------------------------------------------------------------------------------------------------


def _beets_line(item_id: int, **extra: Any) -> str:
    item = {"id": item_id, "path": f"/srv/music/{item_id}.flac", "title": f"Song {item_id}", "artist": "Artist",
            "album": "Album", "albumartist": "Artist", "mb_trackid": f"00000000-0000-0000-0000-{item_id:012d}",
            "mb_albumid": "11111111-1111-1111-1111-111111111111", "length": 201.5, "year": 2001, "track": item_id,
            "added": 1_600_000_000.5, "isrc": "USRC17607839", "genre": "Rock; Indie", **extra}  # fmt: skip
    return json.dumps(item)


def test_beets_jsonl_with_and_without_mpdstats(tmp_path: Path) -> None:
    adapter = BeetsAdapter()
    plain = _write(tmp_path, "plain.jsonl", "\n".join(_beets_line(n) for n in range(1, 4)) + "\n")
    ctx = _ctx([plain], ["jsonl"])
    assert adapter.test(ctx).ok
    tracks = _records(adapter, ctx, "library")
    assert [t.source_id for t in tracks] == ["item:1", "item:2", "item:3"]
    first = tracks[0]
    assert (first.path, first.duration_ms, first.musicbrainz_recording_id, first.genres) == (
        "/srv/music/1.flac",
        201500,
        "00000000-0000-0000-0000-000000000001",
        ["Rock", "Indie"],
    )
    assert first.added_at is not None and first.added_at.year == 2020
    assert adapter.estimate(ctx, "play_counts", {}).unavailable  # no mpdstats: no counts
    assert adapter.estimate(ctx, "ratings", {}).unavailable  # the mpdstats rating is computed

    stats = _write(tmp_path, "stats.jsonl", "\n".join([
        _beets_line(1, play_count=12, skip_count=2, last_played=1_700_000_000, rating=0.83),
        _beets_line(2), "not json", _beets_line(3, play_count=1)]) + "\n")  # fmt: skip
    ctx2 = _ctx([stats], ["jsonl"])
    aggregates = [r for r in _records(adapter, ctx2, "play_counts") if not isinstance(r, InvalidRecord)]
    assert [(a.track.source_id, a.play_count, a.skip_count) for a in aggregates] == [
        ("item:1", 12, 2),
        ("item:3", 1, 0),
    ]
    assert aggregates[0].last_played_at is not None
    estimate = adapter.estimate(ctx2, "play_counts", {})
    assert estimate.records == 2 and estimate.details["invalid"] == 1
    library = _records(adapter, ctx2, "library")
    assert sum(isinstance(r, InvalidRecord) for r in library) == 1


def test_beets_resumes_from_a_byte_offset_and_reads_json_arrays(tmp_path: Path, monkeypatch: pytest.MonkeyPatch
                                                                ) -> None:  # fmt: skip
    monkeypatch.setattr("sonara.services.migrate.adapters.beets.PAGE_SIZE", 2)
    adapter = BeetsAdapter()
    path = _write(tmp_path, "five.jsonl", "\n".join(_beets_line(n) for n in range(1, 6)) + "\n")
    ctx = _ctx([path], ["jsonl"])
    pages = list(adapter.iter_records(ctx, "library", None))
    assert [len(page.records) for page in pages] == [2, 2, 1]
    resumed = _records(adapter, ctx, "library", pages[0].cursor)
    assert [t.source_id for t in resumed] == ["item:3", "item:4", "item:5"]
    array = _write(tmp_path, "export.json", "[" + ",".join(_beets_line(n) for n in range(1, 4)) + "]")
    actx = _ctx([array], ["json"])
    apages = list(adapter.iter_records(actx, "library", None))
    assert [t.source_id for page in apages for t in page.records] == ["item:1", "item:2", "item:3"]
    assert [t.source_id for t in _records(adapter, actx, "library", apages[0].cursor)] == ["item:3"]
    not_beets = _write(tmp_path, "other.json", '{"playlist": {"track": []}}')
    assert not adapter.test(_ctx([not_beets], ["json"])).ok
