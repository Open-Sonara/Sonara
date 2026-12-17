"""Drawing a Blend's cover (decisions §11.5; builder BL): what a design may say, and the picture made from it. Nothing here
reads the database, a file of the library or the network; ``artwork.py`` collects what goes in.

**A design** (:class:`Design`, also the ``content.design`` of a ``blend_artwork`` template) is data: where the pictures go
(``layout``), what they are (``sources``: album covers, artist pictures, participants' initials), the colors behind them
(``gradient``) and the name (``text``). It holds no code, no SVG, no file names and no addresses, so using somebody else's
design can't load or run anything. The built-in layouts are designs too (:data:`LAYOUTS`).

**The same in, the same out.** :func:`compose` turns a design and :class:`Parts` into a :class:`Drawing`: exactly what is
drawn, and nothing that isn't. :meth:`Drawing.digest` tells whether a cover would look different now, and :func:`draw`
gives the same bytes for the same drawing (one bundled font, no system fonts, no randomness).

The font has Latin and Cyrillic letters. A name with letters it doesn't have isn't drawn at all rather than with empty
boxes (:func:`drawable`); the website shows the name beside every cover anyway.
"""

from __future__ import annotations

import functools
import hashlib
import io
import json
import math
import unicodedata
from collections.abc import Callable, Iterable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal

from PIL import Image, ImageDraw, ImageFont, ImageOps
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, model_validator

from sonara.core.errors import ValidationFailed

__all__ = [
    "COLORS",
    "FORMAT",
    "FORMAT_VERSION",
    "LAYOUTS",
    "MAX_TILES",
    "SIZE",
    "Design",
    "Drawing",
    "Parts",
    "Tile",
    "compose",
    "draw",
    "drawable",
    "genre_colors",
    "initials",
    "parse",
    "portable",
]

FORMAT = "sonara.blend_artwork"
FORMAT_VERSION = 1
MAX_BYTES = 16 * 1024
SIZE = 1000  # pixels, square
MAX_TILES = 16
RENDERER = 1  # goes up when the same drawing looks different than before, so covers are drawn again
FONT = Path(__file__).resolve().parents[2] / "assets" / "fonts" / "Geist-SemiBold.ttf"

# The participants' colors (``blend_members.color``) on covers: white letters on them are easy to read (4.5:1 or more).
COLORS = ("#be123c", "#1d4ed8", "#15803d", "#7e22ce", "#b45309", "#0e7490",
          "#a21caf", "#4d7c0f", "#c2410c", "#4338ca", "#0f766e", "#57534e")  # fmt: skip
NEUTRAL = "#475569"  # everyone who isn't shown by name, counted
PLAIN = ("#334155", "#0f172a")  # no colors to go by
# Words in a genre's name and its two colors; the first match counts, so the narrower ones come first.
GENRES: tuple[tuple[tuple[str, ...], tuple[str, str]], ...] = (
    (("metal", "grind", "doom"), ("#3f3f46", "#7f1d1d")),
    (("punk", "hardcore", "emo"), ("#be123c", "#18181b")),
    (("hip hop", "hip-hop", "rap", "trap", "drill", "grime"), ("#b45309", "#1c1917")),
    (("r&b", "rnb", "soul", "gospel"), ("#9d174d", "#4c1d95")),
    (("funk", "disco", "boogie"), ("#c2410c", "#a21caf")),
    (("ambient", "new age", "drone"), ("#0e7490", "#1e3a8a")),
    (("drum and bass", "dubstep", "jungle", "garage"), ("#4d7c0f", "#1e1b4b")),
    (("reggae", "dub", "ska", "dancehall"), ("#15803d", "#a16207")),
    (("house", "techno", "trance", "electro", "edm", "dance", "synth", "idm"), ("#6d28d9", "#0e7490")),
    (("k-pop", "j-pop", "pop"), ("#db2777", "#7c3aed")),
    (("jazz", "swing", "bebop"), ("#92400e", "#1e3a8a")),
    (("blues",), ("#1d4ed8", "#0f172a")),
    (("classical", "baroque", "opera", "orchestra", "romantic"), ("#78350f", "#44403c")),
    (("soundtrack", "score", "musical"), ("#0f766e", "#312e81")),
    (("country", "americana", "bluegrass"), ("#a16207", "#7c2d12")),
    (("folk", "acoustic", "singer-songwriter"), ("#4d7c0f", "#78350f")),
    (("latin", "salsa", "reggaeton", "bossa", "samba", "cumbia"), ("#dc2626", "#b45309")),
    (("indie", "alternative", "shoegaze"), ("#0f766e", "#7e22ce")),
    (("rock", "grunge"), ("#b91c1c", "#1e293b")),
    (("children", "kids"), ("#0284c7", "#ca8a04")),
)  # fmt: skip

