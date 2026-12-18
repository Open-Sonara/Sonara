"""The datasets made of what modules answered (``extensions.py`` asks them and keeps the answers; nothing here calls a module).

* ``module_metrics``: a person's numbers per day from the modules they turned on, each metric ``module:<module id>:<key>``;
  ``module_server_metrics``: those about the server, each with the permission its module names. A day a module said
  nothing about isn't known: it is never 0, and the coverage says how many days are.
* ``listening_labels``: plays and listening time by the labels a module gave the recordings (dimension
  ``module:<module id>:<key>``); ``library_labels``: the library by them.

What a module reports is marked (``external``: its name) on every column, in the list of what can be asked and in every
answer. The datasets are only there when there is something in them for the person who asks.

Other datasets that count recordings can offer the same dimensions: :func:`dimensions` and :func:`labels_of`.
"""

from __future__ import annotations

import copy
import uuid
from collections import defaultdict
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from itertools import product
from typing import Any

from sqlalchemy import func, select, text
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import InsightsExtensionResult, Track
from sonara.services.insights import extensions
from sonara.services.insights.extensions import LABELS, VALUES, Extension
from sonara.services.insights.query import filters, periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import (
    Coverage,
    Dataset,
    Dimension,
    Item,
    Items,
    Metric,
    Plan,
    Row,
    Table,
    Value,
    register,
)
from sonara.services.insights.query.history_days import WEEKDAYS
from sonara.services.modules import manifest as mf
from sonara.services.timemachine import history
from sonara.services.timemachine.history import RecordingRow

__all__ = ["dimensions", "labels_of"]

GRAINS = ("day", "week", "month", "quarter", "year")
_Found = dict[str, dict[str, list[str]]]  # dimension → track id → its labels
FEW = 20_000  # recordings whose labels are asked for by id; for more, all of them are read


# --- numbers --------------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class _Series:
    """What a module said so far: day → value."""

    extension: Extension
    values: Mapping[str, float]
    currency: str | None
    computed_at: str


def _series(ctx: Context, extension: Extension) -> _Series:
    found = extensions.row(ctx.db, extension, ctx.user_id if extension.personal else None, VALUES)
    data = (found.data or {}) if found is not None else {}
    return _Series(extension, dict(data.get("values") or {}), data.get("currency"),
                   found.computed_at.isoformat() if found is not None else "")  # fmt: skip


