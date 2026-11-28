"""Chapter parsing for the compilation importer: tracklists, CUE sheets, JSON chapters, durations, normalization."""

from __future__ import annotations

from sonara.services.compilations import chapters as c

SPEC = """Best of Electronic Music \u2014 2 Hour Compilation

00:00 - Opening Track
04:32 - Second Track
09:15 - Third Track
14:27 - Fourth Track
"""


def test_spec_example_ends_at_next_start_and_duration() -> None:
    parsed = c.parse_tracklist(SPEC)
    checked = c.normalize(parsed.chapters, duration_ms=(2 * 3600) * 1000)
    assert [(x["title"], x["start_ms"], x["end_ms"]) for x in checked.chapters] == [
        ("Opening Track", 0, 272_000), ("Second Track", 272_000, 555_000), ("Third Track", 555_000, 867_000),
        ("Fourth Track", 867_000, 7_200_000)]  # fmt: skip
    assert checked.errors == [] and checked.warnings == []


def test_formats() -> None:
    text = """0:00 Artist - Track Title
4:21 Other Artist \u2013 Second Title
1:02:35 Third Artist \u2014 Third Title
Track 04 [01:10:00] - Opening
5. Song Name 1:15:42
[01:20:00] Bracketed
01:25:00 - 01:30:00 Ranged Song
01:31:00.500 Fractional"""
    chapters = c.parse_tracklist(text).chapters
    assert [(x.start_ms, x.title, x.artist) for x in chapters] == [
        (0, "Track Title", "Artist"), (261_000, "Second Title", "Other Artist"), (3_755_000, "Third Title", "Third Artist"),
        (4_200_000, "Opening", None), (4_542_000, "Song Name", None), (4_800_000, "Bracketed", None),
        (5_100_000, "Ranged Song", None), (5_460_500, "Fractional", None)]  # fmt: skip
    assert chapters[6].end_ms == 5_400_000
    assert c.parse_tracklist("no timestamps here\njust words").chapters == []


def test_normalize_sorts_dedupes_and_reports() -> None:
    parsed = c.parse_tracklist("03:00 B\n00:00 A\n03:00 Again\n10:00 Too late")
    checked = c.normalize(parsed.chapters, duration_ms=300_000)
    assert [x["title"] for x in checked.chapters] == ["A", "B"]
    assert any("not in order" in w for w in checked.warnings)
    assert any("Two chapters start at 3:00" in w for w in checked.warnings)
    assert any("after the end of the recording" in e for e in checked.errors)
    unknown = c.normalize(c.parse_tracklist("00:00 Only").chapters, duration_ms=None)
    assert unknown.errors and not unknown.chapters  # the last end can't be known
    tiny = c.normalize([c.Chapter(0, "A"), c.Chapter(500, "B")], 10_000)
    assert [x["title"] for x in tiny.chapters] == ["B"] and "shorter than a second" in tiny.errors[0]


def test_cue_sheet() -> None:
    cue = """PERFORMER "Various"
TITLE "Live at Somewhere"
FILE "concert.flac" WAVE
  TRACK 01 AUDIO
    TITLE "Intro"
    INDEX 01 00:00:00
  TRACK 02 AUDIO
    TITLE "Song"
    PERFORMER "Band"
    INDEX 00 03:58:00
    INDEX 01 04:00:37
"""
    parsed = c.parse_cue(cue)
    assert [(x.title, x.artist, x.start_ms) for x in parsed.chapters] == [("Intro", "Various", 0),
                                                                          ("Song", "Band", 240_493)]  # fmt: skip
    assert c.detect(cue).origin == "cue"


def test_json_chapters() -> None:
    ffprobe = {"chapters": [{"start_time": "0.000000", "end_time": "200.5", "tags": {"title": "Artist - One"}},
                            {"start_time": "200.5", "end_time": "400.0", "tags": {"title": "Two"}}]}  # fmt: skip
    parsed = c.parse_json(ffprobe)
    assert [(x.start_ms, x.end_ms, x.title, x.artist) for x in parsed.chapters] == [
        (0, 200_500, "One", "Artist"), (200_500, 400_000, "Two", None)]  # fmt: skip
    ytdlp = c.parse_json('[{"start": "1:00", "title": "Later"}, {"start_ms": 0, "title": "First"}]')
    assert sorted(x.start_ms for x in ytdlp.chapters) == [0, 60_000]
    assert c.parse_json("not json").warnings
    assert c.detect('{"chapters": []}').origin == "json"


def test_durations() -> None:
    parsed = c.from_durations([180_000, 200_000], ["A", "B"], ["X", None])
    assert [(x.start_ms, x.end_ms, x.title, x.artist) for x in parsed.chapters] == [
        (0, 180_000, "A", "X"), (180_000, 380_000, "B", None)]  # fmt: skip
