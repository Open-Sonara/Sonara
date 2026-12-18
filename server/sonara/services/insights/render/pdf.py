"""PDF files from blocks: headings, text, numbers, tables and charts (:func:`pdf`).

The blocks are laid out into pages first (one :class:`~.scene.Scene` each, in points), then written with fpdf2: shapes stay
shapes and text stays text that can be selected, copied and searched, also where the fonts of this server can't draw it.
Headings are the file's bookmarks, the head of a table is repeated on every page, and the same document is always the same
file: its date is the caller's, not the clock's.
"""

from __future__ import annotations

import contextlib
import io
import logging
import re
import tempfile
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal
from itertools import islice
from pathlib import Path
from typing import Any, Literal
from unicodedata import bidirectional

from fpdf import FPDF, ViewerPreferences
from PIL import Image

from sonara.services.insights.render.charts import Box, draw_chart, natural_height
from sonara.services.insights.render.fonts import BOLD, Face, FontSet, bundled, clean, font_set, note
from sonara.services.insights.render.scene import (
    Circle,
    Gradient,
    Line,
    Picture,
    Rect,
    Rendered,
    Scene,
    Text,
    gradient_image,
    rounded_corners,
)
from sonara.services.insights.render.scene import Path as Outline
from sonara.services.insights.render.spec import ChartSpec
from sonara.services.insights.render.theme import PRINT, rgb
from sonara.services.insights.render.values import bare, format_value

__all__ = ["PAPER", "Block", "Chart", "Column", "Document", "Heading", "Note", "Number", "Numbers", "PageBreak", "Paragraph",
           "Table", "pdf", "table_from_result"]  # fmt: skip

logger = logging.getLogger("sonara.insights.pdf")

PAPER: dict[str, tuple[float, float]] = {"A4": (595.28, 841.89), "Letter": (612.0, 792.0)}
MAX_ROWS = 10_000  # of all tables together; about 250 pages
_SIDE, _TOP, _BOTTOM = 50.0, 50.0, 62.0
_LANGUAGE = re.compile(r"[A-Za-z]{2,3}(-[A-Za-z0-9]{2,8}){0,4}")
_CHART = 0.8  # how large charts are: their text has the size of the tables' then


# --- what a document holds --------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Heading:
    """``level``: 1 or 2. Also a bookmark."""

    text: str
    level: int = 1


@dataclass(frozen=True, slots=True)
class Paragraph:
    text: str


@dataclass(frozen=True, slots=True)
class Note:
    """Small print: what numbers rest on, what is missing."""

    text: str


@dataclass(frozen=True, slots=True)
class Number:
    """``value`` as text (``values.format_value``); ``detail``: for example what changed."""

    value: str
    label: str
    detail: str = ""


@dataclass(frozen=True, slots=True)
class Numbers:
    """Large numbers side by side, up to four in a row."""

    items: Sequence[Number]


@dataclass(frozen=True, slots=True)
class Column:
    """``unit``: how numbers are written (``values.format_value``). ``number``: at the right, in one line; text can take
    three lines. ``weight``: how much of the room a text column gets, compared with the others."""

    label: str
    unit: str = ""
    number: bool = False
    weight: float | None = None


@dataclass(frozen=True, slots=True)
class Table:
    """``rows``: one value for each column; numbers are formatted with the column's unit, ``None`` is "not recorded". They
    are read once and can come from a database cursor; :data:`MAX_ROWS` of them fit into a file."""

    columns: Sequence[Column]
    rows: Iterable[Sequence[Any]]


@dataclass(frozen=True, slots=True)
class Chart:
    spec: ChartSpec
    pictures: Mapping[str, Image.Image | None] | None = None
    height: float | None = None


@dataclass(frozen=True, slots=True)
class PageBreak:
    pass


Block = Heading | Paragraph | Note | Numbers | Table | Chart | PageBreak


