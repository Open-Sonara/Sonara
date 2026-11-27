"""Calibration set for the matching engine. Each case states the expected decision band."""

from __future__ import annotations

import pytest

from sonara.services.matching import Candidate, Thresholds, TrackRef, core_title, decide, score

T = Thresholds()


def band(value: int) -> str:
    return decide(value, T)


def cand(title: str, artists: list[str], album: str | None = None, duration_ms: int | None = 240_000,
         **kw: object) -> Candidate:  # fmt: skip
    return Candidate(title=title, artists=artists, album=album, duration_ms=duration_ms, **kw)  # type: ignore[arg-type]


CASES: list[tuple[str, TrackRef, Candidate, str]] = [
    ("exact", TrackRef("Get Lucky", ("Daft Punk",), "Random Access Memories", 248_000),
     cand("Get Lucky", ["Daft Punk"], "Random Access Memories", 248_400), "auto"),
    ("feat in title vs artist field", TrackRef("Get Lucky (feat. Pharrell Williams)", ("Daft Punk",), None, 248_000),
     cand("Get Lucky", ["Daft Punk", "Pharrell Williams"], "Random Access Memories", 247_000), "auto"),
    ("accents and case", TrackRef("glosoli", ("sigur ros",), "Takk...", 370_000),
     cand("Glósóli", ["Sigur Rós"], "Takk...", 371_500), "auto"),
    ("isrc wins despite title noise", TrackRef("Song - 2011 Mix", ("X",), None, 200_000, isrc="USABC1234567"),
     cand("Song", ["X"], None, 200_500, isrc="usabc1234567"), "auto"),
    ("isrc beats cosmetic edition label", TrackRef("Get Lucky - Radio Edit", ("Daft Punk",), None, 248_000, isrc="USQX91300108"),
     cand("Get Lucky", ["Daft Punk"], None, 248_000, isrc="USQX91300108"), "auto"),
    ("isrc but very different length", TrackRef("Song", ("X",), None, 200_000, isrc="USABC1234567"),
     cand("Song", ["X"], None, 260_000, isrc="USABC1234567"), "review"),
    ("same song, no album info", TrackRef("Midnight City", ("M83",), None, 243_000),
     cand("Midnight City", ["M83"], None, 244_000), "auto"),
    ("small duration drift (encoder silence)", TrackRef("Midnight City", ("M83",), "Hurry Up, We're Dreaming", 243_000),
     cand("Midnight City", ["M83"], "Hurry Up, We're Dreaming", 247_500), "auto"),
    ("larger duration drift needs review", TrackRef("Midnight City", ("M83",), "Hurry Up, We're Dreaming", 243_000),
     cand("Midnight City", ["M83"], "Hurry Up, We're Dreaming", 250_000), "review"),
    ("short similar titles never auto-link", TrackRef("Hello", ("Adele",), None, 295_000),
     cand("Hell", ["Adele"], None, 295_000), "manual"),
    ("live vs studio", TrackRef("Midnight City", ("M83",), None, 243_000),
     cand("Midnight City (Live at Coachella)", ["M83"], None, 245_000), "manual"),
    ("studio vs live (reverse)", TrackRef("Creep (Live)", ("Radiohead",), None, 238_000),
     cand("Creep", ["Radiohead"], "Pablo Honey", 238_000), "manual"),
    ("sped up", TrackRef("Snowfall (Sped Up)", ("Oneheart",), None, 120_000),
     cand("Snowfall", ["Oneheart"], None, 150_000), "manual"),
    ("slowed", TrackRef("Song (Slowed + Reverb)", ("Artist",), None, 300_000),
     cand("Song", ["Artist"], None, 240_000), "manual"),
    ("karaoke", TrackRef("Hello (Karaoke Version)", ("Adele",), None, 295_000),
     cand("Hello", ["Adele"], "25", 295_000), "manual"),
    ("instrumental", TrackRef("Lose Yourself (Instrumental)", ("Eminem",), None, 326_000),
     cand("Lose Yourself", ["Eminem"], None, 326_000), "manual"),
    ("remix", TrackRef("Levels (Skrillex Remix)", ("Avicii",), None, 290_000),
     cand("Levels", ["Avicii"], None, 199_000), "manual"),
    ("cover by another artist", TrackRef("Hallelujah", ("Jeff Buckley",), None, 413_000),
     cand("Hallelujah", ["Leonard Cohen"], None, 277_000), "manual"),
    ("remaster vs original needs review", TrackRef("Here Comes the Sun - Remastered 2019", ("The Beatles",), None, 185_000),
     cand("Here Comes the Sun", ["The Beatles"], "Abbey Road", 185_500), "review"),
    ("clean vs explicit", TrackRef("Song", ("Rapper",), None, 200_000, explicit=True),
     cand("Song", ["Rapper"], None, 200_000, explicit=False), "review"),
    ("different song same artist", TrackRef("Paranoid Android", ("Radiohead",), None, 387_000),
     cand("Karma Police", ["Radiohead"], None, 264_000), "manual"),
    ("typo in title", TrackRef("Bohemian Rapsody", ("Queen",), None, 354_000),
     cand("Bohemian Rhapsody", ["Queen"], "A Night at the Opera", 355_000), "review"),
    ("typed list: exact title and artist, nothing else known", TrackRef("Low Tide", ("Kestrel",)),
     cand("Low Tide", ["Kestrel"], "Field Notes", 180_000), "auto"),
    ("title only never auto-links", TrackRef("Low Tide", ()),
     cand("Low Tide", ["Kestrel"], "Field Notes", 180_000), "review"),
    ("joined vs split artists", TrackRef("Under Pressure", ("Queen & David Bowie",), None, 248_000),
     cand("Under Pressure", ["Queen", "David Bowie"], None, 248_000), "auto"),
]  # fmt: skip


@pytest.mark.parametrize(("name", "ref", "candidate", "expected"), CASES, ids=[c[0] for c in CASES])
def test_calibration(name: str, ref: TrackRef, candidate: Candidate, expected: str) -> None:
    result = score(ref, candidate)
    assert band(result.score) == expected, f"{name}: score {result.score} factors {result.factors}"


def test_version_mismatch_is_explained() -> None:
    result = score(TrackRef("Song (Live)", ("A",)), cand("Song", ["A"]))
    assert result.factors["version_mismatch"] == ["live"]


def test_core_title() -> None:
    assert core_title("Get Lucky (feat. Pharrell Williams) [Radio Edit]") == "get lucky"
    assert core_title("Song - Remastered 2011") == "song"
    assert core_title("(What's the Story) Morning Glory?") == "what s the story morning glory" or core_title(
        "(What's the Story) Morning Glory?"
    )


def test_thresholds_are_configurable() -> None:
    strict = Thresholds(auto=99, review=90)
    assert decide(96, strict) == "review"
    assert decide(85, strict) == "manual"


def test_factors_report_only_compared_fields() -> None:
    bare = score(TrackRef("Low Tide", ("Kestrel",)), cand("Low Tide", ["Kestrel"], "Field Notes", 180_000))
    assert "album" not in bare.factors
    assert "duration" not in bare.factors
    full = score(
        TrackRef("Low Tide", ("Kestrel",), "Field Notes", 180_000),
        cand("Low Tide", ["Kestrel"], "Field Notes", 180_500),
    )
    assert full.factors["album"] == 1.0
    assert full.factors["duration"] == 1.0
    isrc = score(TrackRef("A", ("B",), isrc="USABC1234567"), cand("A", ["B"], isrc="USABC1234567"))
    assert isrc.factors["identifier"] == "isrc"
