from __future__ import annotations

import pytest

from sonara.providers.acquisition.base import InvalidSource
from sonara.providers.acquisition.youtube import guess_artist_title, parse_source
from sonara.providers.acquisition.ytdlp import YtDlpProvider, _parse_progress
from sonara.services.library.organize import render, template_values, unique_path

VID = "dQw4w9WgXcQ"
PL = "PLFgquLnL59alCl_2TQvOiD5Vgm1hCaGSI"


@pytest.mark.parametrize(
    ("url", "kind", "ident"),
    [
        (f"https://www.youtube.com/watch?v={VID}", "video", VID),
        (f"youtube.com/watch?v={VID}&t=42s", "video", VID),
        (f"https://youtu.be/{VID}?si=abc", "video", VID),
        (f"https://music.youtube.com/watch?v={VID}&feature=share", "video", VID),
        (f"https://www.youtube.com/shorts/{VID}", "video", VID),
        (f"https://www.youtube.com/playlist?list={PL}", "playlist", PL),
        (f"https://m.youtube.com/watch?v={VID}&list={PL}", "video", VID),
        ("https://www.youtube.com/channel/UC38IQsAvIsxxjztdMZQtwHA", "channel", "UC38IQsAvIsxxjztdMZQtwHA"),
        ("https://www.youtube.com/@SomeArtist", "channel", "@SomeArtist"),
    ],
)
def test_parse_valid_sources(url: str, kind: str, ident: str) -> None:
    ref = parse_source(url)
    assert (ref.kind, ref.id) == (kind, ident)
    assert ref.canonical_url.startswith("https://www.youtube.com/")


def test_watch_with_list_can_prefer_playlist() -> None:
    assert (
        parse_source(f"https://www.youtube.com/watch?v={VID}&list={PL}", prefer="playlist").kind == "playlist"
    )


@pytest.mark.parametrize(
    "url",
    [
        "https://example.com/watch?v=dQw4w9WgXcQ",
        "https://youtube.com.evil.example/watch?v=dQw4w9WgXcQ",
        "https://user:pass@www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://www.youtube.com:8443/watch?v=dQw4w9WgXcQ",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "ftp://www.youtube.com/watch?v=dQw4w9WgXcQ",
        "https://www.youtube.com/watch?v=--exec=rm",
        "https://www.youtube.com/watch?v=short",
        "https://www.youtube.com/watch?v=dQw4w9WgXcQ extra",
        "https://169.254.169.254/latest/meta-data",
        "https://www.youtube.com/channel/not-a-channel",
        "",
    ],
)
def test_parse_rejects_unsafe_or_foreign_urls(url: str) -> None:
    with pytest.raises(InvalidSource):
        parse_source(url)


@pytest.mark.parametrize(
    ("title", "uploader", "expected"),
    [
        ("Daft Punk - Get Lucky (Official Video)", "DaftPunkVEVO", ("Daft Punk", "Get Lucky")),
        ("Get Lucky", "Daft Punk - Topic", ("Daft Punk", "Get Lucky")),
        ("Midnight City [Official Audio]", "M83VEVO", ("M83", "Midnight City")),
        # §48.4: an uploader is never taken for the performer; with no artist named it is unknown.
        ("Song | Lyrics", "Some Channel", (None, "Song")),
        ("Sweet but Psycho (Nightcore)", "Nightcore Venyx", (None, "Sweet but Psycho (Nightcore)")),
    ],
)
def test_guess_artist_title(title: str, uploader: str, expected: tuple[str | None, str]) -> None:
    assert guess_artist_title(title, uploader) == expected


def test_guess_artist_title_uses_structured_artists() -> None:
    # yt-dlp's artist/creator fields name the performer even when the title doesn't.
    assert guess_artist_title("Neon Rain", "Some Channel", artist="Nova Lines, Guest") == (
        "Nova Lines",
        "Neon Rain",
    )
    assert guess_artist_title("Nova Lines - Neon Rain", "x", artist="Nova Lines") == (
        "Nova Lines",
        "Neon Rain",
    )
    assert guess_artist_title("Neon Rain - Live", "x", artist="Nova Lines") == (
        "Nova Lines",
        "Neon Rain - Live",
    )


