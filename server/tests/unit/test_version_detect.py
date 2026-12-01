"""Version detection from titles, tags and MusicBrainz relationships; tempo-adjusted comparisons."""

from __future__ import annotations

import uuid

import pytest

from sonara.services.versions import detect, prefs
from sonara.services.versions.service import parse_mb_relations


@pytest.mark.parametrize(
    ("title", "types"),
    [
        ("Song (Nightcore)", {"nightcore"}),
        ("Nightcore - Song", {"nightcore"}),
        ("Song [Sped Up]", {"sped_up"}),
        ("Song (Slowed + Reverb)", {"slowed_reverb"}),
        ("Song (slowed & reverb)", {"slowed_reverb"}),
        ("Song (Slowed Down)", {"slowed"}),
        ("Song (Acoustic Cover)", {"acoustic", "cover"}),
        ("Song (Piano Version)", {"piano"}),
        ("Song (Live)", {"live"}),
        ("Song (Live at Wembley 1986)", {"live"}),
        ("Song (Remix)", {"remix"}),
        ("Song (DJ Snake Remix)", {"remix"}),
        ("Song (Instrumental)", {"instrumental"}),
        ("Song (8D Audio)", {"8d_audio"}),
        ("Song (2026 Remaster)", {"remastered"}),
        ("Song - Remastered 2011", {"remastered"}),
        ("Song (Extended Mix)", {"extended_mix"}),
        ("Song (Radio Edit)", {"radio_edit"}),
        ("Song (Original Mix)", {"original"}),
        ("Song (Lo-Fi)", {"lofi"}),
        ("Song (8-bit)", {"chiptune"}),
        ("Song (Music Box)", {"music_box"}),
        ("Song (Orchestral Version)", {"orchestral"}),
        ("Song (A Cappella)", {"vocal_arrangement"}),
        ("Song (Karaoke Version)", {"karaoke"}),
        ("Song (Clean)", {"clean"}),
        ("Song (Demo)", {"demo"}),
        ("Song (Unreleased)", {"unreleased"}),
        ("Song (Unreleased Version)", {"unreleased"}),
        ("Song [Leaked]", {"unreleased"}),
        ("Song - Leak", {"unreleased"}),
        ("Song (Unreleased Demo)", {"unreleased", "demo"}),
        ("Song (English Version)", {"translation"}),
        ("Song A / Song B (Mashup)", {"mashup"}),
        ("Song (Live Acoustic)", {"live", "acoustic"}),
        ("Song (feat. Someone)", set()),
        # Meaningful title text is never a version marker.
        ("Live Forever", set()),
        ("Cover Me Up", set()),
        ("Remix to Ignition", set()),
        ("Instrumental Breakdown", set()),
        ("Leak Me Out", set()),
        ("The Unreleased Tapes", set()),
    ],
)
def test_title_detection(title: str, types: set[str]) -> None:
    assert detect.parse(title).slugs == types


def test_base_title_and_key_drop_only_decorations() -> None:
    parsed = detect.parse("Nightcore - Shooting Stars (Sped Up) [feat. Someone]")
    assert parsed.base_title == "Shooting Stars"
    assert parsed.key == "shooting stars"
    assert (
        detect.title_key("Shooting Stars (Live at X)")
        == detect.title_key("shooting stars")
        == "shooting stars"
    )
    assert detect.title_key("Live Forever") == "live forever"


def test_credit_hints() -> None:
    remix = detect.parse("Song (DJ Snake Remix)")
    assert [(c.name, c.role) for c in remix.credits] == [("DJ Snake", "remixer")]
    assert detect.parse("Song (Extended Mix)").credits == []
    assert [(c.name, c.role) for c in detect.parse("Hurt (Johnny Cash cover)").credits] == [
        ("Johnny Cash", "original_artist")
    ]
    assert [(c.name, c.role) for c in detect.parse("Hurt (acoustic cover by Jane Doe)").credits] == [
        ("Jane Doe", "cover_artist")
    ]
    assert detect.parse("Song (Acoustic Cover)").credits == []  # "Acoustic" is not an artist
    assert [(c.name, c.role) for c in detect.parse("Song (originally by The Band)").credits] == [
        ("The Band", "original_artist")
    ]


