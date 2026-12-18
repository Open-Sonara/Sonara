"""Font files made in the test (no downloads): every letter is a box, which is enough to see which font draws what."""

from __future__ import annotations

import random
from collections.abc import Iterable
from pathlib import Path

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.t2CharStringPen import T2CharStringPen
from fontTools.pens.ttGlyphPen import TTGlyphPen
from fontTools.ttLib import TTFont
from fontTools.ttLib.tables.TupleVariation import TupleVariation

from sonara.services.insights.render import fonts as f

GREEK = [*range(0x0391, 0x03CA), 0x03AC, 0x03CC, 0x0301]
CJK = [ord(c) for c in "東京事変中村一葉ひらがなカタカナ"]
HEBREW = list(range(0x05D0, 0x05EB))
# Arabic as fonts have it: letters and the forms they take in a word
ARABIC = [*range(0x0621, 0x064B), *range(0xFE70, 0xFEFD)]
DEVANAGARI = list(range(0x0900, 0x0950))
EMOJI = [0x1F3B5, 0x1F44D, 0x2764]


def make_font(path: Path, codes: Iterable[int], *, family: str = "Test", weight: int = 400, empty: Iterable[int] = (),
              wide: int = 600) -> Path:  # fmt: skip
    """A TrueType font with a box for each code point; ``empty`` ones are listed but have nothing to draw."""
    codes, blank = sorted({32, *codes, *empty}), {32, *empty}
    names = [".notdef", *(f"u{c:05X}" for c in codes)]
    builder = FontBuilder(1000, isTTF=True)
    builder.setupGlyphOrder(names)
    builder.setupCharacterMap({c: f"u{c:05X}" for c in codes})
    glyphs = {}
    for name in names:
        pen = TTGlyphPen(None)
        if name != ".notdef" and int(name[1:], 16) not in blank:
            pen.moveTo((60, 0))
            pen.lineTo((60, 700))
            pen.lineTo((wide - 60, 700))
            pen.lineTo((wide - 60, 0))
            pen.closePath()
        glyphs[name] = pen.glyph()
    builder.setupGlyf(glyphs)
    builder.setupHorizontalMetrics(dict.fromkeys(names, (wide, 60)))
    builder.setupHorizontalHeader(ascent=900, descent=-250)
    builder.setupNameTable({"familyName": family, "styleName": "Regular"})
    builder.setupOS2(
        sTypoAscender=900, sTypoDescender=-250, usWinAscent=900, usWinDescent=250, usWeightClass=weight
    )
    builder.setupPost()
    path.parent.mkdir(parents=True, exist_ok=True)
    builder.save(str(path))
    return path


def make_outlines(path: Path, codes: Iterable[int]) -> Path:
    """An OpenType font with PostScript outlines (OTF)."""
    codes = sorted({32, *codes})
    names = [".notdef", *(f"u{c:05X}" for c in codes)]
    builder = FontBuilder(1000, isTTF=False)
    builder.setupGlyphOrder(names)
    builder.setupCharacterMap({c: f"u{c:05X}" for c in codes})
    letters = {}
    for name in names:
        pen = T2CharStringPen(600, None)
        if name != ".notdef" and int(name[1:], 16) != 32:
            pen.moveTo((60, 0))
            pen.lineTo((60, 700))
            pen.lineTo((540, 700))
            pen.lineTo((540, 0))
            pen.closePath()
        letters[name] = pen.getCharString()
    builder.setupCFF("Outlines", {"FullName": "Outlines"}, letters, {})
    builder.setupHorizontalMetrics(dict.fromkeys(names, (600, 60)))
    builder.setupHorizontalHeader(ascent=900, descent=-250)
    builder.setupNameTable({"familyName": "Outlines", "styleName": "Regular"})
    builder.setupOS2(sTypoAscender=900, sTypoDescender=-250, usWinAscent=900, usWinDescent=250)
    builder.setupPost()
    builder.save(str(path))
    return path


def make_variable(path: Path, codes: Iterable[int]) -> Path:
    """A font whose weight can be chosen: letters get wider from 600 to 700 units."""
    make_font(path, codes, family="Variable")
    font = TTFont(str(path))
    builder = FontBuilder(font=font)
    builder.setupFvar([("wght", 100, 100, 900, "Weight")], [])
    moves = {}
    for name in font.getGlyphOrder():
        points = len(font["glyf"][name].coordinates) if font["glyf"][name].numberOfContours > 0 else 0
        moves[name] = [
            TupleVariation({"wght": (0.0, 1.0, 1.0)}, [(0, 0)] * points + [(0, 0), (100, 0), (0, 0), (0, 0)])
        ]
    builder.setupGvar(moves)
    font.save(str(path))
    return path


def fonts_with(*paths: Path) -> f.FontSet:
    """The bundled fonts and these files."""
    return f.FontSet([*f.bundled().faces, *(face for p in paths for face in f._faces(p))])


HOSTILE = [
    "",
    " ",
    "<script>alert(1)</script>",
    '"><image href="https://evil.example/x.png"/>',
    "]]><!--",
    "&amp;&lt;&#0;&#x1;",
    "a\x00b\x01\x1b[31mc\x7f\x85d",
    "line\nbreak\r\n\ttab\u2028\u2029",
    "\u202egnp.exe\u202c",
    "\u2066\u2067x\u2069\u2069",
    "\ud800\udfff",
    "\ufffe\uffff\ufdd0",
    "e" + "\u0301" * 300,
    "\u0301\u0302",
    "👩‍👩‍👧‍👦 🎵 ❤️ 👍🏽",
    "مرحبا بالعالم",
    "שלום world 123",
    "東京事変",
    "हिन्दी",
    "Ωμέγα",
    "x" * 10_000,
    "word " * 2_000,
    "東" * 10_000,
    "}{[]()«»‹›",  # noqa: RUF001
    "\u200b\u200c\u200d\ufeff",
    "\U000e0041\U000e0042",
]


def hostile(rng: random.Random) -> str:
    """Letters from everywhere, in no order."""
    ranges = [(0, 0x20), (0x20, 0x7F), (0x80, 0x250), (0x300, 0x36F), (0x370, 0x530), (0x590, 0x780), (0x900, 0x980),
              (0x2000, 0x2070), (0x3000, 0x3100), (0x4E00, 0x4F00), (0xAC00, 0xAC40), (0xD800, 0xE000), (0xFE00, 0x10000),
              (0x1F300, 0x1F650), (0xE0000, 0xE0080)]  # fmt: skip
    return "".join(chr(rng.randrange(*rng.choice(ranges))) for _ in range(rng.randrange(0, 60)))
