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
        ("Song (English Version)", {"translation"}),
        ("Song A / Song B (Mashup)", {"mashup"}),
        ("Song (Live Acoustic)", {"live", "acoustic"}),
        ("Song (feat. Someone)", set()),
        # Meaningful title text is never a version marker.
        ("Live Forever", set()),
        ("Cover Me Up", set()),
        ("Remix to Ignition", set()),
        ("Instrumental Breakdown", set()),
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
