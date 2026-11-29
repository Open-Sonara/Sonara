"""Lyricsfile (LRCLIB's format with word timings): reading it defensively and turning it into enhanced LRC."""

from __future__ import annotations

import pytest

from sonara.services.library import lyricsfile
from sonara.services.library.lyrics import Line, Word, parse_lrc

# The draft specification's README example.
EXAMPLE = """version: '1.0'

metadata:
  title: 'Song Title'
  artist: 'Artist Name'
  duration_ms: 245000

lines:
  - text: 'A synchronized lyric line'
    start_ms: 12000
    end_ms: 15500
    words:
      - text: 'A '
        start_ms: 12000
        end_ms: 12800
      - text: 'synchronized '
        start_ms: 12800
        end_ms: 14000
      - text: 'lyric '
        start_ms: 14000
        end_ms: 14800
      - text: 'line'
        start_ms: 14800
        end_ms: 15500
  - text: Timed by line only
    start_ms: 61250

plain: |
  A synchronized lyric line
  Timed by line only
"""


def test_reads_the_specification_example() -> None:
    document = lyricsfile.parse(EXAMPLE)
    assert document.word_synced and not document.instrumental
    assert document.plain == "A synchronized lyric line\nTimed by line only\n"
    lrc = lyricsfile.to_lrc(document)
    assert lrc == (
        "[00:12.000]<00:12.000>A <00:12.800>synchronized <00:14.000>lyric <00:14.800>line<00:15.500>\n"
        "[01:01.250]Timed by line only"
    )
    assert lrc is not None
    assert parse_lrc(lrc) == [
        Line(12000, "A synchronized lyric line", (Word(12000, 12800, "A "), Word(12800, 14000, "synchronized "),
                                                  Word(14000, 14800, "lyric "), Word(14800, 15500, "line"))),
        Line(61250, "Timed by line only"),
    ]  # fmt: skip


def test_end_before_start_is_rejected() -> None:
    with pytest.raises(lyricsfile.Invalid, match="before the start"):
        lyricsfile.parse("version: '1.0'\nmetadata: {}\nlines:\n  - {text: a, start_ms: 5, end_ms: 4}\n")


def test_gaps_and_text_cleanup() -> None:
    document = lyricsfile.parse(
        """version: "1.0"
metadata: {title: t, artist: a}
lines:
  - text: yes
    start_ms: 2000
    words:
      - {text: "Wait ", start_ms: 2000, end_ms: 2300}
      - {text: "for ", start_ms: 2600}
      - {text: "<00:09.00>it", start_ms: 2900}
  - text: "[00:30.00] line\\nbreak"
    start_ms: 3500
"""
    )
    assert document.lines[0].text == "yes"  # not a boolean
    lrc = lyricsfile.to_lrc(document)
    assert lrc == "[00:02.000]<00:02.000>Wait <00:02.300><00:02.600>for <00:02.900>it\n[00:03.500]line break"
    assert lrc is not None
    first, second = parse_lrc(lrc)
    assert first.words == (Word(2000, 2300, "Wait "), Word(2600, 2900, "for "), Word(2900, None, "it"))
    assert second == Line(3500, "line break")