@dataclass(frozen=True, slots=True)
class Document:
    """``created``: the date the file says it was made (the same date gives the same file). ``lines``: small lines under
    the title, such as a name or a date."""

    title: str
    created: datetime
    blocks: Sequence[Block] = field(default=())
    period: str = ""
    lines: Sequence[str] = ()
    paper: Literal["A4", "Letter"] = "A4"
    landscape: bool = False
    language: str = "en"


def table_from_result(result: Mapping[str, Any]) -> Table:
    """A query engine's ``Result`` as a table with all its dimensions and measures."""
    query, rows = result.get("query") or {}, result.get("rows") or []
    first = rows[0] if rows else {}
    dims = [str(d) for d in query.get("dimensions") or first.get("keys") or {}]
    metrics = [str(m) for m in query.get("metrics") or first.get("values") or {}]
    named = {str(c.get("key")): c for c in result.get("columns") or [] if isinstance(c, Mapping)}
    columns = [Column(str(named.get(d, {}).get("label") or d)) for d in dims]
    columns += [
        Column(str(named.get(m, {}).get("label") or m), str(named.get(m, {}).get("unit") or ""), number=True)
        for m in metrics
    ]

    def cells() -> Iterator[tuple[Any, ...]]:
        for row in rows:
            keys, values = row.get("keys") or {}, row.get("values") or {}
            names = [
                k.get("label") or k.get("id") if isinstance(k := keys.get(d), Mapping) else k for d in dims
            ]
            numbers = [v.get("value") if isinstance(v := values.get(m), Mapping) else v for m in metrics]
            yield (*(n if n not in (None, "") else "Unknown" for n in names), *numbers)

    return Table(columns, cells())


# --- pages -----------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Mark:
    text: str
    level: int
    page: int
    y: float


@dataclass(frozen=True, slots=True)
class _Row:
    cells: tuple[str, ...]
    unknown: frozenset[int]


def _ready(blocks: Iterable[Block]) -> list[Any]:
    """The blocks with their rows read and written out, so they can be laid out more than once."""
    out: list[Any] = []
    left = MAX_ROWS
    for block in blocks:
        if not isinstance(block, Table):
            out.append(block)
            continue
        rows = list(islice(block.rows, left + 1))
        out.append((tuple(block.columns), [_row(block.columns, r) for r in rows[:left]]))
        if len(rows) > left:
            out.append(
                Note(f"Only the first {MAX_ROWS:,} rows fit into this file. A CSV export has all of them.")
            )
        left -= min(left, len(rows))
    return out


def _row(columns: Sequence[Column], row: Sequence[Any]) -> _Row:
    cells = []
    for column, value in zip(columns, row, strict=True):
        if value is None:
            cells.append(format_value(None))
        elif isinstance(value, bool):
            cells.append("Yes" if value else "No")
        elif isinstance(value, int | float | Decimal):
            cells.append(
                format_value(float(value) if isinstance(value, Decimal) else value, bare(column.unit))
            )
        else:
            cells.append(clean(value, 600))
    return _Row(tuple(cells), frozenset(n for n, v in enumerate(row) if v is None))


