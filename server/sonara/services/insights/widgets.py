"""Widgets (decisions §14.1): one way to say "ask this and draw it like that", for dashboards, reports and shares.

**Ready-made ones** (presets). Every builder registers those of its area at import time, next to the dataset they ask::

    widgets.preset(
        "top_artists", "Most played artists", "bar",
        {"dataset": "listening", "metrics": ["plays"], "dimensions": ["artist"], "limit": 10},
        group="listening", description="The ten artists you played most.",
    )

The question says neither a period nor a comparison: those are the dashboard's or the report's. Who may use a preset
follows from the question (its dataset's, metrics' and dimensions' permissions); :func:`available` asks for one person.

**Stored ones** (:class:`Widget`)::

    {"id": "w1", "type": "bar", "title": "", "preset": "top_artists", "size": {"w": 2, "h": 1}, "options": {}}
    {"id": "w2", "type": "line", "title": "Plays", "query": {"dataset": "listening", "metrics": ["plays"],
     "dimensions": ["week"]}, "filters": {"field": "genre", "op": "eq", "value": "<id>"}, "period": {"preset": "year"}}

``filters`` is added to the question's own conditions, ``period`` and ``compare`` replace the dashboard's
(:class:`Frame`). :func:`read` reads one strictly, :func:`check` also looks whether this person may ask it, whether
every id in it is there and whether it can be drawn that way; that happens when one is saved. What is gone later shows
softly: the widget says so when it is answered (``widget_answers.py``).

:func:`reasons` says why a question can't be drawn in some way. The website decides the same from an answer
(``web/src/lib/insights/chart/from-result.ts``, ``chartTypesFor``); ``tests/unit/test_insights_widgets.py`` and its
counterpart there compare both with one list.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from sonara.core.errors import Forbidden, ValidationFailed
from sonara.services.insights import registry
from sonara.services.insights.query import datasets, engine, filters, refs
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import READ, Dataset, Dimension, Metric
from sonara.services.insights.query.schema import Compare, InsightsQuery, Period, parse
from sonara.services.insights.scope import as_person

__all__ = [
    "MAX_SIZE",
    "Frame",
    "Kind",
    "ModuleOptions",
    "Needs",
    "Options",
    "Preset",
    "Size",
    "Strict",
    "Title",
    "Widget",
    "all_presets",
    "applied",
    "asked",
    "asked_or_none",
    "available",
    "check",
    "check_frame",
    "check_page",
    "datasets_of",
    "get",
    "needs_of",
    "no_data",
    "params_hash",
    "preset",
    "problems",
    "question",
    "read",
    "read_all",
    "reasons",
    "title_of",
    "together",
    "tree",
    "usable",
]

MAX_SIZE = (4, 3)  # columns, rows
_THEIRS = ("period", "compare")  # what the dashboard or report says


@dataclass(frozen=True)
class Preset:
    """``type``: one of ``registry.WIDGET_TYPES``; ``group``: one of ``registry.GROUPS``; ``size``: columns (1 to 4) and
    rows (1 to 3); ``options``: how to draw it, as the widget type has them."""

    key: str
    title: str
    type: str
    query: Mapping[str, Any]
    group: str
    description: str
    size: tuple[int, int] = (2, 1)
    options: Mapping[str, Any] = field(default_factory=dict)

    def question(self, period: Period | None = None, **changes: Any) -> InsightsQuery:
        """What it asks, for a period (default: the engine's, the last 30 days)."""
        asked = {**self.query, **changes}
        return parse(InsightsQuery, asked if period is None else {**asked, "period": period.dump()}, self.key)


_presets: dict[str, Preset] = {}


def preset(
    key: str,
    title: str,
    type: str,
    query: Mapping[str, Any],
    *,
    group: str,
    description: str,
    size: tuple[int, int] = (2, 1),
    options: Mapping[str, Any] | None = None,
) -> Preset:
    """Add a ready-made widget (see the module). A key again must be the same one. Keys are stored in dashboards and
    reports: never rename one. The question itself is checked by ``tests/unit/test_insights_foundation.py``, because its
    dataset may not be imported yet."""
    if type not in registry.WIDGET_TYPES or not registry.WIDGET_TYPES[type].query:
        raise ValueError(f"{key}: {type!r} isn't a widget that shows a question")
    if group not in registry.GROUPS:
        raise ValueError(f"{key}: unknown group {group!r}")
    if not (1 <= size[0] <= MAX_SIZE[0] and 1 <= size[1] <= MAX_SIZE[1]):
        raise ValueError(f"{key}: a widget has 1 to {MAX_SIZE[0]} columns and 1 to {MAX_SIZE[1]} rows")
    if set(_THEIRS) & set(query):
        raise ValueError(f"{key}: the period and the comparison are the dashboard's")
    found = Preset(key, title, type, dict(query), group, description, size, dict(options or {}))
    if _presets.get(key, found) != found:
        raise ValueError(f"the widget {key!r} is registered already")
    _presets[key] = found
    return found


def all_presets() -> list[Preset]:
    """Every one, in the order of the groups and then as they were registered."""
    datasets.load()
    order = list(registry.GROUPS)
    return sorted(_presets.values(), key=lambda p: order.index(p.group))


def get(key: str) -> Preset | None:
    datasets.load()
    return _presets.get(key)


def available(ctx: Context) -> list[Preset]:
    """The ones this person may use."""
    return [item for item in all_presets() if usable(ctx, item)]


# --- what can be drawn how ----------------------------------------------------------------------------------------------

_ONE_OF_SEVERAL = (
    "stacked",
    "donut",
    "treemap",
    "sankey",
    "progress",
)  # draw ``options.metric``, or the first


def reasons(type: str, query: InsightsQuery, metric: str | None = None) -> list[str]:
    """Why this question can't be drawn that way, in words for people (none: it can). ``metric``: the only one of its
    numbers that is drawn (``options.metric``). The question itself has to be one the dataset can answer
    (``engine.prepare``)."""
    kind = registry.WIDGET_TYPES[type]
    if not kind.query:
        return [f"{kind.label} shows no numbers."]
    ds = datasets.get(query.dataset)
    if ds is None:
        return _amounts(kind, query, metric)
    dims = [d for key in query.dimensions if (d := ds.dimension(key)) is not None]
    metrics = [m for key in query.metrics if (m := ds.metric(key)) is not None]
    if metric is not None and (chosen := ds.metric(metric)) is not None and metric in query.metrics:
        metrics = [m for m in metrics if m.key != metric] if type in ("progress", "scatter") else []
        metrics = [chosen, *metrics]
    return [*_amounts(kind, query, metric), *_shape(type, kind.label, query, metrics, dims)]


def _amounts(kind: registry.WidgetType, query: InsightsQuery, metric: str | None) -> list[str]:
    out = []
    given = 1 if metric is not None and kind.metrics[0] <= 1 else len(query.metrics)
    for what, limits, amount in (
        ("grouping", kind.dimensions, len(query.dimensions)),
        ("number", kind.metrics, given),
    ):
        if not limits[0] <= amount <= limits[1]:
            out.append(f"{kind.label} takes {_amount(what, *limits)}, not {amount}.")
    return out


def _amount(what: str, least: int, most: int) -> str:
    if most == 0:
        return f"no {what}"
    if least == 0:
        return f"at most {most} {what}{'' if most == 1 else 's'}"
    amount = f"{least}" if least == most else f"{least} to {most}"
    return f"{amount} {what}{'' if least == most == 1 else 's'}"


def _shape(type: str, label: str, query: InsightsQuery, metrics: Sequence[Metric], dims: Sequence[Dimension]) -> list[str]:  # fmt: skip
    """What the columns are decides, beside how many there are."""
    out: list[str] = []
    time = next((d for d in dims if d.kind == "time"), None)
    units = {m.unit for m in metrics}
    highest_days = (
        len(dims) == 1 and time is not None and bool(query.sort) and query.sort[0].by in query.metrics
    )
    if type in ("stat", "line", "area", "calendar") and highest_days and time is not None:
        out.append(f"{label} needs every {time.grain} in order, and this asks for the highest only.")
    if type == "stat" and dims and time is None:
        out.append(
            f"{label} shows one value or how it went over time, so it can't be grouped by {dims[0].label}."
        )
    if type in ("line", "area"):
        if dims and not any(d.ordered for d in dims):
            out.append(
                f"{label} needs something that runs in order, such as days, months or hours of the day."
            )
        if len(dims) == 1 and len(units) > 1:
            out.append(_units(label))
        if type == "area" and len(dims) == 1 and len(metrics) > 1:
            out.append(f"{label} is stacked, and different numbers of the same plays can't be added up.")
    if type in ("bar", "radar") and len(units) > 1:
        out.append(_units(label))
    if type in ("stacked", "donut", "treemap", "sankey") or (type == "area" and len(dims) == 2):
        out += _parts(label, metrics[:1], dims)
    if type in ("donut", "treemap") and time is not None:
        out.append(f"{label} shows parts, not how something went over time.")
    if type == "histogram" and dims and dims[0].kind not in ("cyclic", "bucket"):
        out.append(f"{label} needs ranges of a number, such as tempo in steps of 10.")
    if type == "calendar" and dims and dims[0].grain != "day":
        out.append(f"{label} needs one value per day, so it is grouped by day.")
    if type == "radar" and time is not None and not (len(metrics) > 2 and len(dims) == 1):
        out.append(f"{label} goes round in a circle, and time doesn't.")
    if type == "radar" and not dims and len(metrics) < 3:
        out.append(f"{label} needs three or more parts: a grouping, or three numbers on one scale.")
    if type == "timeline":
        dated = time is not None or any(m.unit == "date" for m in metrics)
        if not dated:
            out.append(
                f"{label} needs dates: a grouping by days, weeks, months or years, or a first or last day."
            )
        if not any(d is not time for d in dims):
            out.append(f"{label} needs something to place in time, such as artists.")
        elif time is None and len(dims) > 1:
            out.append(f"{label} places one kind of thing in time, not {len(dims)}.")
    if type == "progress" and metrics and not _has_a_whole(metrics, dims):
        out.append(
            f"{label} needs a whole: a percentage, a second number with the same unit, or parts that add up."
        )
    return out


def _units(label: str) -> str:
    return f"{label} has one scale, and these numbers have different units."


def _parts(label: str, metrics: Iterable[Metric], dims: Iterable[Dimension]) -> list[str]:
    """Rows that aren't parts of one whole."""
    out = [
        f"{label} shows parts of a whole, and {m.label} can't be added up." for m in metrics if not m.additive
    ]
    out += [f"{label} shows parts of a whole, and one play can count for several of {d.label}."
            for d in dims if d.overlaps]  # fmt: skip
    return out


def _has_a_whole(metrics: Sequence[Metric], dims: Sequence[Dimension]) -> bool:
    first = metrics[0]
    if first.unit in ("percent", "score"):
        return True
    if any(m.unit == first.unit for m in metrics[1:]):
        return True
    return bool(dims) and first.additive and not any(d.overlaps for d in dims)


# --- stored widgets -----------------------------------------------------------------------------------------------------

Kind = Literal["stat", "line", "area", "bar", "stacked", "donut", "scatter", "histogram", "heatmap", "treemap", "radar",
               "sankey", "table", "timeline", "calendar", "progress", "text", "module"]  # fmt: skip
WidgetId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,39}$")]
Title = Annotated[str, Field(max_length=120)]
MAX_TEXT = 4000
MAX_PARAMS = 4096  # bytes of a module widget's parameters


