"""The letters pictures and PDF files are written with: the bundled font (Geist, Latin and Cyrillic) and whatever an
administrator put into ``<data>/fonts`` (TTF, OTF, TTC, OTC), for names in every other script.

A name is split into pieces, each drawn with the first font that has its letters (:meth:`FontSet.shape`). Arabic letters
are joined and right-to-left text is put in order here, so it looks the same on every machine. Letters no font has are
never drawn as boxes: a plain mark (:data:`MARK`) stands for them, symbols and emoji are left out, and the result says
so (``lost``), which pictures count and mention (:func:`note`).

SVG files don't need any of this: they keep the text, and the viewer's fonts draw it. They only use the widths.
"""

from __future__ import annotations

import bisect
import contextlib
import functools
import hashlib
import logging
import math
import re
import threading
import time
import unicodedata
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from PIL import ImageFont, features

from sonara.core.config import get_settings
from sonara.core.paths import is_within

__all__ = [
    "BOLD",
    "MARK",
    "REGULAR",
    "Face",
    "FontSet",
    "Run",
    "Shaped",
    "bundled",
    "clean",
    "font_set",
    "fonts_dir",
    "note",
]  # fmt: skip

logger = logging.getLogger("sonara.insights.fonts")

REGULAR, BOLD = 400, 600
MARK = "[…]"  # what stands for letters no font has
MAX_TEXT = 2000  # letters of one text that are looked at; nothing this long fits on a page
MAX_FILES = 64
MAX_BYTES = 80 * 1024 * 1024
MAX_FACES = 96
MAX_MARKS = 4  # accents on one letter; more are a joke that covers the lines above and below
_EM = 1000  # the size widths are measured at
_SUFFIXES = {".ttf", ".otf", ".ttc", ".otc"}
_ASSETS = Path(__file__).resolve().parents[3] / "assets" / "fonts"
_RESCAN_S = 10.0

# Scripts whose letters change shape or place in ways only a shaping library (Raqm) knows. Without one they count as
# letters no font has: in the wrong order they would be a different word.
_SHAPED = ((0x0700, 0x074F), (0x07C0, 0x07FF), (0x0840, 0x085F), (0x0900, 0x0DFF), (0x0F00, 0x109F), (0x1780, 0x18AF),
           (0x1900, 0x1CFF), (0xA800, 0xA82F), (0xA840, 0xA87F), (0xA880, 0xA95F), (0xA980, 0xAADF), (0xABC0, 0xABFF),
           (0x10A00, 0x10A5F), (0x11000, 0x11FFF), (0x1E900, 0x1E95F))  # fmt: skip
# Never drawn by themselves: joiners, direction marks, soft hyphens, variation selectors, tags.
_UNSEEN = ((0x00AD, 0x00AD), (0x034F, 0x034F), (0x061C, 0x061C), (0x180B, 0x180E), (0x200B, 0x200F), (0x2060, 0x2064),
           (0xFE00, 0xFE0F), (0xFEFF, 0xFEFF), (0xE0000, 0xE0FFF))  # fmt: skip
# Text there's nothing to do about: Latin and Cyrillic letters, each a sign of its own.
_EASY = re.compile("[ -~\u00a1-\u00ac\u00ae-\u02ff\u0400-\u0482\u048a-\u052f\u2010-\u201e\u2026]*")
_OVERRIDES = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069")
_MIRRORED = str.maketrans("()[]{}<>«»‹›", ")(][}{><»«›‹")  # noqa: RUF001


def _in(code: int, ranges: Sequence[tuple[int, int]]) -> bool:
    return any(a <= code <= b for a, b in ranges)


def _unseen(c: str) -> bool:
    return ord(c) > 0x7F and _in(ord(c), _UNSEEN)


def _never(code: int) -> bool:
    """Code points that will never be letters; files may not hold them."""
    return code & 0xFFFE == 0xFFFE or 0xFDD0 <= code <= 0xFDEF


def _seen(cluster: str) -> str:
    """Without what is never drawn by itself (an accent or joiner without a letter keeps its own sign out, too)."""
    return "".join(c for c in cluster if not _unseen(c))