class _Layout:
    """Puts blocks onto pages, one under the other."""

    def __init__(self, document: Document, fonts: FontSet) -> None:
        self.document, self.fonts = document, fonts
        w, h = PAPER[document.paper]
        self.w, self.h = (h, w) if document.landscape else (w, h)
        self.width = self.w - 2 * _SIDE
        self.pages: list[Scene] = []
        self.marks: list[_Mark] = []
        self._page()

    @property
    def scene(self) -> Scene:
        return self.pages[-1]

    @property
    def bottom(self) -> float:
        return self.h - _BOTTOM

    def _page(self) -> None:
        self.pages.append(Scene(self.w, self.h, background=PRINT.background, fonts=self.fonts))
        self.y = _TOP

    def _room(self, height: float) -> None:
        """A new page when so much doesn't fit on this one."""
        if self.y + height > self.bottom and self.y > _TOP:
            self._page()

    def run(self, blocks: Sequence[Any]) -> None:
        self._title()
        for n, block in enumerate(blocks):
            match block:
                case Heading():
                    self._heading(block, blocks[n + 1] if n + 1 < len(blocks) else None)
                case Paragraph():
                    self._text(block.text, 10.5, PRINT.text, after=9)
                case Note():
                    self._text(block.text, 9, PRINT.muted, after=9)
                case Numbers():
                    self._numbers(block.items)
                case Chart():
                    self._chart(block)
                case PageBreak():
                    if self.y > _TOP:
                        self._page()
                case _:
                    self._table(*block)
        if sentence := note(
            len({t.text for page in self.pages for t, shaped in page.texts() if shaped.lost})
        ):
            self._text(sentence, 9, PRINT.muted, after=0)
        self._footers()

    def _title(self) -> None:
        d = self.document
        size = 22.0
        lines = len(self.fonts.wrap(d.title, size, self.width, 4, BOLD))
        self.scene.text(_SIDE, self.y + size * 0.8, d.title, size, PRINT.text, weight=BOLD, width=self.width, lines=4,
                        leading=1.2)  # fmt: skip
        self.y += size * 1.2 * lines + 4
        for n, line in enumerate((d.period, *d.lines)):
            if line:
                self.scene.text(
                    _SIDE, self.y + 10, line, 11 if n == 0 else 9.5, PRINT.muted, width=self.width
                )
                self.y += 16
        self.y += 14

    def _heading(self, block: Heading, following: Any) -> None:
        level = min(max(block.level, 1), 2)
        size = 15.0 if level == 1 else 12.0
        lines = self.fonts.wrap(block.text, size, self.width, 3, BOLD)
        before = (12 if level == 1 else 6) if self.y > _TOP else 0
        high = len(lines) * size * 1.25 + 8
        # never alone at the end of a page
        with_it = 60.0
        if isinstance(following, Chart):
            with_it = self._chart_height(following)
        self._room(before + high + min(with_it, self.bottom - _TOP - before - high))
        self.y += before if self.y > _TOP else 0
        self.marks.append(_Mark(clean(block.text, 300) or "\u2013", level - 1, len(self.pages) - 1, self.y))
        self.scene.text(
            _SIDE,
            self.y + size * 0.85,
            block.text,
            size,
            PRINT.text,
            weight=BOLD,
            width=self.width,
            lines=3,
            leading=1.25,
        )
        self.y += high

    def _text(self, value: str, size: float, color: str, *, after: float) -> None:
        """A paragraph, which may go on at the next page."""
        for part in str(value)[:20_000].split("\n"):
            for line in self.fonts.wrap(clean(part, 8000), size, self.width, 400):
                self._room(size * 1.45)
                self.scene.text(_SIDE, self.y + size, line, size, color, width=self.width)
                self.y += size * 1.45
        self.y += after

    def _numbers(self, items: Sequence[Number]) -> None:
        across = min(4, max(1, len(items)))
        gap = 14.0
        wide = (self.width - gap * (across - 1)) / across
        size = 20.0
        while size > 11 and any(self.fonts.width(i.value, size, BOLD) > wide for i in items):
            size -= 0.5
        for start in range(0, len(items), across):
            part = items[start : start + across]
            labels = max(len(self.fonts.wrap(i.label, 9, wide, 2)) for i in part)
            details = max(len(self.fonts.wrap(i.detail, 9, wide, 2)) if i.detail else 0 for i in part)
            high = size * 1.1 + (labels + details) * 12 + 14
            self._room(high)
            for n, item in enumerate(part):
                x = _SIDE + n * (wide + gap)
                y = self.y + size * 0.85
                self.scene.text(x, y, item.value, size, PRINT.text, weight=BOLD, width=wide)
                y = self.scene.text(x, y + 13, item.label, 9, PRINT.muted, width=wide, lines=2)
                if item.detail:
                    self.scene.text(x, y + 12, item.detail, 9, PRINT.muted, width=wide, lines=2)
            self.y += high

    def _chart_height(self, block: Chart) -> float:
        high = block.height or natural_height(block.spec, self.width, u=_CHART, fonts=self.fonts)
        return min(high, self.bottom - _TOP - 60)  # its heading still fits above it

    def _chart(self, block: Chart) -> None:
        high = self._chart_height(block)
        self._room(high)
        draw_chart(
            self.scene,
            block.spec,
            Box(_SIDE, self.y, self.width, high),
            theme=PRINT,
            u=_CHART,
            pictures=block.pictures,
        )
        self.y += high + 18

    # - tables -

    def _widths(self, columns: Sequence[Column], rows: Sequence[_Row], size: float) -> list[float]:
        """Numbers get the room they need, text shares the rest."""
        natural = []
        for n, column in enumerate(columns):
            found = [self.fonts.width(column.label, size - 0.5, BOLD)]
            found += [self.fonts.width(row.cells[n], size) for row in rows[:300]]
            natural.append(max(found) + 12)
        texts = [n for n, c in enumerate(columns) if not c.number] or [0]
        fixed = sum(w for n, w in enumerate(natural) if n not in texts)
        room = self.width - fixed
        if room < 70 * len(texts):  # too many numbers: everything gets narrower
            return [w * self.width / sum(natural) for w in natural]
        shares = {n: columns[n].weight or min(natural[n], 240) for n in texts}
        whole = sum(shares.values())
        return [room * shares[n] / whole if n in shares else w for n, w in enumerate(natural)]

    def _table(self, columns: Sequence[Column], rows: Sequence[_Row]) -> None:
        if not columns:
            return
        size = 9.0 if len(columns) <= 8 else 7.5
        widths = self._widths(columns, rows, size)
        step = size * 1.3
        heads = [
            self.fonts.wrap(c.label, size - 0.5, w - 10, 2, BOLD)
            for c, w in zip(columns, widths, strict=True)
        ]
        head = max(1, *(len(h) for h in heads)) * step + 7

        def line(color: str) -> None:
            self.scene.line([(_SIDE, self.y), (_SIDE + self.width, self.y)], color, width=0.6)

        def right(n: int, x: float) -> float:
            """Where numbers end: the last column's at the end of the line below them."""
            return x + widths[n] - (0 if n == len(columns) - 1 else 8)

        def header() -> None:
            x = _SIDE
            for at, (column, words, w) in enumerate(zip(columns, heads, widths, strict=True)):
                for n, text in enumerate(words):
                    y = self.y + head - 6 - (len(words) - 1 - n) * step
                    self.scene.text(right(at, x) if column.number else x, y, text, size - 0.5, PRINT.muted, weight=BOLD,
                                    anchor="end" if column.number else "start", width=w - 8)  # fmt: skip
                x += w
            self.y += head
            line(PRINT.axis)

        self._room(head + step * 2 + 14)
        header()
        if not rows:
            self._text("\nNothing recorded.", size, PRINT.muted, after=12)
            return
        for row in rows:
            cells = [[self.fonts.fit(text, size, w - 8)] if c.number else self.fonts.wrap(text, size, w - 10, 3)
                     for c, text, w in zip(columns, row.cells, widths, strict=True)]  # fmt: skip
            high = max(1, *(len(c) for c in cells)) * step + 5
            if self.y + high > self.bottom:
                self._page()
                header()
            x = _SIDE
            for n, (column, words, w) in enumerate(zip(columns, cells, widths, strict=True)):
                color = PRINT.muted if n in row.unknown else PRINT.text
                for k, text in enumerate(words):
                    self.scene.text(right(n, x) if column.number else x, self.y + 3 + size + k * step - 0.5, text, size, color,
                                    anchor="end" if column.number else "start", width=w - 8)  # fmt: skip
                x += w
            self.y += high
            line(PRINT.grid)
        self.y += 18

    def _footers(self) -> None:
        for n, page in enumerate(self.pages, 1):
            number = f"Page {n} of {len(self.pages)}"
            y = self.h - 30
            page.text(self.w - _SIDE, y, number, 8.5, PRINT.muted, anchor="end")
            page.text(
                _SIDE,
                y,
                self.document.title,
                8.5,
                PRINT.muted,
                width=self.width - page.measure(number, 8.5) - 24,
            )