class Strict(BaseModel):
    """Nothing unknown is accepted."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True, frozen=True)


class Size(Strict):
    """Columns (1 to 4; on a phone everything is as wide as the screen) and rows (1 to 3)."""

    w: int = Field(default=2, ge=1, le=MAX_SIZE[0])
    h: int = Field(default=1, ge=1, le=MAX_SIZE[1])


class ModuleOptions(Strict):
    """Which part of which module a ``module`` widget shows, and what it was set to."""

    module_id: str = Field(min_length=1, max_length=200)
    key: str = Field(min_length=1, max_length=64)
    params: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _small(self) -> ModuleOptions:
        if len(json.dumps(self.params, ensure_ascii=False).encode()) > MAX_PARAMS:
            raise ValueError("the settings of a module's widget may have 4 KB")
        return self


class Options(Strict):
    """How it is drawn. ``metric``: the only one of its numbers to draw. ``text``: what a ``text`` widget says (plain text
    and simple Markdown, never HTML). ``module``: what a ``module`` widget shows. ``note``: a sentence under it."""

    metric: str | None = Field(default=None, max_length=64)
    text: str | None = Field(default=None, max_length=MAX_TEXT)
    module: ModuleOptions | None = None
    note: str | None = Field(default=None, max_length=300)


class Widget(Strict):
    """One widget as it is stored (see the module)."""

    id: WidgetId = Field(default_factory=lambda: uuid.uuid4().hex[:8])
    type: Kind
    title: Title = ""
    preset: str | None = Field(default=None, max_length=64)
    query: dict[str, Any] | None = None
    options: Options = Field(default_factory=Options)
    size: Size = Field(default_factory=Size)
    filters: dict[str, Any] | None = None
    period: Period | None = None
    compare: Literal["none"] | Compare | Period | None = None

    @model_validator(mode="after")
    def _one_source(self) -> Widget:
        asks = registry.WIDGET_TYPES[self.type].query
        if asks and (self.preset is None) == (self.query is None):
            raise ValueError("a widget has either a question or a ready-made one")
        if not asks and (self.preset is not None or self.query is not None or self.filters is not None):
            raise ValueError("this kind of widget asks nothing, so it has no question and no filters")
        if (self.type == "text") != (self.options.text is not None):
            raise ValueError("a text widget has a text, and only that kind")
        if (self.type == "module") != (self.options.module is not None):
            raise ValueError("a module's widget says which module, and only that kind")
        return self

    def dump(self) -> dict[str, Any]:
        """As it is stored."""
        return self.model_dump(mode="json", by_alias=True, exclude_none=True)


def tree(node: Any, path: str) -> dict[str, Any] | None:
    """A filter tree that is at least built like one (what its fields mean is checked against a dataset, which may not
    be there). ValidationFailed names the place."""

    def walk(node: Any, where: str, depth: int) -> None:
        if not isinstance(node, dict) or depth > filters.MAX_DEPTH + 1:
            raise ValidationFailed({where: ["is not a filter: conditions in groups of all, any and not"]})
        if "field" in node:
            if (
                not isinstance(node["field"], str)
                or not isinstance(node.get("op"), str)
                or set(node) - {"field", "op", "value"}
            ):
                raise ValidationFailed({where: ["a condition has a field, an op and a value"]})
            return
        if len(node) != 1 or not set(node) <= {"all", "any", "not"}:
            raise ValidationFailed({where: ["a group is exactly one of all, any and not"]})
        kind, content = next(iter(node.items()))
        if kind == "not":
            walk(content, f"{where}.not", depth + 1)
            return
        if not isinstance(content, list) or len(content) > filters.MAX_CONDITIONS:
            raise ValidationFailed({f"{where}.{kind}": [f"needs a list of at most {filters.MAX_CONDITIONS}"]})
        for index, child in enumerate(content):
            walk(child, f"{where}.{kind}[{index}]", depth + 1)

    if node is None or node == {}:
        return None
    walk(node, path, 1)
    return dict(node)


def read(raw: Any, path: str = "widget") -> Widget:
    """Read a widget strictly. ValidationFailed names what is wrong with it (``<path>.query.metrics[0]``). Whether its
    preset and its dataset exist isn't looked at here."""
    widget = parse(Widget, raw, path)
    if widget.filters is not None:
        widget = widget.model_copy(update={"filters": tree(widget.filters, f"{path}.filters")})
    if widget.query is None:
        return widget
    for key, instead in (("period", "period"), ("compare", "compare")):
        if key in widget.query:
            message = f"belongs to the widget (`{instead}`) or to the whole page, not to its question"
            raise ValidationFailed({f"{path}.query.{key}": [message]})
    stored = parse(InsightsQuery, widget.query, f"{path}.query").dump()
    tree(stored.get("filters"), f"{path}.query.filters")
    return widget.model_copy(update={"query": {k: v for k, v in stored.items() if k not in _THEIRS}})


