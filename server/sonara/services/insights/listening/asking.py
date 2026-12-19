"""What the pages about listening have in common: the days, the comparison and the filter they are asked for, the cache, the time
limit, and the frame around every answer.

A page asks the datasets its questions (:meth:`Page.ask`) and adds what no single question tells. Its answers are the
engine's own, so a number here is the same number in a dashboard, and each comes with the question that shows what is behind it.
A page counts once against the person's rate limit, however many questions it asks.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

from sonara.core import cache
from sonara.core.errors import QueryTooHeavy, ValidationFailed
from sonara.core.timeutil import utc_iso
from sonara.services import imported_history
from sonara.services.insights import preferences, registry
from sonara.services.insights.listening import reading as readings
from sonara.services.insights.listening import sittings
from sonara.services.insights.listening.dataset import library_version
from sonara.services.insights.listening.reading import Narrowed, Reading
from sonara.services.insights.query import datasets, engine, filters, periods, refs
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Coverage, Label, Value
from sonara.services.insights.query.periods import Grain, Span
from sonara.services.insights.query.schema import PRESETS, Compare, InsightsQuery, Period, Sort, parse
from sonara.services.insights.scope import as_person, restriction_signature
from sonara.services.timemachine import preferences as timemachine_preferences
from sonara.services.timemachine import spread

__all__ = ["BUDGET", "Asked", "Page", "both", "change", "figure", "grain_for", "is_", "key_of", "period_of",
           "reading"]  # fmt: skip

LISTENING, SESSIONS = "listening", "sessions"
NAMESPACE = "insights"
TTL_S = 600
BUDGET = 2  # a page may take so many times what one question may

Node = dict[str, Any]


def period_of(ctx: Context, period: str | None, first: Any, last: Any, default: str | None = None) -> Period:
    """The period as an address has it: a preset (``last_30``), a Time Machine period (``year:2015``), or two days. None of
    them: ``default``, or the one the person's pages open with."""
    if first is not None or last is not None:
        if period is not None:
            raise ValidationFailed({"period": ["give a period, or from and to, not both"]})
        if first is None or last is None:
            missing = "to" if last is None else "from"
            raise ValidationFailed({missing: ["a period of dates needs both from and to"]})
        if last < first:
            raise ValidationFailed({"to": ["a period ends on or after the day it starts"]})
        return Period(from_=first, to=last)
    if period is None:
        return Period(preset=default or preferences.get(ctx.db, ctx.user).default_period)
    return parse(Period, {"preset" if period in PRESETS else "spec": period}, "period")


@dataclass(frozen=True)
class Asked:
    """What a page is asked for. ``compare``: None: nothing; ``optional``: leave it out where there is nothing earlier
    (nobody asked for it, it is what the page usually shows). ``dataset``: what the filter is about.
    ``about``: the one thing a page is about (an artist), as a condition beside the filter."""

    period: Period
    compare: Compare | Period | None = None
    filters: Node | None = None
    optional: bool = False
    dataset: str = LISTENING
    about: Node | None = None


def is_(field: str, value: Any) -> Node:
    return {"field": field, "op": "eq", "value": value}


both = filters.both
reading = readings.of


def grain_for(span: Span) -> Grain:
    """The steps the website draws a period in (``lib/insights/period.ts``)."""
    if span.days <= 45:
        return "day"
    if span.days <= 200:
        return "week"
    return "month" if span.days <= 1900 else "year"


def key_of(ident: str | None, label: Label | None) -> dict[str, Any] | None:
    """Something with a name, as rows have it (None: there is none)."""
    if ident is None or label is None:
        return None
    return {"id": ident, "label": label.label, "image": label.image, "detail": label.detail}


def change(now: Value, then: Value, *, unit: str, enough: bool) -> dict[str, Any]:
    """``{value, previous, change, percent, new}`` as the engine's answers have it: no percentage for rates (their change is
    in points), with too little data, or where the earlier value was 0 (``new``)."""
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


def figure(key: str, label: str, unit: str, values: Mapping[str, Any], *, definition: str | None = None,
           basis: str = "measured", about: dict[str, Any] | None = None, before: dict[str, Any] | None = None,
           entity: str | None = None, coverage: dict[str, Any] | None = None, note: str | None = None,
           question: dict[str, Any] | None = None) -> dict[str, Any]:  # fmt: skip
    """One number that explains itself (``schemas.insights_listening.ListeningFigure``). ``about``: who or what it is about (an
    artist, a day, a session), ``before`` the same in the earlier period."""
    return {"key": key, "label": label, "unit": unit, "basis": basis, "definition": definition or key,
            "previous": None, "change": None, "percent": None, "new": False, **values, "about": about, "previous_about": before,
            "entity": entity, "coverage": coverage, "note": note, "question": question}  # fmt: skip