def test_error_classification() -> None:
    p = YtDlpProvider()
    assert p._classify("ERROR: [youtube] abc: Video unavailable. This video is private").kind == "unavailable"
    assert p._classify("ERROR: Sign in to confirm your age").kind == "unavailable"
    assert p._classify("ERROR: Unable to download webpage: <urlopen error timed out>").kind == "transient"
    assert p._classify("ERROR: HTTP Error 429: Too Many Requests").kind == "transient"
    assert p._classify("ERROR: something odd").kind == "internal"
    # YouTube refusing a data-centre address; yt-dlp's cookie advice isn't passed on.
    bot = p._classify(
        "ERROR: [youtube] abcdefghijk: Sign in to confirm you’re not a bot. Use --cookies-from-browser"  # noqa: RUF001 - yt-dlp writes a typographic apostrophe
    )
    assert bot.kind == "unavailable" and "refusing this server" in str(bot) and "cookies" not in str(bot)


def test_progress_parsing() -> None:
    p = _parse_progress("SONARA-PROGRESS 1048576 4194304 NA 524288.5 6\n")
    assert (p.downloaded_bytes, p.total_bytes, p.eta_s) == (1048576, 4194304, 6)
    q = _parse_progress("SONARA-PROGRESS 100 NA 2000 NA NA")
    assert (q.total_bytes, q.speed_bps, q.eta_s) == (2000, None, None)


def test_render_template() -> None:
    t = "{album_artist}/{album}/{disc_track} - {title}"
    values = template_values(
        artist="AC/DC", album_artist=None, album=None, title="Back in Black?", track=None
    )
    assert render(t, values, ".m4a") == "AC_DC/Singles/Back in Black_.m4a"
    multi = template_values(
        artist="A", album_artist="VA", album="Mix", title="T", disc=2, total_discs=2, track=3
    )
    assert render(t, multi, "mp3") == "VA/Mix/2-03 - T.mp3"
    assert render("{artist}/{year} - {album}/{track} {title}", template_values(
        artist="X", album_artist=None, album="Y", title="Z"), "flac") == "X/Y/Z.flac"  # fmt: skip


def test_unique_path(tmp_path) -> None:  # type: ignore[no-untyped-def]
    (tmp_path / "A").mkdir()
    (tmp_path / "A" / "song.mp3").write_bytes(b"")
    assert unique_path(tmp_path, "A/song.mp3") == "A/song (2).mp3"
    assert unique_path(tmp_path, "A/other.mp3") == "A/other.mp3"


def test_demo_playlist_item_is_exempt_from_the_archive_license_rule(monkeypatch: pytest.MonkeyPatch) -> None:
    # The operator chose SONARA_DEMO_PLAYLIST, so its own item downloads without an open license.
    from sonara.core.config import get_settings
    from sonara.providers.acquisition.base import SourceRef
    from sonara.services.acquisition import _demo_playlist_item

    settings = get_settings()
    moth = SourceRef(
        "internet_archive",
        "track",
        "night_tapes/02 Moth.mp3",
        "https://archive.org/download/night_tapes/02%20Moth.mp3",
    )
    monkeypatch.setattr(settings, "demo_mode", True)
    monkeypatch.setattr(settings, "demo_playlist", "https://archive.org/details/night_tapes")
    assert _demo_playlist_item(moth)
    monkeypatch.setattr(settings, "demo_playlist", "https://archive.org/details/other_item")
    assert not _demo_playlist_item(moth)
    monkeypatch.setattr(settings, "demo_playlist", "https://archive.org/details/night_tapes")
    monkeypatch.setattr(settings, "demo_mode", False)
    assert not _demo_playlist_item(moth)


