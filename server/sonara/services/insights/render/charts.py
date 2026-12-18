"""Charts as pictures, for exports, report files and cards. (The website draws its own, which can be used.)

Nobody can point at a picture to learn a number, so every chart says its numbers itself: the highest values, the ends of the
scale, every row of a list. Values that weren't recorded are gaps, estimates are hatched or dashed and named, one chart has
one scale, and labels are measured before they're placed, so they never cover each other. Colors come from a
:class:`~.theme.Theme` in their fixed order; text is always in the text colors.
"""

from __future__ import annotations

import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date, timedelta
from itertools import pairwise

from PIL import Image

from sonara.services.insights.render.fonts import BOLD, FontSet
from sonara.services.insights.render.scene import Scene
from sonara.services.insights.render.spec import MAX_SLICES, WEEKDAYS, ChartSpec, describe
from sonara.services.insights.render.theme import LIGHT, Theme
from sonara.services.insights.render.values import (
    bare,
    caption,
    change_text,
    format_value,
    level,
    share,
    ticks,
    total,
)

__all__ = ["Box", "chart", "draw_chart", "natural_height"]

MAX_BAR = 34
_GAP = "\u2013"  # where a bar would stand
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


@dataclass(frozen=True, slots=True)
class Box:
    x: float
    y: float
    w: float
    h: float

    @property
    def right(self) -> float:
        return self.x + self.w

    @property
    def bottom(self) -> float:
        return self.y + self.h


@dataclass(slots=True)
class _Pen:
    """``u``: how large everything is; 1 for a chart read on a screen, more on a card."""

    scene: Scene
    theme: Theme
    u: float
    pictures: Mapping[str, Image.Image | None]

    def width(self, value: object, size: float, weight: int = 400) -> float:
        return self.scene.measure(value, size * self.u, weight)

    def clear(self, x: float, y: float, w: float, h: float, opacity: float = 1) -> None:
        """Covers lines behind a number; not on a background of several colors, where the patch would be seen."""
        if self.theme.flat:
            self.scene.rect(x, y, w, h, self.theme.background, opacity=opacity)

    def text(self, x: float, y: float, value: object, size: float, color: str | None = None, *, weight: int = 400,
             anchor: str = "start", width: float | None = None, lines: int = 1) -> float:  # fmt: skip
        return self.scene.text(x, y, value, size * self.u, color or self.theme.text, weight=weight,
                               anchor=anchor, width=width, lines=lines)  # type: ignore[arg-type]  # fmt: skip


def chart(spec: ChartSpec, *, width: float = 800, height: float | None = None, theme: Theme = LIGHT,
          pictures: Mapping[str, Image.Image | None] | None = None, fonts: FontSet | None = None) -> Scene:  # fmt: skip
    """The chart as a picture of its own. Without a ``height`` it's as high as it needs to be."""
    pad = 24.0
    inner = width - 2 * pad
    if height is None:
        height = min(4000.0, natural_height(spec, inner, fonts=fonts) + 2 * pad)
    scene = Scene(width, height, background=theme.background, title=spec.title or "Chart", description=describe(spec),
                  fonts=fonts)  # fmt: skip
    draw_chart(scene, spec, Box(pad, pad, inner, height - 2 * pad), theme=theme, pictures=pictures)
    return scene


def draw_chart(scene: Scene, spec: ChartSpec, box: Box, *, theme: Theme = LIGHT, u: float = 1,
               pictures: Mapping[str, Image.Image | None] | None = None, head: bool = True) -> None:  # fmt: skip
    """The chart into a place of a larger picture. ``head``: with its title, period and notes."""
    pen = _Pen(scene, theme, u, pictures or {})
    if head:
        box = _head(pen, spec, box)
        box = _notes(pen, spec, box)
    if box.w < 20 or box.h < 10:
        return
    if spec.empty:
        pen.text(
            box.x + box.w / 2,
            box.y + box.h / 2 + 5 * u,
            spec.nothing,
            14,
            theme.muted,
            anchor="middle",
            width=box.w,
        )
        return
    _DRAW[spec.kind](pen, spec, box)


def natural_height(spec: ChartSpec, width: float, *, u: float = 1, fonts: FontSet | None = None) -> float:
    """How high the chart wants to be at this width, with its title and notes."""
    pen = _Pen(Scene(1, 1, fonts=fonts), LIGHT, u, {})
    head = _head(pen, spec, Box(0, 0, width, 0), draw=False).y
    notes = len(_note_lines(pen, spec, width)) * 17 * u + (10 * u if _note_lines(pen, spec, width) else 0)
    count = len(spec.labels)
    if spec.empty:
        body = 80 * u
    elif spec.kind == "list":
        body = count * _row_height(spec) * u
    elif spec.kind == "table":
        body = (min(count, _TABLE_ROWS) + 1) * 28 * u + (28 * u if count > _TABLE_ROWS else 0)
    elif spec.kind == "progress":
        body = count * 44 * u
    elif spec.kind == "stat":
        body = (150 if spec.trend else 96) * u
    elif spec.kind == "donut":
        slices = min(count, MAX_SLICES + 1) + (1 if spec.whole else 0)
        body = max(220 * u, slices * 26 * u) if width >= 460 * u else 200 * u + slices * 26 * u
    elif spec.kind == "heatmap":
        body = len(spec.series) * min(34 * u, max(14 * u, width / max(1, count) * 0.9)) + 56 * u
    elif spec.kind == "calendar":
        body = len(_bands(spec)) * (_calendar_cell(width, u) * 7 + 46 * u) + 4 * u
    else:
        colors = [pen.theme.accent] * len(spec.series)
        legend = _named(pen, spec, colors, "box", Box(0, 0, width, 0), draw=False).y
        sideways = spec.kind == "bars" and _sideways(pen, spec, width)
        body = (count * 34 * u if sideways else min(360 * u, width * 0.5)) + legend
    return head + body + notes


# --- around the chart ---------------------------------------------------------------------------------------------


