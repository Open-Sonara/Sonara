"""What widgets answer: the data of a dashboard in one go (decisions §14.1), and of a report.

Each widget has an answer of its own (``state``):

* ``ready``: ``result`` is what the query engine answered (``schemas.insights.InsightsResult``), or ``module`` what a
  module answered last, or it is a text.
* ``waiting``: there was no time left in this request; ask again for these ``ids``. A module's widget waits for its
  module (``module.job_id``).
* ``failed``: ``error`` says why (``code``, ``message``), and the others are still there.

:func:`answers` gives what is in the cache first and then counts for at most :data:`BUDGET_S` seconds, in the order of the
page. A widget can be drawn another way than it was when it was saved only if its data changed: ``reasons`` says what
doesn't fit. ``notes`` are sentences for the person, ``missing`` what its filters name that isn't in the library any more.

**Modules.** ``extensions.content`` says what a module answered for these days (a page never waits for one: it has the
module asked in a job when that is due); while a report is made ``extensions.fetch`` asks it at once (``fetching``).
"""

from __future__ import annotations

import importlib
import logging
import time
from collections.abc import Iterable, Sequence
from typing import Any

from sonara.core.errors import Forbidden, RateLimited, SonaraError
from sonara.services.insights import registry, widgets
from sonara.services.insights.query import datasets, engine, refs
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import InsightsQuery, Period
from sonara.services.insights.scope import as_person
from sonara.services.insights.widgets import Frame, ModuleOptions, Widget

__all__ = ["BUDGET_S", "answer", "answers"]

log = logging.getLogger("sonara.insights")

BUDGET_S = 12.0  # a page's widgets are counted for this long in one request
NOT_COUNTED = "This couldn't be counted. Sonara's log has the details."


class _NotCached(Exception):
    """This question would have to be counted."""


def _not_now() -> None:
    raise _NotCached


# --- one widget ---------------------------------------------------------------------------------------------------------


def _blank(widget: Widget) -> dict[str, Any]:
    return {"id": widget.id, "type": widget.type, "title": widgets.title_of(widget), "state": "waiting", "query": None,
            "result": None, "module": None, "error": None, "notes": [], "missing": [], "reasons": []}  # fmt: skip


def _failed(
    out: dict[str, Any], code: str, message: str, details: dict[str, Any] | None = None
) -> dict[str, Any]:
    return {**out, "state": "failed", "error": {"code": code, "message": message, "details": details}}


def _labels(dataset: str, names: Iterable[str]) -> str:
    """What fields are called where they exist."""
    found = []
    for name in names:
        spec = next(
            (s for d in datasets.all_datasets() if (s := d.filter_fields().get(name)) is not None), None
        )
        found.append(spec.label if spec is not None else name)
    return ", ".join(found)


def _prepare(ctx: Context, widget: Widget, frame: Frame) -> tuple[dict[str, Any], InsightsQuery]:
    out = _blank(widget)
    query, unknown = widgets.question(widget, frame)
    out["query"] = query.dump()
    ds = datasets.get(query.dataset)
    if ds is not None and ctx.has(ds.permission):
        if unknown:
            names = _labels(query.dataset, unknown)
            out["notes"].append(f"The filter by {names} doesn't apply here: {ds.label} doesn't know it.")
        with as_person(ctx.db, ctx.user):
            out["missing"] = refs.missing(ctx, query.filters, ds.filter_fields())
        out["reasons"] = widgets.reasons(widget.type, query, widget.options.metric)
    return out, query


