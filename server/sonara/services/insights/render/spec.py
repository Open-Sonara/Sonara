"""What a chart shows (:class:`ChartSpec`); ``results.py`` makes one from an answer of the query engine.

A spec holds only what is drawn: texts, numbers, and the names of pictures. ``None`` is a value that wasn't recorded; it is
drawn as a gap and said in words, never as 0. A shape a chart can't show truthfully (parts of a whole with a negative part,
two measures on one axis, more colors than people can tell apart) is refused with the reason.
"""

from __future__ import annotations

import re
from collections import Counter
from datetime import date
from typing import Annotated, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from sonara.services.insights.render.fonts import clean
from sonara.services.insights.render.values import UNKNOWN, format_value, plural, under

__all__ = ["HOURS", "KINDS", "WEEKDAYS", "ChartSpec", "Kind", "Series", "Words", "describe"]

Kind = Literal["stat", "list", "line", "area", "bars", "stacked", "donut", "heatmap", "calendar", "histogram", "progress",
               "table"]  # fmt: skip
KINDS: tuple[Kind, ...] = ("stat", "list", "line", "area", "bars", "stacked", "donut", "heatmap", "calendar", "histogram",
                           "progress", "table")  # fmt: skip
MAX_SERIES = 8
MAX_SLICES = 7
MAX_POINTS = 5000
WEEKDAYS = tuple(
    (str(n), name) for n, name in enumerate(("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"), 1)
)
HOURS = tuple((str(n), f"{n:02d}:00") for n in range(24))
_DAY = re.compile(r"\d{4}-\d{2}-\d{2}")
_MANY = {"list": 100, "donut": 500, "stacked": 400, "heatmap": 400, "progress": 60, "table": 1000, "bars": 400,
         "histogram": 200}  # fmt: skip


# Names as they are in the library: cut short and without control characters instead of refused.
Words = Annotated[str, BeforeValidator(lambda v: clean(v, 500) if isinstance(v, str) else v)]


class _Part(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)


class Series(_Part):
    """One measure or one group. ``unit`` and ``unknown`` (a table's column can have its own): see ``values.format_value``
    and :class:`ChartSpec`."""

    label: Words = ""
    values: tuple[float | None, ...] = Field(max_length=MAX_POINTS)
    unit: str | None = Field(default=None, max_length=24)
    unknown: Words | None = None


class ChartSpec(_Part):
    """``labels``: the names along the chart (points of a line, bars, rows of a list or table, columns of a heatmap, ISO
    dates of a calendar); every series has one value for each. ``ranks``, ``details``, ``pictures`` and ``moves`` (places
    won since the period before; ``"new"``) belong to the rows of a list; without ``ranks`` it counts from 1, and a row
    whose rank is None ("Not known") has no number. ``previous``: the first series in the period before,
    ``compared``: that period's name. ``ordered``: the labels have an order of their own, like months or speeds.
    ``estimated``: every value is an estimate, or the places of those that are. ``target``: a line to compare with, or
    what is full for a progress bar. ``trend``: how a single number came about. ``whole``: what the parts are parts of,
    when it's more than their sum. ``unknown``: what is said where there's no value ("no value" for an average of
    nothing). ``percentages``: whether there's enough to say by how many percent something changed."""

    kind: Kind
    title: Words = ""
    subtitle: Words = ""
    unit: str = Field(default="", max_length=24)
    labels: tuple[Words, ...] = Field(default=(), max_length=MAX_POINTS)
    series: tuple[Series, ...] = Field(min_length=1, max_length=400)
    ranks: tuple[int | None, ...] = Field(default=(), max_length=MAX_POINTS)
    details: tuple[Words, ...] = Field(default=(), max_length=MAX_POINTS)
    pictures: tuple[str | None, ...] = Field(default=(), max_length=MAX_POINTS)
    moves: tuple[int | Literal["new"] | None, ...] = Field(default=(), max_length=MAX_POINTS)
    previous: tuple[float | None, ...] = Field(default=(), max_length=MAX_POINTS)
    compared: Words = ""
    trend: tuple[float | None, ...] = Field(default=(), max_length=MAX_POINTS)
    ordered: bool = False
    estimated: bool | tuple[int, ...] = False
    target: float | None = None
    target_label: Words = ""
    whole: float | None = None
    unknown: Words = UNKNOWN
    percentages: bool = True
    week_start: Literal[0, 6] = 0
    header: Words = ""
    notes: tuple[Words, ...] = Field(default=(), max_length=10)

    @model_validator(mode="after")
    def _fits(self) -> ChartSpec:
        count = 1 if self.kind == "stat" else len(self.labels)
        for series in self.series:
            if len(series.values) != count:
                raise ValueError(f"every series needs {plural(count, 'value')}, one for each label")
        for name in ("ranks", "details", "pictures", "moves", "previous"):
            if getattr(self, name) and len(getattr(self, name)) != count:
                raise ValueError(f"{name}: one for each label, or none")
        if count > _MANY.get(self.kind, MAX_POINTS):
            raise ValueError(f"A {self.kind} chart can show at most {_MANY[self.kind]} of them.")
        values = [v for s in self.series for v in s.values if v is not None]
        if self.kind in ("donut", "stacked") and any(v < 0 for v in values):
            raise ValueError("Parts of a whole can't be below 0.")
        if self.kind in ("line", "area", "stacked") and len(self.series) > MAX_SERIES:
            raise ValueError(
                f"At most {MAX_SERIES} groups can be told apart by color. Put the rest together."
            )
        if self.kind in ("stat", "list", "bars", "donut", "histogram", "calendar") and len(self.series) > 1:
            raise ValueError(f"A {self.kind} chart shows one measure.")
        if (
            self.kind in ("line", "area", "stacked", "heatmap")
            and len({s.unit or self.unit for s in self.series}) > 1
        ):
            raise ValueError("Measures with different units need a chart each.")
        if self.kind == "progress" and len(self.series) > 2:
            raise ValueError("A progress chart has the values and what is full.")
        if self.kind == "calendar":
            for label in self.labels:
                _iso(label)
        return self

    @property
    def nothing(self) -> str:
        """What stands in place of an empty chart."""
        return "Nothing recorded" if self.unknown == UNKNOWN else _sentence(self.unknown)

    def say(self, value: float | None, series: Series | None = None, *, heading: str = "") -> str:
        """A value in words. ``heading``: what stands above it."""
        unit, unknown = (series.unit, series.unknown) if series else (None, None)
        if value is None:
            return unknown or self.unknown
        return format_value(value, under(heading, self.unit if unit is None else unit))

    def is_estimated(self, at: int) -> bool:
        return self.estimated if isinstance(self.estimated, bool) else at in self.estimated

    @property
    def values(self) -> tuple[float | None, ...]:
        return self.series[0].values

    @property
    def empty(self) -> bool:
        """Whether there's nothing to draw at all."""
        return not any(v is not None for s in self.series for v in s.values)


