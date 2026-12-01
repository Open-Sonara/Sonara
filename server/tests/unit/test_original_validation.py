"""Phase 33: validating original candidates and other versions (pure functions)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

from sonara.providers.catalog.base import ExternalTrack
from sonara.services.external_discovery import originals, reverse
from sonara.services.external_discovery.policy import Policy


def _track(title: str, seconds: int, *, isrc: str | None = None, year: int | None = None) -> Any:
    return SimpleNamespace(title=title, duration_ms=seconds * 1000, isrc=isrc, release_year=year, album=None)


def _ext(title: str, artist: str, seconds: int | None = 200, **kw: Any) -> ExternalTrack:
    return ExternalTrack(provider="deezer", id=title + artist, title=title, artists=[artist],
                         duration_ms=seconds * 1000 if seconds else None, **kw)  # fmt: skip


def test_length_fits_each_kind_of_version() -> None:
    fits = originals.length_fits
    assert fits({"nightcore"}, 160_000, 200_000) == (True, 1.25)  # 1.25x faster: the original is 1.25x longer
    assert fits({"nightcore"}, 160_000, 300_000)[0] is False  # nearly twice as long: not the source
    assert fits({"nightcore"}, 160_000, 150_000)[0] is False  # shorter than the sped-up edit
    assert fits({"slowed_reverb"}, 250_000, 200_000)[0] is True
    assert fits({"slowed"}, 200_000, 260_000)[0] is False
    assert fits({"8d_audio"}, 200_000, 203_000)[0] is True
    assert fits({"extended_mix"}, 400_000, 210_000)[0] is True
    assert fits({"cover"}, 200_000, 600_000)[0] is False and fits({"cover"}, 200_000, 260_000)[0] is True
    assert fits({"nightcore"}, None, 200_000) == (None, None)


def test_assess_validates_artist_markers_length_isrc_and_year() -> None:
    nightcore = _track("Shooting Stars (Nightcore)", 160, isrc="QZAAA2000001", year=2020)
    credit = originals.Identity(title="Shooting Stars", artist="Bag Raiders", source="credit")
    good = originals.assess(
        _ext("Shooting Stars", "Bag Raiders", release_year=2009), credit, nightcore, {"nightcore"}
    )
    assert good is not None and good.confidence == 0.92  # 0.85 + length fits (0.05) + released before (0.02)
    assert good.evidence["length_ratio"] == 1.25 and {r["code"] for r in good.reasons} >= {"artist", "length"}
    assert originals.assess(_ext("Shooting Stars", "Someone Else"), credit, nightcore, {"nightcore"}) is None
    assert (
        originals.assess(_ext("Shooting Stars (Nightcore)", "Bag Raiders"), credit, nightcore, {"nightcore"})
        is None
    )
    assert (
        originals.assess(_ext("Shooting Stars", "Bag Raiders", 320), credit, nightcore, {"nightcore"}) is None
    )
    # Its own ISRC: the version listed again, not its original.
    assert (
        originals.assess(
            _ext("Shooting Stars", "Bag Raiders", isrc="QZAAA2000001"), credit, nightcore, {"nightcore"}
        )
        is None
    )
    newer = originals.assess(
        _ext("Shooting Stars", "Bag Raiders", release_year=2023), credit, nightcore, {"nightcore"}
    )
    assert (
        newer is not None
        and newer.confidence < good.confidence
        and any(r["code"] == "year" for r in newer.reasons)
    )
    # MusicBrainz names the parent recording: its ISRC confirms a candidate.
    mb = originals.Identity(
        title="Shooting Stars", artist="Bag Raiders", source="musicbrainz", isrcs=frozenset({"AUXX10900001"})
    )
    sure = originals.assess(
        _ext("Shooting Stars", "Bag Raiders", isrc="AUXX10900001"), mb, nightcore, {"nightcore"}
    )
    assert sure is not None and sure.confidence >= 0.97 and sure.evidence["isrc"] == "AUXX10900001"


def test_title_only_candidates_are_capped_and_covers_need_a_direct_source() -> None:
    nightcore = _track("Shooting Stars (Nightcore)", 160)
    nobody = originals.Identity(title="Shooting Stars", artist=None, source="none")
    guess = originals.assess(_ext("Shooting Stars", "Anyone"), nobody, nightcore, {"nightcore"})
    assert guess is not None and guess.confidence <= originals.TITLE_ONLY_CAP and not nobody.established
    cover = _ext("Shooting Stars (Cover)", "Cover Kid")
    assert (
        originals.assess(
            cover, originals.Identity("Shooting Stars", "Cover Kid", "credit"), nightcore, {"nightcore"}
        )
        is None
    )
    direct = originals.Identity("Shooting Stars", "Cover Kid", "cover_artist", accepts=frozenset({"cover"}))
    found = originals.assess(cover, direct, nightcore, {"nightcore", "cover"})
    assert found is not None and found.slugs == {"cover"}


def test_musicbrainz_parent_parsing() -> None:
    data = {"relations": [
        {"type": "remix", "target-type": "recording", "direction": "backward", "recording": {"id": "remixed-later"}},
        {"type": "edit", "target-type": "recording", "direction": "forward", "recording": {"id": "the-source"}},
    ]}  # fmt: skip
    assert originals.parent_recording_id(data) == "the-source"
    assert originals.parent_recording_id({"relations": []}) is None
    parsed = originals.parse_mb_recording({"id": "x", "title": "Song", "artist-credit": [{"name": "Artist"}],
                                           "isrcs": ["usabc1234567"], "length": 201000, "first-release-date": "1984-05"})  # fmt: skip
    assert parsed == {"id": "x", "title": "Song", "artist": "Artist", "isrcs": ["USABC1234567"], "length_ms": 201000,
                      "year": 1984}  # fmt: skip


def test_reverse_discovery_checks_the_artist_and_every_type() -> None:
    original = _track("Open Road", 200)
    seed = reverse.Seed(original, "Open Road", "Highway Band")
    # A nightcore of another song called "Open Road" (nothing names Highway Band) is not offered.
    assert (
        reverse.assess(_ext("Open Road (Nightcore)", "NC Channel", 160), seed, "nightcore", "nightcore")
        is None
    )
    named = reverse.assess(
        _ext("Nightcore - Open Road [Highway Band]", "NC Channel", 160), seed, "nightcore", "nightcore"
    )
    assert named is not None and named.confidence == 0.85  # named in the title, and the length fits
    credited = reverse.assess(_ext("Open Road (Remix)", "Highway Band", 230), seed, "remix", "remix")
    assert credited is not None and credited.confidence == 0.8
    # Too long for a nightcore of a 200 s song.
    assert (
        reverse.assess(
            _ext("Open Road (Nightcore) [Highway Band]", "NC", 260), seed, "nightcore", "nightcore"
        )
        is None
    )
    # Types the old list ignored are searched by their own words.
    types = {
        "music_box": SimpleNamespace(name="Music box arrangement"),
        "module_chill": SimpleNamespace(name="Chillstep"),
    }
    assert reverse.keyword("music_box", types) == "music box" and reverse.keyword("mashup", types) == "mashup"
    assert (
        reverse.keyword("module_chill", types) == "chillstep" and reverse.keyword("original", types) is None
    )
    box = reverse.assess(
        _ext("Open Road (Music Box) - Highway Band", "Lullaby Box", 180), seed, "music_box", "music box"
    )
    assert box is not None
    assert reverse.has_type("Open Road (Chillstep Edit)", "module_chill", "chillstep")
    assert not reverse.has_type("Chillstep Open Road", "module_chill", "chillstep")


def test_policy_modes_exclusions_and_overrides() -> None:
    p = Policy(mode="suggest", overrides={"nightcore": "auto", "live": "disabled"}, excluded={"karaoke"})
    assert p.mode_for({"nightcore"}) == "auto" and p.mode_for({"live"}) == "disabled"
    assert p.mode_for({"cover"}) == "suggest" and p.any_automatic
    assert p.automatic_mode({"nightcore", "karaoke"}) == "suggest"  # an excluded type is never acted on
    assert p.automatic_mode({"nightcore"}, {"karaoke"}) == "suggest"
    assert not Policy(mode="suggest", overrides={"live": "disabled"}).any_automatic