def clean(value: object, limit: int = MAX_TEXT) -> str:
    """One line of text that may go into a picture, an SVG or a PDF: no control characters, no marks that reverse the
    direction of text, no more than :data:`MAX_MARKS` accents on a letter, spaces single."""
    text = str(value)[: limit * 2]
    if _EASY.fullmatch(text) and "  " not in text:
        return text.strip()[:limit]
    out: list[str] = []
    marks = 0
    for c in unicodedata.normalize("NFC", text):
        kind = unicodedata.category(c)
        if c in _OVERRIDES or c == "\ufeff" or kind in ("Cs", "Co") or (kind == "Cn" and _never(ord(c))):
            continue
        if kind in ("Cc", "Zl", "Zp", "Zs"):
            c, kind = ("\u3000" if c == "\u3000" else " "), "Zs"
        marks = marks + 1 if kind in ("Mn", "Me") else 0
        if marks <= MAX_MARKS:
            out.append(c)
    return _single("".join(out))[:limit]


def _single(text: str) -> str:
    """Spaces at the ends and doubled ones go (the wide space of Japanese text stays between words)."""
    out: list[str] = []
    for c in text.strip():
        if c == " " and out and out[-1] in " \u3000":
            continue
        out.append(c)
    return "".join(out)


def _clusters(text: str) -> list[str]:
    """Letters with what belongs to them: accents, variation selectors, the parts of one emoji."""
    out: list[str] = []
    joined = False
    for c in text:
        together = out and (joined or c == "\u200d" or unicodedata.category(c) in ("Mn", "Me", "Mc") or "\ufe00" <= c <= "\ufe0f"
                            or "\U0001f3fb" <= c <= "\U0001f3ff")  # fmt: skip
        if together:
            out[-1] += c
        else:
            out.append(c)
        # a joiner ties emoji together; between letters it only says how they touch
        joined = c == "\u200d" and len(out[-1]) > 1 and unicodedata.category(out[-1][0]) == "So"
    return out


# --- fonts --------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, eq=False)
class Face:
    """One style of one font file. ``axes``: the settings of a font whose weight can be chosen (``None``: it can't)."""

    path: Path
    index: int
    family: str
    weight: int
    italic: bool
    starts: tuple[int, ...]
    ends: tuple[int, ...]
    axes: tuple[tuple[str, float], ...] | None = None
    embeds: bool = True  # whether its maker allows putting it into a document
    trusted: bool = False  # bundled: every letter it lists is drawn
    _seen: dict[str, bool] = field(default_factory=dict, repr=False)

    def lists(self, c: str) -> bool:
        at = bisect.bisect_right(self.starts, ord(c)) - 1
        return at >= 0 and ord(c) <= self.ends[at]

    def has(self, c: str) -> bool:
        """Whether it draws this letter: some color fonts list letters and have nothing to draw for them."""
        if not self.lists(c):
            return False
        if self.trusted or c.isspace():
            return True
        if c not in self._seen:
            try:
                self._seen[c] = self.font(48).getmask(c).getbbox() is not None
            except Exception:  # a broken letter in somebody's font file
                self._seen[c] = False
        return self._seen[c]

    def font(self, size: float, *, shaping: bool = False) -> ImageFont.FreeTypeFont:
        return _load(self, round(size, 2), shaping)

    def width(self, text: str, *, shaping: bool = False) -> float:
        """The text's width at size 1."""
        return float(self.font(_EM, shaping=shaping).getlength(text)) / _EM

    @property
    def key(self) -> str:
        return f"{self.path.name}#{self.index}#{self.weight}"


@functools.lru_cache(maxsize=128)
def _load(face: Face, size: float, shaping: bool) -> ImageFont.FreeTypeFont:
    engine = ImageFont.Layout.RAQM if shaping else ImageFont.Layout.BASIC
    font = ImageFont.truetype(str(face.path), size, index=face.index, layout_engine=engine)
    if face.axes is not None:
        font.set_variation_by_axes([value for _, value in face.axes])
    return font


