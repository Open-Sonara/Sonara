"""The dataset ``growth``: how the library became what it is (spec 58.21).

Two things that look alike and aren't:

* **Added** and **still here** come from the day each of today's tracks was added. They go back to the beginning, but tracks
  that were removed since aren't in them, so the past looks smaller than it was. They are marked ``incomplete`` for it.
* Everything else is **what was counted then**, from the day's row of ``library_snapshots``. It starts with the first day
  that was counted, and before it there is no number: nobody wrote it down.

A week or month has the number of its last day that was counted. Days of the second kind are UTC days, as they are stored.
People with library restrictions get the first kind only: what was counted is the whole library's.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from datetime import date
from typing import Any, cast

from sqlalchemy import BigInteger, Float, and_, exists, func, literal, literal_column, select, true
from sqlalchemy.dialects.postgresql import distinct_on

from sonara.core.errors import ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, LibrarySnapshot, Track
from sonara.services.insights.library import items as lists
from sonara.services.insights.library import snapshots
from sonara.services.insights.library.checks import Reader
from sonara.services.insights.query import filters, periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import (
    Coverage,
    Dataset,
    Dimension,
    Field,
    Item,
    Items,
    Metric,
    Plan,
    Row,
    Table,
    Value,
    register,
)
from sonara.services.insights.query.periods import Grain

__all__ = ["Growth"]

# where each number is in a day's snapshot
_STORED: dict[str, tuple[str, str]] = {
    "tracks": ("totals", "tracks"), "albums": ("totals", "albums"), "artists": ("totals", "artists"),
    "duration_ms": ("totals", "duration_ms"), "size": ("files", "bytes"), "files": ("files", "count"),
    "score": ("health", "score"),
}  # fmt: skip
_LIVE = ("added", "still_here")
_ORDER: tuple[str, ...] = periods.GRAINS  # the shortest first


class Growth(Dataset):
    key = "growth"
    label = "Growth of the library"
    description = "How many tracks were added, and how large the library was on each day that was counted."
    scope = "library"
    has_items = True
    tiebreak = None
    metrics = (
        Metric("added", "Added", basis="incomplete",
               description="Tracks by the day they were added, as far as they are still here."),
        Metric("still_here", "Tracks still here", additive=False, basis="incomplete"),
        Metric("tracks", "Tracks", additive=False, definition="library_tracks"),
        Metric("albums", "Albums", additive=False, description="Different albums with at least one track."),
        Metric("artists", "Artists", additive=False, description="Different artists, also those only featured."),
        Metric("duration_ms", "Length", "ms", additive=False, description="How long it takes to play all tracks once."),
        Metric("files", "Files", additive=False, description="Audio files that were there."),
        Metric("size", "Size", "bytes", additive=False, definition="library_size"),
        Metric("score", "Completeness", "score", additive=False, definition="completeness"),
    )  # fmt: skip
    dimensions = tuple(Dimension(grain, grain.capitalize(), "time", grain=grain) for grain in periods.GRAINS)
    fields = (Field("folder", "Library folder", "entity", entity="library_root", ops=("eq",)),)

    def estimate(self, ctx: Context, plan: Plan) -> int:
        from sonara.services.insights.library import source

        return source.library_size(ctx.db) if set(plan.metrics) & set(_LIVE) else plan.span.days

    def version(self, ctx: Context) -> str:
        return f"{snapshots.generation()}:{utcnow().date()}"

    def first_day(self, ctx: Context) -> date | None:
        known = [ctx.db.scalar(select(func.min(_added_on(ctx))).where(Track.available.is_(True)))]
        if not snapshots.restricted(ctx.db):
            known.append(
                ctx.db.scalar(select(func.min(LibrarySnapshot.day)).where(LibrarySnapshot.root_id.is_(None)))
            )
        return min((day for day in known if day is not None), default=None)

    def check(self, ctx: Context, plan: Plan) -> None:
        if len(plan.dimensions) > 1:
            raise ValidationFailed(
                {"dimensions": ["choose one step: days, weeks, months, quarters or years"]}
            )
        _folder(plan.filters)
        for grain in plan.dimensions:
            shorter = [g for g in _steps_of(plan) if _ORDER.index(g) < _ORDER.index(grain)]
            if shorter:
                raise ValidationFailed({"filters": [f"a {grain} can't be chosen by {shorter[0]}"]})

    def run(self, ctx: Context, plan: Plan) -> Table:
        # a question without steps that chooses some ("only March") is counted in those steps and put together
        step = plan.dimensions[0] if plan.dimensions else next(iter(_steps_of(plan)), None)
        folder = _folder(plan.filters)
        values: dict[str | None, dict[str, Value]] = {
            bucket: dict.fromkeys(plan.metrics) for bucket in self._buckets(ctx, plan, step)
        }
        if set(plan.metrics) & set(_LIVE):
            running, added = self._added(ctx, plan, step, folder)
            for bucket, row in values.items():
                here = added.get(bucket, 0)
                running += here
                row.update({k: v for k, v in (("added", here), ("still_here", running)) if k in row})
        stored = [m for m in plan.metrics if m in _STORED]
        coverage: list[Coverage] = []
        if stored and not snapshots.restricted(ctx.db):
            coverage = self._stored(ctx, plan, step, folder, stored, values)
        shown = {
            b: v for b, v in values.items() if filters.matches(plan.filters, _value_of(ctx, plan, step, b))
        }
        if plan.dimensions:
            return Table([Row((b,), v) for b, v in shown.items()], coverage=coverage)
        whole: dict[str, Value] = {}
        for metric in plan.metrics:
            known = [row[metric] for row in shown.values() if row[metric] is not None]
            whole[metric] = sum(n or 0 for n in known) if metric == "added" else known[-1] if known else None
        return Table([Row((), whole)], coverage=coverage)

    def _buckets(self, ctx: Context, plan: Plan, grain: Any) -> list[str | None]:
        if grain is None:
            return [None]
        first = max(plan.span.first, self.first_day(ctx) or plan.span.first)
        return list(periods.buckets(grain, first, plan.span.last, ctx.week_starts))

    def _added(
        self, ctx: Context, plan: Plan, grain: Any, folder: uuid.UUID | None
    ) -> tuple[int, dict[str | None, int]]:
        """How many of today's tracks are older than the period, and how many were added in each bucket of it."""
        day = _added_on(ctx)
        here = [Track.available.is_(True), *_inside(folder)]
        older = ctx.db.scalar(select(func.count()).select_from(Track).where(*here, day < plan.span.first))
        bucket = literal("") if grain is None else periods.bucket_sql(grain, day, ctx.week_starts)
        rows = ctx.db.execute(
            select(bucket.label("bucket"), func.count()).select_from(Track)
            .where(*here, day >= plan.span.first, day <= plan.span.last).group_by("bucket")
        )  # fmt: skip
        return int(older or 0), {(where if grain is not None else None): int(n) for where, n in rows}

    def _stored(
        self, ctx: Context, plan: Plan, grain: Any, folder: uuid.UUID | None, wanted: list[str],
        values: dict[str | None, dict[str, Value]],
    ) -> list[Coverage]:  # fmt: skip
        """Fills in what was counted on the last day of each bucket. Sections of one day come from different jobs, so each
        one has a last day of its own."""
        kept, coverage = LibrarySnapshot, []
        days = [
            kept.root_id.is_(None) if folder is None else kept.root_id == folder,
            kept.day <= plan.span.last,
        ]
        bucket = (
            literal("") if grain is None else periods.bucket_sql(grain, kept.day.expression, ctx.week_starts)
        )
        for section in dict.fromkeys(_STORED[m][0] for m in wanted):
            keys = [m for m in wanted if _STORED[m][0] == section]
            numbers = [
                kept.data[section][_STORED[m][1]].astext.cast(Float if m == "score" else BigInteger)
                for m in keys
            ]
            there = [*days, kept.data.has_key(section)]
            first, counted = ctx.db.execute(
                select(func.min(kept.day), func.count().filter(kept.day >= plan.span.first)).where(*there)
            ).one()
            if first is not None:
                asked = (plan.span.last - max(first, plan.span.first)).days + 1
                coverage += [
                    Coverage(m, int(counted), max(asked, int(counted)), "days", since=first) for m in keys
                ]
            rows = ctx.db.execute(
                select(bucket.label("bucket"), *numbers).ext(distinct_on(literal_column("bucket")))
                .where(*there, kept.day >= plan.span.first).order_by("bucket", kept.day.desc())
            )  # fmt: skip
            for where, *found in rows:
                at = None if grain is None else where
                if at in values:
                    values[at].update(zip(keys, found, strict=True))
        return coverage

    def items(self, ctx: Context, plan: Plan) -> Items:
        """What was added in the period."""
        day = _added_on(ctx)
        where = [day >= plan.span.first, day <= plan.span.last, *_inside(_folder(plan.filters))]

        def one(leaf: dict[str, Any]) -> Any:
            if leaf["field"] == "folder":
                return true()
            bucket = periods.bucket_sql(leaf["field"], day, ctx.week_starts)
            return filters.column_sql(bucket, str(leaf["op"]), leaf["value"])

        condition = and_(*where, filters.compile_sql(plan.filters, one))
        reader = Reader(ctx.db, ctx.user, now=ctx.now)
        found = lists.listing(reader, condition, limit=plan.limit or 50, offset=plan.offset)
        return Items(
            [Item(str(f.id), str(f.id), None, values={"size": f.size_bytes}) for f in found.found],
            found.total,
        )