def test_tags() -> None:
    tagged = detect.from_tags({"SUBTITLE": ["Live"], "REMIXER": "Someone"})
    assert {d.slug for d in tagged.versions} == {"live", "remix"}
    assert [(c.name, c.role) for c in tagged.credits] == [("Someone", "remixer")]
    assert all(d.confidence == detect.TAGS for d in tagged.versions)


def test_tempo_relation() -> None:
    # 1.25x faster, shorter by the same factor, pitch up ~3.9 semitones -> nightcore.
    assert detect.tempo_relation(1.25, 0.8, 4.0) == ("nightcore", 0.8)
    assert detect.tempo_relation(1.25, 0.8, 0.0) == ("sped_up", 0.6)  # pitch kept
    assert detect.tempo_relation(0.8, 1.25, 8.0) == ("daycore", 0.75)  # -3.9 semitones (mod 12)
    assert detect.tempo_relation(1.0, 1.0, 0.0) is None
    assert detect.tempo_relation(1.25, 1.0, 4.0) is None  # tempo and length disagree
    assert detect.tempo_relation(None, None, None) is None
    # Lengths alone are no evidence: two songs by one artist nearly always differ in length.
    assert detect.tempo_relation(None, 1.1, None) is None
    assert detect.tempo_relation(None, 0.8, 4.0) is None
    # What the title says has to agree with the direction of the change.
    assert detect.tempo_relation(1.25, 0.8, 4.0, {"nightcore"}) == ("nightcore", 0.8)
    assert detect.tempo_relation(0.8, 1.25, 0.0, {"slowed_reverb"}) == ("slowed", 0.6)
    assert detect.tempo_relation(0.8, 1.25, 8.0, {"nightcore"}) is None  # "Nightcore", but slower
    assert detect.tempo_relation(1.25, 0.8, 0.0, {"slowed"}) is None  # "Slowed", but faster
    # A type that says nothing about speed.
    assert detect.tempo_relation(1.25, 0.8, 0.0, {"remastered"}) == ("sped_up", 0.6)


def test_musicbrainz_relations() -> None:
    work_id = str(uuid.uuid4())
    data = {
        "id": str(uuid.uuid4()),
        "disambiguation": "live, 1994-05-01",
        "relations": [
            {"type": "performance", "target-type": "work", "attributes": ["cover", "live"],
             "work": {"id": work_id, "title": "Hurt", "iswcs": ["T-123.456.789-0"], "language": "eng",
                      "relations": [{"type": "composer", "target-type": "artist", "artist": {"name": "Trent Reznor"}},
                                    {"type": "lyricist", "target-type": "artist", "artist": {"name": "Trent Reznor"}}]}},
            {"type": "remixer", "target-type": "artist", "artist": {"name": "Someone"}},
            {"type": "remix", "target-type": "recording", "direction": "forward", "recording": {"id": "x"}},
            {"type": "remix", "target-type": "recording", "direction": "backward", "recording": {"id": "y"}},
        ],
    }  # fmt: skip
    parsed = parse_mb_relations(data)
    assert set(parsed["versions"]) == {"cover", "live", "remix"}
    assert ("Trent Reznor", "composer") in parsed["credits"] and ("Someone", "remixer") in parsed["credits"]
    assert parsed["works"][0]["id"] == work_id and parsed["works"][0]["iswc"] == "T-123.456.789-0"
    # Phase 33: the recordings it was made from (forward "remix of" links only) become derived_from candidates.
    assert parsed["recordings"] == [{"id": "x", "type": "remix", "title": ""}]


def test_unreleased_names_and_precedence() -> None:
    assert detect.NAMES["unreleased"] == "Unreleased"
    assert detect.main_type({"unreleased", "remastered"}) == "unreleased"
    assert detect.main_type({"unreleased", "cover"}) == "cover"


def test_custom_type_keywords() -> None:
    rules = detect.keyword_rules([("vaporwave", ["vaporwave", "slushwave"]), ("phonk", ["phonk remix"]),
                                  ("empty", [])])  # fmt: skip
    assert [slug for slug, _ in rules] == ["vaporwave", "phonk"]
    assert detect.parse("Song (Vaporwave)", extra=rules).slugs == {"vaporwave"}
    assert detect.parse("Song [SLUSHWAVE edit]", extra=rules).slugs == {"vaporwave"}
    assert detect.parse("Song - Phonk  Remix", extra=rules).slugs == {
        "phonk",
        "remix",
    }  # a trailing part counts too
    # Whole words in decorations only: the title itself and parts of words never match.
    assert detect.parse("Vaporwave Dreams", extra=rules).slugs == set()
    assert detect.parse("Song (Vaporwaves)", extra=rules).slugs == set()
    assert detect.from_tags({"VERSION": "Vaporwave"}, extra=rules).versions[0].slug == "vaporwave"