def _faces(path: Path, *, trusted: bool = False) -> list[Face]:
    """The styles in a font file. Raises whatever the font reader raises for a file it can't read."""
    from fontTools.ttLib import TTFont
    from fontTools.ttLib.ttCollection import TTCollection

    count = 1
    if path.suffix.lower() in (".ttc", ".otc"):
        with TTCollection(str(path), lazy=True) as collection:
            count = min(len(collection.fonts), 16)
    out: list[Face] = []
    for index in range(count):
        with TTFont(str(path), lazy=True, fontNumber=index if count > 1 else -1) as font:
            if not {"glyf", "CFF ", "CFF2"} & set(font.keys()):
                raise ValueError("it has only pictures of letters, not outlines")
            starts, ends = _ranges(font.getBestCmap() or {})
            if not starts:
                raise ValueError("it doesn't say which letters it has")
            os2 = font.get("OS/2")
            weight = min(max(int(getattr(os2, "usWeightClass", REGULAR) or REGULAR), 1), 1000)
            italic = bool(getattr(os2, "fsSelection", 0) & 1)
            family = str(font["name"].getBestFamilyName() or path.stem)[:100] if "name" in font else path.stem
            rights = int(getattr(os2, "fsType", 0) or 0)
            # restricted, pictures only, or only as a whole: a PDF holds the outlines of the letters it uses
            embeds = rights & 0x000E != 0x0002 and not rights & 0x0300
            axes = list(font["fvar"].axes) if "fvar" in font else []
            scale = next((a for a in axes if a.axisTag == "wght"), None)
            if scale is None:
                settings = tuple((a.axisTag, float(a.defaultValue)) for a in axes) or None
                out.append(Face(path, index, family, weight, italic, starts, ends, settings, embeds, trusted))
                continue
            # the file's own weight is often the thinnest one: ask for the two that are used
            for wanted in (REGULAR, BOLD):
                value = min(max(float(wanted), scale.minValue), scale.maxValue)
                settings = tuple((a.axisTag, value if a is scale else float(a.defaultValue)) for a in axes)
                out.append(
                    Face(path, index, family, int(value), italic, starts, ends, settings, embeds, trusted)
                )
    return out


def _ranges(codes: Iterable[int]) -> tuple[tuple[int, ...], tuple[int, ...]]:
    """The code points as ranges: tens of thousands of letters in a few hundred numbers."""
    starts: list[int] = []
    ends: list[int] = []
    for code in sorted(codes):
        if ends and code == ends[-1] + 1:
            ends[-1] = code
        else:
            starts.append(code)
            ends.append(code)
    return tuple(starts), tuple(ends)


def fonts_dir() -> Path:
    """Where an administrator puts more fonts."""
    return get_settings().data_dir / "fonts"


def _files(folder: Path) -> list[tuple[Path, int, int]]:
    """The font files in the folder: ``(path, size, time)`` by name. Links out of the folder and files too large for a
    font aren't read."""
    found: list[tuple[Path, int, int]] = []
    with contextlib.suppress(OSError):
        for path in sorted(folder.iterdir(), key=lambda p: p.name):
            if path.suffix.lower() not in _SUFFIXES or path.name.startswith("."):
                continue
            with contextlib.suppress(OSError):
                if not path.is_file() or not is_within(path.resolve(), folder.resolve()):
                    continue
                stat = path.stat()
                if 0 < stat.st_size <= MAX_BYTES:
                    found.append((path, stat.st_size, stat.st_mtime_ns))
    return found[:MAX_FILES]


@functools.lru_cache(maxsize=MAX_FILES * 2)
def _read(path: Path, size: int, changed: int) -> tuple[Face, ...]:
    """The styles of a file somebody put there; nothing (and one line in the log) when it can't be used."""
    try:
        faces = _faces(path)
        for face in faces:
            face.font(16).getlength("a")  # the drawing library must be able to open it, too
        return tuple(faces)
    except Exception as exc:  # a font reader fails in many ways on a broken file
        logger.warning("font file %s can't be used: %s", path.name, str(exc)[:200] or type(exc).__name__)
        return ()


# --- writing a line of text ----------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Run:
    """Letters drawn with one font, in the order they stand from left to right. ``x``: where they start, at size 1."""

    face: Face
    text: str
    x: float
    width: float
    shaping: bool = False


