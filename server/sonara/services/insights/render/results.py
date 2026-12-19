"""From an answer of the query engine (``query/result.py``) to a chart (:func:`from_result`). Which dimension goes where is
decided by what the columns say they are, as on the website (``web/src/lib/insights/chart/from-result.ts``); an answer a
kind of chart can't show truthfully is refused (ValueError) with a reason a person can act on.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from typing import Any, Literal, cast

from pydantic import ValidationError

from sonara.services.insights.render.spec import (
    HOURS,
    KINDS,
    MAX_POINTS,
    MAX_SERIES,
    WEEKDAYS,
    ChartSpec,
    Kind,
    Series,
)
from sonara.services.insights.render.values import UNKNOWN, WAITS, caption, format_value

__all__ = ["NO_VALUE", "Shape", "coverage_notes", "from_result", "kind_for", "suggest"]

NO_VALUE = "no value"  # an average of nothing isn't a gap in the recording
OTHER, NOT_KNOWN = "Other", "Not known"
Row = Mapping[str, Any]
Place = tuple[str, str]  # an id and what it's called

# What "count" counts, when the measure's key says it.
_COUNTED = frozenset({"plays", "starts", "skips", "tracks", "recordings", "artists", "albums", "genres", "playlists", "sessions",
                      "files", "versions", "streams", "requests", "downloads", "runs", "errors", "events", "people",
                      "devices"})  # fmt: skip
_MONTHS = tuple((str(n), calendar.month_abbr[n]) for n in range(1, 13))
_CYCLES: dict[str, tuple[Place, ...]] = {"hour": HOURS, "weekday": WEEKDAYS, "month_of_year": _MONTHS}
_LONG = ("week", "month", "quarter", "year")  # what can be only partly inside a period
# Dashboards have more kinds of charts than are drawn here; these come closest without saying anything else.
_KINDS: dict[str, Kind] = {"bar": "bars", "column": "bars", "treemap": "donut", "scatter": "table", "radar": "table",
                           "sankey": "table", "timeline": "table"}  # fmt: skip
_NO_GOAL = "Progress needs a whole or a goal: a percentage, or a second measure of the same kind."
_CALLED: dict[str, str] = {"area": "An area chart", "line": "A line", "donut": "A donut", "heatmap": "A heatmap",
                           "histogram": "A histogram", "calendar": "A calendar", "list": "A list",
                           "stacked": "A stacked chart", "bars": "A bar chart", "progress": "Progress"}  # fmt: skip
_NUMBER = re.compile(r"-?\d+(\.\d+)?")


def kind_for(widget: str) -> Kind:
    """What is drawn for a type of widget (``registry.WIDGET_TYPES``). ValueError for one without numbers."""
    if widget in KINDS:
        return widget
    if widget not in _KINDS:
        raise ValueError(f"A {widget[:40]} widget isn't a chart.")
    return _KINDS[widget]


def _called(kind: str) -> str:
    """A kind of chart at the start of a sentence for the person who chose it."""
    return _CALLED.get(kind, f"A {kind}")


@dataclass(frozen=True, slots=True)
class Column:
    """``axis``: ``time``, ``ordinal`` (hours, weekdays, ranges) or ``name``. ``adds``: a measure's rows add up; a
    dimension's rows are parts of one whole (a song with two artists counts for both, so artists aren't)."""

    key: str
    label: str
    unit: str = ""
    axis: Literal["time", "ordinal", "name"] = "name"
    grain: str = ""
    adds: bool = True
    estimated: bool = False

    @property
    def unknown(self) -> str:
        return UNKNOWN if self.adds else NO_VALUE


class Shape:
    """An answer's dimensions and measures, and its rows."""

    def __init__(self, result: Mapping[str, Any]) -> None:
        self.result = result
        columns = [c for c in result.get("columns") or [] if isinstance(c, Mapping)]
        self.dimensions = [_dimension(c) for c in columns if c.get("kind") == "dimension"]
        self.metrics = [_metric(c, result) for c in columns if c.get("kind") != "dimension"]
        self.rows: list[Row] = list(result.get("rows") or [])
        self.other: list[Row] = list(result.get("other") or [])

    def metric(self, key: str | None) -> Column:
        if key is None and self.metrics:
            return self.metrics[0]
        found = next((m for m in self.metrics if m.key == key), None)
        if found is None:
            raise ValueError(
                "Choose something to measure."
                if key is None
                else f"There's no measure {key[:60]!r} in this answer."
            )
        return found

    def estimated(self, metric: Column) -> bool:
        """Whether the numbers of this measure are estimates. The whole answer says so as soon as one measure is; the
        others stay what they are."""
        if metric.estimated or any(d.estimated for d in self.dimensions):
            return True
        return self.result.get("basis") == "estimated" and not any(m.estimated for m in self.metrics)

    def heading(self, metric: Column) -> str:
        """What stands above a measure's numbers, where those beside it aren't all estimates."""
        return f"{metric.label} (estimated)" if self.estimated(metric) else metric.label

    def total(self, metric: Column, what: str = "value") -> float | None:
        return _value((self.result.get("totals") or {}).get(metric.key), what)

    @staticmethod
    def value(metric: Column, row: Row) -> float | None:
        return _value(row["values"].get(metric.key))

    def names(self, row: Row, *, long: bool = True) -> str:
        """What a row is called, with all its dimensions."""
        return " \u00b7 ".join(self.name(d, row, long=long) for d in self.dimensions)

    def name(self, dimension: Column, row: Row, *, long: bool = True) -> str:
        key = row["keys"].get(dimension.key)
        if not long:
            return _short(dimension, key, self._years(dimension))
        detail = key.get("detail") if isinstance(key, Mapping) else None
        return _label(key) + (f" \u00b7 {detail}" if detail else "")

    def _years(self, dimension: Column) -> bool:
        """Whether the days are from more than one year, so that each has to say which."""
        ids = (
            {_ident(r["keys"].get(dimension.key))[:4] for r in (self.rows[0], self.rows[-1])}
            if self.rows
            else set()
        )
        return len(ids) > 1


