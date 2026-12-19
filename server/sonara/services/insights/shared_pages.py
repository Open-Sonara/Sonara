"""A report or a dashboard as others see it (Phase 43, builder IF): what ``shares`` freezes for people of this server and
``links`` for people without an account.

Nothing the owner saw is passed on: every widget is asked again through ``outside.OutsideContext``, so private plays, hidden
artists and playlists are in no number. What can't be asked that way is left out, and the preview says so
(:data:`LEFT_OUT`):

* numbers about the person that rest on more than their plays (what was recommended to them, their taste, their ratings),
* what modules answered, and what names things only the owner has (devices, playlists, imports),
* for links also everything about the library and the server, and groupings that say how, where or with what somebody
  listens, or that would be a diary (:func:`_refused`).

Links get charts only (:class:`~.render.spec.ChartSpec`: texts and numbers, with no field an id could be in).
"""

from __future__ import annotations

import math
import time
import uuid
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any

from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, ServiceUnavailable, SonaraError, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import User
from sonara.services.insights import (
    dashboards,
    frozen,
    outside,
    registry,
    report_runs,
    reports,
    scope,
    widget_answers,
    widgets,
)
from sonara.services.insights.card_content import SHARE_DAYS, period_text
from sonara.services.insights.query import datasets, engine, filters
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.periods import Span
from sonara.services.insights.query.schema import InsightsQuery
from sonara.services.insights.widgets import Frame, Widget
from sonara.services.timemachine import history

__all__ = ["LEFT_OUT", "Asked", "Page", "charts", "for_people", "page_of"]

BUDGET_S = 20.0  # of a preview; what was counted stays in the cache, so asking again goes on from there

LEFT_OUT: dict[str, str] = {
    "module": "What modules add can't be shared.",
    "personal": "This rests on more about you than what you played, so it can't be shared.",
    "own": "This names your devices, playlists or imports, which others can't see.",
    "library": "Only your listening can be shown without an account.",
    "server": "Numbers about the server can't be shown without an account.",
    "grouping": "How, where and from what you listen can't be shown without an account.",
    "number": "This number can't be shown without an account.",
    "diary": "This would say what you listened to day by day. Choose months or longer.",
    "too_short": f"Others see this only for at least {SHARE_DAYS} days.",
    "not_enough": f"This needs at least {outside.MIN_PLAYS} plays in its time.",
    "not_drawn": "This can't be drawn as a picture.",
    "failed": "This couldn't be counted.",
}

# What an answer warns about is written for its owner. Behind a link it is said like this, and a warning that isn't here not at
# all: what is hidden or gone is nobody's business.
WARNINGS: dict[str, str] = {
    "too_little_data": registry.WARNINGS["too_little_data"],
    "comparison_too_little_data": registry.WARNINGS["comparison_too_little_data"],
    "comparison_before_history": "The earlier period starts before the first known play.",
    "before_history": "The period starts before the first known play.",
    "day_not_over": "The last day wasn't over yet when this was counted.",
    "other_overlaps": registry.WARNINGS["other_overlaps"],
    "truncated": "There are more rows than are shown.",
}
# People of this server also see numbers about the library and the server.
_HERE = {k: v for k, v in registry.WARNINGS.items() if k not in ("hidden", "entity_gone")} | WARNINGS

# What a chart behind a link may be grouped by. Anything new is left out until it's named here.
_FINE = frozenset({"day", "week"})
_LONG = frozenset({"month", "quarter", "year"})
_ROUND = frozenset({"hour", "weekday", "day_of_month", "month_of_year"})
_NAMED = frozenset({"track", "artist", "featured_artist", "album", "work", "label", "producer", "remixer", "composer",
                    "songwriter"})  # fmt: skip
_KINDS = frozenset({"genre", "subgenre", "version_type", "release_type", "release_year", "decade", "language", "mood", "activity",
                    "key", "bpm", "energy", "danceability", "loudness"})  # fmt: skip
_OWN = frozenset({"device", "device_group", "client", "playlist", "collection", "import_source"})
GROUPINGS = _FINE | _LONG | _ROUND | _NAMED | _KINDS
NUMBERS = frozenset({"plays", "listened_ms", "starts", "completed", "partial", "skips", "equivalent_plays", "unique_tracks",
                     "unique_artists", "unique_albums", "unique_genres", "active_days", "average_per_day",
                     "average_per_active_day", "plays_per_active_day", "completion_rate", "skip_rate", "replay_rate",
                     "recent_plays", "consistency", "sessions"})  # fmt: skip