@dataclass(frozen=True, slots=True)
class Shaped:
    """A line of text ready to draw at any size (all measures are for size 1). ``width`` has room for the original text
    too, which an SVG shows with the viewer's fonts. ``lost``: not every letter could be drawn."""

    text: str
    runs: tuple[Run, ...]
    width: float
    drawn: float
    lost: bool
    rtl: bool


class FontSet:
    """The bundled fonts and more. ``shaping``: whether letters of scripts that need a shaping library are drawn (PDF
    files can't)."""

    def __init__(self, faces: Sequence[Face], *, shaping: bool = True) -> None:
        self.faces = tuple(faces)
        self.shaping = shaping and bool(features.check("raqm"))
        self._order = {weight: self._sorted(weight) for weight in (REGULAR, BOLD)}
        self._easy = {
            weight: _easy(faces[0]) if faces else frozenset() for weight, faces in self._order.items()
        }
        self._shaped = functools.lru_cache(maxsize=4096)(self._shape)

    def _sorted(self, weight: int) -> tuple[Face, ...]:
        """Which font is asked first: Sonara's own, then upright ones, the nearest weight, the file's name."""
        return tuple(sorted(self.faces, key=lambda f: (not f.trusted, f.italic, abs(f.weight - weight))))

    @functools.cached_property
    def key(self) -> str:
        """Changes when there are other fonts or other letters in them: pictures drawn before may then look different."""
        made_of = [(f.path.name, f.index, f.family, f.weight, f.italic, f.starts, f.ends) for f in self.faces]
        return hashlib.sha256(repr((self.shaping, made_of)).encode()).hexdigest()[:16]

    def plain(self) -> FontSet:
        """The same fonts for a PDF, which holds a part of each font and can't shape letters."""
        return FontSet([f for f in self.faces if f.embeds], shaping=False)

    def shape(self, value: object, weight: int = REGULAR) -> Shaped:
        return self._shaped(clean(value), BOLD if weight >= 500 else REGULAR)

    def width(self, value: object, size: float, weight: int = REGULAR) -> float:
        return self.shape(value, weight).width * size

    def fit(self, value: object, size: float, width: float, weight: int = REGULAR) -> str:
        """The text, cut short with ``…`` when it's wider than ``width``."""
        text = clean(value)
        if self.width(text, size, weight) <= width:
            return text
        parts = _clusters(text)
        low, high = 0, len(parts)
        while low < high:
            middle = (low + high + 1) // 2
            if self.width(_cut(parts[:middle]), size, weight) <= width:
                low = middle
            else:
                high = middle - 1
        return _cut(parts[:low]) if low else ("…" if self.width("…", size, weight) <= width else "")

    def wrap(self, value: object, size: float, width: float, lines: int, weight: int = REGULAR) -> list[str]:
        """The text in at most ``lines`` lines; the last one is cut short when there's more."""
        text = clean(value)
        if text and self.width(text, size, weight) <= width:
            return [text]
        out: list[str] = []
        line = ""
        pieces = list(_pieces(text))
        for at, piece in enumerate(pieces):
            longer = line + piece if line else piece.lstrip()
            if self.width(longer.rstrip(), size, weight) <= width:
                line = longer
                continue
            if line and len(out) + 1 >= lines:
                return [*out, self.fit("".join([line, *pieces[at:]]), size, width, weight)]
            if line:
                out.append(line.rstrip())
            line = piece.lstrip()
            while self.width(line.rstrip(), size, weight) > width:  # one word wider than the line
                if len(out) + 1 >= lines:
                    return [*out, self.fit("".join([line, *pieces[at + 1 :]]), size, width, weight)]
                head = self._head(line, size, width, weight)
                out.append(head)
                line = line[len(head) :]
        return [*out, line.rstrip()] if line.strip() else out

    def _head(self, word: str, size: float, width: float, weight: int) -> str:
        """As much of a word as fits (at least one letter)."""
        parts = _clusters(word)
        low, high = 1, len(parts)
        while low < high:
            middle = (low + high + 1) // 2
            if self.width("".join(parts[:middle]), size, weight) <= width:
                low = middle
            else:
                high = middle - 1
        return "".join(parts[:low])

    # - one line -

    def _shape(self, text: str, weight: int) -> Shaped:
        first = self._order[weight][0]
        if text and self._easy[weight].issuperset(
            text
        ):  # almost every name: the same result as below, much sooner
            whole = first.width(text)
            return Shaped(text, (Run(first, text, 0.0, whole),), whole, whole, False, False)
        ordered, rtl = _visual(text)
        pieces: list[tuple[Face, str, bool]] = []
        lost = False
        marked = False  # the last letters were a mark: one is enough for several words in a row
        unseen = 0.0  # about how wide the letters are that aren't drawn
        for letters, word in _words(ordered):
            if not word and letters[0].isspace():
                pieces.append(
                    (pieces[-1][0] if pieces else first, "  " if letters == ["\u3000"] else " ", False)
                )
                continue
            found = self._together(letters, weight) if len(letters) > 1 else None
            if found is None:
                one_by_one = [self._find(c, weight) for c in letters]
                found = [f for f in one_by_one if f is not None] if None not in one_by_one else None
            if found is not None:
                lost |= not all(whole for *_, whole in found)
                pieces += [(face, drawn, shaping) for face, drawn, shaping, _ in found]
                marked = False
                continue
            lost = True
            unseen += sum(1.0 if unicodedata.east_asian_width(c[0]) in "WF" else 0.62 for c in letters)
            if unicodedata.category(letters[0][0])[0] in "LNM" and not marked:
                pieces.append((first, MARK, False))
                marked = True
        pieces = _tidy(pieces)
        if lost and not pieces:
            pieces = [(first, MARK, False)]
        runs: list[Run] = []
        x = 0.0
        for face, drawn, shaping in _merged(pieces):
            width = face.width(drawn, shaping=shaping)
            runs.append(Run(face, drawn, x, width, shaping))
            x += width
        marks = sum(drawn == MARK for _, drawn, _ in pieces) * first.width(MARK) if lost else 0.0
        return Shaped(text, tuple(runs), max(x, x - marks + unseen), x, lost, rtl)

    def _together(self, letters: Sequence[str], weight: int) -> list[tuple[Face, str, bool, bool]] | None:
        """A word drawn with one font, so that its letters belong together; a font with half of them isn't used."""
        seen = [_seen(c) for c in letters]
        needs_shaping = any(_in(ord(c), _SHAPED) for part in seen for c in part)
        if needs_shaping and not self.shaping:
            return None
        for face in self._order[weight]:
            if all(face.has(c) for part in seen for c in part):
                return [(face, "".join(letters if needs_shaping else seen), needs_shaping, True)]
        return None

    def _find(self, cluster: str, weight: int) -> tuple[Face, str, bool, bool] | None:
        """``(font, letters, needs shaping, nothing left out)`` for one letter with its accents."""
        seen = _seen(cluster)
        needs_shaping = any(_in(ord(c), _SHAPED) for c in seen)
        if needs_shaping and not self.shaping:
            return None
        faces = self._order[weight]
        for face in faces:
            if all(face.has(c) for c in seen):
                return face, cluster if needs_shaping else seen, needs_shaping, True
        # the same letters written another way: an accent by itself, or the wide and fancy letters of "Ｖａｐｏｒ"  # noqa: RUF003
        for form in ("NFD", "NFKC"):
            other = "".join(c for c in unicodedata.normalize(form, seen) if not _unseen(c))
            if other and other != seen:
                for face in faces:
                    if all(face.has(c) for c in other):
                        return face, other, needs_shaping, True
        if (
            len(seen) > 1 and unicodedata.category(seen[0])[0] in "LN"
        ):  # the letter without an accent no font has
            for face in faces:
                if face.has(seen[0]):
                    return face, seen[0], needs_shaping, False
        return None


