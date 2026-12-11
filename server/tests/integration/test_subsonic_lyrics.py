"""Phase 39 (B2), Subsonic lyrics: ``getLyricsBySongId`` (synced with the offset's sign turned round and the file's own
``[offset:]`` applied, plain, instrumental and none; ``enhanced=true`` with word cues and UTF-8 byte offsets on
multibyte text) and ``getLyrics`` (folded title and artist matching), in JSON and XML, stored lyrics only (no
lookups), restrictions."""

from __future__ import annotations

from typing import Any

import pytest
from sqlalchemy.orm import Session

from sonara.models import TrackLyrics
from sonara.providers.metadata import lrclib
from sonara.services.library import lyrics as lyrics_service
from sonara.services.subsonic import lyrics as subsonic_lyrics
from tests.integration.subsonic_helpers import Library, Subsonic, find, find_all, make_account

pytestmark = pytest.mark.integration

ENHANCED = """[ar:Artist A]
[offset:500]
[00:01.00]<00:01.00>Grüße <00:01.50>日本<00:02.00>
[00:03.00]Plain line
[00:04.00]<00:04.00>Last <00:04.40>words
"""


@pytest.fixture
def stored(subsonic_library: Library, db: Session, monkeypatch: pytest.MonkeyPatch) -> Library:
    """Alpha: word-synced LRC (offset_ms 250, English); Bravo: plain text (Japanese); Charlie: instrumental; Delta:
    nothing. Any lookup on LRCLIB fails the test."""
    lib = subsonic_library
    db.add(TrackLyrics(track_id=lib.tracks["Alpha"], status="found", source="user", synced_lrc=ENHANCED,
                       plain_text=None, language="en", offset_ms=250))  # fmt: skip
    db.add(TrackLyrics(track_id=lib.tracks["Bravo"], status="found", source="embedded", synced_lrc=None,
                       plain_text="First line\n\nSecond line", language="ja-JP"))  # fmt: skip
    db.add(TrackLyrics(track_id=lib.tracks["Charlie"], status="instrumental", source="user"))
    db.commit()

    def no_lookups(*_: Any, **__: Any) -> Any:
        raise AssertionError("a Subsonic request looked lyrics up")

    monkeypatch.setattr(lrclib, "_get", no_lookups)
    monkeypatch.setattr(lyrics_service, "fetch", no_lookups)
    return lib


@pytest.fixture
def rest(client: Any, stored: Library, db: Session) -> Subsonic:
    return Subsonic(client, make_account(db, "fan"))


def test_synced_lyrics(rest: Subsonic, stored: Library, dispatched: list[Any]) -> None:
    doc, root = rest.both("getLyricsBySongId", {"id": str(stored.tracks["Alpha"])})
    (entry,) = doc["lyricsList"]["structuredLyrics"]
    assert entry == {
        "displayArtist": "Artist A", "displayTitle": "Alpha", "lang": "eng", "synced": True,
        # Sonara's offset_ms 250 shows lyrics 250 ms later; OpenSubsonic's positive offset shows them sooner
        "offset": -250,
        # the file's [offset:500] shows them 500 ms sooner, applied to the times as the website does
        "line": [{"start": 500, "value": "Grüße 日本"}, {"start": 2500, "value": "Plain line"},
                 {"start": 3500, "value": "Last words"}],
    }  # fmt: skip
    lines = find_all(find(find(root, "lyricsList"), "structuredLyrics"), "line")  # type: ignore[arg-type]
    assert [(e.get("start"), e.text) for e in lines] == [("500", "Grüße 日本"), ("2500", "Plain line"),
                                                         ("3500", "Last words")]  # fmt: skip
    assert not [d for d in dispatched if "lyrics" in str(d[0])]  # nothing queued either


def test_enhanced_lyrics_with_word_cues_and_byte_offsets(rest: Subsonic, stored: Library) -> None:
    doc, root = rest.both("getLyricsBySongId", {"id": str(stored.tracks["Alpha"]), "enhanced": True})
    (entry,) = doc["lyricsList"]["structuredLyrics"]
    assert entry["kind"] == "main" and "end" not in entry["line"][0]  # no exact line ends
    first, last = entry["cueLine"]
    assert first == {
        "index": 0, "start": 500, "end": 1500, "value": "Grüße 日本",
        "cue": [{"start": 500, "end": 1000, "value": "Grüße ", "byteStart": 0, "byteEnd": 7},
                {"start": 1000, "end": 1500, "value": "日本", "byteStart": 8, "byteEnd": 13}],
    }  # fmt: skip
    encoded = first["value"].encode("utf-8")
    for cue in first["cue"]:  # inclusive UTF-8 offsets into cueLine.value
        assert encoded[cue["byteStart"] : cue["byteEnd"] + 1].decode("utf-8") == cue["value"]
    # the last word has no closing time stamp: no cue of that line has an end (all or none)
    assert last == {
        "index": 2, "start": 3500, "value": "Last words",
        "cue": [{"start": 3500, "value": "Last ", "byteStart": 0, "byteEnd": 4},
                {"start": 3900, "value": "words", "byteStart": 5, "byteEnd": 9}],
    }  # fmt: skip
    # XML: cueLine's value is an attribute, a cue's is its text
    lyrics_el = find(find(root, "lyricsList"), "structuredLyrics")  # type: ignore[arg-type]
    assert lyrics_el is not None
    cue_line = find_all(lyrics_el, "cueLine")[0]
    assert cue_line.get("value") == "Grüße 日本" and cue_line.text is None
    assert [(c.text, c.get("byteStart"), c.get("byteEnd")) for c in find_all(cue_line, "cue")] == [
        ("Grüße ", "0", "7"), ("日本", "8", "13")]  # fmt: skip


