"""Charts as pictures (``insights/render/charts.py``), what they're made from (``spec.py``) and how numbers are written
(``values.py``)."""

from __future__ import annotations

import math
import pathlib
import random
import re
from datetime import date, timedelta
from itertools import pairwise
from typing import Any

import pytest
from PIL import Image
from pydantic import ValidationError

from sonara.services.insights.query import datasets
from sonara.services.insights.render import values as v
from sonara.services.insights.render.charts import chart
from sonara.services.insights.render.fonts import bundled
from sonara.services.insights.render.scene import Circle, Line, Path, Rect, Scene, Text
from sonara.services.insights.render.spec import (
    KINDS,
    ChartSpec,
    Series,
    describe,
)
from sonara.services.insights.render.theme import DARK, LIGHT, THEMES
from tests.insights_render_helpers import HOSTILE, hostile

MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def days(count: int, first: date = date(2026, 1, 1)) -> tuple[str, ...]:
    return tuple((first + timedelta(days=n)).isoformat() for n in range(count))


def make(kind: Any, values: Any = None, *, labels: Any = None, **more: Any) -> ChartSpec:
    """A chart of a kind with sensible data."""
    count = len(values) if values is not None else 1 if kind == "stat" else 12
    found = tuple(values) if values is not None else tuple(float(10 + 7 * n % 50) for n in range(count))
    if labels is None:
        labels = (
            ()
            if kind == "stat"
            else days(count)
            if kind == "calendar"
            else tuple(f"Name {n}" for n in range(count))
        )
    if kind in ("heatmap", "stacked") and "series" not in more:
        more["series"] = tuple(Series(label=f"Group {g}", values=found) for g in range(3))
    more.setdefault("series", (Series(label="Plays", values=found),))
    return ChartSpec(
        kind=kind, title="A title", subtitle="2026", unit=more.pop("unit", "plays"), labels=labels, **more
    )


def texts(scene: Scene) -> list[str]:
    return [e.text for e in scene.elements if isinstance(e, Text)]


def box(scene: Scene, e: Text) -> tuple[float, float, float, float]:
    width = scene.measure(e.text, e.size, e.weight)
    left = e.x - {"start": 0, "middle": width / 2, "end": width}[e.anchor]
    return left, e.y - e.size * 0.7, left + width, e.y + e.size * 0.1


def check_layout(scene: Scene) -> None:
    """No text runs out of the picture or into another one."""
    boxes = [(box(scene, e), e.text) for e in scene.elements if isinstance(e, Text)]
    for (left, top, right, bottom), text in boxes:
        assert left >= -0.5 and right <= scene.width + 0.5 and top >= -0.5 and bottom <= scene.height + 0.5, (
            text
        )
    for n, (a, first) in enumerate(boxes):
        for b, second in boxes[n + 1 :]:
            apart = a[2] <= b[0] + 0.5 or b[2] <= a[0] + 0.5 or a[3] <= b[1] + 0.5 or b[3] <= a[1] + 0.5
            assert apart, (first, second)


