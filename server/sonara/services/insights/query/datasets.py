"""Datasets: what can be counted, by what, and for whom (decisions §8).

A dataset is one subject (listening, the library, traffic). It names its metrics (what is counted), its dimensions (by
what) and its filter fields; the engine checks every question against them and does everything that is the same for all:
periods, comparison, ranks, "Other", totals, missing days, labels, coverage, limits, caching. A dataset only counts::

    class Files(Dataset):
        key, label, permission = "files", "Files", "library.manage"
        scope = "administrative"
        metrics = (Metric("files", "Files"), Metric("size", "Size", "bytes"))
        dimensions = (Dimension("codec", "Codec", "choice"), Dimension("month", "Month added", "time", grain="month"))

        def run(self, ctx: Context, plan: Plan) -> Table:
            by = {"codec": AudioFile.codec, "month": bucket_sql("month", func.date(AudioFile.added_at))}
            ...
            return Table([Row((codec,), {"files": n, "size": b}) for codec, n, b in found])

    register(Files())

Put it into any module under ``services/insights`` (all of them are imported once, :func:`load`), so nobody edits a
shared list.

**The plan.** ``run`` groups by ``plan.dimensions`` (none: one row, the total), counts ``plan.metrics`` over
``plan.span``, applies ``plan.filters`` (``filters.compile`` for SQL, ``filters.matches`` for rows in memory) and
``plan.only`` (a dimension's ids the engine asks about again). It is called several times for one question: for the rows,
the total, the earlier period. A value that isn't known is ``None``, never 0.

**Sorting and paging.** A small dataset returns all its rows (``Table.complete``, the default) and the engine sorts and
cuts them. One that can have very many sorts by ``plan.sort`` in SQL, returns ``plan.limit`` rows from ``plan.offset``, and
says so: ``Table(rows, complete=False, total_rows=…)``. Its order ends like the engine's: the row of what isn't known
(``None``) after all others, ties by ``tiebreak`` and then by something that never changes (the name, the id).

**Permissions** sit on the dataset and, where they differ, on single metrics, dimensions and fields. They are checked
before anything is read and again at every run of a saved report. What somebody may see *within* a dataset (only their
own requests, only workflows shared with them) is the dataset's work: ask ``ctx.has("…")``.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any, Literal

from sonara.services.insights import registry
from sonara.services.insights.query.periods import Grain, Span

if TYPE_CHECKING:
    from sonara.services.insights.query.context import Context

__all__ = [
    "READ",
    "Coverage",
    "Dataset",
    "Dimension",
    "Field",
    "Gap",
    "Item",
    "Items",
    "Label",
    "Metric",
    "Permission",
    "Plan",
    "Row",
    "Table",
    "Value",
    "all_datasets",
    "get",
    "load",
    "register",
    "unregister",
]

READ = "library.stream"  # reading one's own numbers
Permission = str | tuple[str, ...]  # several: one of them is enough
Value = float | int | None
Basis = Literal["measured", "estimated", "incomplete"]

NUMBER_OPS = ("eq", "ne", "gt", "gte", "lt", "lte", "between", "empty", "not_empty")
ID_OPS = ("eq", "ne", "in", "not_in", "empty", "not_empty")
TEXT_OPS = ("eq", "ne", "contains", "not_contains", "empty", "not_empty")
TIME_OPS = ("eq", "ne", "in", "not_in", "gt", "gte", "lt", "lte", "between")
BOOL_OPS = ("eq",)
OPS: dict[str, tuple[str, ...]] = {
    "entity": ID_OPS,
    "choice": ID_OPS,
    "number": NUMBER_OPS,
    "text": TEXT_OPS,
    "time": TIME_OPS,
    "bool": BOOL_OPS,
}


@dataclass(frozen=True)
class Metric:
    """What is counted. ``additive``: rows can be added up (plays can; a rate, or different tracks, can't), so they get
    an "Other" and a total by summing. ``definition``: the term in ``registry.DEFINITIONS`` that explains it (default:
    the metric's own key, when there is one; none for a metric with a ``description`` of its own, and "" when that term is
    about something else). ``empty`` is its value where nothing was found: 0 for what can be added up and with ``zero``,
    otherwise not known."""

    key: str
    label: str
    unit: str = "count"
    additive: bool = True
    basis: Basis = "measured"
    definition: str | None = None
    permission: Permission | None = None
    description: str = ""
    zero: bool | None = None
    external: str | None = None  # the module that reports it (its name): not counted by Sonara

    @property
    def empty(self) -> Value:
        return 0 if (self.additive if self.zero is None else self.zero) else None

    def explained_by(self) -> str | None:
        """The term that explains it. With a sentence of its own it is that: "completed" is a play in one dataset and
        a download in another."""
        if self.definition is not None:
            return self.definition or None
        if self.description:
            return None
        return self.key if self.key in registry.DEFINITIONS else None


@dataclass(frozen=True)
class Dimension:
    """By what it is counted; also a filter field with the same key unless ``filterable`` is false.

    ``kind``: ``entity`` (ids of something Sonara knows: ``entity`` names it, ``refs.py`` gives the labels), ``choice``
    (short codes; ``values`` when all are known), ``time`` (``grain``), ``cyclic`` (hours, weekdays: ``values`` in their
    order) or ``bucket`` (ranges of a number, ``values`` in order). ``overlaps``: one play can count in several rows (the
    artists of a song), so rows don't add up. ``subject``: ``music`` or ``person``; the two are never combined. ``group``: the heading its filter field stands under,
    in a dataset with many of them."""

    key: str
    label: str
    kind: Literal["entity", "choice", "time", "cyclic", "bucket"] = "choice"
    entity: str | None = None
    grain: Grain | None = None
    values: tuple[tuple[str, str], ...] = ()
    overlaps: bool = False
    basis: Basis = "measured"
    permission: Permission | None = None
    filterable: bool = True
    ops: tuple[str, ...] | None = None
    subject: Literal["music", "person"] | None = None
    description: str = ""
    group: str = ""
    external: str | None = None  # the module its labels come from

    def __post_init__(self) -> None:
        if (self.kind == "entity") != (self.entity is not None) or (self.kind == "time") != (
            self.grain is not None
        ):
            raise ValueError(f"dimension {self.key}: an entity names its entity, a time its grain")

    @property
    def ordered(self) -> bool:
        """Has an order of its own (days, hours); the others are ranked by a metric."""
        return self.kind in ("time", "cyclic", "bucket")

    def as_field(self) -> Field:
        kind = self.kind if self.kind in ("entity", "time") else "choice"
        return Field(self.key, self.label, kind, entity=self.entity, grain=self.grain, values=self.values,
                     permission=self.permission, ops=self.ops, subject=self.subject, group=self.group)  # fmt: skip


@dataclass(frozen=True)
class Field:
    """Something to filter by that isn't a dimension (or a dimension with other rules). ``values``: the only choices;
    ``check`` turns a value into the stored one or raises ValueError with a plain message; ``group`` is the heading it stands
    under in the list of fields."""

    key: str
    label: str
    kind: Literal["entity", "choice", "number", "text", "time", "bool"] = "choice"
    entity: str | None = None
    grain: Grain | None = None
    values: tuple[tuple[str, str], ...] = ()
    unit: str | None = None
    minimum: float | None = None
    maximum: float | None = None
    permission: Permission | None = None
    ops: tuple[str, ...] | None = None
    subject: Literal["music", "person"] | None = None
    check: Any = None
    group: str = ""

    @property
    def operators(self) -> tuple[str, ...]:
        return self.ops if self.ops is not None else OPS[self.kind]


@dataclass(frozen=True)
class Label:
    """What a row is called."""

    label: str
    image: str | None = None
    detail: str | None = None  # the artist of a track, the artist of an album


@dataclass(frozen=True)
class Row:
    """One row: an id per dimension (None: not known) and a value per metric."""

    ids: tuple[str | None, ...] = ()
    values: Mapping[str, Value] = field(default_factory=dict)


@dataclass(frozen=True)
class Coverage:
    """How much of it is known: ``known`` of ``total`` (``of``: what is counted, ``plays``, ``tracks``). ``key``: the
    metric or dimension. ``since``: it is recorded from this day on."""

    key: str
    known: int
    total: int
    of: str = "plays"
    since: date | None = None

    def out(self) -> dict[str, Any]:
        return {"key": self.key, "known": self.known, "total": self.total, "of": self.of,
                "since": self.since.isoformat() if self.since else None}  # fmt: skip


@dataclass
class Table:
    """What a dataset found. ``labels``: names only it knows, ``{(dimension, id): Label}`` (the engine finds those of
    entities itself). ``warnings``: codes of ``registry.WARNINGS``. ``data_through``: what it rests on was complete up to
    here (None: up to the end of the period). ``hidden``: rows left out because of library restrictions. ``currency``: what
    its ``money`` metrics are in (``EUR``). There is one per answer: a dataset with amounts in several asks for one of them
    (a filter, :meth:`Dataset.check`), since they can't be added up."""

    rows: Sequence[Row]
    complete: bool = True
    total_rows: int | None = None
    labels: Mapping[tuple[str, str], Label] = field(default_factory=dict)
    coverage: Sequence[Coverage] = ()
    basis: Basis = "measured"
    warnings: Sequence[str] = ()
    data_through: str | None = None
    hidden: int = 0
    currency: str | None = None


@dataclass(frozen=True)
class Plan:
    """One thing to count (see the module)."""

    metrics: tuple[str, ...]
    dimensions: tuple[str, ...]
    span: Span
    filters: dict[str, Any] | None = None
    sort: tuple[tuple[str, str], ...] = ()
    limit: int | None = None
    offset: int = 0
    only: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def dimension(self, key: str) -> int:
        """Where ``key`` is in a row's ids."""
        return self.dimensions.index(key)


@dataclass(frozen=True)
class Gap:
    """What a plan asks isn't kept of the plays before ``day`` (they were summarized). ``counted``: nothing of them is in
    the answer, because a condition is about it. ``metrics``: these can't be told of a time that begins before ``day``.
    Neither: they are in the row of what isn't known."""

    day: date
    counted: bool = False
    metrics: frozenset[str] = frozenset()

    def nothing(self, metric: str, first: date, *, rows: bool) -> bool:
        """Whether ``metric`` isn't known for a time from ``first`` on that nothing was found for, instead of being 0.
        ``rows``: it's about one row, not about everything."""
        if first >= self.day:
            return False
        return self.counted or metric in self.metrics or (rows and not self.metrics)


@dataclass(frozen=True)
class Item:
    """A recording behind a row. ``track_id``: the library track to play (None: not in the library any more, or never)."""

    key: str
    track_id: str | None
    title: str | None
    artist: str | None = None
    album: str | None = None
    values: Mapping[str, Value] = field(default_factory=dict)


@dataclass(frozen=True)
class Items:
    """``summarized``: a part of the plays was summarized without what the filter asks of them, so they aren't in it."""

    items: Sequence[Item]
    total: int | None = None
    hidden: int = 0
    summarized: bool = False


class Dataset:
    """The base class (see the module).

    ``scope``: ``personal`` (the person's own listening or things), ``library`` (what everybody who can play music may
    know about the library) or ``administrative`` (refused to API keys; whoever opens a report with it needs its
    permission). ``listening``: it reads plays, so the engine knows the first known play, gives no numbers before it and
    sends the person's history scope along (``ctx.history``). ``evidence``: the metric that says whether there is
    enough to compare (fewer than ``registry.MIN_PLAYS``: no percentages). ``timeless``: it counts what is there now, so
    the period says nothing and there is nothing to compare with. ``recorded``: ``first_day`` is when Sonara began to write it
    down, so what happened before isn't known (instead of 0). ``tiebreak``: what decides between rows with
    the same value. ``dynamic``: what it has depends on the server or the person (modules): :meth:`for_context`."""

    key: str = ""
    label: str = ""
    description: str = ""
    permission: Permission = READ
    scope: Literal["personal", "library", "administrative"] = "personal"
    listening: bool = False
    timeless: bool = False
    recorded: bool = False
    metrics: tuple[Metric, ...] = ()
    dimensions: tuple[Dimension, ...] = ()
    fields: tuple[Field, ...] = ()
    evidence: str | None = None
    tiebreak: str | None = None
    has_items: bool = False
    dynamic: bool = False
    cache_ttl_s: int = (
        600  # answers about a period that may still change; finished ones are kept longer (``settled``)
    )

    def metric(self, key: str) -> Metric | None:
        return next((m for m in self.metrics if m.key == key), None)

    def dimension(self, key: str) -> Dimension | None:
        return next((d for d in self.dimensions if d.key == key), None)

    def filter_fields(self) -> dict[str, Field]:
        found = {d.key: d.as_field() for d in self.dimensions if d.filterable}
        found.update({f.key: f for f in self.fields})
        return found

    # --- what a dataset may override ---

    def for_context(self, ctx: Context) -> Dataset | None:
        """This dataset as somebody may ask it (None: there is nothing in it for them). Only ``dynamic`` ones differ."""
        return self

    def check(self, ctx: Context, plan: Plan) -> None:
        """Refuse combinations this dataset can't count (ValidationFailed naming ``dimensions`` or ``metrics``)."""

    def estimate(self, ctx: Context, plan: Plan) -> int:
        """About how many rows ``run`` will read. Above ``engine.MAX_COST`` the question becomes a job."""
        return 0

    def version(self, ctx: Context) -> str:
        """Part of the cache key: changes when the data does (a person's listening is covered by the engine)."""
        return ""

    def settled(self, ctx: Context, span: Span) -> bool:
        """Whether nothing in this period will change any more, so its answer may be kept for days."""
        return False

    def first_day(self, ctx: Context) -> date | None:
        """The first day there is data for ("all time" starts there)."""
        return ctx.first_day if self.listening else None

    def gap(self, ctx: Context, plan: Plan) -> Gap | None:
        """What older plays don't say any more of what the plan asks (:class:`Gap`)."""
        return None

    def run(self, ctx: Context, plan: Plan) -> Table:
        raise NotImplementedError(f"{self.key} doesn't count anything")

    def items(self, ctx: Context, plan: Plan) -> Items:
        """The recordings behind ``plan.filters`` in ``plan.span``, ``plan.limit`` from ``plan.offset`` (needs
        ``has_items``)."""
        raise NotImplementedError(f"{self.key} has no items")


# --- the register -------------------------------------------------------------------------------------------------------

_datasets: dict[str, Dataset] = {}
_lock = threading.Lock()


def _validate(dataset: Dataset) -> None:
    if not dataset.key or not dataset.label or not (dataset.metrics or dataset.dynamic):
        raise ValueError("a dataset needs a key, a label and metrics")
    for names in (
        [m.key for m in dataset.metrics],
        [d.key for d in dataset.dimensions],
        [f.key for f in dataset.fields],
    ):
        if len(set(names)) != len(names):
            raise ValueError(f"dataset {dataset.key} names something twice")
    if {m.key for m in dataset.metrics} & {d.key for d in dataset.dimensions}:
        raise ValueError(f"dataset {dataset.key}: a metric and a dimension share a key")
    for metric in dataset.metrics:
        if metric.unit not in registry.UNITS:
            raise ValueError(f"{dataset.key}.{metric.key}: unknown unit {metric.unit!r}")
        if metric.definition:
            registry.definition(metric.definition)
    for extra in (dataset.evidence, dataset.tiebreak):
        found = dataset.metric(extra) if extra is not None else None
        if extra is not None and (
            found is None or found.permission is not None
        ):  # counted for everybody who asks
            raise ValueError(
                f"dataset {dataset.key}: {extra!r} must be a metric without a permission of its own"
            )
    if dataset.scope == "administrative" and READ in (dataset.permission, *dataset.permission):
        raise ValueError(f"dataset {dataset.key} is administrative, so it needs a permission of its own")


def register(dataset: Dataset) -> Dataset:
    """Add a dataset (the same class again replaces it: a module imported twice in tests)."""
    _validate(dataset)
    with _lock:
        current = _datasets.get(dataset.key)
        if current is not None and type(current).__qualname__ != type(dataset).__qualname__:
            raise ValueError(f"the dataset {dataset.key!r} is registered already")
        _datasets[dataset.key] = dataset
    return dataset


def unregister(key: str) -> None:
    """Forget a dataset (tests)."""
    with _lock:
        _datasets.pop(key, None)


def load() -> None:
    """Import every module of Insights once, so all datasets are there."""
    from sonara.services.insights import jobs

    jobs.load_modules()


def get(key: str) -> Dataset | None:
    load()
    return _datasets.get(key)


def all_datasets() -> Iterable[Dataset]:
    load()
    return [_datasets[key] for key in sorted(_datasets)]
