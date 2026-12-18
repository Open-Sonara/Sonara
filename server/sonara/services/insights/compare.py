"""Two to four periods side by side (58.20, ``POST /insights/compare``): a page made of sections, each with its own subject.

A builder adds a section at import time::

    @compare.section("artists", "Artists", order=30)
    def _artists(ctx: Context, request: CompareRequest, now: Span, then: Span) -> dict[str, Any] | None:
        return query.answer(ctx, InsightsQuery(dataset="listening", …, period=request.period, compare=request.to))

``now`` and ``then`` are the resolved days (``then``: only the same part of it while the period isn't over), ``request``
what was asked, for sections that ask the query engine. None: there is nothing to show. Sections only read: they run with
the person's restrictions, in a savepoint that is rolled back, and share one time limit. One that fails or takes too long
says so in its place, and the others are still there.

``more``: up to two other periods. Every section is asked again for each, as if it were ``to``, and has what it said in
``more``, in their order: each of them is compared with ``period``, never with another.
"""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sonara.core.errors import QueryTooHeavy, SonaraError, ValidationFailed
from sonara.core.timeutil import utc_iso
from sonara.services.insights import jobs, registry
from sonara.services.insights.query import engine, periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Permission
from sonara.services.insights.query.periods import Span
from sonara.services.insights.query.schema import CompareRequest, InsightsQuery, Period
from sonara.services.insights.scope import as_person

__all__ = ["Section", "page", "section", "sections"]

logger = logging.getLogger(__name__)
BUDGET = 3  # the page may take so many times what one question may

Build = Callable[[Context, CompareRequest, Span, Span], dict[str, Any] | None]


@dataclass(frozen=True)
class Section:
    key: str
    title: str
    build: Build
    permission: Permission | None = None
    order: int = 100


_sections: dict[str, Section] = {}


def section(
    key: str, title: str, *, permission: Permission | None = None, order: int = 100
) -> Callable[[Build], Build]:
    """Decorator: add a section (one per key). ``permission``: what somebody needs besides playing music."""

    def decorate(fn: Build) -> Build:
        current = _sections.get(key)
        if current is not None and (current.build.__module__, current.build.__qualname__) != (
            fn.__module__,
            fn.__qualname__,
        ):
            raise ValueError(f"the comparison has a section {key!r} already")
        _sections[key] = Section(key, title, fn, permission, order)
        return fn

    return decorate


def sections(ctx: Context) -> list[Section]:
    """What this person may see, in the order of the page."""
    jobs.load_modules()
    allowed = [s for s in _sections.values() if ctx.has(s.permission)]
    return sorted(allowed, key=lambda s: (s.order, s.key))


def _chosen(ctx: Context, request: CompareRequest) -> list[Section]:
    found = sections(ctx)
    if request.sections is None:
        return found
    known = {s.key for s in found}
    for index, key in enumerate(request.sections):
        if key not in known:
            raise ValidationFailed(
                {f"sections[{index}]": [f"there is no {key!r}; there are {', '.join(sorted(known))}"]}
            )
    return [s for s in found if s.key in request.sections]


def page(ctx: Context, request: CompareRequest) -> dict[str, Any]:
    """The whole answer."""
    with as_person(ctx.db, ctx.user):
        now = engine.span_for(ctx, None, request.period)
        then = periods.earlier(
            now,
            engine.span_for(ctx, None, request.to, field="to")
            if isinstance(request.to, Period)
            else request.to,
            field="to",
        )
        others = [
            periods.earlier(now, engine.span_for(ctx, None, p, field=f"more[{n}]"), field=f"more[{n}]")
            for n, p in enumerate(request.more)
        ]
        chosen = _chosen(ctx, request)
        _ = (
            ctx.history
        )  # opened here: the first time it writes the state of the rollups, which a section can't
        ends = time.monotonic() + ctx.timeout_s * BUDGET
        shown = [_one(ctx, s, request, now, then, late=time.monotonic() > ends) for s in chosen]
        for period, span in zip(request.more, others, strict=True):
            asked = request.model_copy(update={"to": period})
            for place, s in zip(shown, chosen, strict=True):
                said = _one(ctx, s, asked, now, span, late=time.monotonic() > ends)
                place["more"].append({k: v for k, v in said.items() if k not in ("key", "title", "more")})
    return {
        "period": now.out(),
        "to": then.out(),
        "same_part": now.running and then.last < then.end,
        "more": [{"period": s.out(), "same_part": now.running and s.last < s.end} for s in others],
        "sections": shown,
        "computed_at": utc_iso(ctx.now),
        "calculation_version": registry.CALCULATION_VERSION,
    }


def _one(
    ctx: Context, item: Section, request: CompareRequest, now: Span, then: Span, *, late: bool
) -> dict[str, Any]:
    out: dict[str, Any] = {"key": item.key, "title": item.title, "status": "ready", "data": None, "more": []}
    if late:
        return {**out, "status": "too_heavy"}
    try:
        with engine.read_only(ctx):
            data = item.build(ctx, request, now, then)
    except QueryTooHeavy:
        return {**out, "status": "too_heavy"}
    except SonaraError as exc:  # it doesn't apply to these periods
        return {**out, "status": "unavailable", "message": exc.message}
    except Exception:
        logger.exception("a section of a comparison failed", extra={"section": item.key})
        return {**out, "status": "failed"}
    return {**out, "status": "empty"} if data is None else {**out, "data": data}


@section("listening", "Listening", order=10)
def _listening(ctx: Context, request: CompareRequest, now: Span, then: Span) -> dict[str, Any] | None:
    return engine.answer(
        ctx,
        InsightsQuery(
            dataset="history_days",
            metrics=["listened_ms", "plays", "starts", "completed", "skips", "active_days"],
            period=request.period,
            compare=request.to,
        ),
    )