@dataclass(frozen=True)
class Page:
    """What is shared: the widgets of one report or dashboard, and the moment its numbers are from."""

    kind: str
    title: str
    sections: list[dict[str, Any]]
    widgets: list[Widget]
    frame: Frame
    as_of: datetime


@dataclass
class Asked:
    """``answers``: what can be shown, per widget. ``left_out``: ``[{"widget", "title", "code", "message"}]``.
    ``first``, ``last``: the days all of it counts. ``since``: the first day it rests on, with the earlier periods it compares
    with. ``period``: the page's own, as others may know it ("all time" starts at the first play they may know of)."""

    answers: list[dict[str, Any]] = field(default_factory=list)
    left_out: list[dict[str, str]] = field(default_factory=list)
    permissions: set[str] = field(default_factory=set)
    first: str | None = None
    last: str | None = None
    since: str | None = None
    period: dict[str, Any] = field(default_factory=dict)

    def leave(self, widget: Widget, code: str, message: str | None = None) -> None:
        self.left_out.append({"widget": widget.id, "title": widgets.title_of(widget), "code": code,
                              "message": message or LEFT_OUT[code]})  # fmt: skip

    def counts(self, result: Mapping[str, Any]) -> None:
        period, earlier = result["period"], result.get("comparison")
        first, since = period["from"], earlier["period"]["from"] if earlier else period["from"]
        self.first = min(self.first or first, first)
        self.last = max(self.last or period["to"], period["to"])
        self.since = min(self.since or first, since, first)


def page_of(
    db: Session,
    user: User,
    *,
    run_id: uuid.UUID | None = None,
    dashboard_id: uuid.UUID | None = None,
    now: datetime | None = None,
) -> Page:
    """One's own report as it was made (``run_id``; also a kept dashboard), or a dashboard as it is now."""
    if (run_id is None) == (dashboard_id is None):
        raise ValidationFailed({"run_id": ["Choose a report or a dashboard."]})
    if dashboard_id is not None:
        row = dashboards.get(db, user, dashboard_id)
        config = dashboards.stored(row)
        frame = dashboards.frame_of(engine.context(db, user, now=now), config)
        sections = [{"title": s.title, "widgets": [w.id for w in s.widgets]} for s in config.sections]
        return Page("dashboard", row.name, sections, config.widgets, frame, now or utcnow())
    assert run_id is not None
    run = report_runs.mine(db, user, run_id)
    if run.status != "ready":
        raise Conflict("This report isn't ready.", details={"reason": "not_ready"})
    data = run.data or {}
    made = reports.stored(data.get("config"))
    assert made.period is not None
    kind = "report" if run.report_id is not None else "dashboard"
    return Page(kind, run.title, _sections(data, made.widgets), made.widgets, Frame(made.period, made.compare, made.filters),
                datetime.fromisoformat(str(data["as_of"])))  # fmt: skip


def _sections(data: Mapping[str, Any], shown: Iterable[Widget]) -> list[dict[str, Any]]:
    found = data.get("sections") or []
    if found:
        return [
            {"title": str(s.get("title") or ""), "widgets": [str(w) for w in s.get("widgets") or ()]}
            for s in found
        ]
    return [{"title": "", "widgets": [w.id for w in shown]}]


# --- for people of this server --------------------------------------------------------------------------------------------


