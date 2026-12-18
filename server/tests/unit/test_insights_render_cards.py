"""Cards to share (``insights/render/cards.py``): what a design may say, files of designs, and the pictures of every kind of
card in every format and design."""

from __future__ import annotations

import io
import json
import random
from pathlib import Path
from typing import Any

import pytest
from PIL import Image
from pydantic import ValidationError

from sonara.core.errors import ValidationFailed
from sonara.services.insights.render import cards as c
from sonara.services.insights.render.fonts import bundled
from sonara.services.insights.render.scene import Picture, Scene, Text
from sonara.services.insights.render.spec import HOURS, WEEKDAYS, ChartSpec, Series
from sonara.services.insights.render.theme import worst
from tests.insights_render_helpers import GREEK, HOSTILE, fonts_with, hostile, make_font
from tests.unit.test_insights_render_charts import box, check_layout

LONG = "A very long title that goes on and on (Extended Night Version)"
MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def photo(color: str, size: tuple[int, int] = (300, 300)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, color).save(out, "JPEG")
    return out.getvalue()


PICTURES: dict[str, bytes | Image.Image | None] = {
    f"p{n}": photo(f"#{n * 25:02x}{200 - n * 20:02x}80") for n in range(10)
}


def contents(name: str = "Björk", other: str = LONG) -> dict[str, c.CardContent]:
    """Every kind of card, with and without pictures, numbers and charts."""
    more = {"period": "December 1, 2025 – November 30, 2026", "name": "Robin"}  # noqa: RUF001
    rows = [
        {
            "title": other if n % 3 == 0 else name,
            "detail": name if n % 2 else other,
            "value": 200 - n * 17,
            "picture": f"p{n}",
        }
        for n in range(10)
    ]
    artists = [
        {"title": name if n % 2 else other, "value": 9e7 / (n + 1), "picture": None if n == 2 else f"p{n}"}
        for n in range(6)
    ]
    trend = ChartSpec(kind="bars", unit="ms", ordered=True, labels=MONTHS,
                      series=(Series(values=tuple(None if n == 2 else n * 4e6 for n in range(12))),))  # fmt: skip
    genres = ChartSpec(kind="donut", unit="plays", labels=tuple(f"{name} {n}" for n in range(10)),
                       series=(Series(values=tuple(400.0 / (n + 1) for n in range(10))),))  # fmt: skip
    heat = ChartSpec(kind="heatmap", unit="plays", ordered=True, labels=tuple(label for _, label in HOURS),
                     series=tuple(Series(label=day, values=tuple(float(h * 2) for h in range(24))) for _, day in WEEKDAYS))  # fmt: skip
    facts = (
        c.Fact(value="4", label="people"),
        c.Fact(value="38", label="shared artists"),
        c.Fact(value="36 h 6 min", label="listened together"),
    )
    return {
        "track": c.favorite_track(
            title=name, artists=other, plays=128, listened_ms=29_000_000, picture="p0", **more
        ),
        "track_words": c.favorite_track(
            title=other, artists=name, plays=1, notes=("Since June 2026", "Estimated"), **more
        ),
        "artist": c.favorite_artist(
            artist=other, plays=402, listened_ms=130_000_000, tracks=46, picture="p4", **more
        ),
        "tracks": c.top_tracks(rows, **more),
        "tracks_few": c.top_tracks(rows[:2], **more),
        "artists": c.top_artists(artists, unit="ms", **more),
        "time": c.listening_time(
            listened_ms=1_520_000_000,
            plays=6120,
            tracks=1844,
            artists=402,
            trend=trend,
            notes=("Nothing recorded in March",),
            **more,
        ),
        "time_words": c.listening_time(listened_ms=1_520_000_000, plays=6120, **more),
        "genres": c.genre_distribution(genres, notes=("Genres known for 1,218 of 1,400 plays",), **more),
        "heatmap": c.heatmap(heat, facts=facts[:2], **more),
        "discovery": c.discovery(
            tracks=312,
            artists=88,
            albums=41,
            genres=6,
            found=c.Entry(title=name, detail=other, picture="p5"),
            **more,
        ),
        "discovery_words": c.discovery(tracks=1, artists=88, albums=None, **more),
        "achievement": c.achievement(
            title="10,000 plays", reached="November 3, 2026", detail=other, name="Robin"
        ),
        "taste": c.taste_profile(genres=[(name, 0.31), (other, 0.22), ("Rock", 0.0)], facts=facts, **more),
        "blend": c.blend_numbers(blend=other, match=0.72, facts=facts, picture="p7", **more),
        "blend_words": c.blend_numbers(blend=name, facts=facts, **more),
    }


