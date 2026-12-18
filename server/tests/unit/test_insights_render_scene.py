"""Pictures as lists of shapes (``insights/render/scene.py``) and their colors: valid, harmless and always the same files."""

from __future__ import annotations

import base64
import io
import random
import re
from pathlib import Path
from typing import Any
from xml.etree.ElementTree import Element

import pytest
from defusedxml.ElementTree import fromstring
from PIL import Image, PngImagePlugin

from sonara.services.insights.render import scene as s
from sonara.services.insights.render import theme as t
from sonara.services.insights.render.fonts import BOLD, bundled
from tests.insights_render_helpers import CJK, HOSTILE, fonts_with, hostile, make_font

SVG = "{http://www.w3.org/2000/svg}"


def scene(width: float = 400, height: float = 200, **more: Any) -> s.Scene:
    return s.Scene(width, height, fonts=more.pop("fonts", bundled()), **more)


def tree(made: s.Scene) -> Element:
    return fromstring(made.svg().data)


def pixels(made: s.Scene, scale: float = 1) -> Image.Image:
    return Image.open(io.BytesIO(made.png(scale).data)).convert("RGB")


def photo(color: str = "#336699", size: tuple[int, int] = (64, 48), kind: str = "JPEG") -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, kind)
    return out.getvalue()


def check_harmless(data: bytes) -> Element:
    """Valid XML with only the elements and attributes the writer knows, and nothing that loads or runs."""
    root = fromstring(data)
    allowed = {"svg", "title", "desc", "rect", "polyline", "path", "circle", "image", "text", "linearGradient", "stop",
               "clipPath"}  # fmt: skip
    for element in root.iter():
        assert element.tag.removeprefix(SVG) in allowed
        for name, value in element.attrib.items():
            assert not name.lower().startswith("on")
            assert "xlink" not in name
            if name == "href":
                assert value.startswith("data:image/jpeg;base64,")
            elif "url(" in value:
                assert re.fullmatch(r"url\(#s[0-9a-f]{10}\d+\)", value)
    text = data.decode()
    assert "<!DOCTYPE" not in text and "<!ENTITY" not in text and "<?" not in text
    assert text.count("http") == text.count('xmlns="http://www.w3.org/2000/svg"') + sum(
        (e.text or "").count("http") for e in root.iter()
    )
    return root


def everything(text: str) -> s.Scene:
    made = scene(background=s.Gradient(("#102030", "#405060"), 135), title=text, description=text)
    made.rect(10, 10, 50, 20, "#ff0000", radius=5, opacity=0.5)
    made.bar(10, 40, 80, 10, "#00ff00")
    made.bar(10, 60, 10, 40, "#00ff00", end="top")
    made.line([(0, 0), (10, 20), (30, 5)], "#0000ff", width=2)
    made.line([(0, 100), (200, 100)], "#0000ff", dash=(4, 3))
    made.circle(100, 50, 12, "#ffffff")
    made.ring(200, 100, 40, 20, 0.1, 0.7, "#ffcc00")
    made.ring(300, 100, 40, 0, 0, 1, "#ffcc00")
    made.picture(250, 10, 60, 60, s.picture(photo()), radius=6)
    made.picture(320, 10, 60, 60, s.picture(photo()), blur=True)
    made.text(10, 150, text, 14, "#ffffff", width=300)
    made.text(200, 170, text, 14, "#ffffff", weight=BOLD, anchor="middle", width=150, lines=2)
    made.text(390, 190, text, 14, "#ffffff", anchor="end", width=200)
    return made


# --- files ----------------------------------------------------------------------------------------------------------------


def test_the_same_scene_always_gives_the_same_bytes() -> None:
    a, b = everything("Björk & Кино"), everything("Björk & Кино")
    assert a.svg() == b.svg()
    assert a.png(2) == b.png(2)
    assert a.svg() != everything("Other").svg()


