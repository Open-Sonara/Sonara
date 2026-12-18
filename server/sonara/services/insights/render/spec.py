"""What a chart shows (:class:`ChartSpec`), and how an answer of the query engine becomes one (:func:`from_result`).

A spec holds only what is drawn: texts, numbers, and the names of pictures. ``None`` is a value that wasn't recorded; it is
drawn as a gap and said in words, never as 0. A shape a chart can't show truthfully (parts of a whole with a negative part,
two measures on one axis, more colors than people can tell apart) is refused with the reason.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, model_validator

from sonara.services.insights.render.fonts import clean
from sonara.services.insights.render.values import UNKNOWN, format_value, plural

__all__ = ["HOURS", "KINDS", "WEEKDAYS", "ChartSpec", "Kind", "Series", "Words", "coverage_notes", "describe", "from_result",
           "suggest"]  # fmt: skip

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
    """One measure or one group. ``unit`` (a table's column can have its own): see ``values.format_value``."""

    label: Words = ""
    values: tuple[float | None, ...] = Field(max_length=MAX_POINTS)
    unit: str | None = Field(default=None, max_length=24)


class ChartSpec(_Part):
    """``labels``: the names along the chart (points of a line, bars, rows of a list or table, columns of a heatmap, ISO
    dates of a calendar); every series has one value for each. ``details``, ``pictures`` and ``moves`` (places won since
    the period before; ``"new"``) belong to the rows of a list. ``previous``: the first series in the period before,
    ``compared``: that period's name. ``ordered``: the labels have an order of their own, like months or speeds.
    ``estimated``: every value is an estimate, or the places of those that are. ``target``: a line to compare with, or
    what is full for a progress bar. ``trend``: how a single number came about. ``whole``: what the parts are parts of,
    when it's more than their sum."""

    kind: Kind
    title: Words = ""
    subtitle: Words = ""
    unit: str = Field(default="", max_length=24)
    labels: tuple[Words, ...] = Field(default=(), max_length=MAX_POINTS)
    series: tuple[Series, ...] = Field(min_length=1, max_length=400)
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
    week_start: Literal[0, 6] = 0
    header: Words = ""
    notes: tuple[Words, ...] = Field(default=(), max_length=10)

    @model_validator(mode="after")
    def _fits(self) -> ChartSpec:
        count = 1 if self.kind == "stat" else len(self.labels)
        for series in self.series:
            if len(series.values) != count:
                raise ValueError(f"every series needs {plural(count, 'value')}, one for each label")
        for name in ("details", "pictures", "moves", "previous"):
            if getattr(self, name) and len(getattr(self, name)) != count:
                raise ValueError(f"{name}: one for each label, or none")
        if count > _MANY.get(self.kind, MAX_POINTS):
            raise ValueError(f"a {self.kind} chart can show at most {_MANY[self.kind]} of them")
        values = [v for s in self.series for v in s.values if v is not None]
        if self.kind in ("donut", "stacked") and any(v < 0 for v in values):
            raise ValueError("parts of a whole can't be below 0")
        if self.kind in ("line", "area", "stacked") and len(self.series) > MAX_SERIES:
            raise ValueError(f"at most {MAX_SERIES} groups can be told apart by color; put the rest together")
        if self.kind in ("stat", "list", "bars", "donut", "histogram", "calendar") and len(self.series) > 1:
            raise ValueError(f"a {self.kind} chart shows one measure")
        if (
            self.kind in ("line", "area", "stacked", "heatmap")
            and len({s.unit or self.unit for s in self.series}) > 1
        ):
            raise ValueError("measures with different units need a chart each")
        if self.kind == "progress" and len(self.series) > 2:
            raise ValueError("a progress chart has the values and what is full")
        if self.kind == "calendar":
            for label in self.labels:
                _iso(label)
        return self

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


def describe(spec: ChartSpec) -> str:
    """The chart in a few sentences, for people who can't see it: what it is, the highest and lowest value, what isn't
    known."""
    out = [f"{_NAMES[spec.kind]}{': ' + spec.title if spec.title else ''}."]
    if spec.subtitle:
        out.append(f"{spec.subtitle}.")
    if spec.empty:
        return " ".join([*out, "Nothing recorded."])
    if spec.kind == "stat":
        out.append(f"{format_value(spec.values[0], spec.unit).capitalize()}.")
    elif spec.kind in ("list", "donut", "progress"):
        rows = [
            f"{label}: {format_value(v, spec.unit)}"
            for label, v in zip(spec.labels, spec.values, strict=True)
        ]
        out.append("; ".join(rows[:10]) + (f"; and {len(rows) - 10} more." if len(rows) > 10 else "."))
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
            out.append(f"{name}: {format_value(value, series.unit or spec.unit)} ({where}).")
    missing = sum(v is None for s in spec.series for v in s.values)
    if missing:
        out.append(f"{plural(missing, 'value')} {UNKNOWN}.")
    if spec.estimated:
        out.append("Estimated." if spec.estimated is True else "Some values are estimates.")
    return " ".join(out)


# --- from the query engine ------------------------------------------------------------------------------------------

_TIMES = ("hour", "day", "date", "week", "month", "quarter", "year", "decade", "time", "weekday")


def _ordered(column: Mapping[str, Any] | None, key: str) -> bool:
    kind = str((column or {}).get("kind", "")).lower()
    return kind in ("time", "date", "ordinal", "bucket", *_TIMES) or key in _TIMES or key.endswith("_bucket")


def suggest(result: Mapping[str, Any]) -> Kind:
    """The chart that fits an answer's shape when nobody chose one."""
    dims, metrics = _shape(result)
    if not dims:
        return "stat"
    columns = {str(c.get("key")): c for c in result.get("columns") or []}
    if len(metrics) > 1:
        return "table"
    if len(dims) == 1:
        if not _ordered(columns.get(dims[0]), dims[0]):
            return "list"
        return "line" if len(result.get("rows") or []) > 24 else "bars"
    if len(dims) == 2:
        return "heatmap" if all(_ordered(columns.get(d), d) for d in dims) else "stacked"
    return "table"


def _shape(result: Mapping[str, Any]) -> tuple[list[str], list[str]]:
    query = result.get("query") or {}
    rows = result.get("rows") or []
    dims = [str(d) for d in query.get("dimensions") or (rows[0].get("keys") or {} if rows else {})]
    metrics = [
        str(m)
        for m in query.get("metrics") or (rows[0].get("values") or {} if rows else result.get("totals") or {})
    ]
    return dims, metrics


def _label(key: Any) -> str:
    if isinstance(key, Mapping):
        return str(key.get("label") or key.get("id") or "Unknown")
    return str(key) if key not in (None, "") else "Unknown"


def _ident(key: Any) -> str:
    return str(key.get("id", key.get("label"))) if isinstance(key, Mapping) else str(key)


def _value(cell: Any, what: str = "value") -> float | None:
    found = cell.get(what) if isinstance(cell, Mapping) else (cell if what == "value" else None)
    return float(found) if isinstance(found, int | float) else None


def coverage_notes(result: Mapping[str, Any]) -> tuple[str, ...]:
    """What an answer rests on, as short sentences for below a chart: estimates, coverage, warnings."""
    out: list[str] = []
    if result.get("basis") == "estimated":
        out.append("Estimated.")
    if result.get("basis") == "incomplete":
        out.append("Some plays in this period weren't recorded in full.")
    for item in [*(result.get("coverage") or []), *(result.get("warnings") or [])]:
        text = item if isinstance(item, str) else None
        if isinstance(item, Mapping):
            text = item.get("text") or item.get("message")
            known, whole = item.get("known"), item.get("total")
            if (
                not text
                and isinstance(known, int | float)
                and isinstance(whole, int | float)
                and known < whole
            ):
                what = item.get("label") or item.get("key") or "This"
                text = f"{what}: known for {format_value(known)} of {format_value(whole)} {item.get('of') or 'plays'}."
        if text and str(text) not in out:
            out.append(str(text)[:300])
    return tuple(out[:4])


def from_result(result: Mapping[str, Any], *, kind: Kind | None = None, title: str = "", subtitle: str = "",
                metric: str | None = None, unit: str | None = None,
                along: Sequence[tuple[str, str]] | None = None, by: Sequence[tuple[str, str]] | None = None,
                absent: float | None = None, compared: str = "", week_start: Literal[0, 6] = 0,
                target: float | None = None) -> ChartSpec:  # fmt: skip
    """A chart of a query engine's ``Result`` (decisions §8): the first dimension goes along the chart, a second one
    becomes the groups. ValueError when the kind can't show it, with the reason in words.

    ``metric``: which measure (default: the first; a table shows them all). ``along`` and ``by``: every place that must
    be there, in order, as ``(id, label)``, e.g. :data:`HOURS` and :data:`WEEKDAYS`; ``absent`` is what a combination
    without a row means (0 for counts; ``None``: not known)."""
    chosen = kind or suggest(result)
    dims, metrics = _shape(result)
    columns = {str(c.get("key")): c for c in result.get("columns") or [] if isinstance(c, Mapping)}
    if metric is not None and metric not in metrics:
        raise ValueError(f"there's no measure {metric[:60]!r} in this answer")
    main = metric or (metrics[0] if metrics else "")
    units = {m: str(columns.get(m, {}).get("unit") or "") for m in metrics}
    base: dict[str, Any] = {
        "kind": chosen, "title": title, "subtitle": subtitle, "unit": units.get(main, "") if unit is None else unit,
        "estimated": result.get("basis") == "estimated", "notes": coverage_notes(result), "compared": compared,
        "week_start": week_start, "target": target,
    }  # fmt: skip
    rows = list(result.get("rows") or [])

    if chosen == "stat":
        cell = (result.get("totals") or {}).get(main)
        if cell is None and len(rows) == 1:
            cell = (rows[0].get("values") or {}).get(main)
        before = _value(cell, "previous")
        trend = (
            tuple(_value(r["values"].get(main)) for r in rows)
            if len(rows) > 2 and _ordered(columns.get(dims[0]), dims[0])
            else ()
        )
        return ChartSpec(**base, series=(Series(values=(_value(cell),)),), trend=trend[:MAX_POINTS],
                         previous=(before,) if before is not None else ())  # fmt: skip
    if not dims:
        raise ValueError("one number without groups fits only a stat")
    if chosen in ("heatmap", "stacked") and len(dims) < 2:
        raise ValueError(f"a {chosen} chart needs two dimensions")

    if len(dims) == 2 and chosen in ("heatmap", "stacked", "line", "area"):
        return _grouped(base, rows, dims, main, along, by, absent)
    if len(dims) > 1 and chosen != "table":
        raise ValueError(f"a {chosen} chart shows one dimension")

    if along is not None and chosen != "table":
        found = {_ident(r["keys"].get(dims[0])): r for r in rows}
        names = [label for _, label in along]
        picked: list[Mapping[str, Any] | None] = [found.get(i) for i, _ in along]
    else:
        picked = list(rows)
        names = [" · ".join(_label(r["keys"].get(d)) for d in dims) for r in rows]
        if chosen == "calendar":
            names = [_ident(r["keys"].get(dims[0]))[:10] for r in rows]
    cells = [(r.get("values") or {}).get(main) if r is not None else absent for r in picked]
    if chosen == "table":
        shown = [main] if metric else metrics
        series = tuple(Series(label=str(columns.get(m, {}).get("label") or m), unit=units[m] if unit is None else unit,
                              values=tuple(_value((r.get("values") or {}).get(m)) if r else None for r in picked))
                       for m in shown)  # fmt: skip
        head = " · ".join(str(columns.get(d, {}).get("label") or d) for d in dims)
        return ChartSpec(**base, labels=tuple(names), series=series, header=head)
    extra: dict[str, Any] = {}
    if chosen == "list":
        pictures = tuple(_image(r["keys"].get(dims[0])) if r else None for r in picked)
        moves = tuple(_move(r) for r in picked)
        extra = {
            "pictures": pictures if any(pictures) else (),
            "moves": moves if any(m is not None for m in moves) else (),
        }
    before_all = tuple(_value(c, "previous") for c in cells)
    if chosen in ("line", "area", "bars") and any(b is not None for b in before_all):
        extra["previous"] = before_all
    return ChartSpec(**base, **extra, labels=tuple(names), ordered=_ordered(columns.get(dims[0]), dims[0]),
                     series=(Series(label=str(columns.get(main, {}).get("label") or main),
                                    values=tuple(_value(c) for c in cells)),))  # fmt: skip


def _image(key: Any) -> str | None:
    found = key.get("image") if isinstance(key, Mapping) else None
    return str(found) if found else None


def _move(row: Mapping[str, Any] | None) -> int | Literal["new"] | None:
    change = row.get("rank_change") if row else None
    if isinstance(change, int) and not isinstance(change, bool):
        return change
    return "new" if change == "new" else None


def _grouped(base: dict[str, Any], rows: Sequence[Mapping[str, Any]], dims: Sequence[str], main: str,
             along: Sequence[tuple[str, str]] | None, by: Sequence[tuple[str, str]] | None,
             absent: float | None) -> ChartSpec:  # fmt: skip
    """Two dimensions: places along the chart, and groups. More groups than colors become "Other", when they add up."""
    places = list(along) if along else _distinct(rows, dims[0])
    groups = list(by) if by else _distinct(rows, dims[1])
    cells = {(_ident(r["keys"].get(dims[0])), _ident(r["keys"].get(dims[1]))): _value((r.get("values") or {}).get(main))
             for r in rows}  # fmt: skip
    values = {g: [cells.get((p, g), absent) for p, _ in places] for g, _ in groups}
    if base["kind"] != "heatmap" and len(groups) > MAX_SERIES:
        if base["kind"] != "stacked":
            raise ValueError(f"at most {MAX_SERIES} groups can be told apart by color")
        order = sorted(groups, key=lambda g: -sum(v or 0 for v in values[g[0]]))
        keep = {g for g, _ in order[: MAX_SERIES - 1]}
        rest = [values[g] for g, _ in groups if g not in keep]
        together = [
            None if all(v is None for v in column) else sum(v or 0 for v in column)
            for column in zip(*rest, strict=True)
        ]
        groups = [*(g for g in groups if g[0] in keep), ("\0other", "Other")]
        values["\0other"] = together
    return ChartSpec(**base, ordered=True, labels=tuple(label for _, label in places),
                     series=tuple(Series(label=label, values=tuple(values[g])) for g, label in groups))  # fmt: skip


def _distinct(rows: Sequence[Mapping[str, Any]], dim: str) -> list[tuple[str, str]]:
    return list({_ident(r["keys"].get(dim)): _label(r["keys"].get(dim)) for r in rows}.items())