# --- numbers --------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "unit", "text"),
    [
        (0, "", "0"),
        (1284, "plays", "1,284 plays"),
        (12.5, "", "12.5"),
        (0.333333, "", "0.33"),
        (-5, "plays", "−5 plays"),  # noqa: RUF001
        (None, "plays", "not recorded"),
        (float("nan"), "", "not recorded"),
        (30_000, "ms", "30 s"),
        (45 * 60_000, "ms", "45 min"),
        (12 * 3_600_000 + 5 * 60_000, "ms", "12 h 5 min"),
        (76 * 3_600_000, "ms", "3 days 4 h"),
        (3.4 * 1024**3, "bytes", "3.4 GB"),
        (512, "bytes", "512 B"),
        (33.4, "percent", "33%"),
        (0.0334, "share", "3.3%"),
        (0.00001, "share", "<0.1%"),
        (12.5, "EUR", "12.50 EUR"),
        (112, "bpm", "112 BPM"),
        (1, "plays", "1 play"),
        (1, "days", "1 day"),
        (1284, "count", "1,284"),
        (2.456, "ratio", "2.46"),
        (72.4, "score", "72.4 of 100"),
        (4.5, "rating", "4.5 of 5"),
        (44_100, "hz", "44.1 kHz"),
        (2.5 * 1024**2, "bytes_per_second", "2.5 MB/s"),
        (3.2, "money", "3.20"),
        (1_788_566_400_000, "date", "5 Sep 2026"),
        (None, "date", "not recorded"),
        (340, "latency_ms", "340 ms"),
        (2.5, "latency_ms", "2.5 ms"),
        (1_400, "latency_ms", "1.4 s"),
        (45_300, "latency_ms", "45 s"),
        (5_400_000, "latency_ms", "1 h 30 min"),
        (99.93, "percent", ">99.9%"),
        (0.995, "share", "99.5%"),
        (100, "percent", "100%"),
        (0.0004, "EUR", "<0.01 EUR"),
        (0, "EUR", "0.00 EUR"),
        (-9.2, "lufs", "−9.2 LUFS"),  # noqa: RUF001
    ],
)
def test_numbers_are_written_as_people_read_them(value: float | None, unit: str, text: str) -> None:
    assert v.format_value(value, unit) == text


def test_waiting_isnt_listening_on_both_sides() -> None:
    """The engine has both in milliseconds. The website has the same list of what is waiting."""
    units = pathlib.Path(__file__).parents[3] / "web/src/lib/insights/chart/units.ts"
    found = re.search(r"const WAITS = new Set\(\[(.*?)\]\)", units.read_text(encoding="utf-8"), re.S)
    assert found is not None and set(re.findall(r'"(\w+)"', found[1])) == v.WAITS
    known = {m.key for d in datasets.all_datasets() for m in d.metrics if m.unit == "ms"}
    assert known >= v.WAITS


def test_short_numbers_for_axes() -> None:
    assert [v.format_value(n, "", short=True) for n in (950, 9500, 12_900, 4_200_000)] == [
        "950",
        "9,500",
        "12.9K",
        "4.2M",
    ]
    assert v.format_value(7_200_000, "ms", short=True) == "2 h"
    assert v.format_value(None, "", short=True) == "–"  # noqa: RUF001


def test_a_change_names_the_difference_and_the_period() -> None:
    assert v.change_text(134, 100, "plays", "June") == "+34 plays (34%) from June"
    assert v.change_text(80, 100) == "−20 (20%)"  # noqa: RUF001
    assert v.change_text(0.34, 0.30, "share") == "+4 points"
    assert v.change_text(0.31, 0.30, "share") == "+1 point"
    assert v.change_text(72, 70, "score", "June") == "+2 points from June"
    assert v.change_text(134, 100, "plays", "June", percent=False) == "+34 plays from June"
    assert v.change_text(5, 0, "plays", "June") == "New since June"  # no percentage of nothing
    assert v.change_text(5, 5, "", "June") == "The same as June"
    assert v.change_text(None, 5) == v.change_text(5, None) == ""


def test_marks_on_a_scale_are_round_and_reach_the_highest_value() -> None:
    rng = random.Random(1)
    assert v.ticks(0, 387, "plays") == [0, 100, 200, 300, 400]
    assert v.ticks(0, 3, "plays") == [0, 1, 2, 3]  # no half plays
    assert v.ticks(0, 0) == [0, 1]
    assert v.ticks(0, 5 * 3_600_000, "ms")[1] % 3_600_000 == 0
    assert v.ticks(108, 124, "bpm", zero=False) == [105, 110, 115, 120, 125]
    assert v.ticks(120, 120, "bpm", zero=False)[0] < 120 < v.ticks(120, 120, "bpm", zero=False)[-1]
    assert v.ticks(-14, -9, "lufs", zero=False)[-1] < 0
    for unit in ("", "ms", "bytes", "share", "percent", "plays"):
        for _ in range(300):
            low, high = sorted((rng.choice((0, 0, -1)) * 10 ** rng.uniform(-3, 9), 10 ** rng.uniform(-3, 13)))
            found = v.ticks(low, high, unit)
            assert 2 <= len(found) <= 6
            almost = (found[1] - found[0]) * 1e-6
            assert found[0] <= min(low + almost, 0) and found[-1] >= high - almost
            steps = {round((b - a) / (found[1] - found[0]), 6) for a, b in pairwise(found)}
            assert steps == {1.0}