def _dimension(column: Mapping[str, Any]) -> Column:
    kind = column.get("type")
    return Column(
        str(column.get("key")), str(column.get("label") or column.get("key")),
        axis="time" if kind == "time" else "ordinal" if kind in ("cyclic", "bucket") else "name",
        grain=str(column.get("grain") or ""), adds=column.get("additive") is not False,
        estimated=column.get("basis") == "estimated",
    )  # fmt: skip


def _metric(column: Mapping[str, Any], result: Mapping[str, Any]) -> Column:
    key, unit = str(column.get("key")), str(column.get("unit") or "")
    if unit == "count" and key in _COUNTED:
        unit = key
    if unit == "ms" and key in WAITS:
        unit = "latency_ms"
    if unit == "money":
        unit = str(column.get("currency") or result.get("currency") or unit)
    return Column(key, str(column.get("label") or key), unit, adds=column.get("additive") is not False,
                  estimated=column.get("basis") == "estimated")  # fmt: skip


# --- keys and values --------------------------------------------------------------------------------------------------


def _label(key: Any) -> str:
    if isinstance(key, Mapping):
        return str(key.get("label") or key.get("id") or NOT_KNOWN)
    return str(key) if key not in (None, "") else NOT_KNOWN


def _ident(key: Any) -> str:
    """What isn't known has no id, and neither has "Other": their names tell them apart."""
    found = key.get("id") if isinstance(key, Mapping) else key
    return str(found) if found not in (None, "") else f"\0{_label(key)}"


def _short(dimension: Column, key: Any, years: bool) -> str:
    """For an axis: ``5 Sep``, ``Sep``, ``Mon``."""
    ident = _ident(key)
    cycle = _CYCLES.get(dimension.key)
    if cycle and ident.isdigit():
        return dict(cycle).get(str(int(ident)), _label(key))
    if dimension.axis != "time" or ident.startswith("\0"):
        return _label(key)
    try:
        if dimension.grain in ("day", "week"):
            day = date.fromisoformat(ident[:10])
            return f"{day.day} {calendar.month_abbr[day.month]}{f' {day.year}' if years else ''}"
        if dimension.grain == "month":
            return f"{calendar.month_abbr[int(ident[5:7])]}{f' {ident[:4]}' if years else ''}"
        if dimension.grain == "quarter":
            return f"{ident[5:]}{f' {ident[:4]}' if years else ''}"
    except (ValueError, IndexError):
        return _label(key)
    return _label(key)