def for_people(db: Session, user: User, page: Page, *, background: bool = False) -> Asked:
    """The answers people of this server get, each still cut down to what its reader may see (``frozen.for_reader``).
    Imported history counts as in the owner's Statistics; explicit tracks are the reader's own setting. ``background``: a job
    asks, so it may take its time."""
    asked = Asked()
    door = outside.OutsideContext(
        db, user, include_imported=True, explicit=False, now=page.as_of, background=background
    )
    plain = engine.context(db, user, now=page.as_of, background=background)
    until = math.inf if background else time.monotonic() + BUDGET_S
    asked.period = _period(door, page.frame)
    for widget in page.widgets:
        if widget.type == "text":
            asked.answers.append(widget_answers.answer(plain, widget, page.frame))
            continue
        if widget.type == "module":
            asked.leave(widget, "module")
            continue
        query = _question(asked, widget, page.frame)
        if query is None:
            continue
        ds = datasets.get(query.dataset)
        if (
            ds is not None
            and ds.scope == "personal"
            and (ds.key not in outside.DATASETS or "rating" in query.metrics)
        ):
            asked.leave(widget, "personal")
            continue
        if ds is not None and ds.scope == "personal" and _OWN & set(query.dimensions):
            asked.leave(widget, "own")
            continue
        _in_time(until)
        ctx: Context = door if ds is not None and ds.key in outside.DATASETS else plain
        answer = _only_days(widget_answers.answer(ctx, widget, page.frame))
        if answer["state"] != "ready" or answer["result"] is None:
            asked.leave(widget, "failed", (answer["error"] or {}).get("message"))
            continue
        with scope.as_person(db, user):
            asked.permissions |= set(engine.prepare(ctx, query).permissions)
        asked.counts(answer["result"])
        asked.answers.append(answer)
    asked.answers = frozen.fit(asked.answers, 1024 * 1024)
    for answer in asked.answers:
        if answer["result"] is not None:
            answer["result"] = _said(answer["result"], _HERE)
    return asked


def _said(result: Mapping[str, Any], known: Mapping[str, str]) -> dict[str, Any]:
    """An answer with its warnings as others read them."""
    said = [{**w, "message": known[w["code"]]} for w in result["warnings"] if w["code"] in known]
    return {**result, "warnings": said}


def _period(door: Context, frame: Frame) -> dict[str, Any]:
    """The page's period as others may know it; empty when it isn't there any more (a deleted chapter)."""
    try:
        with scope.as_person(door.db, door.user):
            span = engine.span_for(door, None, frame.period)
    except SonaraError:
        return {}
    named = {"label": period_text(span.first, span.last)} if frame.period.spec is not None else {}
    return {**span.out(), **named}


def _only_days(answer: dict[str, Any]) -> dict[str, Any]:
    """An answer whose periods are only their days. An era is named after what somebody listened to (which may be hidden), a
    chapter by the person themselves, and both are known by an id of theirs."""
    result = answer["result"]
    if result is None:
        return answer
    earlier = result.get("comparison")
    for key, found in (("period", result["period"]), ("compare", earlier["period"] if earlier else None)):
        asked = answer["query"].get(key)
        if found is None or not isinstance(asked, Mapping) or "spec" not in asked:
            continue
        days = {key: {"from": found["from"], "to": found["to"]}}
        said = {**found, "label": period_text(*(date.fromisoformat(found[k]) for k in ("from", "to")))}
        named = {"period": said} if key == "period" else {"comparison": {**earlier, "period": said}}
        result = {**result, **named, "query": {**result["query"], **days}}
        answer = {**answer, "query": {**answer["query"], **days}}
    return {**answer, "result": result}


def _question(asked: Asked, widget: Widget, frame: Frame) -> InsightsQuery | None:
    try:
        return widgets.question(widget, frame)[0]
    except ValidationFailed as exc:
        asked.leave(widget, "failed", exc.message)
        return None


def _in_time(until: float) -> None:
    if time.monotonic() >= until:
        raise ServiceUnavailable("This takes a while to count. Try again in a moment, it goes on from here.",
                                 details={"reason": "busy"}, headers={"Retry-After": "2"})  # fmt: skip


# --- for people without an account ------------------------------------------------------------------------------------------