def _iso(label: str) -> date:
    if not _DAY.fullmatch(label):
        raise ValueError("a calendar needs days as YYYY-MM-DD")
    return date.fromisoformat(label)


# --- in words ---------------------------------------------------------------------------------------------------------

_NAMES = {"stat": "Number", "list": "Ranked list", "line": "Line chart", "area": "Area chart", "bars": "Bar chart",
          "stacked": "Stacked bar chart", "donut": "Donut chart", "heatmap": "Heatmap", "calendar": "Calendar",
          "histogram": "Histogram", "progress": "Progress", "table": "Table"}  # fmt: skip


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def describe(spec: ChartSpec) -> str:
    """The chart in a few sentences, for people who can't see it: what it is, the highest and lowest value, what isn't
    known."""
    out = [f"{_NAMES[spec.kind]}{': ' + spec.title if spec.title else ''}."]
    if spec.subtitle:
        out.append(f"{spec.subtitle}.")
    if spec.empty:
        return " ".join([*out, f"{spec.nothing}."])
    if spec.kind == "stat":
        out.append(f"{_sentence(spec.say(spec.values[0]))}.")
    elif spec.kind in ("list", "donut", "progress"):
        rows = [f"{label}: {spec.say(v)}" for label, v in zip(spec.labels, spec.values, strict=True)]
        out.append("; ".join(rows[:10]) + (f"; and {len(rows) - 10} more." if len(rows) > 10 else "."))
    elif len({spec.unit if s.unit is None else s.unit for s in spec.series}) > 1:
        # hours and plays have no highest value together
        for s in spec.series[:MAX_SERIES]:
            best = max(
                (n for n, v in enumerate(s.values) if v is not None),
                key=lambda n: s.values[n] or 0,
                default=None,
            )
            if best is not None:
                where = f" ({spec.labels[best]})" if len(spec.labels) > 1 else ""
                out.append(f"{s.label}: {'at most ' if where else ''}{spec.say(s.values[best], s)}{where}.")
    else:
        if len(spec.series) > 1 and spec.kind != "heatmap":
            out.append(f"{', '.join(s.label for s in spec.series[:MAX_SERIES])}.")
        found = [(v, n, s) for s in spec.series for n, v in enumerate(s.values) if v is not None]
        for name, pick in (
            ("Highest", max(found, key=lambda f: f[0])),
            ("Lowest", min(found, key=lambda f: f[0])),
        ):
            value, n, series = pick
            where = ", ".join(p for p in (series.label if len(spec.series) > 1 else "", spec.labels[n]) if p)
            out.append(f"{name}: {spec.say(value, series)} ({where}).")
    if spec.kind not in ("stat", "list", "donut", "progress"):
        gaps = Counter(s.unknown or spec.unknown for s in spec.series for v in s.values if v is None)
        for unknown, missing in gaps.items():
            where = "place" if unknown != UNKNOWN else "value"
            out.append(f"{plural(missing, where)}{' with' if where == 'place' else ''} {unknown}.")
    if spec.estimated:
        out.append("Estimated." if spec.estimated is True else "Some values are estimates.")
    return " ".join(out)