def _head(pen: _Pen, spec: ChartSpec, box: Box, *, draw: bool = True) -> Box:
    u, y = pen.u, box.y
    subtitle = " · ".join(p for p in (spec.subtitle, "estimated" if spec.estimated is True else "") if p)
    if spec.title:
        lines = len(pen.scene.fonts.wrap(spec.title, 18 * u, box.w, 2, BOLD))
        if draw:
            pen.text(box.x, y + 17 * u, spec.title, 18, weight=BOLD, width=box.w, lines=2)
        y += lines * 23.4 * u
    if subtitle:
        if draw:
            pen.text(box.x, y + 14 * u, subtitle, 13, pen.theme.muted, width=box.w)
        y += 20 * u
    if y > box.y:
        y += 14 * u
    return Box(box.x, y, box.w, box.bottom - y)


def _note_lines(pen: _Pen, spec: ChartSpec, width: float) -> list[str]:
    out: list[str] = []
    notes = [*spec.notes]
    if spec.estimated and not any("stimate" in n for n in notes):
        mark = {
            "line": "Dashed",
            "area": "Dashed",
            "bars": "Hatched",
            "histogram": "Hatched",
            "stacked": "Hatched",
        }
        notes.insert(0, "Estimated." if spec.estimated is True else f"{mark.get(spec.kind, '≈')}: estimated.")
    for text in notes:
        out += pen.scene.fonts.wrap(text, 12 * pen.u, width, 2)
    return out[:6]


def _notes(pen: _Pen, spec: ChartSpec, box: Box) -> Box:
    lines = _note_lines(pen, spec, box.w)
    if not lines:
        return box
    high = len(lines) * 17 * pen.u
    for n, line in enumerate(lines):
        pen.text(box.x, box.bottom - high + (n + 1) * 17 * pen.u - 4 * pen.u, line, 12, pen.theme.muted)
    return replace(box, h=box.h - high - 10 * pen.u)


def _legend(pen: _Pen, items: Sequence[tuple[str, str, str]], box: Box, *, draw: bool = True) -> Box:
    """``(color, name, "box" or "line" or "dash")`` in rows above the chart."""
    u = pen.u
    x, y = box.x, box.y
    for color, name, mark in items:
        room = min(box.w, 260 * u) - 18 * u
        wide = min(pen.width(name, 13), room) + 18 * u
        if x > box.x and x + wide > box.right:
            x, y = box.x, y + 21 * u
        if not draw:
            x += wide + 18 * u
            continue
        if mark == "box":
            pen.scene.rect(x, y + 1.5 * u, 11 * u, 11 * u, color, radius=2.5 * u)
        else:
            pen.scene.line([(x, y + 7 * u), (x + 13 * u, y + 7 * u)], color, width=2.5 * u,
                           dash=(4 * u, 3 * u) if mark == "dash" else None)  # fmt: skip
        pen.text(x + 18 * u, y + 11.5 * u, name, 13, pen.theme.muted, width=room)
        x += wide + 18 * u
    y += 30 * u
    return Box(box.x, y, box.w, box.bottom - y)


def _hatch(pen: _Pen, x: float, y: float, w: float, h: float) -> None:
    """Slanted lines over a mark: its value is an estimate."""
    gap = 7 * pen.u
    n = 1
    while n * gap < w + h:
        c = n * gap  # the line x + y = c inside the box
        a = (x + min(c, w), y + max(0.0, c - w))
        b = (x + max(0.0, c - h), y + min(c, h))
        if math.dist(a, b) > 1:
            pen.scene.line([a, b], pen.theme.background, width=1.6 * pen.u)
        n += 1


# --- a scale with marks on it ---------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Plot:
    """Where the data goes, and how high a value is in it."""

    box: Box
    low: float
    high: float

    def y(self, value: float) -> float:
        return self.box.bottom - (value - self.low) / (self.high - self.low) * self.box.h


def _plot(
    pen: _Pen, box: Box, unit: str, values: Sequence[float], *, below: float, zero: bool = True
) -> _Plot:
    """The vertical scale with its lines and numbers. ``below``: room for the names under it. ``zero``: it starts there."""
    u = pen.u
    most = min(5, max(1, int(box.h / (36 * u))))
    steps = ticks(min(values, default=0), max(values, default=0), unit, most, zero=zero)
    names = [format_value(t, bare(unit), short=True) for t in steps]
    if word := caption(unit):  # once above the numbers, not beside each
        pen.text(box.x, box.y + 9 * u, word, 12, pen.theme.muted, width=box.w)
        box = Box(box.x, box.y + 22 * u, box.w, box.h - 22 * u)
    left = max(pen.width(n, 12) for n in names) + 10 * u
    inner = Box(box.x + left, box.y + 8 * u, box.w - left, box.h - below - 8 * u)
    plot = _Plot(inner, steps[0], steps[-1])
    for value, name in zip(steps, names, strict=True):
        y = plot.y(value)
        pen.scene.line(
            [(inner.x, y), (inner.right, y)], pen.theme.axis if value == 0 else pen.theme.grid, width=1
        )
        pen.text(inner.x - 10 * u, y + 4 * u, name, 12, pen.theme.muted, anchor="end")
    return plot


def _below(pen: _Pen, labels: Sequence[str], middles: Sequence[float], y: float, box: Box) -> None:
    """The names along the bottom: as many as fit without touching, at even distances, from the first one."""
    if not labels:
        return
    u = pen.u
    step = (middles[-1] - middles[0]) / max(1, len(middles) - 1)
    widest = min(max(pen.width(label, 12) for label in labels), 150 * u)
    every = max(1, math.ceil((widest + 12 * u) / step)) if step > 0 else len(labels)
    end = -math.inf
    for n in range(0, len(labels), every):
        half = min(pen.width(labels[n], 12), widest) / 2
        x = min(max(middles[n], box.x + half), max(box.x, box.right - half))
        if x - half < end + 6 * u:  # moved in from the edge, it would touch the one before
            continue
        end = x + half
        pen.text(x, y, labels[n], 12, pen.theme.muted, anchor="middle", width=widest)


