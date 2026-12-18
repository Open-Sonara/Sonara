"""PDF files: read back with another library (pypdf), so what is tested is what a reader of the file gets."""

from __future__ import annotations

import io
import itertools
import logging
import random
import time
import unicodedata
from collections.abc import Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fontTools.ttLib import TTCollection, TTFont
from PIL import Image
from pypdf import PdfReader

from sonara.services.insights.render import pdf as p
from sonara.services.insights.render.fonts import FontSet, _faces, bundled
from sonara.services.insights.render.scene import Rendered
from sonara.services.insights.render.spec import ChartSpec, Series
from tests.insights_render_helpers import (
    ARABIC,
    CJK,
    HOSTILE,
    fonts_with,
    hostile,
    make_font,
    make_outlines,
    make_variable,
)
from tests.unit.test_insights_render_results import answer, key, line

WHEN = datetime(2026, 10, 1, 6, 30, tzinfo=UTC)


def make(
    blocks: Sequence[p.Block] = (),
    *,
    fonts: FontSet | None = None,
    title: str = "Your September",
    **more: Any,
) -> Rendered:
    return p.pdf(p.Document(title, WHEN, blocks, **more), fonts=fonts or bundled())


def read(made: Rendered) -> PdfReader:
    assert made.media_type == "application/pdf"
    assert made.data.startswith(b"%PDF-")
    return PdfReader(io.BytesIO(made.data), strict=True)


def words(made: Rendered) -> str:
    return "\n".join(page.extract_text() for page in read(made).pages)


def outline(reader: PdfReader) -> list[tuple[int, str, int]]:
    """The bookmarks as ``(level, title, page)``."""
    found: list[tuple[int, str, int]] = []

    def walk(items: list[Any], level: int) -> None:
        for item in items:
            if isinstance(item, list):
                walk(item, level + 1)
            else:
                found.append((level, str(item.title), reader.get_destination_page_number(item) or 0))

    walk(reader.outline, 1)
    return found


def table(rows: int, **more: Any) -> p.Table:
    return p.Table(
        [p.Column("Track"), p.Column("Plays", number=True), p.Column("Time", "ms", number=True)],
        ((f"Song {n}", n * 1000, n * 60_000) for n in range(1, rows + 1)),
        **more,
    )


def test_text_numbers_and_names_are_real_text() -> None:
    made = make(
        [
            p.Heading("Overview"),
            p.Paragraph("You listened for 62 hours."),
            p.Numbers([p.Number("1,012", "Plays", "+12 compared with August"), p.Number("143", "Artists")]),
            p.Table(
                [p.Column("Artist"), p.Column("Plays", number=True)],
                [("Björk", 98), ("Мумий Тролль", 1200), ("Beyoncé", None)],
            ),
            p.Note("Two days weren't recorded."),
        ],
        period="1 to 30 September 2026",
        lines=("Made on 1 October 2026",),
    )
    text = words(made)
    for part in ("Your September", "1 to 30 September 2026", "Made on 1 October 2026", "Overview", "You listened for 62 hours.",
                 "1,012", "+12 compared with August", "143", "Björk", "Мумий Тролль", "1,200", "not recorded",
                 "Two days weren't recorded.", "Page 1 of 1"):  # fmt: skip
        assert part in text
    assert made.lost == 0
    assert "can't draw" not in text


def test_the_file_says_its_title_language_and_date() -> None:
    reader = read(make(title="Août 2026 | Ночь", language="fr-CA"))
    assert reader.metadata is not None
    assert reader.metadata.title == "Août 2026 | Ночь"
    assert reader.metadata.creation_date == WHEN
    assert reader.metadata.creator == "Sonara"
    root = reader.root_object
    assert root["/Lang"] == "fr-CA"
    assert root["/ViewerPreferences"]["/DisplayDocTitle"]
    assert read(make(language="not a language)")).root_object["/Lang"] == "en"


def test_headings_are_bookmarks_on_their_pages() -> None:
    made = make(
        [
            p.Heading("Artists"),
            table(80),
            p.Heading("Мумий Тролль", 2),
            p.Paragraph("Words."),
            p.PageBreak(),
            p.Heading("Genres"),
        ]
    )
    reader = read(made)
    marks = outline(reader)
    assert [(level, title) for level, title, _ in marks] == [
        (1, "Artists"),
        (2, "Мумий Тролль"),
        (1, "Genres"),
    ]
    for _, title, page in marks:
        assert title in reader.pages[page].extract_text()
    assert marks[0][2] == 0
    assert marks[1][2] >= 1
    assert marks[2][2] == len(reader.pages) - 1


def test_a_first_heading_of_the_second_level_is_still_a_bookmark() -> None:
    assert [title for _, title, _ in outline(read(make([p.Heading("Small", 2), p.Heading("Large")])))] == [
        "Small",
        "Large",
    ]