CONTENTS = contents()


def texts(scene: Scene) -> list[str]:
    return [e.text for e in scene.elements if isinstance(e, Text)]


# --- designs ------------------------------------------------------------------------------------------------------------------


def test_the_designs_sonara_comes_with() -> None:
    assert len(c.DESIGNS) >= 4
    for key, found in c.DESIGNS.items():
        assert found.key == key and found.name and found.description
        assert not found.design.show_name  # nobody's name is shown unless they turn it on
        assert c.parse(c.portable(found.name, found.description, found.design)) == (
            found.name,
            found.description,
            found.design,
        )


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"colors": {"text": "#33333a"}}, "content.design.colors.text"),
        ({"colors": {"accent": "#20252c"}}, "content.design.colors.accent"),
        ({"colors": {"background": ["#000000", "#ffffff"]}}, "content.design.colors.text"),
        ({"colors": {"background": []}}, "content.design.colors.background"),
        ({"colors": {"background": ["#111111"] * 4}}, "content.design.colors.background"),
        ({"colors": {"text": "white"}}, "content.design.colors.text"),
        ({"colors": {"text": "url(https://evil.example)"}}, "content.design.colors.text"),
        ({"colors": {"angle": 720}}, "content.design.colors.angle"),
        ({"format": "banner"}, "content.design.format"),
        ({"layout": "<svg>"}, "content.design.layout"),
        ({"show_name": "yes"}, "content.design.show_name"),
        ({"script": "alert(1)"}, "content.design.script"),
    ],
)
def test_designs_that_can_not_be_used_are_refused(change: dict[str, Any], field: str) -> None:
    file = {"format": c.FORMAT, "version": 1, "name": "Mine", "design": change}
    with pytest.raises(ValidationFailed) as refused:
        c.parse(file)
    assert list(refused.value.details["fields"]) == [field]


def test_a_refused_color_comes_with_one_that_can_be_used() -> None:
    with pytest.raises(ValidationFailed) as refused:
        c.parse({"format": c.FORMAT, "version": 1, "name": "Mine", "design": {"colors": {"text": "#33333a"}}})
    (message,) = refused.value.details["fields"]["content.design.colors.text"]
    assert message.startswith("Too close to the background (1.")
    better = message.split("; ")[1][:7]
    assert c.CardDesign(colors=c.CardColors(text=better)).colors.text == better


@pytest.mark.parametrize(
    ("file", "field"),
    [
        (None, "content"),
        ([], "content"),
        ({"format": "sonara.blend_cover", "version": 1}, "content.format"),
        ({"format": c.FORMAT, "version": True}, "content.version"),
        ({"format": c.FORMAT, "version": 2}, "content.version"),
        ({"format": c.FORMAT, "version": 1, "name": "", "design": {}}, "content.name"),
        ({"format": c.FORMAT, "version": 1, "name": "x" * 101, "design": {}}, "content.name"),
        ({"format": c.FORMAT, "version": 1, "name": "x", "design": {}, "svg": "<svg/>"}, "content.svg"),
        ({"format": c.FORMAT, "version": 1, "name": "x", "design": {}, "description": "x" * 20_000}, "content"),
        ({"format": c.FORMAT, "version": 1, "name": "x", "design": {}, "description": float("nan")}, "content"),
        ({"format": c.FORMAT, "version": 1, "name": "x", "design": {}, "description": {1, 2}}, "content"),
    ],
)  # fmt: skip
def test_files_that_are_no_designs_are_refused(file: Any, field: str) -> None:
    with pytest.raises(ValidationFailed) as refused:
        c.parse(file)
    assert list(refused.value.details["fields"]) == [field]