def _target(pen: _Pen, spec: ChartSpec, plot: _Plot) -> None:
    """The line to compare with; its name is in the legend, where no bar or number can be in its way."""
    if spec.target is not None:
        y = plot.y(spec.target)
        dash = (6 * pen.u, 4 * pen.u)
        pen.scene.line([(plot.box.x, y), (plot.box.right, y)], pen.theme.text, width=1.5 * pen.u, dash=dash)


def _named(
    pen: _Pen, spec: ChartSpec, colors: Sequence[str], mark: str, box: Box, *, draw: bool = True
) -> Box:
    """The legend, where there is something to tell apart: groups, the period before, a target."""
    theme = pen.theme
    items = (
        [(c, s.label, mark) for c, s in zip(colors, spec.series, strict=True)] if len(spec.series) > 1 else []
    )
    if spec.previous and not items:
        items = [(colors[0], spec.subtitle or "This period", mark),
                 (theme.other, spec.compared or "The period before", "box" if mark == "box" else "dash")]  # fmt: skip
    if spec.target is not None:
        name = " ".join(p for p in (spec.target_label, format_value(spec.target, spec.unit)) if p)
        items.append((theme.text, name, "dash"))
    return _legend(pen, items, box, draw=draw) if items else box


def _line(pen: _Pen, spec: ChartSpec, box: Box) -> None:
    u, theme, scene = pen.u, pen.theme, pen.scene
    many = len(spec.series) > 1
    colors = _colors(spec, theme) if many else [theme.accent]
    box = _named(pen, spec, colors, "line", box)
    values = [v for s in spec.series for v in s.values if v is not None]
    values += [v for v in spec.previous if v is not None] + ([spec.target] if spec.target is not None else [])
    plot = _plot(pen, box, spec.unit, values, below=24 * u, zero=spec.kind == "area" or not level(spec.unit))
    count = len(spec.labels)
    edge = 8 * u
    xs = [
        plot.box.x + edge + (plot.box.w - 2 * edge) * (n / (count - 1) if count > 1 else 0.5)
        for n in range(count)
    ]
    if spec.previous and not many:
        for part in _pieces(spec.previous):
            scene.line([(xs[n], plot.y(v)) for n, v in part], theme.other, width=1.6 * u, dash=(5 * u, 4 * u))
    for at, series in enumerate(spec.series):
        color = colors[at]
        for part in _pieces(series.values):
            points = [(xs[n], plot.y(v)) for n, v in part]
            if len(points) == 1:  # nothing known on either side: a line would be invisible
                scene.circle(*points[0], 4 * u, color)
                continue
            if spec.kind == "area" and not many:
                base = plot.y(max(0.0, plot.low))
                scene.path([("M", points[0][0], base), *(("L", *p) for p in points), ("L", points[-1][0], base), ("Z",)],
                           color, opacity=0.16)  # fmt: skip
            for (n, _), (here, there) in zip(part, pairwise(points), strict=False):
                if spec.is_estimated(n) or spec.is_estimated(n + 1):
                    scene.line([here, there], color, width=2.2 * u, dash=(4 * u, 4 * u))
            for solid in _solid(spec, part):
                scene.line([(xs[n], plot.y(v)) for n, v in solid], color, width=2.2 * u)
    _target(pen, spec, plot)
    if not many:
        _peak(pen, spec, plot, xs)
    _below(pen, spec.labels, xs, box.bottom - 5 * u, Box(box.x, box.y, box.w, box.h))


def _pieces(values: Sequence[float | None]) -> list[list[tuple[int, float]]]:
    """The stretches without a gap."""
    out: list[list[tuple[int, float]]] = []
    for n, v in enumerate(values):
        if v is None:
            continue
        if not out or out[-1][-1][0] != n - 1:
            out.append([])
        out[-1].append((n, v))
    return out


def _solid(spec: ChartSpec, part: list[tuple[int, float]]) -> list[list[tuple[int, float]]]:
    """The stretches that aren't estimates: drawn as one line, so its corners are round."""
    if spec.estimated is False:
        return [part]
    out: list[list[tuple[int, float]]] = []
    for a, b in pairwise(part):
        if spec.is_estimated(a[0]) or spec.is_estimated(b[0]):
            continue
        if out and out[-1][-1] == a:
            out[-1].append(b)
        else:
            out.append([a, b])
    return out


def _peak(pen: _Pen, spec: ChartSpec, plot: _Plot, xs: Sequence[float]) -> None:
    """The highest and the last value, with their numbers."""
    u = pen.u
    known = [(v, -n) for n, v in enumerate(spec.values) if v is not None]
    if not known:
        return
    best = -max(known)[1]
    last = max(n for n, v in enumerate(spec.values) if v is not None)
    taken: list[tuple[float, float]] = []
    for n in dict.fromkeys((best, last)):
        value = spec.values[n]
        assert value is not None
        text = ("≈ " if spec.is_estimated(n) else "") + format_value(value, spec.unit)
        wide = pen.width(text, 12, BOLD)
        x = min(max(xs[n], plot.box.x + wide / 2 + 2 * u), plot.box.right - wide / 2 - 2 * u)
        y = plot.y(value)
        if any(x - wide / 2 < b + 6 * u and a - 6 * u < x + wide / 2 for a, b in taken):
            continue
        taken.append((x - wide / 2, x + wide / 2))
        pen.scene.circle(xs[n], y, 6 * u, pen.theme.background)
        pen.scene.circle(xs[n], y, 4 * u, pen.theme.accent)
        before = spec.values[n - 1] if n else None
        falling = (
            n == last and n != best and before is not None and before > value
        )  # the line comes from above
        base = y + 21 * u if falling and y + 24 * u < plot.box.bottom else y - 11 * u
        pen.clear(x - wide / 2 - 2 * u, base - 11 * u, wide + 4 * u, 14 * u, 0.8)
        pen.text(x, base, text, 12, weight=BOLD, anchor="middle")