def test_an_svg_is_valid_and_says_what_it_shows() -> None:
    made = everything("Army of Me")
    root = check_harmless(made.svg().data)
    assert made.svg().media_type == "image/svg+xml"
    assert root.get("role") == "img"
    labels = (root.get("aria-labelledby") or "").split()
    assert [root.find(f"{SVG}{n}").get("id") for n in ("title", "desc")] == labels  # type: ignore[union-attr]
    assert root.find(f"{SVG}title").text == "Army of Me"  # type: ignore[union-attr]
    assert (root.get("width"), root.get("height"), root.get("viewBox")) == ("400", "200", "0 0 400 200")
    ids = [e.get("id") for e in root.iter() if e.get("id")]
    assert len(ids) == len(set(ids))


def test_two_pictures_on_one_page_do_not_share_names() -> None:
    def ids(made: s.Scene) -> set[str]:
        return {i for e in tree(made).iter() if (i := e.get("id"))}

    assert not ids(everything("one")) & ids(everything("two"))


@pytest.mark.parametrize("text", HOSTILE, ids=range(len(HOSTILE)))
def test_hostile_names_stay_text(text: str) -> None:
    made = everything(text)
    root = check_harmless(made.svg().data)
    joined = "".join(e.text or "" for e in root.iter(f"{SVG}text"))
    assert not re.search(r"[\x00-\x1f\x7f-\x9f\u202a-\u202e\u2066-\u2069\ud800-\udfff]", joined)
    assert made.png(1).data.startswith(b"\x89PNG")


def test_random_names_stay_text() -> None:
    rng = random.Random(7)
    for _ in range(150):
        check_harmless(everything(hostile(rng)).svg().data)
    for _ in range(15):
        everything(hostile(rng)).png(1)


def test_an_svg_keeps_the_letters_a_png_can_not_draw() -> None:
    made = scene()
    made.text(10, 50, "東京事変", 20, "#000000")
    made.text(10, 80, "東京事変", 20, "#000000")
    made.text(10, 110, "Björk", 20, "#000000")
    svg, png = made.svg(), made.png(1)
    assert "東京事変" in svg.data.decode()
    assert svg.lost == 0 and svg.notes == []
    assert png.lost == 1  # one name, however often it's there
    assert png.notes == [
        "1 name uses characters this server's fonts can't draw. An administrator can add a font for them."
    ]


def test_a_font_in_the_folder_is_used_for_a_png(tmp_path: Path) -> None:
    fonts = fonts_with(make_font(tmp_path / "cjk.ttf", CJK, wide=1000))
    made = scene(fonts=fonts)
    made.text(10, 100, "東京", 50, "#000000")
    png = made.png(1)
    assert png.notes == []
    assert pixels(made).getpixel((35, 80)) == (0, 0, 0)  # the box this font draws


def test_text_that_just_fits_is_held_to_its_width() -> None:
    """The viewer's font can be wider than the one it was measured with."""
    made = scene()
    made.text(0, 20, "A long name that has to be cut somewhere", 20, "#000000", width=150)
    made.text(0, 60, "Short", 20, "#000000", width=150)
    long, short = tree(made).iter(f"{SVG}text")
    assert (long.text or "").endswith("…")
    assert float(long.get("textLength", "0")) <= 150 and long.get("lengthAdjust") == "spacingAndGlyphs"
    assert short.get("textLength") is None


def test_text_from_right_to_left_keeps_its_side() -> None:
    made = scene()
    made.text(10, 20, "שלום", 20, "#000000")
    made.text(390, 20, "שלום", 20, "#000000", anchor="end")
    made.text(200, 20, "שלום", 20, "#000000", anchor="middle")
    found = [(e.get("direction"), e.get("text-anchor")) for e in tree(made).iter(f"{SVG}text")]
    assert found == [("rtl", "end"), ("rtl", None), ("rtl", "middle")]


# --- drawing ----------------------------------------------------------------------------------------------------------------


