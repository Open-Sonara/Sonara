"""Covers of Sonara Blends (Phase 42): what a design may say, what is drawn for which parts (people who aren't named are
only counted), and that the same parts always give the same picture. No database."""

from __future__ import annotations

import io
import json
from typing import Any

import pytest
from PIL import Image, ImageDraw

from sonara.core.errors import ValidationFailed
from sonara.services.blend import cover, registry

PARTS = cover.Parts(
    title="Été à Köln",
    covers=["a1", "b2", "c3", "d4", "e5"],
    artists=["f6"],
    people=cover.names([("Ana Sol", 0), ("Ben", 1), ("Cleo", 14)]),
    others=2,
    cover_colors=["#be123c", "#1d4ed8", "#be123c"],
    genre="Indie Rock",
)


def _picture(name: str) -> Image.Image | None:
    shade = int(name, 16)
    image = Image.new("RGB", (300, 200), (shade, 40, 255 - shade))
    ImageDraw.Draw(image).ellipse((50, 20, 250, 180), fill=(255 - shade, shade, 90))
    return image


def _file(**changes: Any) -> dict[str, Any]:
    return {**cover.portable("Stripes", "", cover.Design()), **changes}


def _drawn(design: cover.Design, parts: cover.Parts = PARTS) -> Image.Image:
    return Image.open(io.BytesIO(cover.draw(cover.compose(design, parts), _picture)))


def test_every_layout_draws_the_same_picture_for_the_same_parts() -> None:
    seen = set()
    for name, design in cover.LAYOUTS.items():
        drawing = cover.compose(design, PARTS)
        data = cover.draw(drawing, _picture)
        assert data == cover.draw(cover.compose(design, PARTS), _picture), name
        with Image.open(io.BytesIO(data)) as image:
            assert (image.format, image.size, image.mode) == ("PNG", (cover.SIZE, cover.SIZE), "RGB")
        seen.add(data)
        # and for nothing at all
        empty = cover.compose(design, cover.Parts())
        assert empty.tiles == () and empty.title == "" and cover.draw(empty, _picture)
    assert len(seen) == len(cover.LAYOUTS)


def test_the_digest_follows_what_is_drawn_and_nothing_else() -> None:
    mosaic = cover.LAYOUTS["mosaic"]
    digest = cover.compose(mosaic, PARTS).digest()
    fifth = cover.Parts(**{**PARTS.__dict__, "covers": [*PARTS.covers[:4], "99"], "people": (), "others": 9})
    assert cover.compose(mosaic, fifth).digest() == digest  # it shows four covers and no people
    assert cover.compose(mosaic, cover.Parts(**{**PARTS.__dict__, "title": "Winter"})).digest() != digest
    assert cover.compose(mosaic, PARTS, show_title=False).digest() != digest
    other = cover.Parts(**{**PARTS.__dict__, "covers": ["99", *PARTS.covers[1:]]})
    assert cover.compose(mosaic, other).digest() != digest


def test_people_are_initials_and_everyone_else_is_a_number() -> None:
    drawing = cover.compose(cover.LAYOUTS["initials"], PARTS)
    assert [t.letters for t in drawing.tiles] == ["AS", "BE", "CL", "+2"]
    assert [t.color for t in drawing.tiles] == [
        cover.COLORS[0],
        cover.COLORS[1],
        cover.COLORS[2],
        cover.NEUTRAL,
    ]
    assert drawing.names_people and not cover.compose(cover.LAYOUTS["mosaic"], PARTS).names_people
    many = cover.Parts(people=cover.names([(f"Person {n}", n) for n in range(12)]), others=3)
    tiles = cover.compose(cover.LAYOUTS["initials"], many).tiles
    assert len(tiles) == 9 and tiles[-1].letters == "+7"
    exactly = cover.Parts(people=many.people[:9])
    assert [t.letters for t in cover.compose(cover.LAYOUTS["initials"], exactly).tiles][-1] == "P8"
    # nobody is named: the next source, here nothing, and the count alone isn't shown
    assert cover.compose(cover.LAYOUTS["initials"], cover.Parts(others=4)).tiles == ()


def test_initials_are_the_websites() -> None:
    assert [cover.initials(n) for n in ("Sam Rivera", "zoey", "Anna-Maria von Berg", "  ", "Ö", "Иван Петров")] == [
        "SR", "ZO", "AB", "", "Ö", "ИП"]  # fmt: skip
    assert cover.initials("山田") == ""  # a plain circle instead of boxes