def charts(
    db: Session, user: User, page: Page, *, include_imported: bool = False, delay_days: int = 0
) -> tuple[dict[str, Any], Asked]:
    """``{"title", "period", "sections": [{"title", "blocks": [{"title", "chart" | "text"}]}]}`` and what was left out. The
    numbers are those of the report's time, but end ``delay_days`` before it was made."""
    asked = Asked()
    ctx = outside.OutsideContext(
        db, user, include_imported=include_imported, delay_days=delay_days, now=page.as_of
    )
    blocks: dict[str, dict[str, Any]] = {}
    times: dict[str, str] = {}
    until = time.monotonic() + BUDGET_S
    for widget in page.widgets:
        if widget.type == "text":
            blocks[widget.id] = {"title": widget.title, "text": widget.options.text or "", "chart": None}
            continue
        if widget.type == "module":
            asked.leave(widget, "module")
            continue
        query = _question(asked, widget, page.frame)
        if query is None:
            continue
        _in_time(until)
        if (code := _refused(ctx, query)) is not None:
            asked.leave(widget, code)
            continue
        made = _chart(asked, ctx, widget, page.frame)
        if made is not None:
            chart, times[widget.id] = made
            blocks[widget.id] = {"title": widgets.title_of(widget), "text": None, "chart": chart}
    # The report's time is all of them together. When they are about different days, each chart says its own.
    if len(set(times.values())) > 1:
        for key, words in times.items():
            blocks[key]["chart"]["subtitle"] = blocks[key]["chart"]["subtitle"] or words
    sections = []
    for section in page.sections:
        shown = [blocks[i] for i in section["widgets"] if i in blocks]
        if shown:
            sections.append({"title": section["title"], "blocks": shown})
    text = ""
    if asked.first is not None and asked.last is not None:
        text = period_text(date.fromisoformat(asked.first), date.fromisoformat(asked.last))
    return {"title": page.title, "period": text, "sections": sections}, asked


def _refused(ctx: outside.OutsideContext, query: InsightsQuery) -> str | None:
    """Why this question isn't answered for people without an account (a key of :data:`LEFT_OUT`). A filter counts like a
    grouping: "the songs of one evening" and "one song, day by day" are as much of a diary as both together."""
    ds = datasets.get(query.dataset)
    if ds is None:
        return "failed"
    if ds.key not in outside.DATASETS:
        return {"personal": "personal", "library": "library"}.get(ds.scope, "server")
    by = set(query.dimensions)
    if not by <= GROUPINGS:
        return "grouping"
    if not set(query.metrics) <= NUMBERS:
        return "number"
    narrowed = by | filters.used_fields(query.filters)
    if len(by) > 2 or (by & _FINE and len(by) > 1) or (narrowed & _NAMED and narrowed & (_FINE | _ROUND)):
        return "diary"
    try:
        with scope.as_person(ctx.db, ctx.user):
            prepared = engine.prepare(ctx, query)
            spans = [prepared.span, *([prepared.earlier] if prepared.earlier is not None else [])]
            if narrowed & (_ROUND | _KINDS) and any(s.days < SHARE_DAYS for s in spans):
                return "too_short"
            for number, span in enumerate(spans):
                plays = _plays(ctx, query, span)
                if plays < outside.MIN_PLAYS and (number == 0 or plays):
                    return "not_enough"
    except SonaraError:
        return "failed"
    return None


def _plays(ctx: Context, query: InsightsQuery, span: Span) -> int:
    """How many plays an answer about these days rests on."""
    if not query.filters:
        return sum(d.plays for d in history.days(ctx.db, ctx.history, span.first, span.last))
    asked = {"dataset": query.dataset, "metrics": ["plays"], "filters": query.filters,
             "period": {"from": span.first, "to": span.last}}  # fmt: skip
    found = engine.answer(ctx, InsightsQuery.model_validate(asked))
    return int(found["totals"]["plays"]["value"] or 0)


def _chart(asked: Asked, ctx: Context, widget: Widget, frame: Frame) -> tuple[dict[str, Any], str] | None:
    """The chart, and the days it is about in words."""
    from sonara.services.insights.render import results

    answer = _only_days(widget_answers.answer(ctx, widget, frame))
    result = answer["result"]
    if answer["state"] != "ready" or result is None:
        asked.leave(widget, "failed", (answer["error"] or {}).get("message"))
        return None
    result = _said(result, WARNINGS)
    title = widgets.title_of(widget)
    try:
        spec = results.from_result(result, kind=widget.type, title=title, metric=widget.options.metric)
    except ValueError:
        try:
            spec = results.from_result(result, title=title)
        except ValueError:
            asked.leave(widget, "not_drawn")
            return None
    asked.counts(result)
    days = [date.fromisoformat(result["period"][k]) for k in ("from", "to")]
    return spec.model_copy(update={"pictures": ()}).model_dump(mode="json"), period_text(days[0], days[1])