def read_all(raw: Sequence[Any], path: str, seen: set[str] | None = None) -> list[Widget]:
    """The widgets of a page, each with an id of its own (``seen``: the ones of the page's other sections)."""
    seen = set() if seen is None else seen
    found = []
    for index, item in enumerate(raw):
        widget = read(item, f"{path}[{index}]")
        if widget.id in seen:
            raise ValidationFailed({f"{path}[{index}].id": ["is the id of another widget here"]})
        seen.add(widget.id)
        found.append(widget)
    return found


@dataclass(frozen=True)
class Frame:
    """What every widget of a dashboard or a report shares: its period, its comparison and its filters."""

    period: Period
    compare: Compare | Period | None = None
    filters: dict[str, Any] | None = None

    def changed(self, **changes: Any) -> Frame:
        return replace(self, **changes)


def asked(widget: Widget) -> dict[str, Any]:
    """The question of a widget without its period (ValidationFailed: its ready-made one isn't there)."""
    if widget.preset is None:
        assert widget.query is not None
        return dict(widget.query)
    found = get(widget.preset)
    if found is None:
        raise ValidationFailed({"preset": [f"there is no ready-made widget called {widget.preset!r}"]})
    return dict(found.query)


def asked_or_none(widget: Widget) -> dict[str, Any]:
    """:func:`asked`, or nothing when its ready-made one is gone."""
    try:
        return asked(widget) if registry.WIDGET_TYPES[widget.type].query else {}
    except ValidationFailed:
        return {}