Color = Annotated[str, StringConstraints(pattern=r"^#[0-9a-fA-F]{6}$", to_lower=True)]
Source = Literal["covers", "artists", "initials"]


# --- what a design may say ------------------------------------------------------------------------------------------


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Layout(_Part):
    """``grid``: as square as the number of pictures allows. ``row``: side by side. ``circles``: round, with the name above
    or below. ``plain``: only the colors. ``gap`` and ``margin`` in thousandths of the cover, ``radius`` in percent."""

    kind: Literal["grid", "row", "circles", "plain"] = "grid"
    tiles: int = Field(default=4, ge=1, le=MAX_TILES)
    gap: int = Field(default=0, ge=0, le=60)
    margin: int = Field(default=0, ge=0, le=200)
    radius: int = Field(default=0, ge=0, le=100)


class Gradient(_Part):
    """The colors behind the pictures: of the ``covers``, the main ``genre``, the named ``participants`` or ``fixed``
    (``colors``). ``shade``: how much the cover darkens behind the name, in percent (lightens, for dark letters)."""

    source: Literal["covers", "genre", "participants", "fixed"] = "covers"
    colors: tuple[Color, ...] = Field(default=(), max_length=4)
    angle: int = Field(default=135, ge=0, le=359)
    shade: int = Field(default=60, ge=0, le=100)

    @model_validator(mode="after")
    def _has_colors(self) -> Gradient:
        if (self.source == "fixed") != bool(self.colors):
            raise ValueError("colors belong to the source fixed, which needs at least one")
        return self


class Text(_Part):
    """The Blend's name."""

    show: bool = True
    position: Literal["top", "middle", "bottom"] = "bottom"
    align: Literal["left", "center", "right"] = "left"
    size: Literal["small", "medium", "large"] = "medium"
    color: Color = "#ffffff"


class Design(_Part):
    """``sources``: the first of them that the Blend has anything of fills the pictures."""

    layout: Layout = Layout()
    sources: tuple[Source, ...] = Field(default=("covers",), max_length=3)
    gradient: Gradient = Gradient()
    text: Text = Text()

    @model_validator(mode="after")
    def _fits(self) -> Design:
        if len(set(self.sources)) != len(self.sources):
            raise ValueError("sources: each one once")
        if (self.layout.kind == "plain") == bool(self.sources):
            raise ValueError("sources: at least one, and none for the layout plain")
        if self.layout.kind == "circles" and self.text.show and self.text.position == "middle":
            raise ValueError("text.position: top or bottom with the layout circles")
        return self


LAYOUTS: dict[str, Design] = {
    "mosaic": Design(),
    "initials": Design(
        layout=Layout(kind="circles", tiles=9, gap=40, margin=90),
        sources=("initials", "covers"),
        gradient=Gradient(source="participants", shade=40),
        text=Text(align="center"),
    ),
    "artists": Design(
        layout=Layout(tiles=4, gap=16, margin=0),
        sources=("artists", "covers"),
        gradient=Gradient(source="genre"),
    ),
    "gradient": Design(
        layout=Layout(kind="plain"),
        sources=(),
        gradient=Gradient(source="covers", shade=30),
        text=Text(position="bottom", size="large"),
    ),
}