def _value(cell: Any, what: str = "value") -> float | None:
    found = cell.get(what) if isinstance(cell, Mapping) else None
    if isinstance(found, str):
        try:
            moment = datetime.fromisoformat(found)
        except ValueError:
            return None
        return (moment if moment.tzinfo else moment.replace(tzinfo=UTC)).timestamp() * 1000
    return float(found) if isinstance(found, int | float) and not isinstance(found, bool) else None


# --- what a chart says beside its numbers -------------------------------------------------------------------------------


def coverage_notes(result: Mapping[str, Any]) -> tuple[str, ...]:
    """How complete and how sure an answer is, as short sentences for below a chart."""
    shape = Shape(result)
    out: list[str] = []
    labels = {c.key: c.label for c in (*shape.dimensions, *shape.metrics)}
    for item in result.get("coverage") or []:
        known, whole = item.get("known"), item.get("total")
        if not isinstance(known, int | float) or not isinstance(whole, int | float) or known >= whole:
            continue
        label = labels.get(str(item.get("key")))
        since = ""
        if item.get("since"):
            day = date.fromisoformat(str(item["since"])[:10])
            since = f", recorded since {day.day} {calendar.month_name[day.month]} {day.year}"
        out.append(f"{f'{label}: known' if label else 'Known'} for {format_value(known)} of {format_value(whole)} "
                   f"{item.get('of') or 'plays'}{since}.")  # fmt: skip
    if result.get("basis") == "incomplete" and not out:
        out.append("Incomplete: not everything was recorded.")
    time = next((d for d in shape.dimensions if d.axis == "time"), None)
    if time is not None and time.grain in _LONG:
        out += _partly(time.grain, shape, time)
    out += [
        str(w["message"]) for w in result.get("warnings") or [] if isinstance(w, Mapping) and w.get("message")
    ]
    return tuple(dict.fromkeys(out))[:6]


def _partly(grain: str, shape: Shape, time: Column) -> list[str]:
    """A month of which only a few days are counted looks like a bad month unless somebody says so."""
    period = shape.result.get("period") or {}
    ids = sorted(i for r in shape.rows if not (i := _ident(r["keys"].get(time.key))).startswith("\0"))
    if not ids:
        return []
    try:
        starts, ends = _span(grain, ids[0])[0], _span(grain, ids[-1])[1]
        early = starts < date.fromisoformat(period["from"])
        late = ends > date.fromisoformat(period["to"])
    except (KeyError, TypeError, ValueError):  # a period without days
        early, late = False, bool(period.get("running"))
    running = late and bool(period.get("running"))
    if early and late and not running:
        which = f"The {grain} is" if ids[0] == ids[-1] else f"The first and the last {grain} are"
        return [f"{which} only partly in this period."]
    out = [f"The first {grain} is only partly in this period."] if early else []
    if late:
        out.append(
            f"The last {grain} isn't over yet."
            if running
            else f"The last {grain} is only partly in this period."
        )
    return out


def _span(grain: str, ident: str) -> tuple[date, date]:
    """The first and the last day of a week, month, quarter or year, from its id."""
    if grain == "week":
        first = date.fromisoformat(ident)
        return first, first + timedelta(days=6)
    year = int(ident[:4])
    if grain == "year":
        return date(year, 1, 1), date(year, 12, 31)
    last = int(ident[6:]) * 3 if grain == "quarter" else int(ident[5:])
    start = last - 2 if grain == "quarter" else last
    return date(year, start, 1), date(year, last, calendar.monthrange(year, last)[1])