def test_names_the_font_has_no_letters_for_are_left_out() -> None:
    assert cover.drawable("Été 2026 🚗") == "Été 2026"
    assert cover.drawable("Привет, Ana & Ben!") == "Привет, Ana & Ben!"
    assert cover.drawable("夏の旅") == "" and cover.drawable("Summer 夏") == ""
    assert cover.drawable("a\u0000b\nc") == "a b c"


def test_long_names_fit() -> None:
    for title in ("W" * 200, "Bergmannsheilversicherung und " * 6, "a"):
        for design in cover.LAYOUTS.values():
            assert _drawn(design, cover.Parts(title=title, covers=PARTS.covers)).size == (1000, 1000)
    _font, lines = cover._title("word " * 60, "large", 800)
    assert len(lines) == 3 and lines[-1].endswith("…")
    font, lines = cover._title("An extraordinarilylongwordthatgoesonandonandonandon here", "small", 500)
    assert all(font.getlength(line) <= 500 for line in lines)


@pytest.mark.parametrize("count", range(1, cover.MAX_TILES + 1))
def test_tiles_stay_inside_and_apart(count: int) -> None:
    for kind in ("grid", "row", "circles"):
        design = cover.Design(layout=cover.Layout(kind=kind, tiles=16, gap=20, margin=50))  # type: ignore[arg-type]
        boxes = cover._boxes(design, count, (50, 50, 950, 950))
        assert len(boxes) == count
        for i, (x0, y0, x1, y1) in enumerate(boxes):
            assert 50 <= x0 < x1 <= 950 and 50 <= y0 < y1 <= 950, (kind, count)
            for a0, b0, a1, b1 in boxes[:i]:
                assert x0 >= a1 or x1 <= a0 or y0 >= b1 or y1 <= b0, (kind, count)


def test_a_picture_that_cant_be_read_leaves_a_plain_tile() -> None:
    drawing = cover.compose(cover.Design(text=cover.Text(show=False)), PARTS)
    image = Image.open(io.BytesIO(cover.draw(drawing, lambda _: None)))
    assert image.getpixel((100, 100)) == cover._rgb(cover.NEUTRAL)


def test_colors() -> None:
    assert len(cover.COLORS) == len(set(cover.COLORS)) == registry.COLORS

    def light(color: str) -> float:
        parts = [c / 255 for c in cover._rgb(color)]
        r, g, b = (c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
        return 0.2126 * r + 0.7152 * g + 0.0722 * b

    for color in (*cover.COLORS, cover.NEUTRAL):
        assert 1.05 / (light(color) + 0.05) >= 4.5, color  # white letters on it
    assert cover.genre_colors("Melodic Death Metal") == cover.genre_colors("metal") != cover.PLAIN
    assert cover.genre_colors("Synth-Pop") != cover.genre_colors("Pop")
    assert cover.genre_colors("Field recordings") == cover.genre_colors(None) == cover.PLAIN


def test_a_design_survives_its_file() -> None:
    for design in cover.LAYOUTS.values():
        content = json.loads(json.dumps(cover.portable("Mine", "What it's for", design)))
        assert cover.parse(content) == ("Mine", "What it's for", design)


@pytest.mark.parametrize(
    ("content", "field"),
    [
        ("<svg/>", "content"),
        (_file(format="svg"), "content.format"),
        (_file(version=2), "content.version"),
        (_file(version=True), "content.version"),
        (_file(name=" "), "content.name"),
        (_file(description=3), "content.description"),
        (_file(script="alert(1)"), "content.script"),
        (_file(design=None), "content.design"),
        (_file(design={"image": "https://example.com/a.png"}), "content.design.image"),
        (_file(design={"gradient": {"source": "fixed", "colors": ["url(https://example.com)"]}}), "content.design.gradient.colors.0"),
        (_file(design={"gradient": {"source": "fixed"}}), "content.design.gradient"),
        (_file(design={"gradient": {"colors": ["#ffffff"]}}), "content.design.gradient"),
        (_file(design={"sources": ["https://example.com/a.png"]}), "content.design.sources.0"),
        (_file(design={"sources": ["covers", "covers"]}), "content.design"),
        (_file(design={"sources": []}), "content.design"),
        (_file(design={"layout": {"kind": "plain"}}), "content.design"),
        (_file(design={"layout": {"kind": "circles"}, "text": {"position": "middle"}}), "content.design"),
        (_file(design={"layout": {"tiles": 400}}), "content.design.layout.tiles"),
        (_file(design={"text": {"font": "/etc/passwd"}}), "content.design.text.font"),
        (_file(description="x" * 20_000), "content"),
    ],
)  # fmt: skip
def test_a_design_holds_no_code_files_or_addresses(content: Any, field: str) -> None:
    with pytest.raises(ValidationFailed) as refused:
        cover.parse(content)
    assert field in refused.value.details["fields"], refused.value.details