def parse(content: Any) -> tuple[str, str, Design]:
    """A ``blend_artwork`` file: ``(name, description, design)``. ValidationFailed (fields under ``content``) when this
    server can't read it."""
    if not isinstance(content, dict):
        raise ValidationFailed({"content": ["A Blend cover file (a JSON object)."]})
    try:
        size = len(json.dumps(content, separators=(",", ":"), ensure_ascii=False).encode("utf-8"))
    except (TypeError, ValueError, RecursionError) as exc:
        raise ValidationFailed({"content": ["The file holds values that aren't JSON."]}) from exc
    if size > MAX_BYTES:
        raise ValidationFailed({"content": [f"A cover design can be at most {MAX_BYTES // 1024} KB."]})
    if content.get("format") != FORMAT:
        raise ValidationFailed(
            {"content.format": [f'This isn\'t a Blend cover design ("format": "{FORMAT}").']}
        )
    version = content.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ValidationFailed({"content.version": ["Not a format version Sonara knows."]})
    if version > FORMAT_VERSION:
        raise ValidationFailed({"content.version": [f"Made with a newer Sonara (format version {version}); update "
                                                    "Sonara to use it."]})  # fmt: skip
    fields: dict[str, list[str]] = {}
    for key in sorted(set(content) - {"format", "version", "name", "description", "design"}):
        fields[f"content.{key[:64]}"] = ["Unknown field."]
    name = content.get("name")
    if not isinstance(name, str) or not (name := _line(name)) or len(name) > 100:
        fields["content.name"] = ["A name of 1 to 100 characters."]
    description = content.get("description", "")
    if not isinstance(description, str) or len(description) > 1000:
        fields["content.description"] = ["Text of at most 1000 characters."]
    design = None
    try:
        design = Design.model_validate_json(json.dumps(content.get("design")), strict=True)
    except ValidationError as exc:
        for err in exc.errors():
            where = ".".join(["content.design", *(str(p) for p in err["loc"])])
            fields.setdefault(where, []).append(str(err["msg"]).removeprefix("Value error, "))
    if fields or design is None:
        raise ValidationFailed(fields)
    return str(name), _line(str(description)), design


def portable(name: str, description: str, design: Design) -> dict[str, Any]:
    """The file :func:`parse` reads."""
    return {"format": FORMAT, "version": FORMAT_VERSION, "name": name, "description": description,
            "design": design.model_dump(mode="json")}  # fmt: skip


def _line(value: str) -> str:
    return " ".join("".join(" " if unicodedata.category(c)[0] in "CZ" else c for c in value).split())


# --- what goes in ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Parts:
    """What a Blend has for a cover. Pictures are named by the SHA-256 of their file (``artwork.sha256``, hex).
    ``people``: the initials and color number of those who are named; ``others``: how many more take part."""

    title: str = ""
    covers: Sequence[str] = ()
    artists: Sequence[str] = ()
    people: Sequence[tuple[str, int]] = ()
    others: int = 0
    cover_colors: Sequence[str] = ()
    genre: str | None = None


@dataclass(frozen=True)
class Tile:
    """A picture, or letters on a color."""

    picture: str | None = None
    letters: str = ""
    color: str = ""


@dataclass(frozen=True)
class Drawing:
    """Exactly what is drawn."""

    design: Design
    title: str = ""
    tiles: tuple[Tile, ...] = ()
    colors: tuple[str, ...] = PLAIN
    renderer: int = field(default=RENDERER)

    def digest(self) -> str:
        shown = {"design": self.design.model_dump(mode="json"), "title": self.title, "tiles": [asdict(t) for t in self.tiles],
                 "colors": self.colors, "renderer": self.renderer}  # fmt: skip
        return hashlib.sha256(json.dumps(shown, sort_keys=True).encode()).hexdigest()

    @property
    def names_people(self) -> bool:
        """Whether somebody's initials or color are in it."""
        return any(t.letters and not t.letters.startswith("+") for t in self.tiles) or (
            self.design.gradient.source == "participants" and self.colors != PLAIN
        )


def genre_colors(name: str | None) -> tuple[str, str]:
    """The two colors of a genre."""
    lowered = (name or "").lower()
    return next((colors for words, colors in GENRES if any(w in lowered for w in words)), PLAIN)


