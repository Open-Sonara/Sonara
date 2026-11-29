from __future__ import annotations

from pathlib import Path

import pytest

from sonara.services.library.scanner import Exclusions, compile_glob, walk_root
from sonara.services.library.tags import UnreadableAudio, read_metadata, write_tags
from sonara.services.library.text import (
    featured_from_title,
    fold,
    search_key,
    sort_name,
    split_artists,
    version_tags,
)
from tests.audio import make_flac, make_mp3, make_wav, png_bytes

# --- text ------------------------------------------------------------------------------------------------


def test_fold_and_search_key() -> None:
    assert fold("  Beyoncé   Knowles ") == "beyonce knowles"
    assert fold("Sigur Rós") == "sigur ros"
    assert search_key("AC/DC — Back in Black!") == "ac dc back in black"
    assert fold(None) == ""


def test_sort_name_moves_articles() -> None:
    assert sort_name("The Beatles") == "beatles, the"
    assert sort_name("A Tribe Called Quest") == "tribe called quest, a"
    assert sort_name("Theory of a Deadman") == "theory of a deadman"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("Daft Punk feat. Pharrell Williams", ["Daft Punk", "Pharrell Williams"]),
        ("A; B; A", ["A", "B"]),
        ("Artist One / Artist Two", ["Artist One", "Artist Two"]),
        ("Simon & Garfunkel", ["Simon & Garfunkel"]),
        ("Earth, Wind & Fire", ["Earth, Wind & Fire"]),
        ("AC/DC", ["AC/DC"]),
        ("", []),
    ],
)
def test_split_artists(raw: str, expected: list[str]) -> None:
    assert split_artists(raw) == expected


def test_featured_from_title() -> None:
    assert featured_from_title("Song (feat. X & Y)") == ["X", "Y"]
    assert featured_from_title("Song [ft. Someone]") == ["Someone"]
    assert featured_from_title("No Features Here") == []


@pytest.mark.parametrize(
    ("title", "tags"),
    [
        ("Song (Live at Wembley)", ["live"]),
        ("Song - Remastered 2011", ["remaster"]),
        ("Song (Sped Up)", ["sped_up"]),
        ("Song (Slowed + Reverb)", ["slowed"]),
        ("Song (Acoustic Version)", ["acoustic"]),
        ("Song (Instrumental)", ["instrumental"]),
        ("Song (Club Remix)", ["remix"]),
        ("Live Forever", []),  # undecorated title words are not version markers
        ("Remix Culture", []),
    ],
)
def test_version_tags(title: str, tags: list[str]) -> None:
    assert version_tags(title) == tags


# --- exclusions & walking -----------------------------------------------------------------------------------


def test_glob_compilation() -> None:
    assert compile_glob("**/.*").match(".hidden")
    assert compile_glob("**/.*").match("a/b/.hidden")
    assert compile_glob("**/@eaDir/**").match("x/@eaDir/thumb.jpg")
    assert not compile_glob("*.flac").match("dir/file.flac")
    assert compile_glob("**/*.flac").match("dir/file.flac")


def test_walk_root_applies_exclusions(tmp_path: Path) -> None:
    make_mp3(tmp_path / "Artist" / "Album" / "01.mp3")
    make_mp3(tmp_path / "@eaDir" / "junk.mp3")
    make_mp3(tmp_path / ".trash" / "old.mp3")
    (tmp_path / "Artist" / "notes.txt").write_text("not audio")
    found = [f.relative for f in walk_root(tmp_path, Exclusions.from_globs(["**/.*", "**/@eaDir/**"]))]
    assert found == ["Artist/Album/01.mp3"]


# --- tag reading -----------------------------------------------------------------------------------------------


def test_read_mp3_tags(tmp_path: Path) -> None:
    path = make_mp3(
        tmp_path / "a.mp3",
        title="Get Lucky (feat. Pharrell Williams)",
        artist=["Daft Punk"],
        album="Random Access Memories",
        album_artist="Daft Punk",
        track="8/13",
        disc="1/1",
        year="2013-05-17",
        isrc="usqx91300108",
        explicit=False,
        seconds=5,
        picture=png_bytes(),
    )
    meta = read_metadata(path)
    assert meta.title == "Get Lucky (feat. Pharrell Williams)"
    assert meta.artists == ["Daft Punk"]
    assert meta.album_artists == ["Daft Punk"]
    assert (meta.track_number, meta.track_total, meta.disc_number) == (8, 13, 1)
    assert (meta.year, meta.date) == (2013, "2013-05-17")
    assert meta.isrc == "usqx91300108"
    assert meta.explicit is False
    assert meta.codec == "mp3"
    assert not meta.lossless
    assert meta.bitrate_kbps == 128
    assert meta.duration_ms is not None
    assert 4000 <= meta.duration_ms <= 6000
    assert meta.picture is not None
    assert meta.picture.mime == "image/png"


def test_read_flac_hires_with_multivalue_artists(tmp_path: Path) -> None:
    path = make_flac(
        tmp_path / "b.flac",
        tags={
            "title": "Duet",
            "artist": ["Singer A", "Singer B"],
            "albumartist": "Singer A",
            "album": "Together",
            "tracknumber": "2",
            "tracktotal": "9",
            "date": "1999",
            "genre": ["Pop", "Soul"],
            "musicbrainz_trackid": "b1a9c0e9-d987-4042-ae91-78d6a3267d69",
            "itunesadvisory": "1",
        },
        picture=png_bytes(),
    )
    meta = read_metadata(path)
    assert meta.artists == ["Singer A", "Singer B"]
    assert meta.genres == ["Pop", "Soul"]
    assert (meta.track_number, meta.track_total, meta.year) == (2, 9, 1999)
    assert meta.explicit is True
    assert meta.codec == "flac"
    assert meta.lossless
    assert meta.sample_rate_hz == 96000
    assert meta.bit_depth == 24
    assert meta.duration_ms == 4000
    assert meta.mb_recording_id == "b1a9c0e9-d987-4042-ae91-78d6a3267d69"
    assert meta.picture is not None


def test_read_wav(tmp_path: Path) -> None:
    meta = read_metadata(make_wav(tmp_path / "c.wav"))
    assert meta.codec == "pcm"
    assert meta.lossless
    assert meta.title == "Wave"
    assert meta.artists == ["Wave Artist"]


def test_unreadable_file(tmp_path: Path) -> None:
    path = tmp_path / "broken.mp3"
    path.write_bytes(b"this is not audio at all" * 10)
    with pytest.raises(UnreadableAudio):
        read_metadata(path)


@pytest.mark.parametrize("maker", [make_wav, make_flac, make_mp3])
def test_write_tags_in_each_format(tmp_path: Path, maker: object) -> None:
    # WAV carries ID3 tags without mutagen's easy interface: downloads of the Internet Archive's WAV originals
    # failed with "not a Frame instance" until frames were written directly.
    path = maker(tmp_path / f"track.{maker.__name__.removeprefix('make_')}")  # type: ignore[operator, attr-defined]
    assert write_tags(path, {"title": "Anthem Spin (Funk House)", "artist": "Nver Avetyan",
                             "album": "Royalty Free Music", "albumartist": "Nver Avetyan", "tracknumber": "3/12",
                             "website": "https://archive.org/details/royalty-free-music"})  # fmt: skip
    meta = read_metadata(path)
    assert (meta.title, meta.artists, meta.album) == (
        "Anthem Spin (Funk House)",
        ["Nver Avetyan"],
        "Royalty Free Music",
    )
    assert (meta.album_artists, meta.track_number, meta.track_total) == (["Nver Avetyan"], 3, 12)