def test_shapes_are_where_they_were_put() -> None:
    made = scene(background="#ffffff")
    made.rect(10, 10, 50, 20, "#ff0000")
    made.circle(100, 50, 10, "#00ff00")
    made.picture(200, 20, 60, 60, s.picture(photo("#0000ff", kind="PNG")))
    made.line([(0, 150), (400, 150)], "#000000")
    for scale in (1, 1.5, 3):
        image = pixels(made, scale)
        assert image.size == (round(400 * scale), round(200 * scale))

        def at(x: float, y: float, image: Image.Image = image, scale: float = scale) -> Any:
            return image.getpixel((int(x * scale), int(y * scale)))

        assert (at(12, 12), at(61, 12), at(100, 50), at(112, 50)) == (
            (255, 0, 0),
            (255, 255, 255),
            (0, 255, 0),
            (255, 255, 255),
        )
        assert at(230, 50)[2] > 240 and at(230, 50)[0] < 12
        assert at(300, 150) == (0, 0, 0)


def test_edges_are_smooth() -> None:
    made = scene(100, 100)
    made.circle(50, 50, 30, "#000000")
    assert len(pixels(made).getcolors() or []) > 10


def test_a_text_is_as_wide_as_it_was_measured() -> None:
    """Letters used to be moved to whole pixels, so a long line ran over its end."""
    name = "Somebody feat. Somebody Else & Another One, and one more"
    for size in (11.3, 15, 37.7):
        made = scene(1600, 80)
        made.text(5, 60, name, size, "#000000")
        box = Image.eval(pixels(made).convert("L"), lambda v: 255 - v).getbbox()
        assert box is not None
        assert -3 < box[2] - 5 - bundled().width(name, size) <= 1.1


def test_gradients_run_as_css_says() -> None:
    image = pixels(scene(100, 100, background=s.Gradient(("#000000", "#ffffff"), 180)))
    column = [image.getpixel((50, y))[0] for y in range(0, 100, 10)]  # type: ignore[index]
    assert column == sorted(column) and column[0] < 10
    assert image.getpixel((0, 50)) == image.getpixel((99, 50))


# --- limits ------------------------------------------------------------------------------------------------------------------


def test_sizes_are_limited() -> None:
    for width, height in ((0, 10), (10, 5000), (float("nan"), 10), (float("inf"), 10)):
        with pytest.raises(ValueError, match="picture"):
            scene(width, height)
    made = scene()
    for scale in (0.5, 3.1, 100):
        with pytest.raises(ValueError, match="scale: 1 to 3"):
            made.png(scale)
    with pytest.raises(ValueError, match="too many pixels"):
        scene(4000, 4000).png(2)


def test_places_must_be_numbers_and_colors_colors() -> None:
    made = scene()
    for bad in ("red", "#fff", "url(#x)", '#000000" onload="x', "#00000g", ""):
        with pytest.raises(ValueError, match="color"):
            made.rect(0, 0, 1, 1, bad)
        with pytest.raises(ValueError, match="color"):
            made.text(0, 0, "x", 10, bad)
    with pytest.raises(ValueError, match="must be a number"):
        made.rect(float("nan"), 0, 1, 1, "#000000")
    with pytest.raises(ValueError, match="not a path"):
        made.path([("M", 0.0, 0.0), ("X", 1.0, 1.0), ("Z",)], "#000000")