def test_instrumental_and_line_only_documents() -> None:
    instrumental = lyricsfile.parse("version: '1.0'\nmetadata: {title: t, artist: a, instrumental: true}\n")
    assert instrumental.instrumental and lyricsfile.to_lrc(instrumental) is None
    lines = lyricsfile.parse(
        "version: '1.0'\nmetadata: {title: t, artist: a}\nlines:\n  - {text: hi, start_ms: 0}\n"
    )
    assert not lines.word_synced and lyricsfile.to_lrc(lines) == "[00:00.000]hi"


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("version: '2.0'\nmetadata: {}\n", "version"),
        ("version: 1.0\n", "metadata"),  # unquoted 1.0 is still the text "1.0"; metadata is missing
        ("- just a list\n", "mapping"),
        ("version: '1.0'\nmetadata: {}\nlines: {a: 1}\n", "lines"),
        ("version: '1.0'\nmetadata: {}\nlines:\n  - {text: a, start_ms: -5}\n", "milliseconds"),
        ("version: '1.0'\nmetadata: {}\nlines:\n  - {text: a, start_ms: true}\n", "milliseconds"),
        ("version: '1.0'\nmetadata: {}\nlines:\n  - {text: a, start_ms: '1:30'}\n", "milliseconds"),
        ("version: '1.0'\nmetadata: {}\nlines:\n  - {text: 5, start_ms: 1}\n", "text"),
        (
            "version: '1.0'\nmetadata: {}\nlines:\n  - {text: a, start_ms: 1, words: [{text: b}]}\n",
            "milliseconds",
        ),
        ("version: '1.0'\nversion: '1.0'\nmetadata: {}\n", "duplicate"),
        ("version: '1.0'\nmetadata: &m {}\nplain: *m\n", "aliases"),
        ("version: '1.0'\nmetadata: !!python/object:os.system {}\n", "YAML"),
        ("version: '1.0'\nmetadata: {}\n[a]: 1\n", "keys"),
        ("version: '1.0'\nmetadata: {}\nplain: [a]\n", "plain"),
        ("{" * 5000, "YAML|nested"),
        ("version: '1.0'\nplain: '" + "x" * lyricsfile.MAX_BYTES + "'\n", "too large"),
    ],
)
def test_rejects(text: str, reason: str) -> None:
    with pytest.raises(lyricsfile.Invalid, match=reason):
        lyricsfile.parse(text)


def test_stamp() -> None:
    assert lyricsfile.stamp(0) == "[00:00.000]"
    assert lyricsfile.stamp(61_250, "<>") == "<01:01.250>"
    assert lyricsfile.stamp(600_000 + 5) == "[10:00.005]"


def test_lrclib_records_fall_back_to_their_lrc() -> None:
    from sonara.providers.metadata.lrclib import Record
    from sonara.services.library.lyrics import _from_record

    base = {"id": "7", "title": "t", "artist": "a", "album": None, "duration_s": 4.0, "instrumental": False,
            "plain": "a b", "synced": "[00:01.00]a b"}  # fmt: skip
    with_words = _from_record(Record(**base, lyricsfile=EXAMPLE, word_synced=True))
    assert with_words is not None and with_words.synced is not None and "<00:12.000>" in with_words.synced
    assert with_words.plain == "A synchronized lyric line\nTimed by line only"
    broken = _from_record(Record(**base, lyricsfile="version: '1.0'\nlines: [", word_synced=True))
    assert broken is not None and broken.synced == "[00:01.00]a b"
    unflagged = _from_record(
        Record(**base, lyricsfile=EXAMPLE, word_synced=False)
    )  # hasWordSync is the signal
    assert unflagged is not None and unflagged.synced == "[00:01.00]a b"


def test_writes_what_it_reads() -> None:
    lines = [
        lyricsfile.Line(
            "Hello world",
            1200,
            2800,
            (lyricsfile.Word("Hello ", 1200, 1900), lyricsfile.Word("world", 1900, 2800)),
        ),
        lyricsfile.Line("Yes: no", 4000, None, ()),
    ]
    data = lyricsfile.document(lines, title="Song: One", artist="Someone", album=None, duration_ms=245000,
                               language="EN", plain="Hello world\nYes: no")  # fmt: skip
    text = lyricsfile.dump(data)
    assert text.startswith("version: '1.0'\nmetadata:\n  title: 'Song: One'\n")
    assert "plain: |\n  Hello world\n  Yes: no\n" in text  # a literal block, as the draft asks
    back = lyricsfile.parse(text)
    assert back.lines == tuple(lines) and back.plain == "Hello world\nYes: no\n"
    assert "album" not in data["metadata"] and data["metadata"]["language"] == "en"


def test_solves_the_proof_of_work() -> None:
    import hashlib

    from sonara.providers.metadata import lrclib

    target = "0" * 3 + "F" * 61
    nonce = lrclib.solve_challenge("prefix", target)
    assert hashlib.sha256(("prefix" + nonce).encode()).digest() <= bytes.fromhex(target)
    # The smallest nonce: no smaller one works.
    assert all(
        hashlib.sha256(f"prefix{n}".encode()).digest() > bytes.fromhex(target) for n in range(int(nonce))
    )
    with pytest.raises(lrclib.LrclibError):
        lrclib.solve_challenge("prefix", "zz")