# --- the file --------------------------------------------------------------------------------------------------------------


class _UnusableFont(Exception):
    def __init__(self, face: Face) -> None:
        super().__init__(face.key)
        self.face = face


def pdf(document: Document, *, fonts: FontSet | None = None) -> Rendered:
    """The document as a PDF file. ``notes`` of the result says when names couldn't be drawn; the file says it, too."""
    blocks = _ready(document.blocks)
    usable = (fonts or font_set()).plain()
    while True:
        layout = _Layout(document, usable)
        layout.run(blocks)
        try:
            data = _write(document, layout)
        except _UnusableFont as broken:  # a file pictures can be drawn with can still be no font for a PDF
            logger.warning("font file %s can't be put into a PDF", broken.face.path.name)
            rest = [f for f in usable.faces if f.path != broken.face.path]
            usable = FontSet(rest, shaping=False) if rest else bundled().plain()
            continue
        return Rendered(
            data, "application/pdf", len({t.text for p in layout.pages for t, s in p.texts() if s.lost})
        )


def _write(document: Document, layout: _Layout) -> bytes:
    used: dict[Face, set[str]] = {}
    for page in layout.pages:
        for _, shaped in page.texts():
            for run in shaped.runs:
                used.setdefault(run.face, set()).update(run.text)
    with tempfile.TemporaryDirectory(prefix="sonara-pdf-", ignore_cleanup_errors=True) as folder:
        file = _File(layout.w, layout.h)
        file.set_title(clean(document.title, 300))
        file.set_lang(document.language if _LANGUAGE.fullmatch(document.language) else "en")
        file.set_creator("Sonara")
        file.set_creation_date(document.created)
        file.viewer_preferences = ViewerPreferences(display_doc_title=True)
        for face, letters in used.items():
            file.add_face(face, letters, Path(folder))
        marks = list(layout.marks)
        for n, page in enumerate(layout.pages):
            file.add_page()
            while marks and marks[0].page == n:
                mark = marks.pop(0)
                file.bookmark(mark.text, mark.level, mark.y)
            file.scene(page)
        try:
            return bytes(file.output())
        finally:
            file.close_fonts()


