"""What the pages of ``taste`` and ``discovery`` have in common: the days asked for, the comparison, the cache, the time limit
and the frame around every answer (period, coverage, warnings, how it was worked out)."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date
from typing import Any

from sonara.core import cache
from sonara.core.errors import QueryTooHeavy
from sonara.core.timeutil import utc_iso
from sonara.services import imported_history
from sonara.services.insights import preferences, registry
from sonara.services.insights.query import engine, periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Coverage
from sonara.services.insights.query.periods import Span
from sonara.services.insights.query.schema import PRESETS, Compare, Period, parse
from sonara.services.insights.scope import as_person, restriction_signature
from sonara.services.timemachine import preferences as timemachine_preferences

__all__ = ["TTL_S", "Page", "answer", "asked", "change", "drill", "grain_for"]

TTL_S = 600
NAMESPACE = "insights"


def asked(
    ctx: Context, period: str | None, first: date | None, last: date | None, default: str | None = None
) -> Period:
    """The period as the address has it: a preset (``last_30``), a Time Machine period (``year:2015``) or two days; none
    of them: ``default``, or the one the person's pages open with."""
    from sonara.core.errors import ValidationFailed

    if first is not None or last is not None:
        if first is None or last is None:
            raise ValidationFailed(
                {"to" if last is None else "from": ["a period of dates needs both from and to"]}
            )
        if last < first:
            raise ValidationFailed({"to": ["a period ends on or after the day it starts"]})
        return Period(from_=first, to=last)
    if period is None:
        return Period(preset=default or preferences.get(ctx.db, ctx.user).default_period)
    return parse(Period, {"preset" if period in PRESETS else "spec": period}, "period")


@dataclass
class Page:
    """One page being built. ``enough``: each of the periods has the plays percentages need (set by the page)."""

    ctx: Context
    span: Span
    earlier: Span | None = None
    warnings: list[dict[str, Any]] = field(default_factory=list)
    coverage: list[Coverage] = field(default_factory=list)
    basis: str = "measured"
    enough: bool = True
    enough_before: bool = True
    time_machine: str | None = None  # the period for Time Machine's pages (None: the person can't use it)

    def warn(self, code: str, **details: Any) -> None:
        if all(w["code"] != code for w in self.warnings):
            self.warnings.append(registry.warning(code, **details))

    def cover(self, key: str, known: int, total: int, of: str = "plays", since: date | None = None) -> None:
        if total and (known < total or since is not None):
            self.coverage.append(Coverage(key, known, total, of, since))

    def out(self, body: dict[str, Any]) -> dict[str, Any]:
        comparison = None
        if self.earlier is not None:
            comparison = {"period": self.earlier.out(), "enough_data": self.enough and self.enough_before,
                          "same_part": self.span.running and self.earlier.last < self.earlier.end}  # fmt: skip
        return {
            "period": self.span.out(), "comparison": comparison, **body,
            "time_machine": self.time_machine, "coverage": [c.out() for c in self.coverage], "warnings": self.warnings, "basis": self.basis,
            "computed_at": utc_iso(self.ctx.now), "calculation_version": registry.CALCULATION_VERSION, "cached": False,
        }  # fmt: skip


def answer(
    ctx: Context, name: str, period: Period, build: Callable[[Page], dict[str, Any]], *,
    compare: Compare | Period | None = None, key: object = None,
) -> dict[str, Any]:  # fmt: skip
    """Build a page as the person sees it, read only and within the time one question may take, or take it from the
    cache. ``key``: what else the answer depends on."""
    from sonara.services.insights.taste import time_machine

    with as_person(ctx.db, ctx.user):
        span = engine.span_for(ctx, None, period)
        before = None
        if compare is not None:
            before = periods.earlier(
                span, engine.span_for(ctx, None, compare, field="compare") if isinstance(compare, Period) else compare
            )  # fmt: skip
        tm = timemachine_preferences.get(ctx.db, ctx.user)
        spec = None if time_machine.on(ctx.db, ctx.user) else time_machine.spec_of(span)
        cache_key = cache.key(
            NAMESPACE, "page", name, registry.CALCULATION_VERSION, ctx.user_id,
            cache.generation(f"{NAMESPACE}:{ctx.user_id}"), restriction_signature(ctx.user), ctx.history.cache_key,
            imported_history.get(ctx.db, ctx.user).model_dump(mode="json"), ctx.tz, tm.week_starts, ctx.today,
            span.out(), before.out() if before else None, spec, key,
        )  # fmt: skip
        if (found := cache.get(cache_key)) is not None:
            return {**found, "cached": True}
        if ctx.before_counting is not None:
            ctx.before_counting()
        page = Page(ctx, span, before, time_machine=spec)
        _ = ctx.known  # opened before the read-only stretch, like the rollups' state
        if ctx.first_day is None or span.first < ctx.first_day:
            page.warn("before_history")
        try:
            with engine.read_only(ctx):
                result = page.out(build(page))
        except QueryTooHeavy as exc:
            raise QueryTooHeavy("This takes too long to count. Choose a shorter period.",
                                details={"reason": (exc.details or {}).get("reason", "timeout"), "can_queue": False}) from exc  # fmt: skip
    cache.put(cache_key, result, TTL_S)
    return result


def change(now: float | None, then: float | None, *, enough: bool, unit: str = "count") -> dict[str, Any]:
    """``{value, previous, change, percent, new}`` as the query engine's answers have it. No percentage for rates and
    scores (their change is in points), with too little data, or where the earlier value was 0 (``new``)."""
    out: dict[str, Any] = {"value": now, "previous": then, "change": None, "percent": None, "new": False}
    if now is None or then is None:
        return out
    difference = now - then
    out["change"] = round(difference, 4) if isinstance(difference, float) else difference
    if then == 0:
        out["new"] = now > 0
    elif enough and unit not in ("percent", "score"):
        out["percent"] = round(100 * difference / then, 1)
    return out


def drill(dataset: str, *conditions: tuple[str, str, Any]) -> dict[str, Any]:
    """What is behind a number: the dataset and the filter for ``POST /insights/items`` or ``/query``, with the page's own
    period. ``empty`` and ``not_empty`` take no value."""
    parts = [{"field": f, "op": op} if op in ("empty", "not_empty") else {"field": f, "op": op, "value": value}
             for f, op, value in conditions]  # fmt: skip
    return {"dataset": dataset, "filters": parts[0] if len(parts) == 1 else {"all": parts} if parts else None}


def grain_for(span: Span) -> periods.Grain:
    """Steps that make a readable chart of this many days."""
    if span.days <= 31:
        return "day"
    if span.days <= 182:
        return "week"
    return "month" if span.days <= 1_100 else "quarter" if span.days <= 3_700 else "year"