def datasets_of(shown: Iterable[Widget]) -> list[str]:
    """The keys of the data a page asks."""
    return list(dict.fromkeys(str(key) for w in shown if (key := asked_or_none(w).get("dataset"))))


def together(*nodes: dict[str, Any] | None) -> dict[str, Any] | None:
    """Filters that all have to hold, without nesting them deeper."""
    return filters.both(*(part for node in nodes for part in _split(node)))


def _split(node: dict[str, Any] | None) -> list[dict[str, Any]]:
    """The conditions that all have to hold."""
    if not node:
        return []
    return list(node["all"]) if set(node) == {"all"} and isinstance(node["all"], list) else [node]


def applied(ds: Dataset, node: dict[str, Any] | None) -> tuple[list[dict[str, Any]], list[str]]:
    """The conditions of a page's filter this data knows, and the names of the fields it doesn't: those conditions don't
    apply here, which the widget says. A condition is one of those that all have to hold, with everything inside."""
    known = ds.filter_fields()
    kept: list[dict[str, Any]] = []
    unknown: list[str] = []
    for part in _split(node):
        strange = sorted(filters.used_fields(part) - set(known))
        if strange:
            unknown += [name for name in strange if name not in unknown]
        else:
            kept.append(part)
    return kept, unknown


def question(widget: Widget, frame: Frame) -> tuple[InsightsQuery, list[str]]:
    """The complete question of a widget on a page, and the fields of the page's filter that don't apply to it."""
    raw = asked(widget)
    ds = datasets.get(str(raw.get("dataset")))
    shared, unknown = applied(ds, frame.filters) if ds is not None else ([], [])
    node = together(raw.get("filters"), widget.filters, *shared)
    compare = (
        frame.compare if widget.compare is None else None if widget.compare == "none" else widget.compare
    )
    if ds is not None and ds.timeless:
        compare = None  # it is as it is now
    made = parse(InsightsQuery, {**{k: v for k, v in raw.items() if k != "filters"}, "filters": node,
                                 "period": (widget.period or frame.period).dump(),
                                 "compare": compare.dump() if isinstance(compare, Period) else compare})  # fmt: skip
    return made, unknown