def suggest(result: Mapping[str, Any]) -> Kind:
    """The chart that fits an answer's shape when nobody chose one."""
    shape = Shape(result)
    if not shape.dimensions:
        return "stat" if len(shape.metrics) < 2 else "table"
    if len(shape.metrics) > 1 or len(shape.dimensions) > 2:
        return "table"
    metric, first = shape.metric(None), shape.dimensions[0]
    if len(shape.dimensions) == 1:
        if first.axis == "name":
            return "list"
        return "line" if first.axis == "time" and len(shape.rows) > 24 else "bars"
    if all(d.axis != "name" for d in shape.dimensions):
        return "heatmap"
    if (
        any(d.axis != "name" for d in shape.dimensions)
        and metric.adds
        and all(d.adds for d in shape.dimensions)
    ):
        return "stacked"
    return "table"


# --- charts ------------------------------------------------------------------------------------------------------------


def from_result(result: Mapping[str, Any], *, kind: str | None = None, title: str = "", subtitle: str = "",
                metric: str | None = None, compared: str = "", week_start: Literal[0, 6] = 0,
                target: float | None = None, notes: bool = True) -> ChartSpec:  # fmt: skip
    """A chart of an answer. ValueError when this kind can't show it, with the reason as a sentence for the person.

    ``kind``: one of :data:`~.spec.KINDS` or a type of widget (:func:`kind_for`); without it, what fits. ``metric``: which
    measure (default: the first; a table shows them all). ``compared``: what the earlier period is called (default: as the
    answer calls it). ``notes`` false: how complete the answer is stands elsewhere on the page."""
    try:
        return _drawable(result, kind, title, subtitle, metric, compared, week_start, target, notes)
    except (
        ValidationError
    ) as error:  # the chart's own limits (ChartSpec): their sentence, not pydantic's report
        raise ValueError(str(error.errors()[0]["msg"]).removeprefix("Value error, ")) from None


def _drawable(result: Mapping[str, Any], kind: str | None, title: str, subtitle: str, metric: str | None, compared: str,
              week_start: Literal[0, 6], target: float | None, notes: bool) -> ChartSpec:  # fmt: skip
    shape = Shape(result)
    chosen = kind_for(kind) if kind else suggest(result)
    main = shape.metric(metric)
    comparison = result.get("comparison") or {}
    base: dict[str, Any] = {
        "kind": chosen, "title": title, "subtitle": subtitle, "unit": main.unit, "unknown": main.unknown,
        "estimated": shape.estimated(main),
        "notes": coverage_notes(result) if notes else (), "week_start": week_start, "target": target,
        "compared": compared or str((comparison.get("period") or {}).get("label") or ""),
        "percentages": comparison.get("enough_data") is not False,
    }  # fmt: skip
    if chosen == "stat":
        return _stat(shape, main, base)
    if kind in ("bar", "treemap") and len(shape.dimensions) == 2:
        parts = kind == "bar" and main.adds and all(d.adds for d in shape.dimensions)
        chosen = base["kind"] = "stacked" if parts else "table"
    if chosen == "progress" and not shape.dimensions:
        return _one_progress(shape, main, base)
    if chosen == "table":
        return _table(shape, [main] if metric else shape.metrics, base)
    if not shape.dimensions:
        raise ValueError("One number without groups fits only a number or a table.")
    if len(shape.dimensions) > 2:
        raise ValueError("A chart shows two groupings at most. Choose a table.")
    if chosen in ("heatmap", "stacked") and len(shape.dimensions) < 2:
        raise ValueError(f"{_called(chosen)} needs two groupings.")
    if len(shape.dimensions) == 2:
        if chosen not in ("heatmap", "stacked", "line", "area"):
            raise ValueError(f"{_called(chosen)} shows one grouping.")
        return _grid(shape, main, chosen, base)
    if chosen == "line" and metric is None and len(shape.metrics) > 1:
        return _lines(shape, base)
    return _simple(shape, main, chosen, base)


def _parts(main: Column, dimensions: Iterable[Column], what: str) -> None:
    if not main.adds:
        raise ValueError(f"{what} shows the parts of a whole, and {main.label.lower()} can't be added up.")
    for dimension in dimensions:
        if not dimension.adds:
            raise ValueError(
                f"{what} shows the parts of a whole, and one play can count for more than one {dimension.label.lower()}."
            )