def initials(name: str) -> str:
    """Up to two letters for a name, as the website writes them ("Sam Rivera": SR, "zoey": ZO); "" when the font doesn't
    have them."""
    words = ["".join(c for c in word if c.isalnum()) for word in unicodedata.normalize("NFC", name).split()]
    words = [w for w in words if w]
    if not words:
        return ""
    letters = words[0][:2] if len(words) == 1 else words[0][0] + words[-1][0]
    return drawable(letters.upper())


def compose(design: Design, parts: Parts, *, show_title: bool = True) -> Drawing:
    """What this design draws for these parts."""
    tiles: list[Tile] = []
    for source in design.sources if design.layout.kind != "plain" else ():
        tiles = _tiles(source, parts, design.layout.tiles)
        if tiles:
            break
    wanted = design.gradient
    colors: tuple[str, ...]
    if wanted.source == "fixed":
        colors = wanted.colors
    elif wanted.source == "participants":
        colors = tuple(dict.fromkeys(_deep(COLORS[c % len(COLORS)]) for _, c in parts.people))[:4] or PLAIN
    elif wanted.source == "covers" and parts.cover_colors:
        colors = tuple(dict.fromkeys(parts.cover_colors))[:3]
    else:
        colors = genre_colors(parts.genre)
    return Drawing(
        design, drawable(parts.title) if show_title and design.text.show else "", tuple(tiles), colors
    )


def _tiles(source: str, parts: Parts, most: int) -> list[Tile]:
    if source != "initials":
        pictures = parts.covers if source == "covers" else parts.artists
        return [Tile(picture=p) for p in list(dict.fromkeys(pictures))[:most]]
    if not parts.people:
        return []
    others = parts.others
    shown = list(parts.people)
    if len(shown) + (others > 0) > most:
        keep = max(1, most - 1)
        others += len(shown) - keep
        shown = shown[:keep]
    tiles = [Tile(letters=letters, color=COLORS[c % len(COLORS)]) for letters, c in shown]
    if others > 0 and len(tiles) < most:
        tiles.append(Tile(letters=f"+{others}", color=NEUTRAL))
    return tiles


# --- the font -------------------------------------------------------------------------------------------------------


@functools.lru_cache(maxsize=32)
def _font(size: int) -> ImageFont.FreeTypeFont:
    return ImageFont.truetype(str(FONT), size, layout_engine=ImageFont.Layout.BASIC)


@functools.lru_cache(maxsize=4096)
def _has(character: str) -> bool:
    font = _font(40)
    return bytes(font.getmask(character)) != bytes(font.getmask("\U0010fffe"))


def drawable(value: str) -> str:
    """``value`` as far as the font can draw it: symbols and emoji it doesn't have are left out, and with any letter or
    digit it doesn't have the result is empty."""
    out: list[str] = []
    for c in unicodedata.normalize("NFC", _line(value)):
        if c == " " or _has(c):
            out.append(c)
        elif unicodedata.category(c)[0] in "LNM" and c not in "\ufe0e\ufe0f\u20e3":
            return ""
    return " ".join("".join(out).split())


# --- drawing --------------------------------------------------------------------------------------------------------


def _rgb(color: str) -> tuple[int, int, int]:
    return int(color[1:3], 16), int(color[3:5], 16), int(color[5:7], 16)


def _deep(color: str) -> str:
    """Darker, so that a participant's circle stands out from the same color behind it."""
    return "#{:02x}{:02x}{:02x}".format(
        *(round(a * 0.45 + b * 0.55) for a, b in zip(_rgb(color), (15, 23, 42), strict=True))
    )


def _is_light(color: str) -> bool:
    r, g, b = _rgb(color)
    return 0.299 * r + 0.587 * g + 0.114 * b > 140


