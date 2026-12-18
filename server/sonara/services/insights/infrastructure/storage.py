"""The datasets ``storage`` (what takes up space now) and ``storage_days`` (how that changed), both from the sizes
``metrics.daily`` writes once a day (:mod:`sonara.services.storage.sizes`, which defines logical and physical size and every kind of
data).

These are sizes by what something is. How much is on a storage location, whatever it is, is ``used_bytes`` on the storage
pages. The two describe the same bytes, so they are never added together."""

from __future__ import annotations

import uuid
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any

from sqlalchemy import func, select

from sonara.models import StorageCategoryDay
from sonara.services.insights.infrastructure.cells import DAY_WEEK_MONTH, DAYS
from sonara.services.insights.infrastructure.names import Places, labels_for
from sonara.services.insights.query import filters, periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import (
    Coverage,
    Dataset,
    Dimension,
    Label,
    Metric,
    Plan,
    Row,
    Table,
    Value,
    register,
)
from sonara.services.insights.query.periods import Span
from sonara.services.storage import sizes

__all__ = ["CATEGORIES", "LAST_KNOWN_DAYS", "Series", "Storage", "StorageDays", "series"]

CATEGORIES = (
    ("audio", "Music"),
    ("audio_held", "Audio outside the library"),
    ("video", "Music videos"),
    ("artwork", "Covers and artist images"),
    ("replica", "Other copies"),
    ("variant", "Stored streaming variants"),
    ("media_cache", "Copies of remote files"),
    ("transcode_cache", "Converted files"),
    ("staging", "Work in progress"),
    ("quality_backup", "Backups of replaced audio"),
    ("vault", "Vault"),
    ("backup", "Database backups"),
    ("export", "Exports"),
    ("database", "Database"),
)
PLACES = (
    Dimension("location", "Storage location", "entity", entity="storage_location"),
    Dimension("provider", "Storage provider", "entity", entity="storage_provider"),
    Dimension("backend", "Kind of storage"),
)
CATEGORY = Dimension("category", "Kind of data", "choice", values=CATEGORIES)
LAST_KNOWN_DAYS = 31  # a folder there was no time to measure counts with its last size for this long

Key = tuple[str, uuid.UUID | None]


@dataclass(frozen=True)
class Size:
    """One kind of data on one location on one measured day. ``bytes`` None: never measured."""

    category: str
    location_id: uuid.UUID | None
    bytes: int | None
    objects: int | None


class Series:
    """The measured sizes of some weeks, and what is known on any day of them."""

    def __init__(self, rows: Iterable[dict[str, Any]]) -> None:
        self.by_day: dict[date, dict[Key, tuple[int | None, int | None]]] = defaultdict(dict)
        for row in rows:
            self.by_day[row["day"]][(row["category"], row["location_id"])] = (row["bytes"], row["objects"])
        self.days = sorted(self.by_day)

    def last_day(self, on: date, since: date | None = None) -> date | None:
        """The last measured day up to ``on`` (and not before ``since``)."""
        found = next((d for d in reversed(self.days) if d <= on), None)
        return found if found is not None and (since is None or found >= since) else None

    def on(self, day: date) -> list[Size]:
        """The sizes of a measured day; what couldn't be measured then counts with its last known size."""
        return [
            Size(key[0], key[1], *(found if found[0] is not None else self._before(key, day)))
            for key, found in self.by_day[day].items()
        ]

    def _before(self, key: Key, day: date) -> tuple[int | None, int | None]:
        for earlier in reversed([d for d in self.days if day - timedelta(days=LAST_KNOWN_DAYS) <= d < day]):
            found = self.by_day[earlier].get(key)
            if found is not None and found[0] is not None:
                return found
        return None, None


def series(ctx_or_db: Any, since: date, until: date) -> Series:
    db = getattr(ctx_or_db, "db", ctx_or_db)
    return Series(sizes.days(db, since - timedelta(days=LAST_KNOWN_DAYS), until))