@functools.lru_cache(maxsize=8)
def _easy(face: Face) -> frozenset[str]:
    """The signs of a bundled font that stand for themselves, from left to right, whatever is next to them."""
    if not face.trusted:
        return frozenset()
    signs = (
        chr(n) for a, b in zip(face.starts, face.ends, strict=True) for n in range(a, min(b, 0x052F) + 1)
    )
    return frozenset(c for c in signs if unicodedata.category(c)[0] not in "MCZ" and not _unseen(c)) | {" "}


@functools.lru_cache(maxsize=4096)
def _script(c: str) -> str:
    """The script of a letter, by its name in Unicode ("GREEK SMALL LETTER ALPHA"); "" for what isn't a letter."""
    if unicodedata.category(c)[0] != "L":
        return ""
    script = unicodedata.name(c, "OTHER").split(" ")[0].split("-")[0]
    return (
        "CJK"
        if script in ("HIRAGANA", "KATAKANA", "KATAKANA-HIRAGANA", "BOPOMOFO", "IDEOGRAPHIC")
        else script
    )


def _words(clusters: Iterable[str]) -> Iterator[tuple[list[str], bool]]:
    """Letters of one script that stand together, and everything else by itself: ``(letters, whether it's a word)``."""
    word: list[str] = []
    script = ""
    for cluster in clusters:
        if not _seen(cluster):
            continue
        found = _script(cluster[0])
        if word and found != script:
            yield word, True
            word = []
        if found:
            word.append(cluster)
            script = found
        else:
            yield [cluster], False
    if word:
        yield word, True