# --- what a chart may show ---------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("data", "why"),
    [
        ({"kind": "bars", "labels": ("a", "b"), "series": ({"values": (1,)},)}, "one for each label"),
        ({"kind": "donut", "labels": ("a",), "series": ({"values": (-1,)},)}, "below 0"),
        ({"kind": "line", "labels": ("a",), "series": tuple({"values": (1,)} for _ in range(9))}, "At most 8 groups"),
        ({"kind": "bars", "labels": ("a",), "series": tuple({"values": (1,)} for _ in range(2))}, "one measure"),
        ({"kind": "line", "labels": ("a",), "series": ({"values": (1,), "unit": "ms"}, {"values": (1,), "unit": "bytes"})}, "chart each"),
        ({"kind": "calendar", "labels": ("yesterday",), "series": ({"values": (1,)},)}, "YYYY-MM-DD"),
        ({"kind": "list", "labels": ("a",), "pictures": ("x", "y"), "series": ({"values": (1,)},)}, "pictures"),
        ({"kind": "bars", "labels": ("a",) * 401, "series": ({"values": (1,) * 401},)}, "at most 400"),
        ({"kind": "pie", "labels": ("a",), "series": ({"values": (1,)},)}, "Input should be"),
        ({"kind": "stat", "series": ({"values": (1,)},), "extra": 1}, "Extra inputs"),
    ],
)  # fmt: skip
def test_charts_that_would_mislead_are_refused(data: dict[str, Any], why: str) -> None:
    with pytest.raises(ValidationError, match=why):
        ChartSpec(**data)


# --- every kind ----------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("theme", THEMES)
def test_every_chart_draws(kind: str, theme: str) -> None:
    spec = make(kind)
    one, two = (
        chart(spec, theme=THEMES[theme], fonts=bundled()),
        chart(spec, theme=THEMES[theme], fonts=bundled()),
    )
    assert one.svg() == two.svg()
    assert one.png(1) == two.png(1)
    assert one.title == "A title" and one.description
    assert one.elements[0] == Rect(0, 0, one.width, one.height, THEMES[theme].background)
    check_layout(one)


@pytest.mark.parametrize("kind", KINDS)
def test_nothing_recorded_is_said(kind: str) -> None:
    spec = make(kind, (None, None) if kind != "stat" else (None,))
    scene = chart(spec, fonts=bundled())
    assert "Nothing recorded" in texts(scene)
    assert not any("0" in t for t in texts(scene) if t != "2026")
    assert "Nothing recorded." in describe(spec)


@pytest.mark.parametrize("kind", [k for k in KINDS if k != "stat"])
def test_a_chart_without_rows_draws(kind: str) -> None:
    assert "Nothing recorded" in texts(chart(make(kind, ()), fonts=bundled()))


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize(
    "values", [(0.0,), (1.0,), (0.0, 0.0, 0.0), (1e-9, 2e-9), (9e14, 3.0), (5.0, None, 5.0)]
)
def test_unusual_numbers_draw(kind: str, values: tuple[float | None, ...]) -> None:
    for unit in ("plays", "ms", "bytes", "share", "EUR"):
        scene = chart(make(kind, values[:1] if kind == "stat" else values, unit=unit), fonts=bundled())
        check_layout(scene)
    scene.png(1)


@pytest.mark.parametrize("kind", ["line", "area", "bars", "table", "progress", "list", "stat"])
def test_numbers_below_zero_draw(kind: str) -> None:
    values = (-5.0,) if kind == "stat" else (-5.0, 3.0, -1.0)
    check_layout(chart(make(kind, values), fonts=bundled()))