def _stat(shape: Shape, main: Column, base: dict[str, Any]) -> ChartSpec:
    before = shape.total(main, "previous")
    along = shape.dimensions[0] if len(shape.dimensions) == 1 else None
    if shape.dimensions and (along is None or along.axis == "name"):
        raise ValueError("A number shows one value. Remove the groupings or choose a table.")
    trend = [_value(r["values"].get(main.key)) for r in shape.rows] if along and along.axis == "time" else []
    return ChartSpec(**base, series=(Series(values=(shape.total(main),)),), previous=(before,) if before is not None else (),
                     trend=tuple(trend[:MAX_POINTS]) if len(trend) > 2 else ())  # fmt: skip


def _table(shape: Shape, metrics: Sequence[Column], base: dict[str, Any]) -> ChartSpec:
    rows = (
        [*shape.rows, *shape.other]
        if shape.dimensions
        else [{"keys": {}, "values": shape.result.get("totals") or {}}]
    )
    names = [shape.names(r) if shape.dimensions else "All" for r in rows]
    base["estimated"] = all(shape.estimated(m) for m in metrics)
    series = tuple(Series(label=m.label if base["estimated"] else shape.heading(m), unit=m.unit, unknown=m.unknown,
                          values=tuple(_value(r["values"].get(m.key)) for r in rows)) for m in metrics)  # fmt: skip
    return ChartSpec(**base, labels=tuple(names), series=series,
                     header=" \u00b7 ".join(d.label for d in shape.dimensions))  # fmt: skip


def _simple(shape: Shape, main: Column, chosen: Kind, base: dict[str, Any]) -> ChartSpec:
    along = shape.dimensions[0]
    if chosen in ("line", "area") and along.axis == "name":
        raise ValueError(
            f"{_called(chosen)} needs something that runs in order, such as days or months. Choose bars."
        )
    if chosen == "histogram" and along.axis != "ordinal":
        raise ValueError("A histogram needs ranges of a number.")
    if chosen == "calendar" and along.grain != "day":
        raise ValueError("A calendar needs one value for each day.")
    rows = list(shape.rows)
    extra: dict[str, Any] = {}
    if chosen == "donut":
        _parts(main, [along], _called(chosen))
        if along.axis == "time":
            raise ValueError("A donut shows parts, not a course over time. Choose a line or bars.")
        rows += shape.other or _rest(shape, main)
    elif chosen == "bars" and along.axis == "name":
        rows += shape.other
    elif chosen == "progress":
        extra = _goal(shape, main, along, base)
    places = [(_ident(r["keys"].get(along.key)), shape.name(along, r, long=chosen == "list")) for r in rows]
    cells: dict[str, Any] = {i: r["values"].get(main.key) for (i, _), r in zip(places, rows, strict=True)}
    if chosen == "calendar":
        places = [(i, i[:10]) for i, _ in places if not i.startswith("\0")]
    elif along.key in _CYCLES and places:
        places = _cycle(along, places, base["week_start"])
        cells = {i: cells.get(i, {"value": 0 if main.adds else None}) for i, _ in places}
    values = tuple(_value(cells[i]) for i, _ in places)
    series = [Series(label=main.label, values=values)]
    if chosen == "list":
        keys = [r["keys"].get(along.key) or {} for r in rows]
        details, pictures = [str(k.get("detail") or "") for k in keys], [k.get("image") or None for k in keys]
        moves = [_move(r, main, shape) for r in rows]
        places = [(i, _label(k)) for (i, _), k in zip(places, keys, strict=True)]
        extra = {"ranks": [r.get("rank") for r in rows] if any("rank" in r for r in rows) else (),
                 "details": details if any(details) else (), "pictures": pictures if any(pictures) else (),
                 "moves": moves if any(m is not None for m in moves) else ()}  # fmt: skip
    if chosen == "progress" and "goal" in extra:
        series.append(extra.pop("goal"))
    before = tuple(_value(cells[i], "previous") for i, _ in places)
    if chosen in ("line", "area", "bars") and any(b is not None for b in before):
        extra["previous"] = before
    return ChartSpec(
        **{**base, **extra},
        labels=tuple(name for _, name in places),
        ordered=along.axis != "name",
        series=tuple(series),
    )


