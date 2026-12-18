"""The Now Playing widget as a PNG: names in their own letters, inside the picture."""

from __future__ import annotations

import io
from typing import Any, cast

import numpy as np
import pytest
from PIL import Image, ImageChops

from sonara.services import widgets
from sonara.services.insights.render import fonts as f


@pytest.fixture(autouse=True)
def only_bundled_fonts(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(f, "font_set", f.bundled)


def png(title: str, artist: str = "Someone", **options: Any) -> Image.Image:
    track = {"title": title, "artists": [{"name": artist}], "album": None, "duration_ms": 1000}
    payload = {"now_playing": {"track": track if title else None, "status": "playing"}, "options": options}
    image = Image.open(io.BytesIO(widgets.png(cast(Any, None), payload)))
    image.load()
    return image


def same(a: Image.Image, b: Image.Image) -> bool:
    return ImageChops.difference(a.convert("RGB"), b.convert("RGB")).getbbox() is None


@pytest.mark.parametrize("layout", ["compact", "expanded"])
def test_names_are_drawn_in_their_own_letters(layout: str) -> None:
    # a font without them would draw the same box for each
    for one, two in (("Группа крови", "Группы крови"), ("Sigur Rós", "Sigur Rös"), ("Łódź", "Łôdź")):
        assert not same(png(one, layout=layout), png(two, layout=layout)), one
        assert not same(png("x", one, layout=layout), png("x", two, layout=layout)), one


def test_a_name_without_a_font_becomes_a_mark_not_boxes() -> None:
    assert same(png("東京事変"), png("中村一葉"))
    assert same(png("東京事変"), png(f.MARK))


@pytest.mark.parametrize("layout", ["compact", "expanded"])
def test_long_names_end_before_the_edge(layout: str) -> None:
    image = png("Wide " * 60, "Artist " * 60, layout=layout, background="#000000")
    box = image.convert("RGB").getbbox()
    assert box is not None
    assert image.width - 80 < box[2] <= image.width - 30


def test_a_transparent_widget_stays_transparent_around_the_letters() -> None:
    image = png("Группа крови", transparent=True)
    assert image.mode == "RGBA"
    assert image.getpixel((1, 1)) == (0, 0, 0, 0)
    pixels = np.asarray(image)
    assert (pixels == (0xF5, 0xF5, 0xF5, 255)).all(axis=-1).any()
    # half-transparent edges have the letters' color, not a dark seam
    title = pixels[60:115]
    edges = title[(title[..., 3] > 40) & (title[..., 3] < 200)]
    assert len(edges)
    assert edges[:, 0].min() > 0xE0


def test_nothing_playing_shows_the_message() -> None:
    assert not same(
        png("", when_idle="message", idle_message="Тихо"), png("", when_idle="message", idle_message="Tixo")
    )
    assert same(png("", when_idle="hide"), Image.new("RGB", (960, 256), "#111111"))