def test_colors_still_being_chosen_are_corrected() -> None:
    same, changed = c.corrected({})
    assert same == c.CardDesign() and changed == []
    design, changed = c.corrected(
        {"format": "wide", "colors": {"background": ["#ffffff"], "text": "#eeeeee", "accent": "#ffff00"}}
    )
    assert changed == ["colors.text", "colors.accent"] and design.format == "wide"
    design, changed = c.corrected({"colors": {"background": ["#000000", "#ffffff"]}})
    assert "colors.background" in changed and design.colors.background == ("#000000",)
    rng = random.Random(9)
    for _ in range(300):
        colors = [f"#{rng.randrange(1 << 24):06x}" for _ in range(5)]
        design, _ = c.corrected(
            {"colors": {"background": colors[: rng.randint(1, 3)], "text": colors[3], "accent": colors[4]}}
        )
        assert worst(design.colors.text, design.colors.background) >= 4.5
    with pytest.raises(ValidationError):
        c.corrected({"format": "banner"})


# --- content -------------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", CONTENTS)
def test_content_can_be_stored_and_read_again(kind: str) -> None:
    content = CONTENTS[kind]
    stored = json.loads(json.dumps(content.model_dump(mode="json")))
    assert c.CardContent.model_validate(stored) == content


def test_every_kind_the_specification_names_is_there() -> None:
    assert {content.kind for content in CONTENTS.values()} == set(c.Kind.__args__)  # type: ignore[attr-defined]


def test_a_card_needs_something_to_show() -> None:
    with pytest.raises(ValidationError, match="something to show"):
        c.CardContent(kind="genres", heading="Genres")


def test_a_digest_changes_with_what_is_drawn() -> None:
    design = c.CardDesign()
    first = c.digest(design, CONTENTS["track"])
    assert first == c.digest(c.CardDesign(), contents()["track"])
    assert first != c.digest(design, CONTENTS["artist"])
    assert first != c.digest(design.model_copy(update={"show_mark": False}), CONTENTS["track"])


def test_a_digest_changes_when_somebody_adds_a_font(tmp_path: Path) -> None:
    content = c.favorite_track(title="Ωμέγα", artists="Example Artist")
    more = fonts_with(make_font(tmp_path / "greek.ttf", GREEK, family="Greek"))
    assert c.draw(c.CardDesign(), content, fonts=bundled()).png(1).lost == 1
    assert c.draw(c.CardDesign(), content, fonts=more).png(1).lost == 0
    assert c.digest(c.CardDesign(), content, fonts=bundled()) != c.digest(c.CardDesign(), content, fonts=more)
    again = fonts_with(tmp_path / "greek.ttf")
    assert c.digest(c.CardDesign(), content, fonts=again) == c.digest(c.CardDesign(), content, fonts=more)


def test_pictures_are_asked_for_by_name() -> None:
    assert CONTENTS["track"].picture_names() == ["p0"]
    assert CONTENTS["artists"].picture_names() == ["p0", "p1", "p3", "p4", "p5"]
    assert CONTENTS["genres"].picture_names() == []


# --- the pictures --------------------------------------------------------------------------------------------------------------------


def draw(design: c.CardDesign, content: c.CardContent, pictures: Any = PICTURES) -> Scene:
    return c.draw(design, content, pictures, fonts=bundled())


@pytest.mark.parametrize("kind", CONTENTS)
@pytest.mark.parametrize("form", c.FORMATS)
def test_every_card_has_room_for_its_words(kind: str, form: Any) -> None:
    """In every design, with and without pictures, and turned around: no text covers another or leaves the card."""
    for built_in in c.DESIGNS.values():
        for change in (
            {},
            {"show_name": True, "align": "center"},
            {"show_name": True, "layout": "poster", "align": "left"},
        ):
            design = built_in.design.model_copy(update={"format": form, **change})
            for pictures in (PICTURES, None):
                scene = draw(design, CONTENTS[kind], pictures)
                assert (scene.width, scene.height) == c.FORMATS[form]
                check_layout(scene)
                pad = 50
                for e in scene.elements:
                    if isinstance(e, Text):
                        left, _, right, bottom = box(scene, e)
                        assert left >= pad and right <= scene.width - pad and bottom <= scene.height - pad, (
                            e.text
                        )


@pytest.mark.parametrize("kind", CONTENTS)
def test_words_stay_away_from_pictures(kind: str) -> None:
    for form in c.FORMATS:
        scene = draw(c.CardDesign(format=form), CONTENTS[kind])  # type: ignore[arg-type]
        tiles = [e for e in scene.elements if isinstance(e, Picture)]
        for e in scene.elements:
            if isinstance(e, Text):
                left, top, right, bottom = box(scene, e)
                assert all(
                    right <= p.x or left >= p.x + p.w or bottom <= p.y or top >= p.y + p.h for p in tiles
                ), e.text