def answer(
    ctx: Context, widget: Widget, frame: Frame, *, fresh: bool = False, fetching: bool = False
) -> dict[str, Any]:
    """The answer of one widget (see the module). Nothing is raised for a question that can't be answered, except that
    the person has asked too much (RateLimited). ``fetching``: a module may be asked now; only in a job, with everything
    committed."""
    out = _blank(widget)
    if widget.type == "text":
        # no made-up title: it would stand above the text
        return {**out, "title": widget.title.strip(), "state": "ready"}
    if widget.type == "module":
        assert widget.options.module is not None
        return _module(ctx, out, widget.options.module, widget.period or frame.period, fetching)
    try:
        out, query = _prepare(ctx, widget, frame)
        out["result"] = engine.answer(ctx, query, fresh=fresh)
    except RateLimited:
        raise
    except SonaraError as exc:
        return _failed(out, exc.code, exc.message, exc.details)
    except _NotCached:
        raise
    except Exception:  # a dataset that fails takes its widget along, not the page
        log.exception("an Insights widget couldn't be counted (%s)", (out["query"] or {}).get("dataset"))
        return _failed(out, "internal_error", NOT_COUNTED)
    return {**out, "state": "ready"}


# --- a page -------------------------------------------------------------------------------------------------------------


def answers(
    ctx: Context,
    shown: Sequence[Widget],
    frame: Frame,
    *,
    ids: Iterable[str] | None = None,
    fresh: bool = False,
    budget_s: float = BUDGET_S,
) -> list[dict[str, Any]]:
    """The answers of a page's widgets, in their order (``ids``: only these). What is cached comes first; the rest is
    counted as long as there is time, and what's left is ``waiting``."""
    wanted = set(ids) if ids is not None else None
    chosen = [w for w in shown if wanted is None or w.id in wanted]
    found: dict[str, dict[str, Any]] = {}
    if not fresh:
        counting, ctx.before_counting = ctx.before_counting, _not_now
        try:
            for widget in chosen:
                try:
                    found[widget.id] = answer(ctx, widget, frame)
                except _NotCached:
                    continue
        finally:
            ctx.before_counting = counting
    until = time.monotonic() + budget_s
    for widget in chosen:
        if widget.id in found:
            continue
        if time.monotonic() >= until:
            break
        try:
            found[widget.id] = answer(ctx, widget, frame, fresh=fresh)
        except RateLimited as exc:
            wait = (exc.details or {}).get("retry_after_s")
            rest = [w for w in chosen if w.id not in found]
            found.update({w.id: {**_blank(w), "error": {"code": exc.code, "message": exc.message,
                                                        "details": {"retry_after_s": wait}}} for w in rest})  # fmt: skip
            break
    return [found.get(w.id) or _blank(w) for w in chosen]


# --- what a module said -------------------------------------------------------------------------------------------------


_MODULE_STATES = {
    "gone": ("module_gone", "The module this came from isn't installed any more, or no longer offers this."),
    "off": ("module_off", "The module this comes from is turned off, or may not add to Insights."),
    "not_allowed": ("module_not_allowed", "You haven't turned this part of the module on."),
}


def _module(
    ctx: Context, out: dict[str, Any], asked: ModuleOptions, period: Period, fetching: bool
) -> dict[str, Any]:
    if ctx.via_key:
        refused = Forbidden("API keys can't read what modules answered.")
        return _failed(out, refused.code, refused.message)
    try:
        # by name: what modules add to Insights is another builder's, and a server without it has no such widgets
        extensions = importlib.import_module("sonara.services.insights.extensions")
    except ImportError:
        return _failed(out, *_MODULE_STATES["gone"])
    try:
        with as_person(ctx.db, ctx.user):
            span = engine.span_for(ctx, None, period)
        ask = extensions.fetch if fetching else extensions.content
        found = ask(ctx.db, ctx.user, asked.module_id, asked.key, span.first, span.last)
    except SonaraError as exc:
        return _failed(out, exc.code, exc.message, exc.details)
    status = found["status"]
    if status == "ready":
        return {**out, "state": "ready", "module": found}
    if status == "waiting" and not fetching:
        return {**out, "state": "waiting", "module": found}
    code, message = _MODULE_STATES.get(status, ("module_failed", registry.WARNINGS["module_failed"]))
    return _failed(out, code, message)