def test_plain_instrumental_and_missing_lyrics(rest: Subsonic, stored: Library) -> None:
    doc, root = rest.both("getLyricsBySongId", {"id": str(stored.tracks["Bravo"])})
    assert doc["lyricsList"]["structuredLyrics"] == [{
        "displayArtist": "Artist A, Guest", "displayTitle": "Bravo", "lang": "jpn", "synced": False,
        "line": [{"value": "First line"}, {"value": ""}, {"value": "Second line"}]}]  # fmt: skip
    enhanced = rest.ok("getLyricsBySongId", {"id": str(stored.tracks["Bravo"]), "enhanced": True})
    (entry,) = enhanced["lyricsList"]["structuredLyrics"]
    assert entry["kind"] == "main" and "cueLine" not in entry and "offset" not in entry
    for title in ("Charlie", "Delta", "Charlie (part)"):  # instrumental, nothing stored, a virtual track
        doc, root = rest.both("getLyricsBySongId", {"id": str(stored.tracks[title])})
        assert doc["lyricsList"] == {"structuredLyrics": []}, title
        listing = find(root, "lyricsList")
        assert listing is not None and list(listing) == []


def test_lyrics_by_song_refusals_and_restrictions(
    client: Any, rest: Subsonic, stored: Library, db: Session
) -> None:
    assert rest.error("getLyricsBySongId")[0] == 10
    assert rest.error("getLyricsBySongId", {"id": "nope"}) == (70, "Song not found.")
    assert rest.error("getLyricsBySongId", {"id": str(stored.tracks["Alpha"]), "enhanced": "maybe"})[0] == 10
    clean = Subsonic(client, make_account(db, "clean", restrictions_={"hide_explicit": True}))
    assert clean.error("getLyricsBySongId", {"id": str(stored.tracks["Bravo"])}) == (70, "Song not found.")
    kids = Subsonic(
        client, make_account(db, "kids", restrictions_={"library_root_ids": [str(stored.roots["Kids"].id)]})
    )
    assert kids.error("getLyricsBySongId", {"id": str(stored.tracks["Alpha"])}) == (70, "Song not found.")


def test_lyrics_by_artist_and_title(client: Any, rest: Subsonic, stored: Library, db: Session) -> None:
    doc, root = rest.both("getLyrics", {"artist": "artist a", "title": "ALPHA"})
    assert doc["lyrics"] == {
        "artist": "Artist A",
        "title": "Alpha",
        "value": "Grüße 日本\nPlain line\nLast words",
    }
    element = find(root, "lyrics")
    assert element is not None and element.text == "Grüße 日本\nPlain line\nLast words"
    assert element.get("artist") == "Artist A" and element.get("title") == "Alpha"
    # a featured artist counts; no artist means any
    assert (
        rest.ok("getLyrics", {"artist": "Guest", "title": "Bravo"})["lyrics"]["value"]
        == "First line\n\nSecond line"
    )
    assert rest.ok("getLyrics", {"title": "bravo"})["lyrics"]["title"] == "Bravo"
    # no match, no title, instrumental: an empty lyrics element
    for params in ({"artist": "Artist B", "title": "Alpha"}, {"artist": "Artist A"}, {}, {"title": "Charlie"},
                   {"title": "Delta"}):  # fmt: skip
        doc, root = rest.both("getLyrics", params)
        assert doc["lyrics"] == {}, params
        empty = find(root, "lyrics")
        assert empty is not None and not empty.attrib and not empty.text
    clean = Subsonic(client, make_account(db, "clean", restrictions_={"hide_explicit": True}))
    assert clean.ok("getLyrics", {"title": "Bravo"})["lyrics"] == {}  # hidden explicit tracks never match


def test_languages() -> None:
    assert [subsonic_lyrics.language(v) for v in ("en", "EN-us", "pt_BR", "jpn", "zz", "", None, "english")] == [
        "eng", "eng", "por", "jpn", "und", "und", "und", "und"]  # fmt: skip