class _Numbers(Dataset):
    """Numbers per day. ``server``: about the server, else about the person."""

    dynamic = True
    server = False
    dimensions = (
        Dimension("day", "Day", "time", grain="day"),
        Dimension("week", "Week", "time", grain="week"),
        Dimension("month", "Month", "time", grain="month"),
        Dimension("quarter", "Quarter", "time", grain="quarter"),
        Dimension("year", "Year", "time", grain="year"),
        Dimension("weekday", "Weekday", "cyclic", values=WEEKDAYS),
    )
    series: Mapping[str, _Series] = {}

    def for_context(self, ctx: Context) -> Dataset | None:
        usable = [e for e in extensions.offered(ctx.db, "metric") if e.personal != self.server and ctx.has(e.reader)
                  and (self.server or extensions.choice(ctx.db, ctx.user_id, e) is not None)]  # fmt: skip
        if not usable:
            return None
        mine = copy.copy(self)
        mine.series = {e.id: _series(ctx, e) for e in usable}
        mine.metrics = tuple(
            Metric(e.id, e.label, e.unit, additive=e.combine == "sum", zero=False, external=e.module_name,
                   permission=e.reader if self.server else None, description=e.description)
            for e in usable
        )  # fmt: skip
        return mine

    def check(self, ctx: Context, plan: Plan) -> None:
        found = {self.series[key].currency for key in plan.metrics} - {None}
        if len(found) > 1:
            raise ValidationFailed(
                {"metrics": [f"amounts in {' and '.join(sorted(map(str, found)))} can't be put together"]}
            )

    def estimate(self, ctx: Context, plan: Plan) -> int:
        return plan.span.days * len(plan.metrics)

    def version(self, ctx: Context) -> str:
        return ";".join(s.computed_at for s in self.series.values())

    def first_day(self, ctx: Context) -> date | None:
        days = [min(s.values) for s in self.series.values() if s.values]
        return date.fromisoformat(min(days)) if days else None

    def run(self, ctx: Context, plan: Plan) -> Table:
        groups: dict[tuple[str, ...], dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
        known: dict[str, int] = dict.fromkeys(plan.metrics, 0)
        total = 0
        day = plan.span.first
        while day <= plan.span.last:
            if filters.matches(plan.filters, lambda name, d=day: _day_value(ctx, d, name)):  # type: ignore[misc]
                total += 1
                ids = tuple(_day_value(ctx, day, key) for key in plan.dimensions)
                if all(ids[plan.dimension(key)] in only for key, only in plan.only.items()):
                    for key in plan.metrics:
                        value = self.series[key].values.get(day.isoformat())
                        if value is not None:
                            known[key] += 1
                            groups[ids][key].append(value)
            day += timedelta(days=1)
        if not plan.dimensions:
            groups.setdefault((), defaultdict(list))
        currency = next((c for key in plan.metrics if (c := self.series[key].currency) is not None), None)
        return Table(
            [Row(ids, {key: self._combined(key, found.get(key)) for key in plan.metrics}) for ids, found in groups.items()],
            coverage=[Coverage(key, n, total, "days") for key, n in known.items() if n < total], currency=currency,
        )  # fmt: skip

    def _combined(self, key: str, values: Sequence[float] | None) -> Value:
        """Days put together, in their order; None where none is known."""
        if not values:
            return None
        how = self.series[key].extension.combine
        if how == "last":
            return _short(values[-1])
        return _short(sum(values) if how == "sum" else sum(values) / len(values))


def _short(value: float) -> Value:
    return int(value) if value.is_integer() and abs(value) < 2**53 else round(value, 6)


def _day_value(ctx: Context, day: date, name: str) -> str:
    return str(day.isoweekday()) if name == "weekday" else periods.bucket(name, day, ctx.week_starts)  # type: ignore[arg-type]


class ModuleMetrics(_Numbers):
    key = "module_metrics"
    label = "Numbers from modules"
    description = "What modules you turned on report about you, day by day."


class ModuleServerMetrics(_Numbers):
    key = "module_server_metrics"
    label = "Numbers about the server from modules"
    description = "What modules report about this server, day by day."
    scope = "administrative"
    permission = mf.INSIGHTS_READERS
    server = True


register(ModuleMetrics())
register(ModuleServerMetrics())


# --- labels ----------------------------------------------------------------------------------------------------------------


def dimensions(db: Session) -> dict[str, tuple[Extension, Dimension]]:
    """The labels modules gave the library's recordings, as dimensions: ``{module:<id>:<key>: (extension, dimension)}``.
    One that has no label yet isn't there."""
    out = {}
    for extension in extensions.offered(db, "dimension"):
        found = extensions.row(db, extension, None, LABELS)
        names: dict[str, str] = ((found.data or {}).get("values") or {}) if found is not None else {}
        if names:
            values = tuple(sorted(names.items(), key=lambda item: (item[1].casefold(), item[0])))
            out[extension.id] = (extension, Dimension(
                extension.id, extension.label, "choice", values=values, overlaps=extension.multiple, subject="music",
                description=extension.description, external=extension.module_name))  # fmt: skip
    return out


def labels_of(
    db: Session, extension: Extension, ids: Collection[uuid.UUID] | None = None
) -> dict[str, list[str]]:
    """``{track id: label ids}`` (an empty list: the module has no label for it) of these recordings, or of all. One that
    isn't there hasn't been asked about yet."""
    some = ids is not None and len(ids) <= FEW
    stmt = text(
        "SELECT item.key, item.value FROM insights_extension_results r "
        "CROSS JOIN LATERAL jsonb_each(r.data -> 'items') item "
        "WHERE r.module_id = :module AND r.extension_key = :key AND r.user_id IS NULL "
        "AND r.params_hash LIKE 'labels:%' AND (CAST(:ids AS text[]) IS NULL OR item.key = ANY(CAST(:ids AS text[])))"
    )
    wanted = [str(i) for i in ids or ()] if some else None
    params = {"module": extension.module_id, "key": extension.key, "ids": wanted}
    return {track_id: list(found[1:]) for track_id, found in db.execute(stmt, params)}


class _Labelled(Dataset):
    """Recordings by their labels. ``given``: the extension behind each dimension that comes from a module."""

    dynamic = True
    has_items = True
    given: Mapping[str, Extension] = {}

    def for_context(self, ctx: Context) -> Dataset | None:
        found = dimensions(ctx.db)
        if not found:
            return None
        mine = copy.copy(self)
        mine.given = {key: extension for key, (extension, _) in found.items()}
        mine.dimensions = (*(d for _, d in found.values()), *type(self).dimensions)
        return mine

    def version(self, ctx: Context) -> str:
        table = InsightsExtensionResult
        newest = ctx.db.execute(
            select(table.module_id, table.extension_key, func.max(table.computed_at))
            .where(table.kind == "dimension").group_by(table.module_id, table.extension_key)
            .order_by(table.module_id, table.extension_key)
        )  # fmt: skip
        return ";".join(f"{m}:{k}:{at.isoformat()}" for m, k, at in newest)

    def used(self, plan: Plan) -> list[str]:
        """The labels a plan needs."""
        names = {*plan.dimensions, *filters.used_fields(plan.filters), *plan.only}
        return [key for key in self.given if key in names]

    def labels(self, ctx: Context, plan: Plan, ids: Collection[uuid.UUID]) -> dict[str, dict[str, list[str]]]:
        return {key: labels_of(ctx.db, self.given[key], ids) for key in self.used(plan)}


def _matches(node: Mapping[str, Any] | None, values_of: Callable[[str], Sequence[str]]) -> bool:
    """:func:`filters.matches` for things that can have several values: "is" asks whether one of them is it."""
    if not node:
        return True
    if "all" in node:
        return all(_matches(child, values_of) for child in node["all"])
    if "any" in node:
        return any(_matches(child, values_of) for child in node["any"])
    if "not" in node:
        return not _matches(node["not"], values_of)
    found, op = values_of(str(node["field"])), str(node["op"])
    if op in ("empty", "not_empty"):
        return (not found) == (op == "empty")
    if op in ("ne", "not_in"):
        wanted = node["value"] if op == "not_in" else [node["value"]]
        return not any(v in wanted for v in found)
    return any(filters.matches({**node}, lambda _, v=value: v) for value in found)  # type: ignore[misc]


@dataclass
class _Sum:
    plays: int = 0
    listened_ms: int = 0
    keys: set[str] | None = None


class ListeningLabels(_Labelled):
    key = "listening_labels"
    label = "Listening by labels from modules"
    description = "Plays and listening time by the groups a module sorted the tracks into."
    listening = True
    evidence = "plays"
    metrics = (
        Metric("plays", "Plays"),
        Metric("listened_ms", "Listening time", "ms"),
        # a track that is played in two months counts in both
        Metric(
            "recordings",
            "Different tracks",
            additive=False,
            zero=True,
            description="How many different tracks you played.",
        ),
    )
    dimensions = (
        Dimension("month", "Month", "time", grain="month"),
        Dimension("quarter", "Quarter", "time", grain="quarter"),
        Dimension("year", "Year", "time", grain="year"),
    )

    def _pieces(self, ctx: Context, plan: Plan) -> Iterator[tuple[date, date]]:
        """The whole period, or its months when the question tells them apart."""
        used = {*plan.dimensions, *filters.used_fields(plan.filters)}
        if not used & set(GRAINS):
            yield plan.span.first, plan.span.last
            return
        for month in periods.buckets("month", plan.span.first, plan.span.last):
            first, last = periods.bucket_span("month", month)
            yield max(first, plan.span.first), min(last, plan.span.last)

    def estimate(self, ctx: Context, plan: Plan) -> int:
        return sum(1 for _ in self._pieces(ctx, plan)) * 5_000

    def _found(
        self, ctx: Context, plan: Plan
    ) -> Iterator[tuple[RecordingRow, Callable[[str], Sequence[str]], bool]]:
        """Each recording of each piece that matches, with its values, and whether it is hidden from the person."""
        for first, last in self._pieces(ctx, plan):
            rows = history.recordings(ctx.db, ctx.history, first, last, played_only=False)
            library = history.visible_rows(ctx.db, ctx.history, rows).tracks
            labels = self.labels(ctx, plan, list(library))
            for found in rows:
                hidden = (
                    found.track_id is not None
                    and found.track_id not in library
                    and ctx.history.restrictions.active
                )

                def values_of(
                    name: str, r: RecordingRow = found, day: date = first, given: _Found = labels
                ) -> Sequence[str]:
                    if name in given:
                        return given[name].get(str(r.track_id), ())
                    return (periods.bucket(name, day, ctx.week_starts),)  # type: ignore[arg-type]

                if hidden or _matches(plan.filters, values_of):
                    yield found, values_of, hidden

    def run(self, ctx: Context, plan: Plan) -> Table:
        groups: dict[tuple[str | None, ...], _Sum] = defaultdict(_Sum)
        if not plan.dimensions:
            groups[()] = _Sum()
        known, total, hidden = dict.fromkeys(self.used(plan), 0), 0, set()
        for found, values_of, out_of_sight in self._found(ctx, plan):
            if out_of_sight:
                hidden.add(found.key)
                continue
            total += found.plays
            for key in known:
                known[key] += found.plays if values_of(key) else 0
            for ids in product(*((values_of(key) or (None,)) for key in plan.dimensions)):
                if all(ids[plan.dimension(key)] in only for key, only in plan.only.items()):
                    group = groups[ids]
                    group.plays += found.plays
                    group.listened_ms += found.listened_ms
                    if found.plays:
                        group.keys = (group.keys or set()) | {found.key}
        rows = [
            Row(ids, {key: {"plays": g.plays, "listened_ms": g.listened_ms, "recordings": len(g.keys or ())}[key]
                      for key in plan.metrics})
            for ids, g in groups.items()
        ]  # fmt: skip
        coverage = [Coverage(key, n, total, "plays") for key, n in known.items() if n < total]
        return Table(rows, coverage=coverage, hidden=len(hidden))

    def items(self, ctx: Context, plan: Plan) -> Items:
        rows: dict[str, RecordingRow] = {}
        hidden = set()
        for found, _, out_of_sight in self._found(ctx, plan):
            if out_of_sight:
                hidden.add(found.key)
            elif found.key in rows:
                rows[found.key].merge(found)
            else:
                rows[found.key] = found
        ordered = sorted(rows.values(), key=lambda r: (-r.plays, -r.listened_ms, r.key))
        there = history.visible_rows(ctx.db, ctx.history, ordered).tracks
        page = _page(ordered, plan)
        return Items([Item(r.key, str(r.track_id) if r.track_id in there else None, r.title, r.artist, r.album,
                           {"plays": r.plays, "listened_ms": r.listened_ms}) for r in page], len(ordered), len(hidden))  # fmt: skip


class LibraryLabels(_Labelled):
    key = "library_labels"
    label = "Library by labels from modules"
    description = "The tracks of the library by the groups a module sorted them into."
    scope = "library"
    timeless = True
    metrics = (
        Metric("tracks", "Tracks", description="Tracks in the library."),
        Metric("duration_ms", "Length", "ms", description="How long these tracks are together."),
    )

    def estimate(self, ctx: Context, plan: Plan) -> int:
        return ctx.db.scalar(select(func.count()).select_from(Track).where(Track.deleted_at.is_(None))) or 0

    def _found(
        self, ctx: Context, plan: Plan
    ) -> Iterator[tuple[uuid.UUID, int | None, Mapping[str, Sequence[str]]]]:
        rows = ctx.db.execute(select(Track.id, Track.duration_ms).where(Track.deleted_at.is_(None))).all()
        labels = self.labels(ctx, plan, [r.id for r in rows])
        for track_id, length in rows:
            values = {key: found.get(str(track_id), ()) for key, found in labels.items()}
            if _matches(plan.filters, lambda name, v=values: v.get(name, ())):  # type: ignore[misc]
                yield track_id, length, values

    def run(self, ctx: Context, plan: Plan) -> Table:
        groups: dict[tuple[str | None, ...], dict[str, int]] = defaultdict(
            lambda: {"tracks": 0, "duration_ms": 0}
        )
        if not plan.dimensions:
            groups[()]
        known, total, timed = dict.fromkeys(self.used(plan), 0), 0, 0
        for _, length, values in self._found(ctx, plan):
            total += 1
            timed += length is not None
            for key in known:
                known[key] += bool(values[key])
            for ids in product(*((values[key] or (None,)) for key in plan.dimensions)):
                if all(ids[plan.dimension(key)] in only for key, only in plan.only.items()):
                    groups[ids]["tracks"] += 1
                    groups[ids]["duration_ms"] += length or 0
        coverage = [Coverage(key, n, total, "tracks") for key, n in known.items() if n < total]
        if "duration_ms" in plan.metrics and timed < total:
            coverage.append(Coverage("duration_ms", timed, total, "tracks"))
        return Table(
            [Row(ids, {k: g[k] for k in plan.metrics}) for ids, g in groups.items()], coverage=coverage
        )

    def items(self, ctx: Context, plan: Plan) -> Items:
        found = sorted(track_id for track_id, _, _ in self._found(ctx, plan))
        return Items([Item(f"t:{i}", str(i), None) for i in _page(found, plan)], len(found))


def _page[T](found: Iterable[T], plan: Plan) -> list[T]:
    everything = list(found)
    return (
        everything[plan.offset :]
        if plan.limit is None
        else everything[plan.offset : plan.offset + plan.limit]
    )


register(ListeningLabels())
register(LibraryLabels())