def title_of(widget: Widget) -> str:
    """What it is called: its own title, its preset's, or what it asks."""
    if widget.title.strip():
        return widget.title.strip()
    if widget.preset is not None and (found := get(widget.preset)) is not None:
        return found.title
    if widget.query is None:
        return registry.WIDGET_TYPES[widget.type].label
    ds = datasets.get(str(widget.query.get("dataset")))
    if ds is None:
        return registry.WIDGET_TYPES[widget.type].label
    names = [m.label for key in widget.query["metrics"] if (m := ds.metric(key)) is not None]
    by = [
        d.label.lower() for key in widget.query.get("dimensions", []) if (d := ds.dimension(key)) is not None
    ]
    title = " and ".join([", ".join(names[:-1]), names[-1]] if len(names) > 1 else names)
    return f"{title} by {' and '.join(by)}" if by else title or ds.label


# --- checking one that is about to be saved -----------------------------------------------------------------------------


@dataclass
class Needs:
    """What somebody needs to see what these widgets answer. ``personal``: it has numbers about the person's own listening
    or things; ``administrative``: numbers about the server that need a permission."""

    permissions: set[str] = field(default_factory=set)
    personal: bool = False
    administrative: bool = False

    def add(self, ds: Dataset, permissions: Iterable[str]) -> None:
        self.permissions |= {p for p in permissions if p != READ}
        self.personal = self.personal or ds.scope == "personal"
        self.administrative = self.administrative or ds.scope == "administrative"


