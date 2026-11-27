from __future__ import annotations

import json

import pytest

from sonara.core.errors import ValidationFailed
from sonara.services.imports.parsers import detect_and_parse

SPOTIFY_EXPORT = {
    "playlists": [
        {
            "name": "Road Trip",
            "lastModifiedDate": "2024-05-01",
            "description": "Windows down",
            "items": [
                {"track": {"trackName": "Get Lucky", "artistName": "Daft Punk", "albumName": "Random Access Memories",
                           "trackUri": "spotify:track:69kOkLUCkxIZYexIgSG8rq"}, "episode": None, "addedDate": "2024-01-01"},
                {"track": None, "episode": {"episodeName": "A podcast"}, "addedDate": "2024-01-02"},
                {"track": {"trackName": "Midnight City", "artistName": "M83", "albumName": "Hurry Up, We're Dreaming",
                           "trackUri": "spotify:track:1eyzqe2QqGZUmfcPZtrIyt"}},
            ],
        },
        {"name": "Empty", "items": []},
    ]
}  # fmt: skip


def test_spotify_playlist_export() -> None:
    [playlist] = detect_and_parse(json.dumps(SPOTIFY_EXPORT).encode(), "Playlist1.json")
    assert playlist.name == "Road Trip"
    assert playlist.description == "Windows down"
    assert playlist.source_type == "spotify_export"
    assert [e.title for e in playlist.entries] == ["Get Lucky", "Midnight City"]  # podcast skipped
    first = playlist.entries[0]
    assert first.artists == ["Daft Punk"]
    assert first.source_id == "spotify:track:69kOkLUCkxIZYexIgSG8rq"
    assert first.source_url == "https://open.spotify.com/track/69kOkLUCkxIZYexIgSG8rq"


def test_spotify_library_export() -> None:
    data = {"tracks": [{"artist": "Queen", "album": "A Night at the Opera", "track": "Bohemian Rhapsody",
                        "uri": "spotify:track:4u7EnebtmKWzUH433cf5Qv"}]}  # fmt: skip
    [playlist] = detect_and_parse(json.dumps(data).encode(), "YourLibrary.json")
    assert playlist.name == "Liked Songs (Spotify)"
    assert playlist.entries[0].title == "Bohemian Rhapsody"


def test_exportify_csv() -> None:
    csv_text = (
        '"Track URI","Track Name","Artist Name(s)","Album Name","Track Duration (ms)","Explicit","ISRC"\n'
        '"spotify:track:69kOkLUCkxIZYexIgSG8rq","Get Lucky (feat. Pharrell Williams)","Daft Punk,Pharrell Williams",'
        '"Random Access Memories","369626","false","USQX91300108"\n'
    )
    [playlist] = detect_and_parse(csv_text.encode(), "road-trip.csv")
    entry = playlist.entries[0]
    assert playlist.name == "road-trip"
    assert entry.artists == ["Daft Punk", "Pharrell Williams"]
    assert entry.duration_ms == 369626
    assert entry.isrc == "USQX91300108"
    assert entry.explicit is False


def test_generic_csv_with_seconds_and_semicolons() -> None:
    text = "title;artist;duration\nSong A;Artist A;245\n"
    [playlist] = detect_and_parse(text.encode(), "list.csv", name="My list")
    assert playlist.name == "My list"
    assert playlist.entries[0].duration_ms == 245_000


def test_m3u_with_extinf_and_paths() -> None:
    text = "#EXTM3U\n#PLAYLIST:Chill\n#EXTINF:243,M83 - Midnight City\n/music/M83/01 Midnight City.flac\n" \
           "/music/Other/02 - Untitled Song.mp3\nhttps://example.com/stream.mp3\n"  # fmt: skip
    [playlist] = detect_and_parse(text.encode(), "chill.m3u8")
    assert playlist.name == "Chill"
    a, b, c = playlist.entries
    assert (a.title, a.artists, a.duration_ms, a.location) == (
        "Midnight City",
        ["M83"],
        243_000,
        "/music/M83/01 Midnight City.flac",
    )
    assert b.title == "Untitled Song"
    assert c.location is None
    assert c.source_url == "https://example.com/stream.mp3"


def test_plain_text_lines() -> None:
    text = "Daft Punk - Get Lucky\nBohemian Rhapsody by Queen\n# comment\n\nhttps://open.spotify.com/track/4u7EnebtmKWzUH433cf5Qv\n"
    [playlist] = detect_and_parse(text.encode(), "notes.txt", name="Notes")
    assert [(e.title, e.artists) for e in playlist.entries[:2]] == [
        ("Get Lucky", ["Daft Punk"]),
        ("Bohemian Rhapsody", ["Queen"]),
    ]
    assert playlist.entries[2].source_id == "spotify:track:4u7EnebtmKWzUH433cf5Qv"


def test_sonara_export_roundtrip() -> None:
    data = {
        "name": "Mine",
        "tracks": [{"title": "Alpha", "artists": "Band A", "duration_ms": 61000, "isrc": None}],
    }
    [playlist] = detect_and_parse(json.dumps(data).encode(), "mine.json")
    assert playlist.source_type == "json"
    assert playlist.entries[0].artists == ["Band A"]


@pytest.mark.parametrize(
    ("content", "name"),
    [
        (b"{not json", "x.json"),
        (b'{"foo": 1}', "x.json"),
        (b"", "empty.txt"),
        (b"title\n", "x.csv"),
        (b"a,b\n1,2\n", "x.csv"),
    ],
)
def test_invalid_inputs(content: bytes, name: str) -> None:
    with pytest.raises(ValidationFailed):
        detect_and_parse(content, name)


def test_entry_limit() -> None:
    text = "\n".join(f"Artist - Song {i}" for i in range(10_001))
    with pytest.raises(ValidationFailed):
        detect_and_parse(text.encode(), "big.txt")