def _cut(parts: Sequence[str]) -> str:
    return "".join(parts).rstrip(" \u3000,;:-–(") + "…"  # noqa: RUF001


def _pieces(text: str) -> Iterator[str]:
    """Where a line may end: after a space, and between the letters of scripts that are written without spaces."""
    piece = ""
    for cluster in _clusters(text):
        wide = unicodedata.east_asian_width(cluster[0]) in "WF" and unicodedata.category(cluster[0])[0] == "L"
        if piece and (wide or cluster in (" ", "\u3000")):
            yield piece
            piece = ""
        piece += cluster
    if piece:
        yield piece


def _tidy(pieces: list[tuple[Face, str, bool]]) -> list[tuple[Face, str, bool]]:
    """No space at the ends or twice where something was left out."""
    out: list[tuple[Face, str, bool]] = []
    for piece in pieces:
        if piece[1].isspace() and (not out or out[-1][1].isspace()):
            continue
        out.append(piece)
    while out and out[-1][1].isspace():
        out.pop()
    return out


def _merged(pieces: Iterable[tuple[Face, str, bool]]) -> Iterator[tuple[Face, str, bool]]:
    last: tuple[Face, str, bool] | None = None
    for face, letters, shaping in pieces:
        if last is not None and last[0] is face and last[2] == shaping:
            last = (face, last[1] + letters, shaping)
            continue
        if last is not None:
            yield last
        last = (face, letters, shaping)
    if last is not None:
        yield last


# --- right to left -------------------------------------------------------------------------------------------------


@functools.lru_cache(maxsize=1)
def _arabic() -> tuple[dict[str, dict[str, str]], dict[str, str]]:
    """The joined forms of Arabic letters, and the two-letter signs for lam with alef, as Unicode lists them."""
    forms: dict[str, dict[str, str]] = {}
    ligatures: dict[str, str] = {}
    for code in (*range(0xFB50, 0xFC00), *range(0xFE70, 0xFF00)):
        kind, _, letters = unicodedata.decomposition(chr(code)).partition(" ")
        parts = "".join(chr(int(p, 16)) for p in letters.split()) if letters else ""
        if len(parts) == 1 and unicodedata.category(parts) == "Lo":
            forms.setdefault(parts, {})[kind.strip("<>")] = chr(code)
        elif len(parts) == 2 and parts[0] == "\u0644" and code >= 0xFEF5:
            ligatures[parts + kind.strip("<>")] = chr(code)
    return forms, ligatures