@pytest.mark.parametrize("bad", ["(a+)+$", ".*", "x" * 61, "<b>", "a|b", "_x"])
def test_keywords_are_plain_text(bad: str) -> None:
    with pytest.raises(ValueError, match=r"letters|at most"):
        detect.clean_keywords([bad])


def test_keyword_cleanup_and_limits() -> None:
    assert detect.clean_keywords([" phonk   remix ", "Phonk Remix", "rock'n'roll", "drum & bass", ""]) == [
        "phonk remix", "rock'n'roll", "drum & bass"]  # fmt: skip
    with pytest.raises(ValueError, match=r"letters|at most"):
        detect.clean_keywords([f"word{n}" for n in range(21)])
    # Escaped literals: characters with a meaning in patterns match themselves only.
    pattern = detect.keyword_pattern(["a.b", "c+d"])
    assert (
        pattern is not None
        and pattern.search("x a.b y")
        and not pattern.search("axb")
        and not pattern.search("ccd")
    )


@pytest.mark.parametrize(
    ("title", "parts"),
    [
        ("Toxic x Seven Nation Army (Mashup)", ["Toxic", "Seven Nation Army"]),
        ("Song A vs. Song B", ["Song A", "Song B"]),
        ("Song A / Song B (Mashup)", ["Song A", "Song B"]),
        ("Mashup: Artist A - Song A \u00d7 Song B", ["Artist A - Song A", "Song B"]),
        ("Rich x", []),
        ("Plain Song", []),
    ],
)
def test_mashup_parts(title: str, parts: list[str]) -> None:
    assert detect.mashup_parts(title) == parts


def test_song_of_mashup_part() -> None:
    assert detect.song_of("Artist A - Song A") == ["Song A", "Artist A"]
    assert detect.song_of("Song B") == ["Song B"]


def test_work_identifiers_from_tags() -> None:
    work = str(uuid.uuid4())
    assert detect.work_identifiers({"MUSICBRAINZ_WORKID": [work], "ISWC": ["T0345246801"]}) == (
        work,
        "T-034.524.680-1",
    )
    assert detect.work_identifiers({"TXXX:MusicBrainz Work Id": work}) == (work, None)
    assert detect.work_identifiers({"----:com.apple.iTunes:ISWC": "T-034.524.680-1"}) == (
        None,
        "T-034.524.680-1",
    )
    assert detect.work_identifiers({"MUSICBRAINZ_WORKID": "not-a-uuid", "ISWC": "12345"}) == (None, None)
    assert detect.work_identifiers({}) == (None, None)


def test_provider_tags_are_weak() -> None:
    found = detect.from_provider_tags(["Nightcore", "electronic", "Slowed + Reverb", "covers"])
    assert {d.slug for d in found} == {"nightcore", "slowed_reverb", "cover"}
    assert all(d.confidence == detect.PROVIDER < 0.5 and d.origin == "provider" for d in found)


def test_preferences_rank_collapse_and_spread() -> None:
    a, b, c, d, e = (uuid.uuid4() for _ in range(5))
    comp = uuid.uuid4()
    compositions = {a: comp, b: comp, c: comp}
    types = {a: [], b: ["nightcore"], c: ["live"]}
    nightcore = prefs.Prefs(mode="prefer_types", preferred_types=["nightcore"])
    assert prefs.collapse([a, d, b, c], compositions, types, nightcore) == [b, d]
    original = prefs.Prefs(mode="prefer_original")
    assert prefs.collapse([c, d, b, a], compositions, types, original) == [a, d]
    no_live = prefs.Prefs(excluded_types=["live"])
    assert no_live.excluded(["live"]) and no_live.rank(["live"])[0] == 99
    clean = prefs.Prefs(explicit="clean")
    assert clean.rank([], explicit=False) < clean.rank([], explicit=True)
    # Versions move apart while other tracks fill the gap; when nothing else is left they still play.
    assert prefs.spread([a, b, d, e, c], compositions, gap=2) == [a, d, e, b, c]
    assert prefs.spread([a, d, e, b], compositions, gap=2) == [a, d, e, b]
