"""Answering a question (decisions §8): what every dataset has in common.

:func:`run` checks the question (:func:`prepare`), looks for a cached answer, refuses or hands on what is too big, and
otherwise counts inside a **read-only** stretch of the transaction with a time limit (:func:`read_only`), as the person
who asks: their library restrictions and their choice about imported history apply to every number and every name.

What ``result.py`` adds to what a dataset counts: totals, the comparison with an earlier period, ranks and their change,
"Other", missing days, names and the filter that leads to what is behind a row.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Any, Literal

from psycopg import errors as pg_errors
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session

from sonara.core import cache
from sonara.core.errors import QueryTooHeavy, ValidationFailed
from sonara.models import User
from sonara.services import imported_history
from sonara.services.insights import config, registry
from sonara.services.insights.query import datasets, filters, periods, refs
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Dataset, Dimension, Items, Label, Metric, Permission, Plan
from sonara.services.insights.query.periods import Span
from sonara.services.insights.query.schema import DEFAULT_LIMIT, InsightsQuery, ItemsRequest, Period
from sonara.services.insights.scope import as_person, restriction_signature
from sonara.services.timemachine import periods as timemachine_periods
from sonara.services.timemachine import preferences as timemachine_preferences

__all__ = [
    "JOB_TIMEOUT_S",
    "MAX_BUCKETS",
    "MAX_COST",
    "Prepared",
    "answer",
    "available",
    "before_history",
    "check",
    "checked_filters",
    "context",
    "forget",
    "items",
    "prepare",
    "read_only",
    "run",
    "span_for",
    "too_heavy",
    "within",
]

MAX_COST = 1_500_000  # rows a request may read (about); more becomes a job
MAX_BUCKETS = 1_000  # days, weeks… in one answer
JOB_TIMEOUT_S = 120
SETTLED_TTL_S = 7 * 86400
CACHE = "insights"


# --- preparing ------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Prepared:
    """A question that has been checked: it makes sense, and this person may ask it."""

    ctx: Context
    query: InsightsQuery
    dataset: Dataset
    metrics: tuple[Metric, ...]
    dimensions: tuple[Dimension, ...]
    filters: dict[str, Any] | None
    span: Span
    earlier: Span | None
    sort: tuple[tuple[str, str], ...]
    ranked: (
        int | None
    )  # the dimension whose values are ranked and limited (None: all have an order of their own)
    limit: int
    extra: tuple[str, ...] = ()  # metrics counted along: enough data to compare, what decides ties

    @property
    def keys(self) -> tuple[str, ...]:
        return tuple(m.key for m in self.metrics)

    @property
    def permissions(self) -> list[str]:
        """What somebody needs to open the stored answer, besides being allowed to play music."""
        ds, spec = self.dataset, self.dataset.filter_fields()
        used: list[Permission | None] = [ds.permission, *(m.permission for m in self.metrics)]
        used += [d.permission for d in self.dimensions]
        used += [spec[name].permission for name in filters.used_fields(self.filters)]
        found = set()
        for permission in used:
            options = (permission,) if isinstance(permission, str) else permission or ()
            held = next((p for p in options if self.ctx.has(p)), None)
            if held is not None and held != datasets.READ:
                found.add(held)
        return sorted(found)

    def plan(self, **changes: Any) -> Plan:
        base = Plan(metrics=(*self.keys, *self.extra), dimensions=tuple(d.key for d in self.dimensions),
                    span=self.span, filters=self.filters, sort=self.sort)  # fmt: skip
        return replace(base, **changes)


def context(
    db: Session,
    user: User,
    *,
    via_key: bool = False,
    background: bool = False,
    now: datetime | None = None,
    before_counting: Callable[[], None] | None = None,
) -> Context:
    limit = JOB_TIMEOUT_S if background else config.settings(db).query_timeout_s
    return Context(
        db,
        user,
        via_key=via_key,
        background=background,
        now=now,
        timeout_s=limit,
        before_counting=before_counting,
    )


def _dataset(ctx: Context, key: str) -> Dataset:
    ds = datasets.get(key)
    if ds is None:
        known = ", ".join(d.key for d in datasets.all_datasets() if ctx.has(d.permission))
        raise ValidationFailed({"dataset": [f"there is no data called {key!r}; there are {known}"]})
    ctx.require(ds.permission, ds.label)
    mine = ds.for_context(ctx)
    if mine is None:
        raise ValidationFailed({"dataset": [f"{ds.label}: there is nothing for you yet"]})
    return mine


def _named(
    ctx: Context, ds: Dataset, kind: Literal["metrics", "dimensions"], keys: Sequence[str]
) -> list[Any]:
    known: Sequence[Any] = getattr(ds, kind)
    found = []
    for index, key in enumerate(keys):
        item = next((i for i in known if i.key == key), None)
        if item is None:
            names = ", ".join(i.key for i in known if ctx.has(i.permission)) or "none"
            raise ValidationFailed({f"{kind}[{index}]": [f"{ds.label} has no {key!r}; there are {names}"]})
        found.append(item)
    return found


def _calendar(period: Period) -> bool:
    """A Time Machine period that is only dates (it needs nobody's listening)."""
    kind = (period.spec or "").partition(":")[0].strip().lower()
    return kind in ("day", "week", "month", "season", "year", "decade", "range")


def span_for(ctx: Context, ds: Dataset | None, period: Period, *, field: str = "period") -> Span:
    """The person's days of a period. ``ds`` says where "all time" starts (None: with their listening)."""
    allowed = ds is None or ds.listening or _calendar(period)
    return periods.resolve(
        period,
        today=ctx.today,
        week_starts=ctx.week_starts,
        first_day=lambda: ctx.first_day if ds is None else ds.first_day(ctx),
        spec=(lambda spec: timemachine_periods.resolve(ctx.db, ctx.history, spec)) if allowed else None,
        field=field,
    )


def _earlier(ctx: Context, ds: Dataset, query: InsightsQuery, span: Span) -> Span | None:
    if query.compare is None:
        return None
    if ds.timeless:
        raise ValidationFailed({"compare": [f"{ds.label} is as it is now, there is no earlier period"]})
    if isinstance(query.compare, Period):
        return periods.earlier(span, span_for(ctx, ds, query.compare, field="compare"))
    return periods.earlier(span, query.compare)


def _filters(ctx: Context, ds: Dataset, raw: dict[str, Any] | None, dims: Iterable[Dimension]) -> Any:
    """The checked filter tree. People and music are never combined: nobody sees what another person plays
    (decisions §2)."""
    spec = ds.filter_fields()
    node = filters.normalize(raw, spec, listed=[f.key for f in spec.values() if ctx.has(f.permission)])
    used = sorted(filters.used_fields(node))
    for name in used:
        ctx.require(spec[name].permission, spec[name].label)
    if {"music", "person"} <= {d.subject for d in dims} | {spec[name].subject for name in used}:
        message = "people can't be combined with music: what somebody plays is private"
        raise ValidationFailed({"dimensions": [message]})
    return node


def checked_filters(ctx: Context, dataset: str, raw: dict[str, Any] | None) -> dict[str, Any] | None:
    """A filter tree on its own (a saved filter, a dashboard's), checked for a dataset and for what this person may
    use. Its ids aren't looked up: ``refs.require`` does that when it's saved, ``refs.missing`` when it's read."""
    found: dict[str, Any] | None = _filters(ctx, _dataset(ctx, dataset), raw, ())
    return found


def _sort(
    query: InsightsQuery, metrics: Sequence[Metric], dims: Sequence[Dimension]
) -> tuple[tuple[str, str], ...]:
    allowed = [*(m.key for m in metrics), *(d.key for d in dims)]
    for index, sort in enumerate(query.sort):
        if sort.by not in allowed:
            message = f"sort by something the query has: {', '.join(allowed)}"
            raise ValidationFailed({f"sort[{index}].by": [message]})
    return tuple((s.by, s.direction) for s in query.sort)


def _check_buckets(dims: Sequence[Dimension], span: Span) -> None:
    for dim in dims:
        if dim.grain is None:
            continue
        per = {"day": 1, "week": 7, "month": 30, "quarter": 91, "year": 365}[dim.grain]
        count = span.days // per + 1
        if count > MAX_BUCKETS:
            message = f"that is about {count:,} {dim.grain}s; choose a longer step or a shorter period"
            raise ValidationFailed({"dimensions": [message]})


def prepare(ctx: Context, query: InsightsQuery) -> Prepared:
    """Check a question. ValidationFailed (422) names the field and what is allowed, Forbidden (403) the permission."""
    ds = _dataset(ctx, query.dataset)
    metrics: list[Metric] = _named(ctx, ds, "metrics", query.metrics)
    dims: list[Dimension] = _named(ctx, ds, "dimensions", query.dimensions)
    parts: list[Metric | Dimension] = [*metrics, *dims]
    for part in parts:
        ctx.require(part.permission, part.label)
    node = _filters(ctx, ds, query.filters, dims)
    span = span_for(ctx, ds, query.period)
    earlier = _earlier(ctx, ds, query, span)
    sort = _sort(query, metrics, dims)
    ranked = next((i for i, d in enumerate(dims) if not d.ordered), None)
    if ranked is None and len(dims) == 1 and sort and sort[0][0] in query.metrics:
        ranked = 0  # "the five days with the most listening": here days are ranked, too
    if not sort and ranked is not None:
        sort = ((metrics[0].key, "desc"),)
    if ranked is None and query.limit is None:
        _check_buckets(dims, span)
    extra = [k for k in (ds.evidence, ds.tiebreak) if k is not None and k not in query.metrics]
    prepared = Prepared(
        ctx, query, ds, tuple(metrics), tuple(dims), node, span, earlier, sort, ranked,
        query.limit or DEFAULT_LIMIT, tuple(dict.fromkeys(extra)),
    )  # fmt: skip
    ds.check(ctx, prepared.plan())
    return prepared


def check(ctx: Context, query: InsightsQuery) -> tuple[InsightsQuery, list[str]]:
    """Check a definition that is about to be saved: everything :func:`prepare` does, and every id in its filters must
    be there. Returns it in its stored form and the permissions its answers need."""
    with as_person(ctx.db, ctx.user):
        prepared = prepare(ctx, query)
        refs.require(ctx, prepared.filters, prepared.dataset.filter_fields())
    return query.model_copy(update={"filters": prepared.filters}), prepared.permissions


# --- the read-only stretch --------------------------------------------------------------------------------------------


@contextmanager
def read_only(ctx: Context) -> Iterator[None]:
    """Read only, for at most the context's time. It is a savepoint that is rolled back at the end, which also takes
    the two settings back; so the session (with the restrictions on it) goes on as before, also after a timeout.
    Whatever writes (the first rollup of somebody's history) happens before. Raises QueryTooHeavy when the time is
    up."""
    ctx.db.flush()
    stretch = ctx.db.begin_nested()
    try:
        ctx.db.execute(text("SET LOCAL transaction_read_only = on"))
        ctx.start_clock()
        ctx.limit_statements()
        yield
    except DBAPIError as exc:
        if isinstance(exc.orig, pg_errors.QueryCanceled):
            raise too_heavy("timeout", background=ctx.background) from exc
        raise
    finally:
        stretch.rollback()


def too_heavy(reason: Literal["size", "timeout"], *, background: bool = False) -> QueryTooHeavy:
    if background:
        return QueryTooHeavy(
            f"This couldn't be counted within {JOB_TIMEOUT_S} seconds. Choose a shorter period or fewer details.",
            details={"reason": reason, "can_queue": False},
        )
    return QueryTooHeavy(
        "This takes too long to count while you wait. Choose a shorter period or fewer details, or let Sonara count "
        "it in the background.",
        details={"reason": reason, "can_queue": True},
    )


# --- running --------------------------------------------------------------------------------------------------------


def _cache_key(p: Prepared) -> str:
    """Everything the answer depends on: who asks and what they may see, the data's version, the days meant (not
    "this month"), and the question."""
    ctx, listening = p.ctx, p.dataset.listening
    prefs = timemachine_preferences.get(ctx.db, ctx.user)
    imported = imported_history.get(ctx.db, ctx.user).model_dump(mode="json") if listening else None
    asked = p.query.model_dump(mode="json", by_alias=True, exclude={"period", "compare", "filters"})
    return cache.key(
        CACHE, registry.CALCULATION_VERSION, ctx.user_id, cache.generation(f"{CACHE}:{ctx.user_id}"),
        restriction_signature(ctx.user), p.permissions, ctx.history.cache_key if listening else "", imported,
        p.dataset.version(ctx), ctx.tz, prefs.week_starts, prefs.session_gap_min, asked, p.filters, p.span.out(),
        p.earlier.out() if p.earlier else None, ctx.today,
    )  # fmt: skip


def forget(user_id: Any) -> None:
    """Forget every cached answer of a person (their history changed or was deleted)."""
    cache.bump(f"{CACHE}:{user_id}")


def _ttl(p: Prepared) -> int:
    """Days that can't change any more are kept long: the months behind them are counted and closed
    (``complete_through``); a late play or an import marks them, which changes the key."""
    if p.dataset.listening:
        through = p.ctx.history.complete_through
        settled = through is not None and p.span.last < through
    else:
        settled = p.dataset.settled(p.ctx, p.span)
    return SETTLED_TTL_S if settled else p.dataset.cache_ttl_s


def _cost(p: Prepared) -> int:
    cost = p.dataset.estimate(p.ctx, p.plan())
    if p.earlier is not None:
        cost += p.dataset.estimate(p.ctx, p.plan(span=p.earlier))
    return cost


def before_history(ctx: Context, ds: Dataset, span: Span) -> bool:
    """Whether nothing was recorded yet: what happened then isn't known, so there is no 0 either."""
    return ds.listening and (ctx.first_day is None or span.last < ctx.first_day)


def run(
    db: Session,
    user: User,
    query: InsightsQuery,
    *,
    via_key: bool = False,
    background: bool = False,
    fresh: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The answer (``schemas.insights.InsightsResult`` as JSON-ready data). ``background``: it runs in a job, which may
    take longer. ``fresh``: don't take it from the cache. Raises ValidationFailed, Forbidden, or QueryTooHeavy
    (``details.reason`` ``size`` before counting, ``timeout`` while counting)."""
    return answer(context(db, user, via_key=via_key, background=background, now=now), query, fresh=fresh)


def _counting(ctx: Context) -> None:
    if ctx.before_counting is not None:
        ctx.before_counting()


def answer(ctx: Context, query: InsightsQuery, *, fresh: bool = False) -> dict[str, Any]:
    """:func:`run` for a context that is there already (several questions of one page, sections of a comparison)."""
    from sonara.services.insights.query.result import Answer

    with as_person(ctx.db, ctx.user):
        prepared = prepare(ctx, query)
        key = _cache_key(prepared)
        if not fresh and (found := cache.get(key)) is not None:
            return {**found, "cached": True}
        if not ctx.background and _cost(prepared) > MAX_COST:
            raise too_heavy("size")
        _counting(ctx)
        with read_only(ctx):
            result = Answer(prepared).build()
    cache.put(key, result, _ttl(prepared))
    return result


def within(prepared: Prepared) -> dict[str, Any]:
    """The answer to one question of a page that is being counted: inside the page's :func:`read_only`, and not cached on
    its own, because the page is."""
    from sonara.services.insights.query.result import Answer

    if not prepared.ctx.background and _cost(prepared) > MAX_COST:
        raise too_heavy("size")
    prepared.ctx.start_clock()
    return Answer(prepared).build()


def items(ctx: Context, request: ItemsRequest) -> dict[str, Any]:
    """The recordings behind a filter, a page at a time (never cached)."""
    db, user = ctx.db, ctx.user
    names: dict[str, Label] = {}
    with as_person(db, user):
        ds = _dataset(ctx, request.dataset)
        if not ds.has_items:
            raise ValidationFailed({"dataset": [f"{ds.label} has no tracks behind it"]})
        node = _filters(ctx, ds, request.filters, ())
        span = span_for(ctx, ds, request.period)
        plan = Plan((), (), span, node, limit=request.limit, offset=request.offset)
        if before_history(ctx, ds, span):
            found = Items([], 0)
        elif not ctx.background and ds.estimate(ctx, plan) > MAX_COST:
            raise too_heavy("size")
        else:
            _counting(ctx)
            with read_only(ctx):
                found = ds.items(ctx, plan)
                names = refs.describe(ctx, "track", [i.track_id for i in found.items if i.track_id])
    shown = []
    for i in found.items:
        name = names.get(
            i.track_id or ""
        )  # as the library calls it today; else as it was called when it was played
        shown.append({"key": i.key, "track_id": i.track_id, "title": name.label if name else i.title,
                      "artist": name.detail if name and name.detail else i.artist, "album": i.album,
                      "image": name.image if name else None, "values": dict(i.values)})  # fmt: skip
    after = request.offset + request.limit
    more = len(found.items) >= request.limit if found.total is None else found.total > after
    return {"items": shown, "total": found.total, "hidden": found.hidden, "summarized": found.summarized, "period": span.out(),
            "next_offset": after if more and found.items else None}  # fmt: skip


# --- what there is to ask ----------------------------------------------------------------------------------------------


def available(ctx: Context) -> list[dict[str, Any]]:
    """The datasets this person may use, with what they may use of each (``GET /insights/datasets``)."""
    out = []
    for found in datasets.all_datasets():
        ds = found.for_context(ctx) if ctx.has(found.permission) else None
        if ds is None:
            continue
        fields = [f for f in ds.filter_fields().values() if ctx.has(f.permission)]
        out.append({
            "key": ds.key, "label": ds.label, "description": ds.description, "scope": ds.scope,
            "listening": ds.listening, "timeless": ds.timeless, "has_items": ds.has_items,
            "metrics": [{"key": m.key, "label": m.label, "unit": m.unit, "additive": m.additive, "basis": m.basis,
                         "definition": m.explained_by(), "description": m.description, "external": m.external}
                        for m in ds.metrics if ctx.has(m.permission)],
            "dimensions": [{"key": d.key, "label": d.label, "kind": d.kind, "entity": d.entity, "grain": d.grain,
                            "overlaps": d.overlaps, "basis": d.basis, "description": d.description,
                            "external": d.external,
                            "values": [{"id": c, "label": n} for c, n in d.values]}
                           for d in ds.dimensions if ctx.has(d.permission)],
            "fields": [{"key": f.key, "label": f.label, "kind": f.kind, "entity": f.entity, "grain": f.grain,
                        "ops": list(f.operators), "unit": f.unit, "minimum": f.minimum, "maximum": f.maximum,
                        "group": f.group, "values": [{"id": c, "label": n} for c, n in f.values]} for f in fields],
        })  # fmt: skip
    return out