def _lines(shape: Shape, base: dict[str, Any]) -> ChartSpec:
    """Several measures over time, a line each."""
    units = {m.unit for m in shape.metrics}
    if not all(caption(u) for u in units) and len(units) > 1:
        names = " and ".join(m.label.lower() for m in shape.metrics)
        raise ValueError(
            f"{names[:1].upper()}{names[1:]} have different units and need a chart each. Choose one, or a table."
        )
    base["estimated"] = all(shape.estimated(m) for m in shape.metrics)
    each = [
        _simple(shape, m, "line", {**base, "unit": "" if len(units) > 1 else m.unit}) for m in shape.metrics
    ]
    series = tuple(
        Series(label=m.label if base["estimated"] else shape.heading(m), values=spec.values)
        for m, spec in zip(shape.metrics, each, strict=True)
    )
    return each[0].model_copy(update={"series": series, "previous": ()})


def _one_progress(shape: Shape, main: Column, base: dict[str, Any]) -> ChartSpec:
    """One number and what is full, without groups."""
    goal = next((m for m in shape.metrics if m is not main and m.unit == main.unit), None)
    if base["target"] is None:
        full = {"share": 1.0, "percent": 100.0, "score": 100.0}.get(main.unit)
        base["target"] = full if full is not None or goal is None else shape.total(goal)
    if base["target"] is None:
        raise ValueError(_NO_GOAL)
    return ChartSpec(**base, labels=(main.label,), series=(Series(values=(shape.total(main),)),))


def _cycle(along: Column, places: Sequence[Place], week_start: int) -> list[Place]:
    """All hours or weekdays in their order, also those without a single play; what isn't known comes last."""
    every = list(_CYCLES[along.key])
    if along.key == "weekday" and week_start == 6:
        every = [every[-1], *every[:-1]]
    wide = any(i.isdigit() and len(i) == 2 and i[0] == "0" for i, _ in places)  # "07"
    return [
        *((i.zfill(2) if wide else i, name) for i, name in every),
        *(p for p in places if p[0].startswith("\0")),
    ]


def _rest(shape: Shape, main: Column) -> list[Row]:
    """What the rows left out, when the answer counted them all but didn't put them together: without it a donut would say
    that the best ten are everything."""
    whole, total = shape.total(main), shape.result.get("total_rows")
    missing = (whole or 0) - sum(_value(r["values"].get(main.key)) or 0 for r in shape.rows)
    if not isinstance(total, int) or total <= len(shape.rows) or missing <= 0:
        return []
    return [
        {
            "keys": {shape.dimensions[0].key: {"id": None, "label": OTHER}},
            "values": {main.key: {"value": missing}},
        }
    ]


def _goal(shape: Shape, main: Column, along: Column, base: dict[str, Any]) -> dict[str, Any]:
    """What is full: 100 %, a second measure, or all of it together."""
    goal = next((m for m in shape.metrics if m is not main and m.unit == main.unit), None)
    if base["target"] is not None:
        return {}
    if main.unit in ("percent", "score", "share"):
        return {"target": 1.0 if main.unit == "share" else 100.0}
    if goal is not None:
        return {
            "goal": Series(
                label=goal.label, values=tuple(_value(r["values"].get(goal.key)) for r in shape.rows)
            )
        }
    whole = shape.total(main) if main.adds and along.adds else None
    if whole is None:
        raise ValueError(_NO_GOAL)
    return {"target": whole}


def _move(row: Row, main: Column, shape: Shape) -> int | Literal["new"] | None:
    """Places won. Without an earlier place it's new only when nothing was counted then."""
    change = row.get("rank_change")
    if isinstance(change, int) and not isinstance(change, bool):
        return change
    then = _value(row["values"].get(main.key), "previous")
    return "new" if shape.result.get("comparison") and row.get("rank") is not None and then == 0 else None