def _coverage(found: list[Size]) -> list[Coverage]:
    kinds = {s.category for s in found}
    unknown = {s.category for s in found if s.bytes is None}
    return [Coverage("bytes", len(kinds) - len(unknown), len(kinds), "kinds of data")] if unknown else []


def _add_up(found: list[Size]) -> dict[str, Value]:
    known = [s for s in found if s.bytes is not None]
    if not known:
        return {"bytes": None, "library_bytes": None, "files": None}
    counted = [s.objects for s in known if s.objects is not None]
    return {
        "bytes": sum(s.bytes or 0 for s in known),
        "library_bytes": sum(s.bytes or 0 for s in known if s.category in sizes.LOGICAL),
        "files": sum(counted) if counted else None,
    }


def _labels(ctx: Context, plan: Plan, places: Places, found: Iterable[Size]) -> dict[tuple[str, str], Label]:
    labels = places.labels()
    if "location" in plan.dimensions:
        ids = {places.of(s.location_id).location for s in found}
        labels |= labels_for(ctx, "location", "storage_location", ids, "Removed location")
    return labels


class Storage(Dataset):
    key = "storage"
    label = "Storage"
    description = "What takes up space now, by kind of data and by place, as it was measured last."
    permission = "storage.manage"
    scope = "administrative"
    timeless = True
    cache_ttl_s = 300
    metrics = (
        Metric("bytes", "Size", "bytes", description="Everything Sonara stores, every copy of it."),
        Metric("library_bytes", "Library size", "bytes", description="The music and videos of the library, each file once."),
        Metric("files", "Files", description="The database has none."),
    )  # fmt: skip
    dimensions = (CATEGORY, *PLACES)

    def version(self, ctx: Context) -> str:
        return str(ctx.db.scalar(select(func.max(StorageCategoryDay.measured_at))))

    def run(self, ctx: Context, plan: Plan) -> Table:
        day = ctx.db.scalar(select(func.max(StorageCategoryDay.day)))
        if day is None:
            return Table([] if plan.dimensions else [Row((), dict.fromkeys(plan.metrics))])
        places, groups = Places(ctx.db), defaultdict(list)
        matching = []
        for size in series(ctx, day, day).on(day):
            keys = {"category": size.category, **places.keys(size.location_id)}
            if not filters.matches(plan.filters, keys.get):
                continue
            ids = tuple(keys[d] for d in plan.dimensions)
            if any(ids[plan.dimension(d)] not in only for d, only in plan.only.items()):
                continue
            matching.append(size)
            groups[ids].append(size)
        if not plan.dimensions:
            groups.setdefault((), [])
        rows = [Row(ids, {m: _add_up(found)[m] for m in plan.metrics}) for ids, found in groups.items()]
        return Table(rows, coverage=_coverage(matching), labels=_labels(ctx, plan, places, matching),
                     data_through=day.isoformat())  # fmt: skip