@pytest.mark.parametrize(
    ("paper", "landscape", "size"),
    [("A4", False, (595.28, 841.89)), ("Letter", False, (612, 792)), ("A4", True, (841.89, 595.28))],
)
def test_paper(paper: Any, landscape: bool, size: tuple[float, float]) -> None:
    for page in read(make([table(60)], paper=paper, landscape=landscape)).pages:
        assert (float(page.mediabox.width), float(page.mediabox.height)) == pytest.approx(size, abs=0.02)


def test_a_long_table_repeats_its_head_and_loses_no_row() -> None:
    pages = [page.extract_text() for page in read(make([table(500)])).pages]
    assert len(pages) > 8
    for n, page in enumerate(pages, 1):
        assert "Track" in page
        assert "Plays" in page
        assert f"Page {n} of {len(pages)}" in page
    text = "\n".join(pages).split()
    assert [int(b) for a, b in itertools.pairwise(text) if a == "Song"] == list(range(1, 501))


def test_everything_stays_on_the_page() -> None:
    rng = random.Random(4)
    for paper in p.PAPER:
        for _ in range(12):
            columns = [
                p.Column(hostile(rng) or "x", number=rng.random() < 0.5) for _ in range(rng.randrange(1, 12))
            ]
            rows = [
                [rng.choice([None, 1, 10**12, -3.5]) if c.number else rng.choice(HOSTILE) for c in columns]
                for _ in range(30)
            ]
            document = p.Document(
                rng.choice(HOSTILE),
                WHEN,
                [
                    p.Heading(rng.choice(HOSTILE)),
                    p.Numbers([p.Number("1", rng.choice(HOSTILE), rng.choice(HOSTILE))] * 5),
                    p.Table(columns, rows),
                ],
                paper=paper,  # type: ignore[arg-type]
            )
            layout = p._Layout(document, bundled().plain())
            layout.run(p._ready(document.blocks))
            for page in layout.pages:
                for text, shaped in page.texts():
                    left = (
                        text.x - {"start": 0, "middle": 0.5, "end": 1}[text.anchor] * shaped.width * text.size
                    )
                    assert left >= p._SIDE - 0.5
                    assert left + shaped.width * text.size <= page.width - p._SIDE + 0.5
                    assert 0 < text.y < page.height