# --- bars -------------------------------------------------------------------------------------------------------------


def _sideways(pen: _Pen, spec: ChartSpec, width: float) -> bool:
    """Whether the names are too long to stand under the bars: then the bars lie. Months and speeds stay in a row."""
    if spec.ordered or spec.kind == "histogram" or not spec.labels:
        return False
    slot = (width - 60 * pen.u) / len(spec.labels)
    return max(pen.width(label, 12) for label in spec.labels) > slot - 8 * pen.u


def _bars(pen: _Pen, spec: ChartSpec, box: Box) -> None:
    u, theme = pen.u, pen.theme
    if _sideways(pen, spec, box.w):
        _lying(pen, spec, box)
        return
    box = _named(pen, spec, [theme.accent], "box", box)
    values = [v for v in (*spec.values, *spec.previous, spec.target) if v is not None]
    plot = _plot(pen, box, spec.unit, values, below=24 * u)
    count = len(spec.labels)
    slot = plot.box.w / count
    histogram = spec.kind == "histogram"
    pairs = 2 if spec.previous else 1
    gap = min(2 * u, slot * 0.2)
    wide = (
        slot - gap
        if histogram
        else max(1.0, min(MAX_BAR * u, slot * 0.68 / pairs - (gap if pairs > 1 else 0)))
    )
    middles = [plot.box.x + slot * (n + 0.5) for n in range(count)]
    zero = plot.y(max(0.0, plot.low))
    for n, value in enumerate(spec.values):
        left = middles[n] - (wide * pairs + gap * (pairs - 1)) / 2
        if spec.previous and (before := spec.previous[n]) is not None:
            _bar(pen, left, zero, wide, plot.y(before), theme.other)
        if value is not None:
            x = left + (wide + gap) * (pairs - 1)
            _bar(pen, x, zero, wide, plot.y(value), theme.accent)
            if spec.is_estimated(n):
                _hatch(pen, x, min(zero, plot.y(value)), wide, abs(plot.y(value) - zero))
        elif slot > 12 * u:
            pen.text(
                left + (wide + gap) * (pairs - 1) + wide / 2,
                zero - 5 * u,
                _GAP,
                12,
                theme.muted,
                anchor="middle",
            )
    _target(pen, spec, plot)
    texts = [(("≈ " if spec.is_estimated(n) else "") + format_value(v, bare(spec.unit), short=True)) if v is not None else ""
             for n, v in enumerate(spec.values)]  # fmt: skip
    room = slot * (1 if pairs == 1 else 0.5) - 4 * u
    known = [v for v in spec.values if v is not None]
    for n, text in enumerate(texts):
        value = spec.values[n]
        fits = all(pen.width(t, 12) <= room for t in texts)
        if value is None or not (fits or (value == max(known) and spec.values.index(value) == n)):
            continue
        x = middles[n] + ((wide + gap) / 2 if pairs > 1 else 0)
        half = pen.width(text, 12) / 2
        x = min(max(x, plot.box.x + half), plot.box.right - half)
        _number(pen, x, min(plot.y(value), zero) - 6 * u, text, bold=not fits)
    _below(pen, spec.labels, middles, box.bottom - 5 * u, box)


def _number(pen: _Pen, x: float, y: float, text: str, *, bold: bool) -> None:
    """A value over its bar; the line behind it is covered."""
    u, half = pen.u, pen.width(text, 12, BOLD if bold else 400) / 2
    pen.clear(x - half - 2 * u, y - 10 * u, half * 2 + 4 * u, 12 * u)
    pen.text(x, y, text, 12, weight=BOLD if bold else 400, anchor="middle")


def _bar(pen: _Pen, x: float, zero: float, w: float, y: float, color: str) -> None:
    radius = min(4 * pen.u, w / 3)
    if y <= zero:
        pen.scene.bar(x, y, w, max(zero - y, 0.0), color, radius=radius, end="top")
    else:  # below zero
        pen.scene.rect(x, zero, w, y - zero, color)


def _lying(pen: _Pen, spec: ChartSpec, box: Box) -> None:
    """Bars beside their names, for names too long to stand under them."""
    u, theme = pen.u, pen.theme
    box = _named(pen, spec, [theme.accent], "box", box)
    high, shown = _fitting(box, len(spec.labels), 34 * u, 17 * u)
    names = min(max(pen.width(label, 13) for label in spec.labels[:shown]), box.w * 0.4)
    texts = [("≈ " if spec.is_estimated(n) and v is not None else "") + spec.say(v)
             for n, v in enumerate(spec.values[:shown])]  # fmt: skip
    numbers = max(pen.width(t, 12) for t in texts)
    left = box.x + names + 12 * u
    room = max(10.0, box.right - left - numbers - 10 * u)
    most = max((abs(v) for v in (*spec.values, *spec.previous, spec.target) if v is not None), default=0) or 1
    for n, text in enumerate(texts):
        value = spec.values[n]
        middle = box.y + high * (n + 0.5)
        thick = min(18 * u, high * 0.62)
        pen.text(left - 12 * u, middle + 4.5 * u, spec.labels[n], 13, anchor="end", width=names)
        long = abs(value) / most * room if value is not None else 0
        top = middle - thick / 2
        if spec.previous:
            thick = thick / 2 - u
            if before := spec.previous[n]:
                pen.scene.bar(left, middle + u, abs(before) / most * room, thick, theme.other, radius=3 * u)
        pen.scene.bar(left, top, long, thick, theme.accent, radius=min(4 * u, thick / 2))
        if spec.is_estimated(n):
            _hatch(pen, left, top, long, thick)
        end = max(long, abs(spec.previous[n] or 0) / most * room if spec.previous else 0)
        color = theme.muted if value is None else theme.text
        pen.text(left + end + (8 * u if end else 0), middle + 4 * u, text, 12, color)
    if spec.target is not None:
        x = left + abs(spec.target) / most * room
        line = [(x, box.y), (x, box.y + high * shown)]
        pen.scene.line(line, theme.text, width=1.5 * u, dash=(6 * u, 4 * u))
    _more(pen, box.x, box.y + high * shown + 13 * u, len(spec.labels) - shown)


