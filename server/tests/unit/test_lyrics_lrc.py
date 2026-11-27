"""LRC parsing and the rules for telling synced from plain lyrics."""

from __future__ import annotations

from sonara.services.library.lyrics import Line, _found, looks_synced, normalize, parse_lrc, plain_from_lrc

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
        Line(20000, "Word timed"),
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