def test_labels_never_cover_each_other() -> None:
    """Random charts at many widths: every text has its own place."""
    rng = random.Random(58)
    words = [
        "Jan",
        "A long name",
        "Elektronische Tanzmusik aus Köln",
        "Группа крови",
        "x",
        "2026-12-18",
        "Godspeed You! Black Emperor",
    ]
    for n in range(260):
        kind = rng.choice([k for k in KINDS if k != "calendar"])
        count = 1 if kind == "stat" else rng.choice((1, 2, 5, 12, 24, 31, 53))
        values = [None if rng.random() < 0.1 else round(10 ** rng.uniform(0, 7)) * 1.0 for _ in range(count)]
        labels = None if kind == "stat" else tuple(f"{rng.choice(words)} {k}" for k in range(count))
        more: dict[str, Any] = {"unit": rng.choice(["plays", "ms", "bytes", "percent", "", "EUR"])}
        if kind in ("line", "area", "bars") and rng.random() < 0.4:
            more |= {"previous": tuple(values[::-1]), "compared": "the year before"}
        if kind in ("line", "area", "bars", "histogram", "stacked") and rng.random() < 0.3:
            more |= {"target": 10 ** rng.uniform(0, 7), "target_label": "Budget"}
        if kind in ("line", "stacked", "table") and rng.random() < 0.4:
            more["series"] = tuple(
                Series(label=rng.choice(words), values=tuple(values))
                for _ in range(rng.randint(2, 4 if kind == "table" else 8))
            )
        if kind == "list":
            more |= {
                "moves": tuple(rng.choice((None, 0, 3, -12, "new")) for _ in values),
                "details": tuple(rng.choice(words) for _ in values),
            }
        more["estimated"] = rng.choice((False, True, (0,)))
        more["ordered"] = rng.random() < 0.5
        spec = make(
            kind,
            tuple(values),
            labels=labels,
            notes=("Genres: known for 812 of 1,204 plays.",) * (n % 2),
            **more,
        )
        scene = chart(spec, width=rng.choice((320, 480, 800, 1400)), fonts=bundled())
        check_layout(scene)


@pytest.mark.parametrize("count", [1, 6, 31, 200, 365, 366, 800, 3000])
def test_calendars_of_any_length(count: int) -> None:
    spec = make(
        "calendar",
        tuple(float(n % 9) if n % 13 else None for n in range(count)),
        labels=days(count, date(2018, 3, 5)),
    )
    for width in (420, 800, 1400):
        check_layout(chart(spec, width=width, fonts=bundled()))


def test_hostile_names_in_charts() -> None:
    rng = random.Random(3)
    names = [*HOSTILE, *(hostile(rng) for _ in range(20))]
    for kind in ("list", "bars", "donut", "table", "stacked", "heatmap", "progress", "line"):
        scene = chart(
            make(kind, tuple(float(n) for n in range(len(names))), labels=tuple(names)),
            fonts=bundled(),
        )
        check_layout(scene)
        scene.svg()


# --- honest pictures --------------------------------------------------------------------------------------------------------------


def shapes(scene: Scene, color: str) -> list[Any]:
    return [
        e
        for e in scene.elements
        if (isinstance(e, Line) and e.color == color)
        or (isinstance(e, Path | Rect | Circle) and e.fill == color)
    ]


def test_a_missing_value_is_a_gap_not_a_zero() -> None:
    line = chart(make("line", (5.0, 6.0, None, 7.0, 8.0)), fonts=bundled())
    drawn = [e for e in shapes(line, LIGHT.accent) if isinstance(e, Line)]
    assert [len(e.points) for e in drawn] == [2, 2]
    alone = chart(make("line", (None, 6.0, None)), fonts=bundled())
    assert any(
        isinstance(e, Circle) for e in shapes(alone, LIGHT.accent)
    )  # a line of one point couldn't be seen
    bars = chart(make("bars", (5.0, None, 0.0), labels=("a", "b", "c")), fonts=bundled())
    assert texts(bars).count("–") == 1  # noqa: RUF001
    assert "0" in texts(bars)
    grid = chart(make("heatmap", (5.0, None, 0.0)), fonts=bundled())
    assert "not recorded" in texts(grid)