def _gradient(colors: Sequence[str], angle: int) -> Image.Image:
    """A linear gradient; ``angle`` as in CSS (180: from top to bottom). Worked out small and scaled up, which is smooth."""
    stops = [_rgb(c) for c in colors]
    if len(stops) == 1:
        return Image.new("RGB", (SIZE, SIZE), stops[0])
    small = 100
    dx, dy = math.sin(math.radians(angle)), -math.cos(math.radians(angle))
    length = abs(dx) + abs(dy)
    pixels = bytearray()
    for y in range(small):
        for x in range(small):
            at = (((x + 0.5) / small - 0.5) * dx + ((y + 0.5) / small - 0.5) * dy) / length + 0.5
            at = min(max(at, 0.0), 1.0) * (len(stops) - 1)
            first = min(int(at), len(stops) - 2)
            part = at - first
            pixels += bytes(
                round(a + (b - a) * part) for a, b in zip(stops[first], stops[first + 1], strict=True)
            )
    return Image.frombytes("RGB", (small, small), bytes(pixels)).resize(
        (SIZE, SIZE), Image.Resampling.BICUBIC
    )


def _rows(count: int, kind: str) -> list[int]:
    """How many tiles go in each row."""
    if kind == "row":
        return [count]
    across = math.ceil(math.sqrt(count))
    rows = math.ceil(count / across)
    out = [across] * (rows - 1)
    return [*out, count - sum(out)]


def _boxes(design: Design, count: int, area: tuple[int, int, int, int]) -> list[tuple[int, int, int, int]]:
    """Where the tiles go: the rows fill the area; circles are the same size everywhere and centered."""
    left, top, right, bottom = area
    gap = design.layout.gap * SIZE // 1000
    rows = _rows(count, design.layout.kind)
    height = bottom - top
    out: list[tuple[int, int, int, int]] = []
    if design.layout.kind == "circles":
        most = max(rows)
        side = min((right - left - gap * (most - 1)) // most, (height - gap * (len(rows) - 1)) // len(rows))
        y = top + (height - side * len(rows) - gap * (len(rows) - 1)) // 2
        for n in rows:
            x = left + (right - left - side * n - gap * (n - 1)) // 2
            for i in range(n):
                out.append((x + i * (side + gap), y, x + i * (side + gap) + side, y + side))
            y += side + gap
        return out
    for r, n in enumerate(rows):
        y0 = top + (height + gap) * r // len(rows)
        y1 = top + (height + gap) * (r + 1) // len(rows) - gap
        for i in range(n):
            x0 = left + (right - left + gap) * i // n
            x1 = left + (right - left + gap) * (i + 1) // n - gap
            out.append((x0, y0, x1, y1))
    return out


def _mask(size: tuple[int, int], radius: int) -> Image.Image:
    """Rounded corners without jagged edges: drawn four times as large."""
    big = (size[0] * 4, size[1] * 4)
    mask = Image.new("L", big, 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, big[0] - 1, big[1] - 1), radius=radius * 4, fill=255)
    return mask.resize(size, Image.Resampling.LANCZOS)


def _tile(
    tile: Tile, size: tuple[int, int], open_picture: Callable[[str], Image.Image | None]
) -> Image.Image:
    picture = open_picture(tile.picture) if tile.picture else None
    if picture is not None:
        return ImageOps.fit(picture.convert("RGB"), size, Image.Resampling.LANCZOS)
    image = Image.new("RGB", size, _rgb(tile.color or NEUTRAL))
    if tile.letters:
        font = _font(max(12, int(min(size) * (0.42 if len(tile.letters) < 3 else 0.32))))
        ImageDraw.Draw(image).text(
            (size[0] / 2, size[1] / 2), tile.letters, font=font, fill="#ffffff", anchor="mm"
        )
    return image


def _wrap(words: Sequence[str], font: ImageFont.FreeTypeFont, width: int) -> list[str]:
    """The words in as few lines as they need."""
    lines: list[str] = []
    for word in words:
        if lines and font.getlength(f"{lines[-1]} {word}") <= width:
            lines[-1] = f"{lines[-1]} {word}"
        else:
            lines.append(word)
    return lines


def _pieces(word: str, font: ImageFont.FreeTypeFont, width: int) -> list[str]:
    """A word that is wider than a line, broken where the line ends."""
    out = [""]
    for c in word:
        if font.getlength(out[-1] + c) > width:
            out.append("")
        out[-1] += c
    return out