def test_rows_beyond_the_limit_are_said_not_dropped_silently(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(p, "MAX_ROWS", 20)
    read_rows = 0

    def rows() -> Any:
        nonlocal read_rows
        for n in range(1000):
            read_rows += 1
            yield (f"Song {n}", n, n)

    columns = [p.Column("Track"), p.Column("Plays", number=True), p.Column("Time", "ms", number=True)]
    text = words(make([p.Table(columns, rows())]))
    assert "Song 19" in text
    assert "Song 20" not in text
    assert "Only the first 20 rows fit into this file. A CSV export has all of them." in text
    assert read_rows == 21
    assert "Only the first" not in words(make([table(20)]))


def test_an_empty_table_says_so() -> None:
    assert "Nothing recorded." in words(make([table(0)]))


def test_unknown_is_never_zero() -> None:
    text = words(make([p.Table([p.Column("Track"), p.Column("Plays", number=True)], [("Song", None)])]))
    assert "not recorded" in text
    assert "\n0" not in text


def test_a_chart_is_drawn_with_text_and_pictures() -> None:
    spec = ChartSpec(kind="list", title="Top artists", labels=("Björk", "Мумий Тролль"), pictures=("a", "b"),
                     series=(Series(label="Plays", values=(1234, 80)),))  # fmt: skip
    made = make([p.Heading("Charts"), p.Chart(spec, {"a": Image.new("RGB", (64, 64), "#803020"), "b": None})])
    text = words(made)
    for part in ("Top artists", "Björk", "Мумий Тролль", "1,234"):
        assert part in text
    assert len(read(made).pages[0].images) == 1


@pytest.mark.parametrize(
    "kind", ["stat", "line", "area", "bars", "stacked", "donut", "heatmap", "histogram", "progress", "table"]
)
def test_every_kind_of_chart_goes_into_a_file(kind: Any) -> None:
    one = kind in ("stat", "bars", "donut", "histogram", "progress")
    labels = ("Mon",) if kind == "stat" else ("Mon", "Tue", "Wed")
    series = tuple(
        Series(label=f"Series {n}", values=(5, 3, 9)[: len(labels)]) for n in range(1 if one else 2)
    )
    made = make(
        [
            p.Chart(
                ChartSpec(
                    kind=kind,
                    title="A chart",
                    labels=labels,
                    series=series,
                    target=8 if kind == "progress" else None,
                )
            )
        ]
    )
    assert "A chart" in words(made)


def test_a_chart_stays_with_its_heading_even_when_it_is_as_high_as_a_page() -> None:
    spec = ChartSpec(
        kind="bars",
        labels=tuple(f"Artist {n}" for n in range(60)),
        series=(Series(label="Plays", values=(1,) * 60),),
    )
    reader = read(make([p.Paragraph("Words. " * 300), p.Heading("Long"), p.Chart(spec)]))
    page = reader.pages[outline(reader)[0][2]].extract_text()
    assert "Long" in page
    assert "Artist 0" in page


def test_a_heading_is_never_the_last_line_of_a_page() -> None:
    for lines in range(30, 56):
        reader = read(
            make([p.Paragraph("\n".join(["Words"] * lines)), p.Heading("Heading"), p.Paragraph("After it")])
        )
        assert "After it" in reader.pages[outline(reader)[0][2]].extract_text()


def test_the_same_document_is_the_same_file() -> None:
    def once(created: datetime = WHEN) -> bytes:
        return p.pdf(p.Document("Same", created, [p.Heading("One"), table(40)]), fonts=bundled()).data

    first = once()
    time.sleep(1.1)  # a file that holds the time it was written would differ now
    assert once() == first
    assert once(datetime(2026, 10, 2, tzinfo=UTC)) != first


def test_names_that_cannot_be_drawn_are_marked_said_and_can_still_be_copied() -> None:
    made = make([p.Table([p.Column("Artist")], [("東京事変",), ("Björk",), ("東京事変",)])])
    text = words(made)
    assert made.lost == 1
    assert made.notes == [
        "1 name uses characters this server's fonts can't draw. An administrator can add a font for them."
    ]
    assert made.notes[0] in text.replace("\n", " ")
    content = b"".join(page.get_contents().get_data() for page in read(made).pages)  # type: ignore[union-attr]
    assert content.count("東京事変".encode("utf-16-be").hex().upper().encode()) == 2
    assert content.count(b"/ActualText") == 2  # names the fonts have are written as they are


def test_a_font_an_administrator_added_is_put_into_the_file(tmp_path: Path) -> None:
    fonts = fonts_with(make_font(tmp_path / "cjk.ttf", CJK))
    made = make([p.Paragraph("東京事変")], fonts=fonts)
    assert made.lost == 0
    assert "東京事変" in words(made)


def test_joined_arabic_is_copied_as_it_was_written(tmp_path: Path) -> None:
    made = make([p.Paragraph("مرحبا")], fonts=fonts_with(make_font(tmp_path / "arabic.ttf", ARABIC)))
    assert made.lost == 0
    # it stands on the page from the right, and the reader turns it around
    drawn = next(line for line in words(made).splitlines() if ord(line[0]) > 0xFE00)
    assert unicodedata.normalize("NFKC", drawn.strip()) == "مرحبا"
    content = read(made).pages[0].get_contents()
    assert content is not None
    assert b"/ActualText" not in content.get_data()


def test_fonts_of_every_kind(tmp_path: Path) -> None:
    collection = TTCollection()
    collection.fonts = [
        TTFont(str(make_font(tmp_path / "a.ttf", [0x391]))),
        TTFont(str(make_font(tmp_path / "b.ttf", [0x416, *CJK]))),
    ]
    collection.save(str(tmp_path / "both.ttc"))
    for path in (
        tmp_path / "both.ttc",
        make_outlines(tmp_path / "c.otf", CJK),
        make_variable(tmp_path / "d.ttf", CJK),
    ):
        made = make([p.Heading("東京"), p.Paragraph("事変")], fonts=fonts_with(path))
        assert made.lost == 0, path.name
        text = words(made)
        assert "東京" in text, path.name
        assert "事変" in text, path.name


def test_a_variable_font_is_as_wide_as_it_was_measured(tmp_path: Path) -> None:
    fonts = fonts_with(make_variable(tmp_path / "v.ttf", CJK))
    reader = read(make([p.Paragraph("東京")], fonts=fonts))
    widths = []
    for font in reader.pages[0]["/Resources"]["/Font"].values():  # type: ignore[index]
        inner = font.get_object()["/DescendantFonts"][0].get_object()
        if "Variable" in str(inner["/BaseFont"]):
            widths = [w for part in inner["/W"] if isinstance(part, list) for w in part]
    assert fonts.width("東", 1000) in [pytest.approx(w, abs=2) for w in widths]
    assert 600 < fonts.width("東", 1000) < 700


def test_a_font_that_may_not_be_embedded_is_left_out(tmp_path: Path) -> None:
    path = make_font(tmp_path / "shop.ttf", CJK)
    font = TTFont(str(path))
    font["OS/2"].fsType = 0x0002
    font.save(str(tmp_path / "restricted.ttf"))
    fonts = fonts_with(tmp_path / "restricted.ttf")
    assert not fonts.shape("東京").lost  # pictures hold no font
    assert make([p.Paragraph("東京")], fonts=fonts).lost == 1
    font["OS/2"].fsType = 0x0008
    font.save(str(tmp_path / "editable.ttf"))
    assert make([p.Paragraph("東京")], fonts=fonts_with(tmp_path / "editable.ttf")).lost == 0


def test_a_font_no_file_can_hold_is_skipped(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    fonts = fonts_with(make_font(tmp_path / "cjk.ttf", CJK), make_font(tmp_path / "broken.ttf", ARABIC))
    real = p._part

    def part(face: Any, *rest: Any) -> Any:
        if face.path.name == "broken.ttf":
            raise ValueError("no table")
        return real(face, *rest)

    monkeypatch.setattr(p, "_part", part)
    with caplog.at_level(logging.WARNING, logger="sonara.insights.pdf"):
        made = make([p.Paragraph("東京 مرحبا")], fonts=fonts)
    assert "東京" in words(made)
    assert made.lost == 1
    assert [r.getMessage() for r in caplog.records] == ["font file broken.ttf can't be put into a PDF"]


def test_no_files_are_left_behind(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fonts = fonts_with(make_font(tmp_path / "cjk.ttf", CJK))
    work = tmp_path / "work"
    work.mkdir()
    monkeypatch.setattr(p.tempfile, "tempdir", str(work))
    make([p.Paragraph("東京")], fonts=fonts)
    assert list(work.iterdir()) == []


def test_hostile_text_never_breaks_the_file(tmp_path: Path) -> None:
    rng = random.Random(9)
    names = [
        *HOSTILE,
        *(hostile(rng) for _ in range(150)),
        ") Tj ET /JS (app.alert(1))",
        "\\",
        "(((",
        "%%EOF",
        "endstream endobj",
    ]
    fonts = fonts_with(make_font(tmp_path / "cjk.ttf", CJK), make_font(tmp_path / "arabic.ttf", ARABIC))
    made = make(
        [
            *(p.Heading(n, 1 + k % 2) for k, n in enumerate(names)),
            *(p.Paragraph(n[:500]) for n in names),
            p.Table([p.Column("Name")], [(n,) for n in names]),
        ],
        fonts=fonts,
        title=") /JavaScript (x",
        period="\\",
        lines=names[:5],
    )
    reader = read(made)
    assert reader.metadata is not None
    assert reader.metadata.title == ") /JavaScript (x"
    assert len(outline(reader)) == len(names)
    for page in reader.pages:
        page.extract_text()
    assert reader.root_object["/OpenAction"][1] == "/FitH"  # where to open it, not something to do
    assert "/Names" not in reader.root_object


def test_fifty_pages_take_less_than_ten_seconds() -> None:
    rows = (
        (f"Song number {n} | Ночь", f"Artist {n % 900}", n, n * 1000, None if n % 9 else 0.5)
        for n in range(2300)
    )
    columns = [
        p.Column("Track"),
        p.Column("Artist"),
        p.Column("Plays", number=True),
        p.Column("Time", "ms", True),
        p.Column("Skipped", "share", True),
    ]
    start = time.perf_counter()
    made = make([p.Table(columns, rows)])
    took = time.perf_counter() - start
    assert len(read(made).pages) >= 50
    assert took < 10


def test_a_table_from_an_answer_of_the_engine() -> None:
    result = answer(
        "artist", "plays listened_ms completion",
        [(key("1", "Björk"), 1200, 3_600_000, 80), (None, 3, None, None)],
        other=[line(["artist"], ["plays", "listened_ms", "completion"], (key(None, "Other"), 7, None, None))],
    )  # fmt: skip
    text = words(make([p.table_from_result(result)]))
    for part in (
        "Artist",
        "Plays",
        "Listening time",
        "Björk",
        "1,200",
        "1 h",
        "80%",
        "Not known",
        "not recorded",
        "no value",
        "Other",
    ):
        assert part in text
    assert "1,200 plays" not in text  # the head says it
    result["columns"][3]["basis"] = "estimated"
    table = p.table_from_result(result)
    assert [c.label for c in table.columns] == ["Artist", "Plays", "Listening time", "Finished (estimated)"]
    whole = answer("", "plays", [], totals={"plays": {"value": 5}})
    assert "5" in words(make([p.table_from_result(whole)]))


def test_bundled_fonts_may_be_embedded() -> None:
    assert all(face.embeds for face in bundled().faces)
    assert all(face.embeds for path in {f.path for f in bundled().faces} for face in _faces(path))