def test_a_scene_can_not_grow_without_end(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(s, "MAX_ELEMENTS", 5)
    made = scene()
    for _ in range(4):  # the background is the first one
        made.rect(0, 0, 1, 1, "#000000")
    with pytest.raises(ValueError, match="too much"):
        made.rect(0, 0, 1, 1, "#000000")


def test_nothing_is_drawn_outside_of_the_picture() -> None:
    made = scene(50, 50)
    made.rect(-100, -100, 120, 120, "#ff0000")
    made.circle(60, 60, 30, "#00ff00")
    made.text(-30, 20, "text that begins outside", 12, "#000000")
    made.text(2000, 20, "far away", 12, "#000000")
    made.ring(0, 0, 500, 10, 0, 0.5, "#0000ff")
    assert pixels(made).size == (50, 50)


# --- somebody's pictures ---------------------------------------------------------------------------------------------------


def test_pictures_are_read_safely() -> None:
    assert s.picture(None) is None
    assert s.picture(b"") is None
    assert s.picture(b"<svg xmlns='http://www.w3.org/2000/svg'/>") is None
    assert s.picture(photo()[:200]) is None
    assert s.picture(b"GIF89a" + b"\xff" * 50) is None
    found = s.picture(photo(size=(40, 30)))
    assert found is not None and found.mode == "RGB" and found.size == (40, 30)


def test_a_picture_that_would_fill_the_memory_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(s, "MAX_PIXELS", 1000)
    assert s.picture(photo(size=(100, 100))) is None
    monkeypatch.setattr(s, "MAX_PICTURE_BYTES", 10)
    assert s.picture(photo(size=(4, 4))) is None


def test_metadata_of_a_picture_is_not_passed_on() -> None:
    out, info = io.BytesIO(), PngImagePlugin.PngInfo()
    info.add_text("Comment", "taken at home")
    exif = Image.Exif()
    exif[0x010E] = "taken at home"
    Image.new("RGB", (40, 30), "#123456").save(out, "PNG", pnginfo=info, exif=exif)
    made = scene()
    assert made.picture(0, 0, 40, 30, s.picture(out.getvalue()))
    href = next(e.get("href") or "" for e in tree(made).iter(f"{SVG}image"))
    assert b"taken at home" not in base64.b64decode(href.partition(",")[2])


def test_a_transparent_picture_is_put_on_white() -> None:
    out = io.BytesIO()
    Image.new("RGBA", (10, 10), (255, 0, 0, 0)).save(out, "PNG")
    found = s.picture(out.getvalue())
    assert found is not None and found.getpixel((5, 5)) == (255, 255, 255)


# --- colors -------------------------------------------------------------------------------------------------------------------


def test_contrast_is_measured_as_wcag_does() -> None:
    assert t.contrast("#000000", "#ffffff") == pytest.approx(21)
    assert t.contrast("#777777", "#ffffff") == pytest.approx(4.48, abs=0.01)


def test_readable_moves_a_color_only_as_far_as_needed() -> None:
    assert t.readable("#000000", ["#ffffff"]) == "#000000"
    for color in ("#ff9966", "#eeeeee", "#123456", "#00ff00"):
        for backgrounds in (["#ffffff"], ["#12151a"], ["#b8320f", "#8f1d3c"]):
            found = t.readable(color, backgrounds)
            assert t.worst(found, backgrounds) >= 4.5
    everything = ["#000000", "#444444", "#808080", "#bbbbbb", "#ffffff"]
    assert t.readable("#808080", everything) in ("#000000", "#ffffff")  # nothing can be read on all of them


@pytest.mark.parametrize("theme", t.THEMES.values(), ids=t.THEMES)
def test_the_themes_can_be_read(theme: t.Theme) -> None:
    for color in (theme.text, theme.muted):
        assert t.contrast(color, theme.background) >= 4.5
        assert t.contrast(color, theme.surface) >= 4.5
    for color in (*theme.series, theme.other, theme.accent):
        assert t.contrast(color, theme.background) >= 3
    assert len(set(theme.series)) == 8
    # neighbors in a legend, a donut or a stack can't be mixed up
    for a, b in zip(theme.series[1:], theme.series[2:], strict=False):
        assert t.apart(a, b) >= 15
    steps = [theme.surface, *(theme.step(n / 5) for n in range(1, 6))]
    assert theme.step(0) == theme.surface and steps[-1] == theme.accent
    assert len(set(steps)) == 6


def test_a_chosen_color_leads_the_categorical_ones() -> None:
    for accent in ("#0a60be", "#da6521", "#5fd0bd", "#000000", "#808080"):
        for theme in t.THEMES.values():
            lead = t.readable(accent, [theme.background], 3)
            found = t.series_from(lead, theme.series, [theme.background])
            assert found[0] == lead and len(found) == 8 and len(set(found)) == 8
            assert min(t.apart(lead, c) for c in found[1:]) > 5
    assert t.series_from(t.LIGHT.accent, t.LIGHT.series, [t.LIGHT.background]) == t.LIGHT.series