def _fitting(box: Box, count: int, most: float, least: float) -> tuple[float, int]:
    """``(how high a row is, how many are shown)``: all of them, or as many as can be read above a line that says how
    many more there are."""
    high = min(most, box.h / count)
    if high >= least:
        return high, count
    return least, max(1, int((box.h - least) / least))


def _more(pen: _Pen, x: float, y: float, count: int) -> None:
    if count > 0:
        pen.text(x, y, f"and {count:,} more", 13, pen.theme.muted)


def _stacked(pen: _Pen, spec: ChartSpec, box: Box) -> None:
    u, theme, scene = pen.u, pen.theme, pen.scene
    colors = _colors(spec, theme)
    box = _named(pen, spec, colors, "box", box)
    count = len(spec.labels)
    sums = [total([s.values[n] for s in spec.series]) for n in range(count)]
    plot = _plot(
        pen, box, spec.unit, [*sums, *([spec.target] if spec.target is not None else [])], below=24 * u
    )
    slot = plot.box.w / count
    wide = max(1.0, min(MAX_BAR * u, slot * 0.68))
    middles = [plot.box.x + slot * (n + 0.5) for n in range(count)]
    for n in range(count):
        x = middles[n] - wide / 2
        parts = [(c, v) for c, s in zip(colors, spec.series, strict=True) if (v := s.values[n])]
        if slot > 12 * u and all(s.values[n] is None for s in spec.series):
            pen.text(middles[n], plot.box.bottom - 5 * u, _GAP, 12, theme.muted, anchor="middle")
        at = 0.0
        for k, (color, value) in enumerate(parts):
            bottom, top = plot.y(at), plot.y(at + value)
            at += value
            high = bottom - top - (2 * u if k < len(parts) - 1 else 0)
            if high < 0.4:
                continue
            if k == len(parts) - 1:
                scene.bar(x, bottom - high, wide, high, color, radius=min(4 * u, wide / 3), end="top")
            else:
                scene.rect(x, bottom - high, wide, high, color)
            if spec.is_estimated(n):
                _hatch(pen, x, bottom - high, wide, high)
    _target(pen, spec, plot)
    texts = [format_value(v, bare(spec.unit), short=True) for v in sums]
    fits = all(pen.width(t, 12) <= slot - 4 * u for t in texts)
    for n, value in enumerate(sums):
        if value and (fits or (value == max(sums) and sums.index(value) == n)):
            half = pen.width(texts[n], 12) / 2
            x = min(max(middles[n], plot.box.x + half), plot.box.right - half)
            _number(pen, x, plot.y(value) - 6 * u, texts[n], bold=not fits)
    _below(pen, spec.labels, middles, box.bottom - 5 * u, box)


# --- lists, numbers, parts -----------------------------------------------------------------------------------------


def _row_height(spec: ChartSpec) -> float:
    return 56 if spec.details or spec.pictures else 40


def _list(pen: _Pen, spec: ChartSpec, box: Box) -> None:
    u, theme = pen.u, pen.theme
    high = _row_height(spec) * u
    fitting = max(1, int((box.h + 1) / high))
    shown = len(spec.labels) if len(spec.labels) <= fitting else max(1, fitting - 1)
    most = max((abs(v) for v in spec.values if v is not None), default=0) or 1
    ranks = spec.ranks or tuple(range(1, len(spec.labels) + 1))
    numbers = [str(r) for r in ranks[:shown] if r is not None]
    rank = max(pen.width(n, 14, BOLD) for n in numbers) + 12 * u if numbers else 0
    moves = 34 * u if spec.moves else 0
    side = 40 * u if spec.pictures else 0
    left = box.x + rank + moves + (side + 12 * u if side else 0)
    for n in range(shown):
        value, y = spec.values[n], box.y + n * high
        detail = spec.details[n] if spec.details else ""
        first = y + (17 if detail or not side else 22) * u
        if ranks[n] is not None:
            pen.text(box.x + rank - 12 * u, first, ranks[n], 14, theme.muted, weight=BOLD, anchor="end")
        if spec.moves:
            _move(pen, spec.moves[n], box.x + rank + 2 * u, first)
        if side:
            _artwork(pen, spec.pictures[n], box.x + rank + moves, y + 2 * u, side, spec.labels[n])
        text = ("≈ " if spec.is_estimated(n) and value is not None else "") + spec.say(value)
        room = pen.width(text, 14)
        pen.text(box.right, first, text, 14, theme.muted if value is None else theme.text, anchor="end")
        pen.text(left, first, spec.labels[n], 15, weight=BOLD, width=box.right - left - room - 16 * u)
        if detail:
            pen.text(left, first + 17 * u, detail, 13, theme.muted, width=box.right - left - room - 16 * u)
        base = y + high - 15 * u
        if value is None:
            continue
        pen.scene.rect(left, base, box.right - left, 4 * u, theme.surface, radius=2 * u)
        if value:
            pen.scene.rect(
                left,
                base,
                max(4 * u, abs(value) / most * (box.right - left)),
                4 * u,
                theme.accent,
                radius=2 * u,
            )
    if shown < len(spec.labels):
        pen.text(
            left, box.y + shown * high + 14 * u, f"and {len(spec.labels) - shown:,} more", 13, theme.muted
        )


def _move(pen: _Pen, move: int | str | None, x: float, y: float) -> None:
    """Places won or lost since the period before: an arrow with the number, so that it doesn't need a color."""
    u, theme = pen.u, pen.theme
    if move == "new":
        pen.text(x, y, "new", 11, theme.muted, weight=BOLD)
    elif isinstance(move, int) and move:
        up = move > 0
        tip, flat = (y - 9 * u, y - 2 * u) if up else (y - 1 * u, y - 8 * u)
        pen.scene.path([("M", x, flat), ("L", x + 8 * u, flat), ("L", x + 4 * u, tip), ("Z",)], theme.muted)
        pen.text(x + 11 * u, y, abs(move), 11, theme.muted, weight=BOLD)
    elif move == 0:
        pen.scene.rect(x, y - 6 * u, 8 * u, 2 * u, theme.muted)