def _placed(exc: ValidationFailed, path: str, inner: Mapping[str, str]) -> ValidationFailed:
    """The same problem with its place on the page."""
    fields: dict[str, list[str]] = {}
    for name, messages in ((exc.details or {}).get("fields") or {}).items():
        head = next((k for k in inner if name == k or name.startswith((f"{k}.", f"{k}["))), None)
        place = f"{path}.{inner[head]}{name[len(head) :]}" if head is not None else f"{path}.query.{name}"
        fields[place] = messages
    return ValidationFailed(fields or {path: [exc.message]})


def check(ctx: Context, widget: Widget, frame: Frame, path: str, needs: Needs | None = None) -> None:
    """Whether this person may have this widget: its question is one its data can answer, every id in it is there, and it
    can be drawn that way. ValidationFailed names the place on the page; Forbidden the permission. ``needs`` collects
    what seeing it takes."""
    if not registry.WIDGET_TYPES[widget.type].query:
        return
    try:
        plain = widget.model_copy(update={"filters": None})
        query, _ = question(plain, frame.changed(filters=None))
        checked, permissions = engine.check(ctx, query)
    except ValidationFailed as exc:
        own = {"preset": "preset", "period": "period", "compare": "compare"}
        raise _placed(exc, path, own) from exc
    ds = datasets.get(checked.dataset)
    assert ds is not None
    if widget.filters is not None:
        try:
            _, more = engine.check(ctx, query.model_copy(update={"filters": widget.filters}))
            permissions = [*permissions, *more]
            engine.prepare(ctx, question(widget, frame.changed(filters=None))[0])  # both together
        except ValidationFailed as exc:
            raise _placed(exc, path, {"filters": "filters"}) from exc
    metric = widget.options.metric
    if metric is not None and metric not in query.metrics:
        raise ValidationFailed({f"{path}.options.metric": ["is not one of the numbers this widget asks for"]})
    if found := reasons(widget.type, query, metric):
        raise ValidationFailed({f"{path}.type": found})
    if needs is not None:
        needs.add(ds, permissions)


def _same_question(a: Widget, b: Widget) -> bool:
    return all(getattr(a, name) == getattr(b, name)
               for name in ("type", "preset", "query", "filters", "period", "compare")) and a.options.metric == b.options.metric  # fmt: skip


def check_page(
    ctx: Context,
    frame: Frame,
    placed: Sequence[tuple[Widget, str]],
    *,
    path: str,
    before: Iterable[Widget] = (),
    before_filters: dict[str, Any] | None = None,
) -> None:
    """Check what a page that is about to be saved has new: ``placed`` are its widgets with their places, ``before`` those
    it had. One that asks the same as before isn't looked at: it may have stopped working through no fault of this
    change."""
    with as_person(ctx.db, ctx.user):
        try:
            engine.span_for(ctx, None, frame.period)
            if isinstance(frame.compare, Period):
                engine.span_for(ctx, None, frame.compare, field="compare")
        except ValidationFailed as exc:
            fields = (exc.details or {}).get("fields") or {}
            raise ValidationFailed({f"{path}.{name}": messages for name, messages in fields.items()}) from exc
    if frame.filters != before_filters:
        check_frame(ctx, frame, datasets_of(w for w, _ in placed), f"{path}.filters")
    old = {w.id: w for w in before}
    for widget, place in placed:
        if widget.id not in old or not _same_question(widget, old[widget.id]):
            check(ctx, widget, frame, place)