def _join(text: str) -> str:
    """Arabic letters in the shapes they take next to each other. Marks don't break a word; a zero-width non-joiner does."""
    forms, ligatures = _arabic()
    letters = list(text)
    solid = [i for i, c in enumerate(letters) if unicodedata.category(c) not in ("Mn", "Me")]
    out = list(letters)
    before = False  # whether the letter before reaches over to this one
    skip = -1
    for n, i in enumerate(solid):
        if i == skip:
            continue
        c = letters[i]
        shapes = forms.get(c)
        if shapes is None:
            before = c in "\u0640\u200d"
            continue
        j = solid[n + 1] if n + 1 < len(solid) else -1
        after = letters[j] if j >= 0 else ""
        if (
            c == "\u0644"
            and after
            and (sign := ligatures.get(c + after + ("final" if before else "isolated")))
        ):
            out[i], out[j] = sign, ""
            skip, before = j, False
            continue
        touches = after in ("\u0640", "\u200d") or "final" in forms.get(after, {})
        reaches = "initial" in shapes and touches
        kind = ("medial" if reaches else "final") if before else ("initial" if reaches else "isolated")
        out[i] = shapes.get(kind) or shapes.get("isolated") or c
        before = reaches
    return "".join(out)


def _visual(text: str) -> tuple[list[str], bool]:
    """The letters (with their accents) from left to right, and whether the text itself starts at the right."""
    if not any(unicodedata.bidirectional(c) in ("R", "AL", "AN") for c in text if c > "\u0590"):
        return _clusters(text), False
    from fpdf.bidi import BidiParagraph, auto_detect_base_direction
    from fpdf.enums import TextDirection

    joined = _join(text)
    rtl = auto_detect_base_direction(joined) == TextDirection.RTL
    paragraph = BidiParagraph(joined, base_direction=TextDirection.RTL if rtl else TextDirection.LTR)
    levels = [(c.character, c.embedding_level) for c in paragraph.get_characters_with_embedding_level()]
    clusters: list[tuple[str, int]] = []
    for c, level in levels:
        if clusters and unicodedata.category(c) in ("Mn", "Me"):
            clusters[-1] = (clusters[-1][0] + c, clusters[-1][1])
        else:
            clusters.append((c.translate(_MIRRORED) if level % 2 else c, level))
    # Unicode's rule L2: turn around every stretch, from the deepest level up
    for level in range(max((n for _, n in clusters), default=0), 0, -1):
        at = 0
        while at < len(clusters):
            end = at
            while end < len(clusters) and clusters[end][1] >= level:
                end += 1
            clusters[at:end] = reversed(clusters[at:end])
            at = end + 1
    return [c for c, _ in clusters], rtl


# --- the fonts of this server ----------------------------------------------------------------------------------------


@functools.lru_cache(maxsize=1)
def bundled() -> FontSet:
    """Only the fonts Sonara comes with."""
    return FontSet(
        [
            f
            for name in ("Geist-Regular.ttf", "Geist-SemiBold.ttf")
            for f in _faces(_ASSETS / name, trusted=True)
        ]
    )


_lock = threading.Lock()
_current: tuple[float, object, FontSet] | None = None


def font_set() -> FontSet:
    """The bundled fonts and those in ``<data>/fonts``. The folder is looked at again every few seconds, so a font is used
    soon after it was put there, without a restart."""
    global _current
    folder = fonts_dir()
    with _lock:
        entry = _current
    if entry is not None and time.monotonic() - entry[0] < _RESCAN_S and entry[1] is not None:
        signature = entry[1]
        if isinstance(signature, tuple) and signature[0] == folder:
            return entry[2]
    files = _files(folder)
    signature = (folder, tuple(files))
    if entry is not None and entry[1] == signature:
        fonts = entry[2]
    else:
        more = [face for path, size, changed in files for face in _read(path, size, changed)][:MAX_FACES]
        fonts = FontSet([*bundled().faces, *more]) if more else bundled()
    with _lock:
        _current = (time.monotonic(), signature, fonts)
    return fonts


def note(count: int) -> str | None:
    """What to tell the person when letters were left out."""
    if count <= 0:
        return None
    return (f"{count} {'name uses' if count == 1 else 'names use'} characters this server's fonts can't draw. "
            "An administrator can add a font for them.")  # fmt: skip


def rounded(value: float) -> int:
    """Half up, whatever the machine does."""
    return math.floor(value + 0.5)
