"""What widgets answer: the data of a dashboard in one go (decisions §14.1), and of a report.

Each widget has an answer of its own (``state``):

* ``ready``: ``result`` is what the query engine answered (``schemas.insights.InsightsResult``), or ``module`` what a
  module answered last, or it is a text.
* ``waiting``: there was no time left in this request; ask again for these ``ids``.
* ``failed``: ``error`` says why (``code``, ``message``), and the others are still there.

:func:`answers` gives what is in the cache first and then counts for at most :data:`BUDGET_S` seconds, in the order of the
page. A widget can be drawn another way than it was when it was saved only if its data changed: ``reasons`` says what
doesn't fit. ``notes`` are sentences for the person, ``missing`` what its filters name that isn't in the library any more.

**Modules.** Their widgets show the stored answer in ``insights_extension_results``; nobody is asked while a page waits.
:func:`on_module_widget` registers what should happen when there is none or it is old (asking in a job).
"""

from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Callable, Iterable, Sequence
from typing import Any

from sqlalchemy import or_, select

from sonara.core.errors import Forbidden, RateLimited, SonaraError
from sonara.models import InsightsExtensionResult, Module
from sonara.services.insights import registry, widgets
from sonara.services.insights.query import datasets, engine, refs
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import InsightsQuery
from sonara.services.insights.scope import as_person
from sonara.services.insights.widgets import Frame, ModuleOptions, Widget

__all__ = ["BUDGET_S", "answer", "answers", "module_answer", "on_module_widget"]

log = logging.getLogger("sonara.insights")

BUDGET_S = 12.0  # a page's widgets are counted for this long in one request
NOT_COUNTED = "This couldn't be counted. Sonara's log has the details."

ModuleAsked = Callable[[Context, ModuleOptions], None]
_module_asked: list[ModuleAsked] = []


def on_module_widget(fn: ModuleAsked) -> ModuleAsked:
    """Decorator: ``fn(ctx, options)`` runs when a module's widget is shown and its stored answer is missing or old. It
    queues a job; it never asks the module itself."""
    if fn not in _module_asked:
        _module_asked.append(fn)
    return fn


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


def answer(ctx: Context, widget: Widget, frame: Frame, *, fresh: bool = False) -> dict[str, Any]:
    """The answer of one widget (see the module). Nothing is raised for a question that can't be answered, except that
    the person has asked too much (RateLimited)."""
    out = _blank(widget)
    if widget.type == "text":
        return {**out, "state": "ready"}
    if widget.type == "module":
        assert widget.options.module is not None
        return _module(ctx, out, widget.options.module)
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


def module_answer(ctx: Context, asked: ModuleOptions) -> InsightsExtensionResult | None:
    """The stored answer of a module for this person (or the same for everybody) with these settings."""
    own: uuid.UUID = ctx.user_id
    return ctx.db.scalars(
        select(InsightsExtensionResult)
        .where(
            InsightsExtensionResult.module_id == asked.module_id,
            InsightsExtensionResult.extension_key == asked.key,
            InsightsExtensionResult.params_hash == widgets.params_hash(asked.params),
            or_(InsightsExtensionResult.user_id == own, InsightsExtensionResult.user_id.is_(None)),
        )
        .order_by(InsightsExtensionResult.user_id.is_(None))
        .limit(1)
    ).first()


def _module(ctx: Context, out: dict[str, Any], asked: ModuleOptions) -> dict[str, Any]:
    module = ctx.db.get(Module, asked.module_id)
    if module is None or module.status != "enabled":
        return _failed(out, "module_gone", "The module this came from isn't installed or is turned off.")
    if ctx.via_key:
        refused = Forbidden("API keys can't read what modules answered.")
        return _failed(out, refused.code, refused.message)
    row = module_answer(ctx, asked)
    old = row is None or (row.expires_at is not None and row.expires_at <= ctx.now)
    if old:
        for fn in _module_asked:
            fn(ctx, asked)
    if row is None:
        return _failed(out, "module_waiting", "The module hasn't answered yet.")
    if row.data is None:
        return _failed(out, "module_failed", registry.WARNINGS["module_failed"])
    shown = {"module_id": asked.module_id, "name": module.name, "key": asked.key, "data": row.data,
             "computed_at": row.computed_at.isoformat(), "stale": old}  # fmt: skip
    return {**out, "state": "ready", "module": shown}