def test_estimates_are_marked() -> None:
    bars = chart(make("bars", (50.0, 40.0), labels=("a", "b"), estimated=(1,)), fonts=bundled())
    assert "≈ 40" in texts(bars) and "50" in texts(bars)
    assert "Hatched: estimated." in texts(bars)
    line = chart(make("line", (5.0, 6.0, 7.0, 8.0), estimated=(3,)), fonts=bundled())
    assert any(isinstance(e, Line) and e.dash for e in shapes(line, LIGHT.accent))
    assert "Dashed: estimated." in texts(line)
    whole = chart(make("stat", (5.0,), estimated=True), fonts=bundled())
    assert "2026 · estimated" in texts(whole) and "≈ 5 plays" in texts(whole)


def test_a_donut_folds_small_parts_together() -> None:
    values = tuple(float(100 - n) for n in range(20))
    scene = chart(make("donut", values, whole=3000.0), fonts=bundled())
    names = texts(scene)
    assert [f"Name {n}" in names for n in range(8)] == [True] * 7 + [False]
    assert "Other" in names and "Not known" in names
    assert "3,000" in names
    shares = [float(t.rstrip("%")) for t in names if t.endswith("%")]
    assert len(shares) == 9 and math.isclose(sum(shares), 100, abs_tol=2)


def test_rankings_that_do_not_fit_say_how_many_are_left_out() -> None:
    spec = make("list", tuple(float(n) for n in range(50)))
    found = texts(chart(spec, height=430, fonts=bundled()))
    shown = sum(t.startswith("Name ") for t in found)
    assert 5 < shown < 12 and f"and {50 - shown} more" in found
    for kind in ("bars", "progress"):
        small = texts(
            chart(
                make(
                    kind,
                    tuple(float(n) for n in range(40)),
                    labels=tuple(f"Name {n} and more" for n in range(40)),
                ),
                height=300,
                fonts=bundled(),
            )
        )
        assert any(t.startswith("and ") and t.endswith(" more") for t in small)
    table = make("table", tuple(float(n) for n in range(100)))
    assert "and 40 more" in texts(chart(table, fonts=bundled()))


def test_colors_follow_their_fixed_order() -> None:
    spec = make(
        "line", (1.0, 2.0), series=tuple(Series(label=f"g{n}", values=(1.0 + n, 2.0 + n)) for n in range(8))
    )
    for theme in (LIGHT, DARK):
        drawn = [
            e.color
            for e in chart(spec, theme=theme, fonts=bundled()).elements
            if isinstance(e, Line) and e.color in theme.series
        ]
        assert list(dict.fromkeys(drawn)) == list(theme.series)


def test_pictures_in_a_list() -> None:
    cover = Image.new("RGB", (80, 80), "#336699")
    spec = make("list", (2.0, 1.0), labels=("Björk", "Кино"), pictures=("a", "b"))
    scene = chart(spec, pictures={"a": cover, "b": None}, fonts=bundled())
    assert sum(type(e).__name__ == "Picture" for e in scene.elements) == 1
    assert "К" in texts(scene)  # noqa: RUF001 - its first letter where there is no picture


def test_only_lines_of_levels_start_above_zero() -> None:
    def marks(kind: Any, unit: str) -> set[str]:
        return set(texts(chart(make(kind, (118.0, 121.0, 108.0), unit=unit, ordered=True), fonts=bundled())))

    assert "0" not in marks("line", "bpm")  # a tempo of 0 means nothing
    assert "0" in marks("line", "plays") & marks("bars", "bpm") & marks(
        "area", "bpm"
    )  # lengths and areas start at 0


def test_a_chart_in_words() -> None:
    spec = make("line", (5.0, None, 9.0), labels=("Mon", "Tue", "Wed"), estimated=(2,))
    assert describe(spec) == ("Line chart: A title. 2026. Highest: 9 plays (Wed). Lowest: 5 plays (Mon). "
                              "1 value not recorded. Some values are estimates.")  # fmt: skip