def test_search_completes_youtube_music_results(monkeypatch: pytest.MonkeyPatch) -> None:
    """YouTube Music's search names neither artist nor length: its hits are completed (from the regular results or
    one lookup each) and regular results follow, so a search can be scored at all."""
    from sonara.providers.acquisition.base import AcquisitionError, MediaInfo, SourceRef
    from sonara.providers.acquisition.youtube import video

    music = [{"id": "aaaaaaaaaaa", "title": "Sweet but Psycho"}, {"id": "bbbbbbbbbbb", "title": "So Am I"},
             {"id": "ccccccccccc", "title": "Sweet but Psycho (Originally Performed by Ava Max)"},
             {"id": "ddddddddddd", "title": "Sweet but Psycho"}, {"id": "eeeeeeeeeee", "title": "Sweet but Psycho"}]  # fmt: skip
    regular = [{"id": "ddddddddddd", "title": "Ava Max - Sweet but Psycho (Lyrics)", "channel": "Lyrics Channel",
                "channel_id": "UC1", "duration": 188},
               {"id": "fffffffffff", "title": "Ava Max - Sweet but Psycho [Official Music Video]", "channel": "Ava Max",
                "channel_id": "UC2", "duration": 208}]  # fmt: skip
    asked: list[str] = []

    def run_json(self: YtDlpProvider, args: list[str], workdir: object) -> dict[str, object]:
        source = args[-1]
        asked.append(source)
        return {"entries": music if source.startswith("https://music.youtube.com/search") else regular}

    def describe(self: YtDlpProvider, ref: SourceRef) -> MediaInfo:
        if ref.id == "eeeeeeeeeee":
            raise AcquisitionError("Video unavailable", "unavailable")
        return MediaInfo(ref=ref, title="Sweet but Psycho", uploader="Ava Max", duration_s=187, artist="Ava Max",
                         track="Sweet but Psycho", album="Heaven & Hell")  # fmt: skip

    looked_up: list[str] = []
    monkeypatch.setattr(YtDlpProvider, "_run_json", run_json)
    monkeypatch.setattr(
        YtDlpProvider, "describe", lambda self, ref: looked_up.append(ref.id) or describe(self, ref)
    )
    found = YtDlpProvider().search("Ava Max Sweet but Psycho", limit=6)
    assert len(asked) == 2 and "ytsearch6:Ava Max Sweet but Psycho" in asked
    # Hits whose title isn't in the query aren't looked up; the one the regular results have needs no lookup.
    assert sorted(looked_up) == ["aaaaaaaaaaa", "eeeeeeeeeee"]
    assert [(m.ref.id, m.artist or m.uploader, m.duration_s) for m in found] == [
        ("aaaaaaaaaaa", "Ava Max", 187), ("ddddddddddd", "Lyrics Channel", 188), ("fffffffffff", "Ava Max", 208)]  # fmt: skip
    assert found[0].album == "Heaven & Hell" and found[0].ref == video("aaaaaaaaaaa")


def test_subscriptions_imports_and_catalog_never_name_the_uploader(monkeypatch: pytest.MonkeyPatch) -> None:
    """§48.4 in every path that reads YouTube items without structured metadata."""
    from sonara.providers.acquisition import registry
    from sonara.providers.acquisition.base import MediaInfo
    from sonara.providers.acquisition.youtube import video
    from sonara.providers.catalog.base import Ref
    from sonara.providers.catalog.others import YouTube
    from sonara.services import subscriptions
    from sonara.services.imports import find

    item = MediaInfo(
        ref=video("aaaaaaaaaaa"), title="Neon Rain (Official Audio)", uploader="Lyric Hub", duration_s=200
    )
    assert subscriptions._metadata(item) == ("Neon Rain", [])
    assert find._candidate(item).artists == []

    class Stub:
        def describe(self, ref: object) -> MediaInfo:
            return item

    monkeypatch.setattr(registry, "get", lambda provider_id: Stub())
    fetched = YouTube().fetch(Ref("youtube", "track", "aaaaaaaaaaa", "https://youtu.be/aaaaaaaaaaa"))
    assert fetched.tracks[0].artists == [] and fetched.tracks[0].title == "Neon Rain"
    topic = MediaInfo(ref=video("aaaaaaaaaaa"), title="Neon Rain", uploader="Nova Lines - Topic")
    assert subscriptions._metadata(topic) == ("Neon Rain", ["Nova Lines"])