def _grid(shape: Shape, main: Column, chosen: Kind, base: dict[str, Any]) -> ChartSpec:
    """Two groupings: one runs along the chart, the other is its lines, parts or rows."""
    first, second = shape.dimensions
    if chosen == "heatmap":
        along = second if _reach(second) > _reach(first) else first
    else:
        steps = next((d for d in shape.dimensions if d.axis == "time"), None) or next(
            (d for d in shape.dimensions if d.axis == "ordinal"), None
        )
        if steps is None and chosen != "stacked":
            raise ValueError(
                f"{_called(chosen)} needs something that runs in order, such as days or months. Choose a table."
            )
        along = steps or first
    by = second if along is first else first
    if chosen in ("stacked", "area"):
        _parts(main, shape.dimensions, _called(chosen))
    rows = [*shape.rows, *shape.other]
    places, groups = (
        _places(shape, rows, along, base["week_start"]),
        _places(shape, rows, by, base["week_start"]),
    )
    cells = {
        (_ident(r["keys"].get(along.key)), _ident(r["keys"].get(by.key))): _value(r["values"].get(main.key))
        for r in rows
    }
    recorded = {p for (p, _), v in cells.items() if v is not None}
    if along.key in _CYCLES and recorded:
        recorded.update(p for p, _ in places)

    def at(place: str, group: str) -> float | None:
        # a genre without a row in a month that has others wasn't heard then; a rate isn't known there
        return cells.get((place, group), 0.0 if main.adds and place in recorded else None)

    groups = groups or [("", "")]
    values = {g: [at(p, g) for p, _ in places] for g, _ in groups}
    if chosen != "heatmap" and len(groups) > MAX_SERIES:
        if not main.adds or not by.adds:
            raise ValueError(
                f"At most {MAX_SERIES} groups can be told apart by color. Filter them or choose a table."
            )
        groups, values = _together(groups, values)
    return ChartSpec(**base, ordered=along.axis != "name", labels=tuple(name for _, name in places),
                     series=tuple(Series(label=name, values=tuple(values[g])) for g, name in groups))  # fmt: skip


def _reach(dimension: Column) -> int:
    """What belongs along a heatmap rather than beside it."""
    return 3 if dimension.key == "hour" else {"time": 2, "ordinal": 1, "name": 0}[dimension.axis]


def _places(shape: Shape, rows: Sequence[Row], dimension: Column, week_start: int) -> list[Place]:
    """Every value of a grouping once, in its order: time by its ids, ranges by their numbers, names as they came."""
    found: dict[str, str] = {}
    for row in rows:
        ident = _ident(row["keys"].get(dimension.key))
        if ident not in found:
            found[ident] = shape.name(dimension, row, long=False)
    known = [(i, name) for i, name in found.items() if not i.startswith("\0")]
    last = sorted(
        ((i, name) for i, name in found.items() if i.startswith("\0")), key=lambda p: p[1] == NOT_KNOWN
    )
    if dimension.key in _CYCLES and known:
        return _cycle(dimension, [*known, *last], week_start)
    if dimension.axis == "time":
        known.sort()
    elif dimension.axis == "ordinal":
        starts = {i: _NUMBER.match(i) for i, _ in known}
        if all(starts.values()):
            known.sort(key=lambda p: float(cast(re.Match[str], starts[p[0]])[0]))
    return [*known, *last]


def _together(
    groups: Sequence[Place], values: Mapping[str, list[float | None]]
) -> tuple[list[Place], dict[str, list[float | None]]]:
    """The largest groups, and the others as one."""
    other = f"\0{OTHER}"
    named = [g for g in groups if g[0] != other]
    keep = {g for g, _ in sorted(named, key=lambda g: -sum(v or 0 for v in values[g[0]]))[: MAX_SERIES - 1]}
    rest = [values[g] for g, _ in groups if g not in keep]
    sums = [
        None if all(v is None for v in column) else sum(v or 0 for v in column)
        for column in zip(*rest, strict=True)
    ]
    return [*(g for g in groups if g[0] in keep), (other, OTHER)], {**values, other: sums}