class Page:
    """One page being built: its days, its comparison, its filter and what it has read."""

    def __init__(self, ctx: Context, asked: Asked) -> None:
        self.ctx, self.asked = ctx, asked
        about = datasets.get(asked.dataset)
        assert about is not None
        self.dataset = about
        # Of all music (``without``), and of what the page is about.
        self.without = engine.checked_filters(ctx, asked.dataset, asked.filters)
        self.filters = both(self.without, engine.checked_filters(ctx, asked.dataset, asked.about))
        self.span = engine.span_for(ctx, about, asked.period)
        self.compare = asked.compare
        self.earlier = self._earlier()
        self.read: Reading = readings.of(ctx)
        self.warnings: list[dict[str, Any]] = []
        self._comparison: dict[str, Any] | None = None
        self._ends: float | None = None
        self._parts: list[Page] = []

    def part(self, about: Node) -> Page:
        """The same page about one of several things: it takes from this one's time, and what it warns of is this one's."""
        out = Page(self.ctx, replace(self.asked, about=about))
        out._ends, out.warnings = self._ends, self.warnings
        self._parts.append(out)
        return out

    def _earlier(self) -> Span | None:
        if self.compare is None:
            return None
        try:
            if isinstance(self.compare, Period):
                other = engine.span_for(self.ctx, self.dataset, self.compare, field="compare")
                return periods.earlier(self.span, other)
            return periods.earlier(self.span, self.compare)
        except ValidationFailed:
            if not self.asked.optional:
                raise
            self.compare = None  # "All time" has nothing before it
            return None

    # --- questions ---

    def question(self, metrics: Sequence[str], dimensions: Sequence[str] = (), *, dataset: str | None = None,
                 filters: Node | None = None, sort: Sequence[tuple[str, str]] = (), limit: int | None = None, offset: int = 0,
                 other: bool = False, compare: bool = True, period: Period | None = None, timeless: bool = False,
                 everything: bool = False
                 ) -> InsightsQuery:  # fmt: skip
        """One question about the page's days (or ``period``'s), narrowed by its filter and ``filters``. ``everything``: not
        only about what the page is about."""
        own = None if timeless else self.without if everything else self.filters
        return InsightsQuery(
            dataset=dataset or self.dataset.key, metrics=list(metrics), dimensions=list(dimensions), filters=both(own, filters),
            period=period or self.asked.period, compare=self.compare if compare and period is None and not timeless else None,
            sort=[Sort(by=by, direction=way) for by, way in sort], limit=limit, offset=offset, other=other,
        )  # fmt: skip

    def ask(self, query: InsightsQuery, *, also: Sequence[str] = ()) -> dict[str, Any]:
        """The engine's answer; what it warns of is the page's, too. ``also``: more metrics than a question may have."""
        if self._ends is not None and time.monotonic() > self._ends:
            raise engine.too_heavy("timeout", background=self.ctx.background)
        prepared = engine.prepare(self.ctx, query)
        if also:
            more = (prepared.dataset.metric(key) for key in also)
            prepared = replace(prepared, metrics=(*prepared.metrics, *(m for m in more if m is not None)))
        found = engine.within(prepared)
        for warning in found["warnings"]:
            self.warn_of(warning)
        if self._comparison is None and found["comparison"] is not None:
            self._comparison = found["comparison"]
        return found

    def figures(self, behind: Mapping[str, dict[str, Any]]) -> list[dict[str, Any]]:
        """Metrics of the page's dataset over all of its days, each with the question ``behind`` it: one question for all."""
        keys = list(behind)
        found = self.ask(self.question(keys[:1]), also=keys[1:])
        known = {c["key"]: c for c in found["coverage"] if c["known"] < c["total"] and c["of"] != "confirmed"}
        return [
            figure(column["key"], column["label"], column["unit"], found["totals"][column["key"]],
                   definition=column["definition"], basis=column["basis"], coverage=known.get(column["key"]),
                   question=behind[column["key"]])
            for column in found["columns"]
        ]  # fmt: skip

    def behind(self, metrics: Sequence[str], dimensions: Sequence[str] = (), **more: Any) -> dict[str, Any]:
        """The question that shows what is behind a number, for ``POST /insights/query``."""
        return self.question(metrics, dimensions, **more).dump()

    def request(self, filters: Node | None = None, period: Period | None = None) -> dict[str, Any]:
        """The recordings behind a number, for ``POST /insights/items``, a playlist or an export."""
        return {"dataset": LISTENING, "filters": both(self.filters, filters),
                "period": (period or self.asked.period).dump()}  # fmt: skip

    # --- plays ---

    def plays(
        self, filters: Node | None = None, *, library: bool = False, span: Span | None = None
    ) -> Narrowed:
        """The plays the page is about, for reading them by hand."""
        span = span or self.span
        return self.read.narrow(span.first, span.last, both(self.filters, filters), library=library)

    def knows_recordings(self, span: Span) -> bool:
        """Whether it's known of all plays in these days which recordings they were and whether they fit the filter."""
        return self.read.told(self.plays(span=span), [spread.RECORDING]).since is None

    @property
    def about_sessions(self) -> bool:
        """Whether the page's filter can be asked of whole sessions."""
        return filters.used_fields(self.filters) <= set(sittings.PER_SESSION)

    # --- the frame ---

    def warn(self, code: str, **details: Any) -> None:
        self.warn_of(registry.warning(code, **details))

    def warn_of(self, warning: dict[str, Any]) -> None:
        if all(w["code"] != warning["code"] for w in self.warnings):
            self.warnings.append(warning)

    @property
    def enough(self) -> bool:
        """Both periods have the plays percentages need (known once a question was asked)."""
        if self._comparison is None:
            return any(part.enough for part in self._parts)
        return bool(self._comparison["enough_data"])

    def names(self, entity: str, ids: Iterable[str]) -> dict[str, Label]:
        return refs.describe(self.ctx, entity, ids)

    def out(self, body: Mapping[str, Any]) -> dict[str, Any]:
        comparison = None
        if self.earlier is not None:
            comparison = {"period": self.earlier.out(), "enough_data": self.enough,
                          "same_part": self.span.running and self.earlier.last < self.earlier.end}  # fmt: skip
        return {
            "period": self.span.out(), "comparison": comparison, "filters": self.filters,
            "labels": refs.labels(self.ctx, self.filters, self.dataset.filter_fields()), **body, "warnings": self.warnings,
            "computed_at": utc_iso(self.ctx.now), "calculation_version": registry.CALCULATION_VERSION, "cached": False,
        }  # fmt: skip