def _artwork(pen: _Pen, name: str | None, x: float, y: float, side: float, label: str) -> None:
    """A cover, or a plain square with the first letter where there is none."""
    if pen.scene.picture(x, y, side, side, pen.pictures.get(name) if name else None, radius=side * 0.12):
        return
    pen.scene.rect(x, y, side, side, pen.theme.surface, radius=side * 0.12)
    letter = next((c for c in label if c.isalnum()), "")
    if letter and not pen.scene.fonts.shape(letter).lost:
        size = side * 0.42
        pen.scene.text(x + side / 2, y + side / 2 + size * 0.355, letter.upper(), size, pen.theme.muted, weight=BOLD,
                       anchor="middle")  # fmt: skip


def _stat(pen: _Pen, spec: ChartSpec, box: Box) -> None:
    u, theme = pen.u, pen.theme
    value = spec.values[0]
    text = ("≈ " if spec.is_estimated(0) and value is not None else "") + spec.say(value)
    size = 56.0
    while size > 20 and pen.width(text, size, BOLD) > box.w:
        size -= 2
    y = box.y + size * 0.78 * u
    pen.text(box.x, y, text, size, weight=BOLD, width=box.w)
    changed = change_text(value, spec.previous[0] if spec.previous else None, spec.unit, spec.compared,
                          percent=spec.percentages)  # fmt: skip
    if changed:
        y += 28 * u
        pen.text(box.x, y, changed, 14, theme.muted, width=box.w)
    if len(spec.trend) > 1 and box.bottom - y > 40 * u:
        _spark(pen, spec.trend, Box(box.x, y + 18 * u, box.w, min(70 * u, box.bottom - y - 22 * u)))


def _spark(pen: _Pen, values: Sequence[float | None], box: Box) -> None:
    known = [v for v in values if v is not None]
    if not known:
        return
    low, high = min(0.0, *known), max(known) or 1.0
    if high <= low:
        high = low + 1

    def at(n: int, v: float) -> tuple[float, float]:
        r = 4 * pen.u
        return (
            box.x + r + (box.w - 2 * r) * n / (len(values) - 1),
            box.bottom - r - (v - low) / (high - low) * (box.h - 2 * r),
        )

    for part in _pieces(values):
        pen.scene.line([at(n, v) for n, v in part], pen.theme.other, width=2 * pen.u)
        if len(part) == 1:
            pen.scene.circle(*at(*part[0]), 2.5 * pen.u, pen.theme.other)
    last = max(n for n, v in enumerate(values) if v is not None)
    pen.scene.circle(*at(last, values[last] or 0), 4 * pen.u, pen.theme.accent)


def _colors(spec: ChartSpec, theme: Theme) -> list[str]:
    """One for each series; what was left over and what isn't known stay gray."""
    gray = {"Other": theme.other, "Not known": theme.axis}
    return [gray.get(s.label) or theme.color(n) for n, s in enumerate(spec.series)]


def _slices(spec: ChartSpec, theme: Theme) -> list[tuple[str, float, str]]:
    """``(name, value, color)``: at most seven parts with a color each, then the rest together, then what isn't known."""
    parts = [(label, v) for label, v in zip(spec.labels, spec.values, strict=True) if v]
    named = [p for p in parts if p[0] not in ("Other", "Not known")]
    rest = sum(v for label, v in parts if label == "Other")
    unknown = sum(v for label, v in parts if label == "Not known")
    if len(named) > MAX_SLICES:
        keep = sorted(range(len(named)), key=lambda n: (-named[n][1], n))[:MAX_SLICES]
        rest += sum(v for n, (_, v) in enumerate(named) if n not in keep)
        named = [named[n] for n in sorted(keep)]
    out = [(label, v, theme.color(n)) for n, (label, v) in enumerate(named)]
    if rest:
        out.append(("Other", rest, theme.other))
    known = sum(v for _, v, _ in out) + unknown
    if spec.whole is not None and spec.whole - known > known * 0.0005:
        unknown += spec.whole - known
    if unknown:
        out.append(("Not known", unknown, theme.axis))
    return out


def _donut(pen: _Pen, spec: ChartSpec, box: Box) -> None:
    u, theme = pen.u, pen.theme
    slices = _slices(spec, theme)
    if not slices:  # recorded, and all of it 0
        pen.text(box.x, box.y + 22 * u, format_value(0, spec.unit), 24, weight=BOLD, width=box.w)
        return
    whole = sum(v for _, v, _ in slices)
    beside = box.w >= 460 * u
    row = 26 * u
    across = (
        min(box.h, box.w * 0.42, 300 * u)
        if beside
        else min(box.w, max(90 * u, box.h - len(slices) * row - 16 * u), 240 * u)
    )
    if not beside:
        spare = max(0.0, box.h - across - 16 * u - len(slices) * row)
        box = Box(box.x, box.y + spare * 0.4, box.w, box.h - spare * 0.4)
    r = across / 2
    cx = box.x + r if beside else box.x + box.w / 2
    cy = box.y + box.h / 2 if beside else box.y + r
    at = 0.0
    gap = (2 * u) / (2 * math.pi * r * 0.81) if len(slices) > 1 else 0
    for _, value, color in slices:
        part = value / whole
        if part > gap * 1.2:
            pen.scene.ring(cx, cy, r, r * 0.62, at + gap / 2, at + part - gap / 2, color)
        at += part
    text = format_value(whole, bare(spec.unit), short=True)
    size = 30.0
    while size > 10 and pen.width(text, size, BOLD) > r * 1.08:
        size -= 1
    pen.text(
        cx, cy + size * (0.2 if caption(spec.unit) else 0.355) * u, text, size, weight=BOLD, anchor="middle"
    )
    if word := caption(spec.unit):
        pen.text(cx, cy + (size * 0.2 + 18) * u, word, 13, theme.muted, anchor="middle", width=r * 1.1)
    left = box.x + across + 32 * u if beside else box.x
    y = box.y + (box.h - len(slices) * row) / 2 if beside else box.y + across + 16 * u
    values = [format_value(v, spec.unit) for _, v, _ in slices]
    shares = [share(v, whole) for _, v, _ in slices]
    numbers = max(pen.width(t, 13) for t in values)
    parts = max(pen.width(t, 13, BOLD) for t in shares)
    with_values = box.right - left - parts - numbers - 34 * u > 90 * u
    for n, (label, _, color) in enumerate(slices):
        base = y + n * row + 17 * u
        pen.scene.rect(left, base - 10 * u, 11 * u, 11 * u, color, radius=2.5 * u)
        right = box.right - parts
        pen.text(box.right, base, shares[n], 13, weight=BOLD, anchor="end")
        if with_values:
            pen.text(right - 14 * u, base, values[n], 13, theme.muted, anchor="end")
            right -= numbers + 14 * u
        pen.text(left + 20 * u, base, label, 13, width=right - left - 34 * u)