def test_the_same_card_is_the_same_file() -> None:
    design = c.DESIGNS["cover"].design
    a, b = draw(design, CONTENTS["track"]), draw(design, CONTENTS["track"])
    assert a.png(1) == b.png(1) and a.svg() == b.svg()
    image = Image.open(io.BytesIO(a.png(1).data))
    assert image.size == (1080, 1080) and not image.info.get("exif")


def test_hostile_names_on_cards() -> None:
    rng = random.Random(5)
    for name, other in [
        (HOSTILE[n % len(HOSTILE)], HOSTILE[(n * 7) % len(HOSTILE)]) for n in range(len(HOSTILE))
    ] + [(hostile(rng), hostile(rng)) for _ in range(10)]:
        short = (name, other)
        for content in contents(*short).values():
            for form in c.FORMATS:
                check_layout(draw(c.CardDesign(format=form, show_name=True), content))  # type: ignore[arg-type]


def test_what_a_design_turns_off_is_not_in_the_file() -> None:
    content = CONTENTS["track"]
    full = draw(c.CardDesign(show_name=True), content)
    assert "Robin · December 1, 2025 – November 30, 2026" in texts(full)  # noqa: RUF001
    assert "Sonara" in texts(full) and "Robin" in full.description
    bare = draw(c.CardDesign(show_name=False, show_period=False, show_mark=False, artwork="none"), content)
    for word in (b"Robin", b"2026", b"Sonara", b"<image"):
        assert word not in bare.svg().data
    assert not any(isinstance(e, Picture) for e in bare.elements)


def test_a_picture_that_is_missing_or_broken_leaves_the_words() -> None:
    content = CONTENTS["track"]
    without = draw(c.CardDesign(), content, None)
    for pictures in ({}, {"p0": None}, {"p0": b"not a picture"}, {"other": PICTURES["p1"]}):
        assert draw(c.CardDesign(), content, pictures).svg() == without.svg()
    assert "Björk" in texts(without)


def test_text_can_be_read_on_any_cover() -> None:
    """The blurred cover behind a card is covered as far as it takes for white and for black covers."""
    content = CONTENTS["track"]
    for background, text in (("#14161b", "#ffffff"), ("#ffffff", "#0f1217"), ("#b8320f", "#ffffff")):
        design = c.CardDesign(
            artwork="backdrop",
            show_name=True,
            colors=c.CardColors(background=(background,), text=text, accent=text),
        )
        for color in ("#ffffff", "#000000", "#ff0000", "#00ff00"):
            scene = draw(design, content, {"p0": photo(color)})
            image = Image.open(io.BytesIO(scene.png(1).data)).convert("RGB")
            corner = "#{:02x}{:02x}{:02x}".format(*image.getpixel((5, 5)))  # type: ignore[misc]
            colors = {e.fill for e in scene.elements if isinstance(e, Text)}
            assert min(worst(shade, [corner]) for shade in colors) >= 4.4  # rounding to whole color values


def test_muted_text_can_be_read_on_every_design() -> None:
    for built_in in c.DESIGNS.values():
        scene = draw(built_in.design, CONTENTS["taste"])
        for e in scene.elements:
            if isinstance(e, Text):
                assert worst(e.fill, c._shades(built_in.design.colors)) >= 4.5


def test_rows_are_ranked_and_the_rest_is_dropped_where_there_is_no_room() -> None:
    scene = draw(c.CardDesign(format="story"), CONTENTS["tracks"])
    assert [t for t in texts(scene) if t.isdigit()] == [str(n) for n in range(1, 11)]
    wide = [t for t in texts(draw(c.CardDesign(format="wide"), CONTENTS["tracks"])) if t.isdigit()]
    assert 5 <= len(wide) < 10 and wide == [str(n) for n in range(1, len(wide) + 1)]


def test_nothing_unknown_becomes_a_zero() -> None:
    content = c.top_artists([{"title": "Björk", "value": None}, {"title": "Кино", "value": 0}], period="2026")
    assert [e.value for e in content.entries] == ["not recorded", "0 plays"]
    assert content.entries[0].part is None
    assert c.favorite_track(title="x", artists="y").facts == ()
    assert c.discovery(tracks=None, artists=3).number == c.Fact(value="3", label="new artists")