def answer(ctx: Context, name: str, asked: Asked, build: Callable[[Page], Mapping[str, Any]], *,
           also: object = None, keep: bool = True) -> dict[str, Any]:  # fmt: skip
    """Build a page as the person sees it: read only, within its time, or from the cache. ``also``: what else the answer
    depends on. ``keep`` false: it is never cached."""
    with as_person(ctx.db, ctx.user):
        page = Page(ctx, asked)
        key = _key(page, name, also) if keep else ""
        if keep and (found := cache.get(key)) is not None:
            return {**found, "cached": True}
        counting, ctx.before_counting = ctx.before_counting, None
        if counting is not None:
            counting()
        page._ends = time.monotonic() + BUDGET * ctx.timeout_s
        _ = ctx.known  # opened before the read-only stretch, like the state of the rollups
        try:
            with engine.read_only(ctx):
                result = page.out(build(page))
        except QueryTooHeavy as exc:
            reason = (exc.details or {}).get("reason", "timeout")
            raise QueryTooHeavy(
                "This takes too long to count while you wait. Choose a shorter period or a narrower filter.",
                details={"reason": reason, "can_queue": False},
            ) from exc
    if keep:
        cache.put(key, result, TTL_S)
    return result


def _key(page: Page, name: str, also: object) -> str:
    ctx = page.ctx
    prefs = timemachine_preferences.get(ctx.db, ctx.user)
    return cache.key(
        NAMESPACE, "page", name, registry.CALCULATION_VERSION, ctx.user_id,
        cache.generation(f"{NAMESPACE}:{ctx.user_id}"), restriction_signature(ctx.user), ctx.history.cache_key,
        imported_history.get(ctx.db, ctx.user).model_dump(mode="json"), library_version(ctx), ctx.tz, prefs.week_starts,
        prefs.session_gap_min, ctx.today, page.span.out(), page.earlier.out() if page.earlier else None, page.filters, also,
    )  # fmt: skip


def covered(key: str, known: int, total: int, of: str = "plays", since: Any = None) -> dict[str, Any] | None:
    """Coverage of a figure, where something isn't known."""
    return Coverage(key, known, total, of, since).out() if known < total else None