def _progress(pen: _Pen, spec: ChartSpec, box: Box) -> None:
    u, theme = pen.u, pen.theme
    full = (
        spec.series[1].values
        if len(spec.series) > 1
        else tuple([spec.target if spec.target is not None else spec.whole] * len(spec.labels))
    )
    high, shown = _fitting(box, len(spec.labels), 44 * u, 36 * u)
    for n, (label, value) in enumerate(zip(spec.labels[:shown], spec.values[:shown], strict=True)):
        y = box.y + n * high
        goal = full[n]
        text = spec.say(value)
        if value is not None and goal and spec.unit not in ("percent", "share", "score"):
            text = f"{format_value(value, bare(spec.unit))} of {format_value(goal, spec.unit)} ({share(value, goal)})"
        room = min(pen.width(text, 13), box.w * 0.6)
        pen.text(box.right, y + 14 * u, text, 13, theme.muted, anchor="end", width=room)
        pen.text(box.x, y + 14 * u, label, 14, weight=BOLD, width=box.w - room - 14 * u)
        pen.scene.rect(box.x, y + 22 * u, box.w, 8 * u, theme.surface, radius=4 * u)
        if value and goal:
            long = max(8 * u, min(1.0, max(0.0, value / goal)) * box.w)
            pen.scene.rect(box.x, y + 22 * u, long, 8 * u, theme.accent, radius=4 * u)
    _more(pen, box.x, box.y + high * shown + 14 * u, len(spec.labels) - shown)


# --- grids -------------------------------------------------------------------------------------------------------------


def _cell(pen: _Pen, x: float, y: float, w: float, h: float, value: float | None, most: float) -> None:
    """One value of a grid. Nothing heard is an empty cell; nothing recorded only a dot, so they can't be mixed up."""
    if value is None:
        pen.scene.circle(x + w / 2, y + h / 2, min(1.5 * pen.u, w / 5), pen.theme.axis)
        return
    pen.scene.rect(
        x, y, w, h, pen.theme.step(value / most if most else 0), radius=min(3 * pen.u, w / 4, h / 4)
    )


def _scale(pen: _Pen, spec: ChartSpec, box: Box, y: float, most: float) -> None:
    """What the shades mean, at the right; the busiest cell in words, at the left."""
    u, theme = pen.u, pen.theme
    text = format_value(most, spec.unit)
    side = 11 * u
    x = box.right - pen.width(text, 12)
    pen.text(box.right, y, text, 12, theme.muted, anchor="end")
    for n in range(5, -1, -1):
        x -= side + 3 * u
        pen.scene.rect(x - 4 * u, y - 10 * u, side, side, theme.step(n / 5), radius=2.5 * u)
    x -= 11 * u
    pen.text(x, y, "0", 12, theme.muted, anchor="end")
    x -= pen.width("0", 12)
    if any(v is None for s in spec.series for v in s.values):
        x -= 14 * u
        pen.text(x, y, spec.unknown, 12, theme.muted, anchor="end")
        x -= pen.width(spec.unknown, 12) + 6 * u
        pen.scene.circle(x, y - 4 * u, 1.5 * u, theme.axis)
    best = max(
        (
            (v, -s, -n)
            for s, series in enumerate(spec.series)
            for n, v in enumerate(series.values)
            if v is not None
        )
    )
    label = spec.labels[-best[2]]
    where = " ".join(p for p in (spec.series[-best[1]].label if len(spec.series) > 1 else "", label) if p)
    if spec.kind == "calendar":
        where = _day_text(date.fromisoformat(label))
    if best[0] > 0:
        pen.text(
            box.x,
            y,
            f"Most: {where}, {format_value(best[0], spec.unit)}",
            12,
            theme.muted,
            width=x - 12 * u - box.x,
        )


def _heatmap(pen: _Pen, spec: ChartSpec, box: Box) -> None:
    u = pen.u
    names = min(max(pen.width(s.label, 12) for s in spec.series), box.w * 0.3)
    left = box.x + (names + 10 * u if names else 0)
    spare = max(0.0, box.h - 50 * u - 44 * u * len(spec.series))  # in a place much higher than needed
    grid = Box(left, box.y + spare * 0.4, box.right - left, box.h - 50 * u - spare * 0.4)
    wide, high = grid.w / len(spec.labels), min(grid.h / len(spec.series), 44 * u)
    gap = min(2 * u, wide * 0.15, high * 0.15)
    most = max((v for s in spec.series for v in s.values if v is not None), default=0)
    for r, series in enumerate(spec.series):
        y = grid.y + r * high
        if high >= 11 * u or r % 2 == 0:
            pen.text(
                left - 10 * u,
                y + high / 2 + 4 * u,
                series.label,
                12,
                pen.theme.muted,
                anchor="end",
                width=names,
            )
        for n, value in enumerate(series.values):
            _cell(pen, grid.x + n * wide, y, wide - gap, high - gap, value, most)
    bottom = grid.y + high * len(spec.series)
    _below(
        pen, spec.labels, [grid.x + (n + 0.5) * wide for n in range(len(spec.labels))], bottom + 15 * u, box
    )
    _scale(pen, spec, box, bottom + 42 * u, most)