class _File(FPDF):
    """Writes scenes onto pages of the same size."""

    def __init__(self, width: float, height: float) -> None:
        super().__init__(unit="pt", format=(width, height))
        self.set_auto_page_break(False)
        self.set_margin(0)
        self.names: dict[Face, str] = {}

    def add_face(self, face: Face, letters: set[str], folder: Path) -> None:
        name = f"sonara{len(self.names)}"
        try:
            # a whole font for Chinese, or one with adjustable weights, takes seconds to read: only its letters are passed on
            path = (
                face.path
                if face.trusted
                else _part(
                    face,
                    letters,
                    folder / f"{name}.{'otf' if face.path.suffix.lower() in ('.otf', '.otc') else 'ttf'}",
                )
            )
            self.add_font(name, "", path)
        except Exception as exc:  # readers of fonts fail in many ways
            raise _UnusableFont(face) from exc
        self.names[face] = name

    def close_fonts(self) -> None:
        """Their files can't be deleted on Windows while they are open."""
        for font in self.fonts.values():
            if hasattr(font, "ttfont"):
                font.ttfont.close()

    def bookmark(self, text: str, level: int, y: float) -> None:
        self.set_xy(0, y)
        self.start_section(text, level=level, strict=False)

    def scene(self, scene: Scene) -> None:
        for e in scene.elements:
            match e:
                case Rect():
                    self._rect(e, scene)
                case Line():
                    self.set_draw_color(*rgb(e.color))
                    self.set_line_width(e.width)
                    self.set_dash_pattern(*(e.dash or (0, 0)))
                    self.polyline(list(e.points))
                case Outline():
                    self._shape(e)
                case Circle():
                    self.set_fill_color(*rgb(e.fill))
                    self.circle(e.x, e.y, e.r, style="F")
                case Picture():
                    self._picture(e)
                case Text():
                    self._text(e, scene)

    def _rect(self, e: Rect, scene: Scene) -> None:
        if e is scene.elements[0] and e.fill == "#ffffff":
            return  # paper is white
        if isinstance(e.fill, Gradient):
            self._image(gradient_image((max(1, round(e.w)), max(1, round(e.h))), e.fill), e.x, e.y, e.w, e.h)
            return
        with self._opacity(e.opacity):
            self.set_fill_color(*rgb(e.fill))
            self.rect(e.x, e.y, e.w, e.h, style="F", round_corners=e.radius > 0, corner_radius=e.radius)

    def _opacity(self, value: float) -> Any:
        return self.local_context(fill_opacity=value) if value < 1 else contextlib.nullcontext()

    def _shape(self, e: Outline) -> None:
        with self.new_path() as path:
            path.style.fill_color = e.fill
            path.style.fill_opacity = e.opacity
            path.style.stroke_color = None
            path.style.auto_close = False
            for name, *v in e.commands:
                if name == "M":
                    path.move_to(v[0], v[1])
                elif name == "L":
                    path.line_to(v[0], v[1])
                elif name == "C":
                    path.curve_to(*v)
                else:
                    path.close()

    def _picture(self, e: Picture) -> None:
        image = e.image
        if e.radius:  # its corners become paper
            paper = Image.new("RGB", image.size, "#ffffff")
            paper.paste(image, (0, 0), rounded_corners(image.size, e.radius * image.width / e.w))
            image = paper
        self._image(image, e.x, e.y, e.w, e.h)

    def _image(self, image: Image.Image, x: float, y: float, w: float, h: float) -> None:
        out = io.BytesIO()
        image.save(out, "JPEG", quality=86, subsampling=0)
        self.image(out, x=x, y=y, w=w, h=h)

    def _text(self, e: Text, scene: Scene) -> None:
        shaped = scene.fonts.shape(e.text, e.weight)
        x = e.x - {"start": 0.0, "middle": 0.5, "end": 1.0}[e.anchor] * shaped.drawn * e.size
        # What couldn't be drawn can still be copied and searched. Right-to-left text goes without: readers turn it around
        # themselves, and would do it to this, too.
        drawn = "".join(run.text for run in shaped.runs)
        other = drawn != shaped.text and (
            shaped.lost or not any(bidirectional(c) in ("R", "AL") for c in drawn)
        )
        if other:
            self._out(
                f"/Span <</ActualText <FEFF{shaped.text.encode('utf-16-be', 'replace').hex().upper()}>>> BDC"
            )
        self.set_text_color(*rgb(e.fill))
        for run in shaped.runs:
            self.set_font(self.names[run.face], size=e.size)
            self.text(x + run.x * e.size, e.y, run.text)
        if other:
            self._out("EMC")


# What a PDF needs of a font: no rules for putting letters together, no signatures, no tables of one maker.
_TABLES = frozenset({"GlyphOrder", "head", "hhea", "hmtx", "maxp", "cmap", "name", "OS/2", "post", "glyf", "loca", "CFF ", "CFF2",
                     "VORG", "fvar", "gvar", "avar", "HVAR", "MVAR", "STAT"})  # fmt: skip


def _part(face: Face, letters: set[str], target: Path) -> Path:
    """A font file with only these letters, in the weight that was asked for."""
    from fontTools import subset
    from fontTools.varLib import instancer

    options = subset.Options()
    options.font_number = face.index
    options.notdef_outline = True
    options.hinting = False
    options.layout_features = []
    options.recalc_timestamp = False
    with subset.load_font(str(face.path), options) as font:
        options.drop_tables = [name for name in font.keys() if name not in _TABLES]  # noqa: SIM118
        cutter = subset.Subsetter(options)
        cutter.populate(unicodes={32, *(ord(c) for c in letters)})
        cutter.subset(font)
        if face.axes is not None and "fvar" in font:
            instancer.instantiateVariableFont(font, dict(face.axes), inplace=True)
        font.save(str(target))
    return target