def _added_on(ctx: Context) -> Any:
    """The day a track was added, in the person's time."""
    return func.date(func.timezone(ctx.tz, Track.added_at))


def _folder(node: dict[str, Any] | None) -> uuid.UUID | None:
    """The one library folder that is asked for. Folders overlap and are counted one by one, so there is no answer for
    two of them, nor for "all but this one"."""
    found = [leaf for leaf in filters.leaves(node) if leaf["field"] == "folder"]
    if not found:
        return None
    parts = [node] if node and "field" in node else (node or {}).get("all", [])
    if len(found) > 1 or found[0] not in parts:
        raise ValidationFailed({"filters": ["choose one library folder, beside the other conditions"]})
    return uuid.UUID(str(found[0]["value"]))


def _inside(folder: uuid.UUID | None) -> list[Any]:
    if folder is None:
        return []
    file = AudioFile.__table__
    return [
        exists().where(
            file.c.track_id == Track.id, file.c.library_root_id == folder, file.c.status == "present"
        )
    ]


def _steps_of(plan: Plan) -> list[str]:
    """The steps a filter chooses by, the shortest first."""
    used = filters.used_fields(plan.filters)
    return [grain for grain in _ORDER if grain in used]


def _value_of(ctx: Context, plan: Plan, step: Any, bucket: str | None) -> Callable[[str], Any]:
    """What a row has for a filter's field. Its first day says which longer step it is in; the folder was dealt with
    before."""

    def value(field: str) -> Any:
        if field == "folder":
            return next(leaf["value"] for leaf in filters.leaves(plan.filters) if leaf["field"] == "folder")
        assert bucket is not None
        first = periods.bucket_span(step, bucket)[0]
        return periods.bucket(cast(Grain, field), first, ctx.week_starts)

    return value


register(Growth())
