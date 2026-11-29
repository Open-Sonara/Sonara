"""LRC parsing and the rules for telling synced from plain lyrics."""

from __future__ import annotations

from sonara.services.library.lyrics import (
    Line,
    Word,
    _found,
    _rank,
    has_words,
    looks_synced,
    normalize,
    parse_lrc,
    plain_from_lrc,
    same_lines,
    strip_words,
)

NL = chr(10)
CR = chr(13)


def lrc(*lines: str) -> str:
    return NL.join(lines)


def test_parse_lrc() -> None:
    text = lrc("[ti:Song]", "[ar:Someone]", "[00:12.00][00:45.50]Chorus", "[00:05.1]Verse", "[01:02:30]Colon style",
               "[00:20.00]<00:20.00>Word <00:20.50>timed", "[00:30.00]", "not a lyric line")  # fmt: skip
    assert parse_lrc(text) == [
        Line(5100, "Verse"),
        Line(12000, "Chorus"),
        Line(20000, "Word timed", (Word(20000, 20500, "Word "), Word(20500, None, "timed"))),
        Line(30000, ""),
        Line(45500, "Chorus"),
        Line(62300, "Colon style"),
    ]


def test_offset_tag() -> None:
    # A positive [offset:] shows lyrics sooner; times never go below zero.
    assert parse_lrc(lrc("[offset:+500]", "[00:00.20]a", "[00:02.00]b")) == [Line(0, "a"), Line(1500, "b")]
    assert parse_lrc(lrc("[offset:-250]", "[00:01.00]a")) == [Line(1250, "a")]
    assert parse_lrc(lrc("[offset:soon]", "[00:01.00]a")) == [Line(1000, "a")]


def test_synced_detection() -> None:
    assert looks_synced(lrc("[ar:x]", "[00:01.00]one", "[00:02.00]two"))
    assert not looks_synced(lrc("Just words", "More words", "[00:01.00]one stray stamp"))
    assert not looks_synced(lrc("[00:01.00]", "[00:02.00]"))  # timestamps but no words
    assert not looks_synced("[Chorus]" + NL + "la la")


def test_plain_and_normalize() -> None:
    assert plain_from_lrc(
        lrc("[00:01.00]one", "[00:02.00]", "[00:03.00]", "[00:04.00]", "[00:05.00]two")
    ) == lrc("one", "", "two")
    assert normalize(chr(0xFEFF) + "a" + CR + NL + "b" + CR + "c" + chr(0) + "  ") == lrc("a", "b", "c")
    assert normalize("   ") is None and normalize(None) is None


def test_found_classifies_text() -> None:
    swapped = _found("embedded", None, lrc("[00:01.00]one", "[00:02.00]two"))  # LRC in the plain field
    assert swapped is not None and swapped.synced is not None and swapped.plain == lrc("one", "two")
    plain = _found("sidecar", "no stamps at all", None)  # a .lrc without timestamps is plain text
    assert plain is not None and (plain.synced, plain.plain) == (None, "no stamps at all")
    assert _found("lrclib", " ", None) is None


def test_word_timings() -> None:
    # A timestamp with no text after it marks where the word before it ends; spaces stay with the word before.
    (line,) = parse_lrc("[00:01.00]<00:01.20> Hello <00:01.70> <00:01.90>world<00:02.80>")
    assert line == Line(1000, "Hello world", (Word(1200, 1700, "Hello "), Word(1900, 2800, "world")))
    assert "".join(w.text for w in line.words) == line.text
    # Text before the first timestamp starts with the line; words without spaces (CJK) join as they are.
    (lead,) = parse_lrc("[00:05.00]Oh <00:05.50>yeah")
    assert lead.words == (Word(5000, 5500, "Oh "), Word(5500, None, "yeah"))
    (cjk,) = parse_lrc("[00:03.000]<00:03.000>你<00:03.400>好")
    assert (cjk.text, [w.text for w in cjk.words]) == ("你好", ["你", "好"])
    # A time earlier than the word's start isn't an end; a line timed as a whole has no words.
    (back,) = parse_lrc("[00:02.00]<00:02.00>a <00:01.00>b")
    assert back.words[0] == Word(2000, None, "a ")
    assert parse_lrc("[00:01.00]plain line")[0].words == ()


def test_word_timings_follow_offsets_and_repeats() -> None:
    lines = parse_lrc("[offset:500]" + NL + "[00:10.00][00:40.00]<00:10.00>La <00:10.50>la<00:11.00>")
    assert lines == [
        Line(9500, "La la", (Word(9500, 10000, "La "), Word(10000, 10500, "la"))),
        Line(39500, "La la", (Word(39500, 40000, "La "), Word(40000, 40500, "la"))),
    ]


def test_strip_words_and_same_lines() -> None:
    words = lrc(
        "[ar:Someone]", "[00:01.000]<00:01.000>Hello <00:01.500> <00:01.700>world<00:02.000>", "[00:03.00]Bye"
    )
    assert has_words(words) and not has_words(lrc("[00:01.00]a", "[00:02.00]b")) and not has_words(None)
    stripped = strip_words(words)
    assert stripped == lrc("[ar:Someone]", "[00:01.000]Hello world", "[00:03.00]Bye")
    assert same_lines(words, stripped) and not has_words(stripped)
    assert not same_lines(words, lrc("[00:01.00]Hello world", "[00:03.00]Bye bye"))


def test_rank_prefers_word_timings_within_a_source() -> None:
    words, lines = "[00:01.00]<00:01.00>a <00:01.50>b", "[00:01.00]a b"
    assert _rank("lrclib", words) > _rank("lrclib", lines) > _rank("embedded", None)
    assert (
        _rank("sidecar", words) > _rank("embedded", lines) > _rank("sidecar", lines) > _rank("lrclib", words)
    )