class StorageDays(Dataset):
    """At the end of each day, week or month: the last measurement in it. Without a grouping by time: at the end of the
    period."""

    key = "storage_days"
    label = "Storage over time"
    description = "How what is stored grew: sizes at the end of each day, week or month. Days are UTC days."
    permission = "storage.manage"
    scope = "administrative"
    recorded = True
    cache_ttl_s = 300
    metrics = (
        Metric("bytes", "Size", "bytes", additive=False, description="Everything Sonara stores, at the end of each step."),
        Metric("library_bytes", "Library size", "bytes", additive=False,
               description="The music and videos of the library, each file once, at the end of each step."),
        Metric("files", "Files", additive=False, description="At the end of each step. The database has none."),
        Metric("growth_bytes", "Growth", "bytes", zero=False,
               description="Size at the end of a step less the size before it."),
    )  # fmt: skip
    # filtering by a day would leave a step without its end, so time is only the period's
    dimensions = (
        *(Dimension(d.key, d.label, "time", grain=d.grain, filterable=False) for d in DAY_WEEK_MONTH),
        CATEGORY,
        *PLACES,
    )

    def version(self, ctx: Context) -> str:
        return str(ctx.db.scalar(select(func.max(StorageCategoryDay.measured_at))))

    def first_day(self, ctx: Context) -> date | None:
        return ctx.db.scalar(select(func.min(StorageCategoryDay.day)))

    def settled(self, ctx: Context, span: Span) -> bool:
        last = ctx.db.scalar(select(func.max(StorageCategoryDay.day)))
        return last is not None and span.last < last

    def run(self, ctx: Context, plan: Plan) -> Table:
        time = next((d for d in plan.dimensions if d in DAYS), None)
        others = [d for d in plan.dimensions if d not in DAYS]
        measured, places = series(ctx, plan.span.first, plan.span.last), Places(ctx.db)

        def matching(day: date) -> dict[tuple[str | None, ...], list[Size]]:
            groups: dict[tuple[str | None, ...], list[Size]] = defaultdict(list)
            for size in measured.on(day):
                keys = {"category": size.category, **places.keys(size.location_id)}
                ids = tuple(keys[d] for d in others)
                if filters.matches(plan.filters, keys.get) and all(
                    keys[d] in only for d, only in plan.only.items()
                ):
                    groups[ids].append(size)
            return groups

        rows, seen = [], []
        for bucket, days in self._steps(ctx, plan.span, time, measured):
            start = matching(days[0]) if "growth_bytes" in plan.metrics else {}
            end = matching(days[1])
            seen += [s for found in end.values() for s in found]
            for ids in {*end, *start}:
                values = _add_up(end.get(ids, []))
                values["growth_bytes"] = _growth(start.get(ids, []), end.get(ids, []))
                place = iter(ids)
                row = tuple(bucket if d == time else next(place) for d in plan.dimensions)
                rows.append(Row(row, {m: values[m] for m in plan.metrics}))
        if not plan.dimensions and not rows:
            rows = [Row((), dict.fromkeys(plan.metrics))]
        last = measured.last_day(plan.span.last)
        late = measured.last_day(plan.span.last, plan.span.first) is None or self._late(ctx, plan.span)
        return Table(rows, coverage=_coverage(_last_of(seen)), labels=_labels(ctx, plan, places, seen),
                     data_through=last.isoformat() if last else None,
                     warnings=("before_recording",) if late else ())  # fmt: skip

    def _late(self, ctx: Context, span: Span) -> bool:
        first = self.first_day(ctx)
        return first is None or first > span.first

    def _steps(self, ctx: Context, span: Span, time: str | None, measured: Series) -> Iterable[Any]:
        """``(bucket, (the day before it, its last day))``, both measured days. The very first step starts with its own
        first measurement: what was there before it isn't known."""
        inside = [d for d in measured.days if span.first <= d <= span.last]
        steps: dict[str | None, list[date]] = {}
        for day in inside:
            bucket = periods.bucket(DAYS[time], day, ctx.week_starts) if time is not None else None
            steps.setdefault(bucket, []).append(day)
        for bucket, days in steps.items():
            before = measured.last_day(days[0] - timedelta(days=1))
            yield bucket, (before or days[0], days[-1])


def _growth(before: list[Size], after: list[Size]) -> Value:
    """Added up over what is known on both days: something measured for the first time hasn't grown by its whole size."""
    then = {(s.category, s.location_id): s.bytes for s in before}
    now = {(s.category, s.location_id): s.bytes for s in after}
    changes = []
    for key in {*then, *now}:
        old, new = then.get(key, 0), now.get(key, 0)  # not listed: there was none of it
        if old is not None and new is not None:
            changes.append(new - old)
    return sum(changes) if changes else None


def _last_of(found: list[Size]) -> list[Size]:
    """One per kind and place: what isn't known at all in the whole period."""
    by: dict[Key, Size] = {}
    for size in found:
        key = (size.category, size.location_id)
        if key not in by or by[key].bytes is None:
            by[key] = size
    return list(by.values())


register(Storage())
register(StorageDays())
