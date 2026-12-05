"""Sonara Watch (Phase 37) music videos and external playlists without a database: classification and the filters
(shorts, interviews, promos, teasers, reactions, kinds, the person's words, durations), the channel feed parser on a
recorded answer (and refusing DTDs and entities), and the playlist helpers."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest

from sonara.core.errors import ValidationFailed
from sonara.services.watch import playlists, videos

FEED = Path(__file__).resolve().parents[1] / "fixtures" / "youtube_channel_feed.xml"


@pytest.mark.parametrize(
    ("title", "duration", "description", "expected"),
    [
        ("Kestrel - Low Tide (Official Video)", None, None, ("official", None)),
        ("Kestrel - Low Tide (Official Music Video)", 215, None, ("official", None)),
        ("Kestrel - Low Tide [MV]", None, None, ("official", None)),
        ("Kestrel - Low Tide (Lyric Video)", None, None, ("lyric", None)),
        ("Kestrel - Low Tide (Official Lyric Video)", None, None, ("lyric", None)),
        ("Kestrel - Low Tide (Official Visualizer)", None, None, ("visualizer", None)),
        ("Kestrel - Low Tide (Acoustic Version)", None, None, ("acoustic", None)),
        ("Kestrel - Low Tide (Unplugged)", None, None, ("acoustic", None)),
        ("Kestrel - Harbour Lights (Live at Paradiso)", None, None, ("live", None)),
        ("Kestrel - Harbour Lights - Live", None, None, ("live", None)),
        ("Live Your Life (Official Video)", None, None, ("official", None)),  # a song title, not a live video
        ("Kestrel - Low Tide (Alternate Video)", None, None, ("alternate", None)),
        ("Kestrel - Low Tide (Director's Cut)", None, None, ("alternate", None)),
        ("Kestrel - Low Tide (Official Audio)", None, None, (None, None)),
        ("Low Tide out now! #shorts", None, None, (None, "short")),
        ("Low Tide out now!", None, "Out now #Shorts", (None, "short")),
        ("Low Tide (Official Video)", 45, None, ("official", "short")),
        ("Kestrel talks about Shorelines | Interview", None, None, (None, "interview")),
        ("Kestrel Q&A with fans", None, None, (None, "interview")),
        ("Shorelines (Official Teaser)", None, None, (None, "teaser")),
        ("Shorelines - Official Trailer", None, None, (None, "teaser")),
        ("Making of Shorelines - Behind the Scenes", None, None, (None, "promo")),
        ("Shorelines tour dates announcement", None, None, (None, "promo")),
        ("Producer reacts to Low Tide", None, None, (None, "reaction")),
        ("Low Tide (Official Video) REACTION", None, None, ("official", "reaction")),
    ],
)
def test_classification(title: str, duration: float | None, description: str | None,
                        expected: tuple[str | None, str | None]) -> None:  # fmt: skip
    assert videos.classify(title, duration=duration, description=description) == expected


def test_filters_are_validated_and_applied() -> None:
    assert videos._filters({}) == {}
    normalized = videos._filters({"kinds": ["live", "official", "live"], "exclude": ["short"], "policy": "wishlist",
                                  "exclude_words": [" Remix ", "8D"], "min_duration": 90, "max_duration": 600})  # fmt: skip
    assert normalized == {"kinds": ["official", "live"], "exclude": ["short"], "policy": "wishlist",
                          "exclude_words": ["8d", "remix"], "min_duration": 90, "max_duration": 600}  # fmt: skip
    for bad in ({"kinds": ["karaoke"]}, {"exclude": ["covers"]}, {"policy": "everything"}, {"min_duration": -1},
                {"min_duration": 300, "max_duration": 200}, {"exclude_words": ["x" * 41]}, {"surprise": True},
                {"min_duration": True}):  # fmt: skip
        with pytest.raises(ValidationFailed):
            videos._filters(bad)

    default: dict[str, object] = {}
    # every exclusion applies by default; kinds: anything, unclassified included
    assert videos._passes(default, "Low Tide (Official Video)", "official", None, None)
    assert videos._passes(default, "Low Tide (Official Audio)", None, None, None)
    for excluded in videos.EXCLUDED:
        assert not videos._passes(default, "x", None, excluded, None)
    # a person can keep interviews, and choose kinds
    keep_interviews = {"exclude": ["short", "promo", "teaser", "reaction"]}
    assert videos._passes(keep_interviews, "Interview", None, "interview", None)
    assert not videos._passes({"kinds": ["official"]}, "Low Tide (Lyric Video)", "lyric", None, None)
    assert not videos._passes({"kinds": ["official"]}, "Low Tide", None, None, None)
    # their own words, and durations when one is known
    assert not videos._passes({"exclude_words": ["remix"]}, "Low Tide (Remix) [Official Video]", "official", None,
                              None)  # fmt: skip
    assert not videos._passes({"min_duration": 90}, "Low Tide", "official", None, 80)
    assert videos._passes(
        {"min_duration": 90}, "Low Tide", "official", None, None
    )  # the feed has no durations
    assert not videos._passes({"max_duration": 600}, "Low Tide (Live)", "live", None, 3600)


def test_channel_feed_parses_a_recorded_answer() -> None:
    feed = videos.parse_feed(FEED.read_bytes())
    assert feed.channel_id == "UCkestrelkestrelkestrel1" and feed.title == "Kestrel"
    assert [e.video_id for e in feed.entries] == ["offic1al001", "lyr1cvideo1", "short000001", "intervi3w01",
                                                  "tea5er00001", "be5hind0001", "l1veat00001", "old00000001"]  # fmt: skip
    first = feed.entries[0]
    assert first.title == "Kestrel - Low Tide (Official Video)"
    assert first.published is not None and first.published.isoformat() == "2026-12-04T15:00:00+00:00"
    # markup in descriptions is stripped to text
    assert first.description == "Low Tide, from the album Shorelines. Directed by someone."
    shorts = [e.video_id for e in feed.entries if e.short]
    assert shorts == ["short000001"]  # linked as a Short
    # the cached copy on the reference round-trips
    again = videos.FeedEntry.from_cache(first.cached())
    assert again is not None and (again.video_id, again.title, again.published) == (first.video_id, first.title,
                                                                                     first.published)  # fmt: skip
    assert videos.FeedEntry.from_cache({"id": "../../etc", "title": "x"}) is None


@pytest.mark.parametrize(
    "content",
    [
        b'<?xml version="1.0"?><!DOCTYPE feed [<!ENTITY a "aaaaaaaaaa"><!ENTITY b "&a;&a;&a;&a;">]>'
        b'<feed xmlns="http://www.w3.org/2005/Atom"><title>&b;</title></feed>',
        b'<?xml version="1.0"?><!DOCTYPE feed [<!ENTITY x SYSTEM "file:///etc/passwd">]>'
        b'<feed xmlns="http://www.w3.org/2005/Atom"><title>&x;</title></feed>',
        b"<html><body>not a feed</body></html>",
        b"not xml at all",
    ],
)
def test_channel_feed_refuses_entities_and_other_documents(content: bytes) -> None:
    with pytest.raises(videos.ChannelFeedError):
        videos.parse_feed(content)


def test_playlist_helpers() -> None:
    assert playlists.metadata_hash("Afterglow", ["Nova Lines"], None) == playlists.metadata_hash(
        "Afterglow", ["Nova Lines"], None
    )
    assert playlists.metadata_hash("Afterglow", ["Nova Lines"], None) != playlists.metadata_hash(
        "Afterglow (Remastered)", ["Nova Lines"], None
    )
    a = SimpleNamespace(title="Low Tide", artists=["Kestrel"])
    b = SimpleNamespace(title="low tide", artists=["KESTREL", "Guest"])
    c = SimpleNamespace(title="Low Tide", artists=["Someone Else"])
    assert playlists.same_song(a, b) and not playlists.same_song(a, c)  # type: ignore[arg-type]
    assert playlists.summary({"added": 3, "removed": 1, "reordered": 0, "replaced": 1}) == (
        "3 added, 1 removed, 1 replaced"
    )
    # what each provider allows is said plainly; Spotify only reads your own and collaborative playlists
    assert "own or collaborate" in (playlists.LIMITS["spotify"] or "")
    assert "Public Deezer playlists" in playlists.LIMITS["deezer"]