def _bands(spec: ChartSpec) -> list[tuple[date, date]]:
    """The calendar in stretches of at most a year and a few days, each a row of weeks."""
    days = sorted(date.fromisoformat(label) for label in spec.labels)
    if not days:
        return []
    if (days[-1] - days[0]).days <= 371:
        return [(days[0], days[-1])]
    years = range(days[0].year, days[-1].year + 1)
    if len(years) > 12:
        raise ValueError("a calendar can show at most 12 years")
    return [(max(days[0], date(y, 1, 1)), min(days[-1], date(y, 12, 31))) for y in years]


def _calendar_cell(width: float, u: float) -> float:
    return min(22 * u, (width - 36 * u) / 54)


def _calendar(pen: _Pen, spec: ChartSpec, box: Box) -> None:
    u, theme = pen.u, pen.theme
    values = {date.fromisoformat(label): v for label, v in zip(spec.labels, spec.values, strict=True)}
    most = max((v for v in values.values() if v is not None), default=0)
    bands = _bands(spec)
    side = min(_calendar_cell(box.w, u), (box.h - 4 * u - len(bands) * 46 * u) / (7 * len(bands)))
    if side < 2:
        raise ValueError("too little room for a calendar")
    gap = min(3 * u, side * 0.2)
    many_years = bands[0][0].year != bands[-1][1].year
    y = box.y
    for first, last in bands:
        start = first - timedelta(days=(first.weekday() - spec.week_start) % 7)
        weeks = (last - start).days // 7 + 1
        # a short period gets larger squares than a year
        cell = min(
            22 * u,
            (box.w - 36 * u) / max(weeks, 1),
            max(side, 16 * u) if len(bands) == 1 and box.h > 7 * 16 * u + 70 * u else side,
        )
        left, top = box.x + 34 * u, y + 20 * u
        for row in (0, 2, 4):
            pen.text(
                left - 8 * u,
                top + (row + 0.5) * cell + 4 * u,
                WEEKDAYS[(row + spec.week_start) % 7][1],
                11,
                theme.muted,
                anchor="end",
            )
        named = -1.0
        for week in range(weeks):
            x = left + week * cell
            monday = start + timedelta(days=7 * week)
            # a month is named over the week its first day is in
            month = next(
                (d for k in range(7) if (d := monday + timedelta(days=k)).day == 1 and first <= d <= last),
                None,
            )
            if month is None and week == 0:
                month = first
            if month is not None and x >= named:
                text = _MONTHS[month.month - 1]
                if many_years and (month.month == 1 or named < 0):
                    text = f"{text} {month.year}"
                if x + pen.width(text, 11) <= box.right:
                    pen.text(x, y + 12 * u, text, 11, theme.muted)
                    named = x + pen.width(text, 11) + 6 * u
            for k in range(7):
                day = monday + timedelta(days=k)
                if first <= day <= last:
                    _cell(pen, x, top + k * cell, cell - gap, cell - gap, values.get(day), most)
        y = top + 7 * cell + 26 * u
    _scale(pen, spec, box, y, most)


def _day_text(day: date) -> str:
    return f"{day.day} {_MONTHS[day.month - 1]} {day.year}"


_TABLE_ROWS = 60


def _table(pen: _Pen, spec: ChartSpec, box: Box) -> None:
    u, theme = pen.u, pen.theme
    row = min(28 * u, box.h / 2)
    fitting = max(1, int(box.h / row + 0.01) - 1)
    shown = (
        len(spec.labels)
        if len(spec.labels) <= min(fitting, _TABLE_ROWS)
        else max(1, min(fitting - 1, _TABLE_ROWS))
    )
    cells = [[spec.say(s.values[n], s, heading=s.label) for n in range(shown)] for s in spec.series]
    wide = [max(pen.width(s.label, 12, BOLD), *(pen.width(c, 13) for c in column)) + 22 * u
            for s, column in zip(spec.series, cells, strict=True)]  # fmt: skip
    space = box.w * 0.72
    if sum(wide) > space:
        wide = [w * space / sum(wide) for w in wide]
    names = box.w - sum(wide)
    pen.text(box.x, box.y + 17 * u, spec.header, 12, theme.muted, weight=BOLD, width=names - 8 * u)
    x = box.x + names
    for series, w in zip(spec.series, wide, strict=True):
        x += w
        pen.text(
            x, box.y + 17 * u, series.label, 12, theme.muted, weight=BOLD, anchor="end", width=w - 12 * u
        )
    for n in range(shown):
        y = box.y + (n + 1) * row
        pen.scene.line([(box.x, y), (box.right, y)], theme.axis if n == 0 else theme.grid, width=1)
        pen.text(box.x, y + 18.5 * u, spec.labels[n], 13, width=names - 8 * u)
        x = box.x + names
        for k, w in enumerate(wide):
            x += w
            unknown = spec.series[k].values[n] is None
            pen.text(
                x,
                y + 18.5 * u,
                cells[k][n],
                13,
                theme.muted if unknown else theme.text,
                anchor="end",
                width=w - 8 * u,
            )
    if shown < len(spec.labels):
        pen.text(
            box.x,
            box.y + (shown + 1) * row + 17 * u,
            f"and {len(spec.labels) - shown:,} more",
            13,
            theme.muted,
        )


_DRAW: dict[str, Callable[[_Pen, ChartSpec, Box], None]] = {
    "stat": _stat, "list": _list, "line": _line, "area": _line, "bars": _bars, "histogram": _bars, "stacked": _stacked,
    "donut": _donut, "heatmap": _heatmap, "calendar": _calendar, "progress": _progress, "table": _table,
}  # fmt: skip