def problems(ctx: Context, shown: Iterable[Widget], frame: Frame) -> list[dict[str, Any]]:
    """The widgets of a page this person can't use as they are: ``[{widget, title, reason}]`` (for templates and files:
    nothing is refused because of them)."""
    found = []
    for widget in shown:
        try:
            check(ctx, widget, frame, "widget")
        except Forbidden as exc:
            reason = exc.message
        except ValidationFailed as exc:
            dataset = str(asked_or_none(widget).get("dataset") or "")
            fields = (exc.details or {}).get("fields") or {}
            if dataset and datasets.get(dataset) is None:
                reason = no_data(dataset)
            elif fields and all(".filters" in name for name in fields):
                continue  # listed as unmatched already
            else:
                reason = next(iter(next(iter(fields.values()), [])), exc.message)
        else:
            continue
        found.append({"widget": widget.id, "title": title_of(widget), "reason": reason})
    return found


def no_data(dataset: str) -> str:
    """What is said about a question whose data isn't there."""
    return f"This server has no data called “{dataset}”."


def needs_of(shown: Iterable[Widget], shared: dict[str, Any] | None = None) -> Needs:
    """What seeing these widgets takes, from what they ask alone (nobody's permissions are looked at)."""
    needs = Needs()
    for widget in shown:
        raw = asked_or_none(widget)
        ds = datasets.get(str(raw.get("dataset")))
        if ds is None:
            continue
        spec = ds.filter_fields()
        node = together(raw.get("filters"), widget.filters, *applied(ds, shared)[0])
        used = [
            ds.permission,
            *(m.permission for k in raw.get("metrics") or () if (m := ds.metric(k)) is not None),
        ]
        used += [d.permission for k in raw.get("dimensions") or () if (d := ds.dimension(k)) is not None]
        used += [spec[name].permission for name in filters.used_fields(node) if name in spec]
        needs.add(
            ds, [p if isinstance(p, str) else p[0] for p in used if p is not None and READ not in (p, *p)]
        )
    return needs


def check_frame(ctx: Context, frame: Frame, wanted: Iterable[str], path: str) -> None:
    """Whether a page's filter means something: each condition has to be one that some data knows, first of all the data
    the page asks (``wanted``: keys of datasets). ValidationFailed names it."""
    parts = _split(frame.filters)
    if not parts:
        return
    first = [ds for key in dict.fromkeys(wanted) if (ds := datasets.get(key)) is not None]
    rest = [ds for ds in datasets.all_datasets() if ds not in first and ctx.has(ds.permission)]
    for index, part in enumerate(parts):
        place = f"{path}.all[{index}]" if len(parts) > 1 else path
        try:
            used = filters.used_fields(part)
        except (KeyError, TypeError, AttributeError):
            used = set()
        ds = next((ds for ds in (*first, *rest) if used and used <= set(ds.filter_fields())), None)
        if ds is None:
            names = ", ".join(sorted(used)) or "this"
            raise ValidationFailed({place: [f"nothing here can be filtered by {names}"]})
        try:
            with as_person(ctx.db, ctx.user):
                node = engine.checked_filters(ctx, ds.key, part)
                refs.require(ctx, node, ds.filter_fields())
        except ValidationFailed as exc:
            fields = (exc.details or {}).get("fields") or {}
            raise ValidationFailed(
                {f"{place}{name.removeprefix('filters')}": m for name, m in fields.items()}
            ) from exc


def usable(ctx: Context, item: Preset) -> bool:
    """Whether this person may ask a ready-made widget's question (and its data is there)."""
    try:
        engine.prepare(ctx, item.question())
    except (Forbidden, ValidationFailed):
        return False
    return True


def params_hash(params: Mapping[str, Any] | None) -> str:
    """The key of a module's stored answer for these settings (``insights_extension_results.params_hash``; nothing set:
    an empty text)."""
    if not params:
        return ""
    text = json.dumps(params, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


# --- the foundation's ---------------------------------------------------------------------------------------------------

preset("listening_calendar", "Listening calendar", "calendar",
       {"dataset": "history_days", "metrics": ["listened_ms"], "dimensions": ["day"]},
       group="listening", description="How long you listened on each day.", size=(4, 1))  # fmt: skip
preset("listening_weekdays", "Days of the week", "bar",
       {"dataset": "history_days", "metrics": ["listened_ms"], "dimensions": ["weekday"]},
       group="time", description="How long you listened on Mondays, Tuesdays and so on.")  # fmt: skip