def _title(value: str, size: str, width: int) -> tuple[ImageFont.FreeTypeFont, list[str]]:
    """The largest letters in which the name fits in three lines; a very long one is cut with an ellipsis."""
    words = value.split()
    for points in range({"small": 72, "medium": 100, "large": 136}[size], 43, -4):
        font = _font(points)
        if all(font.getlength(word) <= width for word in words):
            lines = _wrap(words, font, width)
            if len(lines) <= 3:
                return font, lines
    font = _font(44)
    lines = _wrap([piece for word in words for piece in _pieces(word, font, width)], font, width)
    if len(lines) > 3:
        last = lines[2]
        while last and font.getlength(last + "…") > width:
            last = last[:-1]
        lines = [*lines[:2], last.rstrip() + "…"]
    return font, lines


def _shade(image: Image.Image, design: Design, band: int) -> None:
    """Darken (for light letters) or lighten the cover behind the name."""
    strongest = design.gradient.shade * 235 // 100
    if not strongest:
        return
    ink = "#000000" if _is_light(design.text.color) else "#ffffff"
    if design.text.position == "middle":
        mask = Image.new("L", (SIZE, SIZE), strongest * 2 // 3)
    else:
        reach = min(SIZE, band * 2)
        ramp = Image.new("L", (1, SIZE), 0)
        for i in range(reach):  # 0 at the far end, strongest behind the letters
            at = min(1.0, (i / reach) * 1.5)
            alpha = round(strongest * at * at * (3 - 2 * at))
            ramp.putpixel((0, SIZE - reach + i if design.text.position == "bottom" else reach - 1 - i), alpha)
        mask = ramp.resize((SIZE, SIZE))
    image.paste(Image.new("RGB", (SIZE, SIZE), ink), (0, 0), mask)


def draw(drawing: Drawing, open_picture: Callable[[str], Image.Image | None]) -> bytes:
    """The cover as a PNG of :data:`SIZE` pixels. ``open_picture`` gives the picture of a tile (None: it can't be read,
    and the tile stays a plain color)."""
    design = drawing.design
    image = _gradient(drawing.colors, design.gradient.angle)
    margin = design.layout.margin * SIZE // 1000
    pad = max(margin, 64)
    font, lines = (
        _title(drawing.title, design.text.size, SIZE - 2 * pad) if drawing.title else (_font(44), [])
    )
    line_height = int(font.size * 1.15)
    band = pad + line_height * len(lines) if lines else 0
    apart = (
        design.layout.kind == "circles"
    )  # the name has its own place: nothing to darken but what's behind it
    if lines and apart:
        _shade(image, design, band)
    if drawing.tiles:
        top, bottom = margin, SIZE - margin
        if apart and lines:
            if design.text.position == "top":
                top = max(top, band + 24)
            else:
                bottom = min(bottom, SIZE - band - 24)
        for tile, box in zip(drawing.tiles, _boxes(design, len(drawing.tiles), (margin, top, SIZE - margin, bottom)),
                             strict=True):  # fmt: skip
            size = (max(1, box[2] - box[0]), max(1, box[3] - box[1]))
            rounded = 100 if apart else design.layout.radius
            mask = _mask(size, min(size) * rounded // 200) if rounded else None
            image.paste(_tile(tile, size, open_picture), box[:2], mask)
    if lines:
        if not apart:
            _shade(image, design, band)
        pen = ImageDraw.Draw(image)
        height = line_height * len(lines)
        y = {"top": pad, "middle": (SIZE - height) // 2, "bottom": SIZE - pad - height}[design.text.position]
        x, anchor = {"left": (pad, "la"), "center": (SIZE // 2, "ma"), "right": (SIZE - pad, "ra")}[
            design.text.align
        ]
        for line in lines:
            pen.text((x, y), line, font=font, fill=design.text.color, anchor=anchor)
            y += line_height
    out = io.BytesIO()
    image.save(out, "PNG", optimize=True)
    return out.getvalue()


def names(people: Iterable[tuple[str, int]]) -> tuple[tuple[str, int], ...]:
    """Names and color numbers as :attr:`Parts.people` wants them."""
    return tuple((initials(name), color) for name, color in people)
