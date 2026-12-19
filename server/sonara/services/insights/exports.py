"""Files people take out of Insights (decisions §14.3, spec 58.42): ``insights_exports``.

What can be asked for (:class:`Ask`): the listening ``history``; an answer (``query``); a ``report``'s run or a dashboard, whole
or one widget of it; a ``comparison``; the ``taste`` profile. The stored kind also says whose numbers they are: a question about
the library is ``library``, one that needs a permission ``administrative``.

Small ones are written while the person waits, the rest (a long history, every PDF) in an Insights job (kind ``export``). The
file is ``<data>/exports/insights/<id>/<name>``; it goes after ``insights.retention.exports`` days.

**Whose.** Only who made a file can fetch it, signed in (never with an API key), and only while they still hold every
permission its numbers needed and their account may still see the same parts of the library (:func:`download`). Other people's
names are "Person 1", "Person 2" unless they asked for names.

**For others.** :func:`create` for a person or a workflow, :func:`of_run` for the files of a scheduled report. A kind whose
content another area makes registers it: ``@exports.content("taste")``.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib
import logging
import os
import re
import shutil
import unicodedata
import uuid
from collections.abc import Callable, Iterable, Iterator, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Literal
from zoneinfo import ZoneInfo

from pydantic import Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.csv import encoded
from sonara.core.errors import Conflict, Forbidden, NotFound, QueryTooHeavy, SonaraError, ValidationFailed
from sonara.core.paths import safe_join
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import InsightsExport, InsightsJob, InsightsReportRun, User
from sonara.services import audit, imported_history
from sonara.services.insights import (
    compare,
    dashboards,
    export_files,
    history_file,
    jobs,
    registry,
    signals,
    tick,
    widget_answers,
    widgets,
)
from sonara.services.insights import config as settings
from sonara.services.insights.export_files import MEDIA_TYPES, Made, Page, Part
from sonara.services.insights.query import datasets, engine, periods
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import CompareRequest, InsightsQuery, Period
from sonara.services.insights.scope import as_person, restriction_signature
from sonara.services.timemachine import history

__all__ = ["KINDS", "Ask", "Chart", "ModuleFormat", "active", "content", "create", "delete", "download", "folder", "formats",
           "get", "listing", "of_run", "out"]  # fmt: skip

logger = logging.getLogger("sonara.insights.exports")

KINDS = ("history", "query", "report", "comparison", "taste")
ACTIVE = ("queued", "running")
MODULE = "module"  # the format of files that modules write
AT_ONCE = 5_000  # plays written while somebody waits
LOST_AFTER = timedelta(minutes=30)
KEEP_GONE = timedelta(days=30)  # how long the list says that a file is gone
NOT_MADE = "This file couldn't be made."
GONE = "This file is gone. Make it again."
_PICTURES = ("png", "svg")
_UNSAFE = re.compile(r"[^\w.-]+")
# The codes whose message was written for people
_FOR_PEOPLE = frozenset(
    {"forbidden", "query_too_heavy", "validation_error", "not_found", "conflict", "module_failed"}
)


class Chart(widgets.Strict):
    """How a picture shows an answer. ``type``: as a widget has it (``bar``, ``line`` …; default: what fits). ``metric``: which of
    its numbers. ``dark``: for a dark background."""

    type: str | None = Field(default=None, max_length=24)
    metric: str | None = Field(default=None, max_length=64)
    dark: bool = False


class ModuleFormat(widgets.Strict):
    """A file format that a module offers (``GET /insights/exports/formats``)."""

    module_id: str = Field(min_length=1, max_length=64)
    key: str = Field(min_length=1, max_length=64)


class Ask(widgets.Strict):
    """What file somebody wants. ``kind`` decides what else it takes: ``history`` a ``period`` (default: everything), ``query``
    a ``query``, ``report`` a ``run_id`` or a ``dashboard_id`` (``widget``: only this one), ``comparison`` a ``compare``, ``taste`` a ``period`` (default: the last
    year, as on its page)."""

    kind: Literal["history", "query", "report", "comparison", "taste"]
    format: Literal["csv", "json", "jsonl", "png", "svg", "pdf", "module"]
    title: str | None = Field(default=None, max_length=200)
    period: Period | None = None
    query: InsightsQuery | None = None
    run_id: uuid.UUID | None = None
    dashboard_id: uuid.UUID | None = None
    widget: str | None = Field(default=None, max_length=32)
    compare: CompareRequest | None = None
    chart: Chart | None = None
    module: ModuleFormat | None = None
    names: bool = Field(default=False, description="With other people's names instead of Person 1, Person 2")


Build = Callable[[Context, Ask], Page]
_contents: dict[str, Build] = {}


def content(kind: str) -> Callable[[Build], Build]:
    """Decorator: what a file of this kind has in it. It runs in the request or in the job, with the person's rights, and only
    reads."""

    def decorate(fn: Build) -> Build:
        if kind not in KINDS:
            raise ValueError(f"there is no export {kind!r}")
        _contents[kind] = fn
        return fn

    return decorate


# --- checking what is asked -----------------------------------------------------------------------------------------------


@dataclass
class _Plan:
    """``kind``: as it's stored. ``now``: it can be made while the person waits. ``others``: it comes from somebody else's
    report."""

    kind: str
    title: str
    permissions: list[str]
    now: bool = True
    others: bool = False


_NEEDS: dict[str, tuple[str, ...]] = {"query": ("query",), "comparison": ("compare",)}
_TAKES: dict[str, set[str]] = {
    "history": {"period"}, "query": {"query", "chart", "module"}, "report": {"run_id", "dashboard_id", "widget", "chart"},
    "comparison": {"compare"}, "taste": {"period"},
}  # fmt: skip
_PARTS = ("period", "query", "run_id", "dashboard_id", "widget", "compare", "chart", "module")


def _check(ctx: Context, ask: Ask) -> _Plan:
    """Whether this can be made for this person. Raises ValidationFailed, Forbidden or NotFound."""
    problems: dict[str, list[str]] = {}
    for name in _PARTS:
        given = getattr(ask, name) is not None
        if given and name not in _TAKES[ask.kind]:
            problems[name] = [f"doesn't belong to an export of kind {ask.kind}"]
        elif not given and name in _NEEDS.get(ask.kind, ()):
            problems[name] = ["is needed"]
    if ask.kind == "report" and (ask.run_id is None) == (ask.dashboard_id is None):
        problems["run_id"] = ["give a run_id or a dashboard_id"]
    if (ask.format == MODULE) != (ask.module is not None):
        problems["module"] = ["goes with the format module"]
    one = ask.kind == "query" or (ask.kind == "report" and ask.widget is not None)
    if ask.format in _PICTURES and not one:
        problems["format"] = ["a picture shows one answer. Choose a widget, or another format"]
    if ask.kind == "history" and ask.format not in history_file.FORMATS:
        problems["format"] = [f"a history is written as one of {', '.join(history_file.FORMATS)}"]
    if ask.chart is not None and ask.chart.type is not None and ask.chart.type not in registry.WIDGET_TYPES:
        problems["chart.type"] = ["is no kind of chart"]
    if problems:
        raise ValidationFailed(problems)
    plan = _PLANS[ask.kind](ctx, ask)
    if ask.title and (title := " ".join(ask.title.split())):
        plan.title = title
    if ask.format in ("pdf", MODULE):
        plan.now = False
    return plan


def _plan_history(ctx: Context, ask: Ask) -> _Plan:
    with as_person(ctx.db, ctx.user):
        span = engine.span_for(ctx, None, ask.period or Period(preset="lifetime"))
        few = history_file.count(ctx.db, ctx.history, span.first, span.last, AT_ONCE + 1) <= AT_ONCE
    return _Plan("history", "Listening history", [], few)


def _plan_query(ctx: Context, ask: Ask) -> _Plan:
    assert ask.query is not None
    with as_person(ctx.db, ctx.user):
        prepared = engine.prepare(ctx, ask.query)
    if ask.module is not None and export_files.about_people(
        prepared.dataset, (d.key for d in prepared.dimensions), prepared.filters
    ):
        raise Forbidden(export_files.NOT_FOR_MODULES)
    permissions = prepared.permissions
    kind = {"personal": "query", "library": "library"}.get(prepared.dataset.scope, "administrative")
    title = prepared.metrics[0].label
    if prepared.dimensions:
        title += f" by {prepared.dimensions[0].label.lower()}"
    return _Plan("administrative" if permissions else kind, title, permissions)


def _run(ctx: Context, ask: Ask) -> InsightsReportRun:
    from sonara.services.insights import report_runs

    assert ask.run_id is not None
    run = report_runs.open_run(ctx.db, ctx.user, ask.run_id, via_key=ctx.via_key)
    if run.status != "ready":
        raise Conflict("This report isn't ready.", details={"status": run.status})
    return run


def _plan_report(ctx: Context, ask: Ask) -> _Plan:
    if ask.run_id is not None:
        from sonara.services.insights import report_runs

        run = _run(ctx, ask)
        titles = {str(a["id"]): str(a.get("title") or "") for a in report_runs.answers_of(run, ctx.user_id)}
        plan = _Plan("report", run.title, list(run.permissions), others=run.user_id != ctx.user_id)
    else:
        assert ask.dashboard_id is not None
        row = dashboards.get(ctx.db, ctx.user, ask.dashboard_id)
        page = dashboards.stored(row)
        titles = {w.id: widgets.title_of(w) for w in page.widgets}
        needed = sorted(widgets.needs_of(page.widgets, page.filters).permissions)
        plan = _Plan("report", row.name, needed, now=False)
    if not titles:
        raise Conflict("There is nothing in it yet.")
    if ask.widget is not None:
        if ask.widget not in titles:
            raise ValidationFailed({"widget": ["isn't in it"]})
        plan.title = titles[ask.widget] or plan.title
    if plan.permissions:
        plan.kind = "administrative"
    return plan


def _plan_comparison(ctx: Context, ask: Ask) -> _Plan:
    assert ask.compare is not None
    there = {s.key: s for s in compare.sections(ctx)}
    chosen = ask.compare.sections if ask.compare.sections is not None else list(there)
    if strange := [k for k in chosen if k not in there]:
        raise ValidationFailed({"compare.sections": [f"there is no {strange[0]!r}"]})
    needed = {p for key in chosen if (p := _held(ctx, there[key].permission)) is not None}
    return _Plan("comparison", "Comparison", sorted(needed))


def _plan_taste(ctx: Context, ask: Ask) -> _Plan:
    jobs.load_modules()
    if "taste" not in _contents:
        raise Conflict("There is no taste profile on this server yet.")
    if ask.period is not None:
        with as_person(ctx.db, ctx.user):
            engine.span_for(ctx, None, ask.period)  # says what is wrong with it
    return _Plan("taste", "Taste profile", [])


_PLANS: dict[str, Callable[[Context, Ask], _Plan]] = {
    "history": _plan_history, "query": _plan_query, "report": _plan_report, "comparison": _plan_comparison, "taste": _plan_taste,
}  # fmt: skip


def _held(ctx: Context, permission: Any) -> str | None:
    """The permission that lets this person see something (None: playing music is enough)."""
    options = (permission,) if isinstance(permission, str) else permission or ()
    held = next((p for p in options if ctx.has(p)), None)
    return None if held == datasets.READ else held


# --- asking for one -------------------------------------------------------------------------------------------------------


def _new(db: Session, user: User, ask: Ask, plan: _Plan, *, notify: bool) -> InsightsExport:
    row = InsightsExport(
        id=uuid.uuid4(), user_id=user.id, kind=plan.kind, format=ask.format, status="queued", permissions=plan.permissions,
        params={"ask": ask.model_dump(mode="json", by_alias=True, exclude_none=True), "title": plan.title[:200],
                "notify": notify, "others": plan.others, "seen": restriction_signature(user)},
    )  # fmt: skip
    db.add(row)
    db.flush()
    db.refresh(row)
    if plan.kind == "administrative":
        audit.record(db, "insights.export_requested", actor=user, target_type="insights_export", target_id=row.id,
                     details={"kind": ask.kind, "format": ask.format})  # fmt: skip
    return row


def _queue(db: Session, row: InsightsExport, origin: str, actor_id: uuid.UUID | None) -> InsightsJob:
    return jobs.create(db, "export", user_id=row.user_id, job_key=_key(row.id), params={"export_id": str(row.id)},
                       origin=origin if origin in registry.JOB_ORIGINS else "system", actor_id=actor_id)  # fmt: skip


def create(
    ctx: Context,
    ask: Ask,
    *,
    at_once: bool = False,
    notify: bool = False,
    origin: str = "user",
    actor_id: uuid.UUID | None = None,
) -> InsightsExport:
    """A file for the person of ``ctx``. ``at_once``: a small one is written now and comes back ``ready``; whatever takes longer
    is made in a job (``queued``), and ``notify`` tells them when it's there. Conflict when too many of theirs are being made."""
    db, user = ctx.db, ctx.user
    plan = _check(ctx, ask)
    db.scalar(select(User.id).where(User.id == user.id).with_for_update())  # so nobody passes the limit twice
    most = settings.settings(db).max_exports
    if active(db, user.id) >= most:
        raise Conflict(
            f"{most} of your files are still being made. Wait for one of them.", details={"limit": most}
        )
    row = _new(db, user, ask, plan, notify=notify)
    if at_once and plan.now:
        try:
            _write(ctx, row, ask)
            _ready(db, row)
            return row
        except QueryTooHeavy:
            _clear(row.id)  # longer than somebody waits: a job has more time
        except BaseException:
            _clear(row.id)
            raise
    _queue(db, row, origin, actor_id)
    return row


def of_run(db: Session, owner: User, run: InsightsReportRun, formats: Iterable[str]) -> list[InsightsExport]:
    """The files that go with a finished run, made in jobs. They don't count against what a person may have on the way: there
    are as many as their schedules ask for."""
    made = []
    for fmt in dict.fromkeys(formats):
        ask = Ask.model_validate({"kind": "report", "format": fmt, "run_id": run.id})
        plan = _Plan("administrative" if run.permissions else "report", run.title, list(run.permissions))
        row = _new(db, owner, ask, plan, notify=False)
        _queue(db, row, "schedule", None)
        made.append(row)
    return made


def active(db: Session, user_id: uuid.UUID) -> int:
    """How many files of a person are still being made."""
    stmt = select(func.count()).where(InsightsExport.user_id == user_id, InsightsExport.status.in_(ACTIVE))
    return db.scalar(stmt) or 0


def _key(export_id: uuid.UUID) -> str:
    return f"export:{export_id}"


# --- what is in it --------------------------------------------------------------------------------------------------------


def _page(ctx: Context, ask: Ask, title: str, job: jobs.JobContext | None) -> Page:
    """The page behind a file."""
    if ask.kind == "comparison":
        assert ask.compare is not None
        return _compared(compare.page(ctx, ask.compare), title)
    if ask.kind == "taste":
        with as_person(ctx.db, ctx.user):
            return _contents["taste"](ctx, ask)
    if ask.run_id is not None:
        from sonara.services.insights import report_runs

        found = report_runs.out(ctx.db, ctx.user, _run(ctx, ask))
        return export_files.page_of(title, found["widgets"], name="report", sections=found["sections"],
                                    period=found["period"], as_of=found["as_of"])  # fmt: skip
    return _live(ctx, ask, title, job)


def _live(ctx: Context, ask: Ask, title: str, job: jobs.JobContext | None) -> Page:
    """What a dashboard shows now."""
    assert ask.dashboard_id is not None
    page = dashboards.stored(dashboards.get(ctx.db, ctx.user, ask.dashboard_id))
    frame = dashboards.frame_of(ctx, page)
    answers = []
    chosen = [w for w in page.widgets if ask.widget in (None, w.id)]
    for number, widget in enumerate(chosen):
        if job is not None:  # also: a module is asked with nothing uncommitted
            job.checkpoint(percent=round(90 * number / len(chosen), 1))
        found = widget_answers.answer(ctx, widget, frame, fetching=job is not None)
        shown = widget.options
        answers.append({**found, "text": shown.text, "note": shown.note, "metric": shown.metric})
    with as_person(ctx.db, ctx.user):
        span = engine.span_for(ctx, None, frame.period)
    sections = [{"title": s.title, "widgets": [w.id for w in s.widgets]} for s in page.sections]
    return export_files.page_of(title, answers, name="dashboard", period=span.out(), as_of=utc_iso(ctx.now), sections=sections)  # fmt: skip


_STATUS = {"too_heavy": "This takes too long to count for these periods.", "failed": "This couldn't be counted.",
           "empty": "There is nothing here for these periods.", "unavailable": "This doesn't apply to these periods."}  # fmt: skip


def _compared(found: dict[str, Any], title: str) -> Page:
    """A comparison as a page: a section for each subject, with every answer of the query engine in it; what else a section
    says is in JSON files only."""
    sections = []
    for item in found["sections"]:
        parts = _said(item, item["title"])
        for other, said in zip(found["more"], item["more"], strict=True):
            parts += _said(said, f"{item['title']}, against {export_files.days_of(other['period'])}")
        sections.append((item["title"], parts))
    more = {
        "to": found["to"],
        "more": found["more"],
        "same_part": found["same_part"],
        "calculation_version": found["calculation_version"],
    }
    against = [found["to"], *(other["period"] for other in found["more"])]
    return Page(title, "comparison", sections, period=found["period"],
                lines=[f"Compared with {export_files.days_of(period)}" for period in against], as_of=found["computed_at"],
                data=more)  # fmt: skip


def _said(item: dict[str, Any], name: str) -> list[Part]:
    """What a section said about one pair of periods."""
    if item["status"] != "ready":
        return [
            Part(title=name, type="text", error=item.get("message") or _STATUS.get(item["status"], NOT_MADE))
        ]
    parts = [Part(title=called, result=answer) for called, answer in _answers_in(item["data"], name)]
    if (rest := _without_answers(item["data"])) is not None:
        parts.append(Part(title=name, type="text", data=rest))
    return parts


def _is_answer(value: Any) -> bool:
    return isinstance(value, dict) and {"columns", "rows", "totals"} <= value.keys()


def _answers_in(value: Any, name: str) -> Iterator[tuple[str, dict[str, Any]]]:
    """Every answer of the query engine in what a section said, with a name."""
    if _is_answer(value):
        yield name, value
    elif isinstance(value, dict):
        for key, inner in value.items():
            title = inner.get("title") if isinstance(inner, dict) else None
            yield from _answers_in(
                inner, title if isinstance(title, str) and title else f"{name}: {key.replace('_', ' ')}"
            )


def _without_answers(value: Any) -> Any:
    """The rest of it (None: nothing)."""
    if _is_answer(value):
        return None
    if not isinstance(value, dict):
        return value
    return {k: kept for k, v in value.items() if (kept := _without_answers(v)) is not None} or None


def _made(ctx: Context, ask: Ask, title: str, job: jobs.JobContext | None, created: datetime) -> Made:
    """The file in pieces (everything but a history)."""
    notes: list[str] = []
    if ask.kind == "query":
        assert ask.query is not None
        chart = ask.chart or Chart()
        made = _one(
            ask, Part(type=chart.type or "", result=engine.answer(ctx, ask.query)), title, created, notes
        )
    else:
        page = _page(ctx, ask, title, job)
        if ask.widget is not None:
            part = next((p for _, p in page.parts if p.id == ask.widget), None)
            if part is None:
                raise NotFound("This widget isn't in it any more.")
            if part.result is not None:
                made = _one(ask, part, title, created, notes)
            elif part.error or ask.format not in ("pdf", "json"):
                raise ValidationFailed({"widget": [part.error or "has no numbers. Choose PDF or JSON"]})
            else:
                made = export_files.page_file(Page(title, page.name, [("", [part])], page.period), ask.format, created=created)  # fmt: skip
        else:
            parts = [p for _, p in page.parts]
            for part, result in zip(parts, _named(ask, [p.result for p in parts], notes), strict=True):
                part.result = result
            made = export_files.page_file(page, ask.format, created=created)
    made.notes[:0] = notes
    return made


def _one(ask: Ask, part: Part, title: str, created: datetime, notes: list[str]) -> Made:
    """One answer as a file."""
    chart = ask.chart or Chart()
    result = _named(ask, [part.result], notes)[0]
    assert result is not None
    try:
        return export_files.answer_file(result, ask.format, title=title, created=created, look=chart.type or part.type or None,
                                        metric=chart.metric or part.metric, dark=chart.dark)  # fmt: skip
    except ValueError as reason:  # this kind of chart can't show it, with the reason as a sentence
        raise ValidationFailed({"chart": [str(reason)]}) from None


def _named(
    ask: Ask, results: Sequence[dict[str, Any] | None], notes: list[str]
) -> list[dict[str, Any] | None]:
    if ask.names:
        return list(results)
    found, people = export_files.without_names(results)
    if people:
        notes.append("People are called Person 1, Person 2 and so on in this file.")
    return found


# --- writing --------------------------------------------------------------------------------------------------------------


def folder(export_id: uuid.UUID) -> Path:
    return safe_join(get_settings().data_dir, f"exports/insights/{export_id}")


def clear_files(export_ids: Iterable[uuid.UUID]) -> None:
    """Delete the files of exports whose rows are gone."""
    for export_id in export_ids:
        _clear(export_id)


def _clear(export_id: uuid.UUID) -> None:
    shutil.rmtree(folder(export_id), ignore_errors=True)


def _filename(title: str, kind: str, day: str, extension: str) -> str:
    plain = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode()
    name = _UNSAFE.sub("-", plain).strip("-._").lower()[:60].strip("-._") or kind
    return f"sonara-{name}-{day}.{extension}"


def _write(ctx: Context, row: InsightsExport, ask: Ask, job: jobs.JobContext | None = None) -> None:
    """Write the file, and into ``row`` what there is to say about it."""
    created, title = utcnow(), str(row.params["title"])
    target = folder(row.id)
    target.mkdir(parents=True, exist_ok=True)
    part = target / "file.part"
    extension, media_type = str(ask.format), MEDIA_TYPES.get(ask.format, "application/octet-stream")
    notes: list[str] = []
    if ask.kind == "history":
        notes = _write_history(ctx, part, ask, job, created)
    elif ask.format == MODULE:
        data, extension, media_type = _by_module(ctx, ask, title, job, notes)
        part.write_bytes(data)
    else:
        made = _made(ctx, ask, title, job, created)
        with part.open("wb") as file:
            for piece in made.pieces:
                file.write(piece)
        notes = made.notes
    digest = hashlib.sha256()
    with part.open("rb") as file:
        while piece := file.read(1024 * 1024):
            digest.update(piece)
    row.size_bytes, row.sha256 = part.stat().st_size, digest.hexdigest()
    row.filename = _filename(
        title, row.kind, created.astimezone(ZoneInfo(ctx.tz)).date().isoformat(), extension
    )
    os.replace(part, target / row.filename)
    row.params = {**row.params, "notes": list(dict.fromkeys(notes)), "media_type": media_type}


def _write_history(
    ctx: Context, part: Path, ask: Ask, job: jobs.JobContext | None, created: datetime
) -> list[str]:
    """A month at a time. A job that continues cuts the file off behind the last month it finished and goes on there."""
    with as_person(ctx.db, ctx.user):
        span = engine.span_for(ctx, None, ask.period or Period(preset="lifetime"))
        scope = ctx.history
        writer = history_file.Writer(ctx.db, scope, ask.format)
    start, size = span.first, 0
    done = job.progress if job is not None else {}
    if (
        done.get("since") == span.first.isoformat()
        and part.is_file()
        and part.stat().st_size >= done["bytes"]
    ):
        start = date.fromisoformat(done["through"]) + timedelta(days=1)
        size, writer.rows = done["bytes"], done["rows"]
    parts = history_file.months(start, span.last) if ctx.known is not None else []
    with part.open("r+b" if size else "wb") as file:
        file.truncate(size)
        file.seek(size)
        if not size:
            file.write(writer.head(span.out(), created).encode())
        for first, last in parts:
            with as_person(ctx.db, ctx.user):
                for piece in encoded(writer.month(first, last)):
                    file.write(piece)
            if job is not None:
                file.flush()
                os.fsync(file.fileno())
                percent = 99 * ((last - span.first).days + 1) / ((span.last - span.first).days + 1)
                job.checkpoint(percent=round(percent, 1), bytes=file.tell(), rows=writer.rows, through=last.isoformat(),
                               since=span.first.isoformat())  # fmt: skip
                if last < span.last:
                    job.give_way()  # other people's reports and files don't wait for all of it
        file.write(writer.tail().encode())
    notes = []
    if (summarized := history.summarized_until(ctx.db, scope, span.first)) is not None and parts:
        through = periods.bucket_label("day", min(summarized, span.last).isoformat())
        notes.append(
            f"Plays up to {through} were summarized, so they aren't in this file one by one. “Download my data” has their sums."
        )
    if scope.sources.everything:
        return notes
    if not imported_history.get(ctx.db, ctx.user).includes("statistics"):
        return [*notes, "Imported plays aren't in this file: you keep them out of Statistics and Insights."]
    return [*notes, "The imports you keep out of Statistics and Insights aren't in this file."]


def _by_module(
    ctx: Context, ask: Ask, title: str, job: jobs.JobContext | None, notes: list[str]
) -> tuple[bytes, str, str]:
    """A file that a module writes from an answer: its content, its extension and its media type."""
    assert ask.module is not None
    assert ask.query is not None
    assert job is not None
    try:
        extensions = importlib.import_module("sonara.services.insights.extensions")
    except ImportError:
        raise NotFound("The module this format came from isn't installed any more.") from None
    result = _named(ask, [engine.answer(ctx, ask.query)], notes)[0]
    job.checkpoint()  # a module is asked with nothing uncommitted
    try:
        made = extensions.make_file(
            ctx.db, ctx.user, ask.module.module_id, ask.module.key, result, title=title
        )
    except extensions.ExtensionFailed as reason:
        job.fail(str(reason), code="module_failed")
    extension = re.sub(r"[^a-z0-9]", "", str(made.extension).lower())[:8] or "bin"
    return made.content, extension, str(made.media_type)


def _ready(db: Session, row: InsightsExport) -> None:
    row.status, row.error, row.finished_at = "ready", None, utcnow()
    days = settings.settings(db).retention.exports
    row.expires_at = row.finished_at + timedelta(days=days) if days is not None else None
    db.flush()


def _read(db: Session, raw: Any) -> InsightsExport | None:
    return db.get(InsightsExport, uuid.UUID(str(raw)), populate_existing=True) if raw else None


@jobs.handler("export")
def _make(job: jobs.JobContext) -> dict[str, Any]:
    db = job.db
    row = _read(db, job.params.get("export_id"))
    if row is None or row.status not in ACTIVE:
        return {}
    if not job.user.has_permission("library.stream") or not job.user.has_permission(registry.USE):
        job.fail("Your account may not export any more.", code="forbidden")
    row.status = "running"
    job.checkpoint()
    ctx = engine.context(db, job.user, background=True)
    ask = Ask.model_validate(row.params["ask"])
    row.permissions = _check(ctx, ask).permissions  # their rights, and what it is made from, as they are now
    row.params = {**row.params, "seen": restriction_signature(job.user)}
    _write(ctx, row, ask, job)
    _ready(db, row)
    signals.send(db, "export_finished", job.user, export_id=row.id, kind=row.kind, format=row.format,
                 notify=bool(row.params.get("notify")))  # fmt: skip
    return {"export_id": str(row.id)}


def _failed(db: Session, row: InsightsExport, code: str, message: str, *, cancelled: bool = False) -> None:
    row.status, row.finished_at = "cancelled" if cancelled else "failed", utcnow()
    row.error = {"code": code, "message": message}
    _clear(row.id)
    db.flush()


@jobs.on_end("export")
def _ended(db: Session, job: InsightsJob) -> None:
    """The job failed for good or was cancelled."""
    row = _read(db, (job.params or {}).get("export_id"))
    if row is None or row.status not in ACTIVE:
        return
    if job.status == "cancelled":
        _failed(db, row, "cancelled", job.error or "It was cancelled.", cancelled=True)
        return
    code = str((job.result or {}).get("code") or "")
    code, message = (code, job.error or NOT_MADE) if code in _FOR_PEOPLE else ("internal_error", NOT_MADE)
    _failed(db, row, code, message)
    owner = db.get(User, row.user_id)
    if owner is not None:
        signals.send(db, "export_failed", owner, export_id=row.id, kind=row.kind, format=row.format, code=code,
                     notify=bool(row.params.get("notify")))  # fmt: skip


# --- reading --------------------------------------------------------------------------------------------------------------


def get(db: Session, user: User, export_id: uuid.UUID) -> InsightsExport:
    """One of the person's own files."""
    row = db.scalar(
        select(InsightsExport).where(InsightsExport.id == export_id, InsightsExport.user_id == user.id)
    )
    if row is None:
        raise NotFound("File not found.")
    return row


def listing(
    db: Session, user: User, *, before: tuple[datetime, uuid.UUID] | None = None, limit: int = 20
) -> list[InsightsExport]:
    """The person's files, the newest first (those that are gone stay in the list for a month, as ``expired``)."""
    made, row_id = InsightsExport.created_at, InsightsExport.id
    stmt = select(InsightsExport).where(InsightsExport.user_id == user.id)
    if before is not None:
        stmt = stmt.where((made < before[0]) | ((made == before[0]) & (row_id < before[1])))
    return list(db.scalars(stmt.order_by(made.desc(), row_id.desc()).limit(limit)))


def _over(row: InsightsExport) -> bool:
    return row.expires_at is not None and row.expires_at <= utcnow()


def out(db: Session, row: InsightsExport) -> dict[str, Any]:
    """A file in a list."""
    params = row.params or {}
    ask = params.get("ask") or {}
    job = jobs.active(db, _key(row.id)) if row.status in ACTIVE else None
    return {"id": row.id, "kind": row.kind, "format": row.format, "title": params.get("title") or "",
            "status": "expired" if row.status == "ready" and _over(row) else row.status, "filename": row.filename,
            "size_bytes": row.size_bytes, "sha256": row.sha256, "error": row.error, "notes": params.get("notes") or [],
            "run_id": ask.get("run_id"), "dashboard_id": ask.get("dashboard_id"),
            "job_id": job.id if job is not None else None,
            "percent": (job.progress or {}).get("percent") if job is not None else None,
            "created_at": row.created_at, "finished_at": row.finished_at, "expires_at": row.expires_at}  # fmt: skip


def download(db: Session, user: User, export_id: uuid.UUID) -> tuple[Path, str, str]:
    """The file, its name and its media type, for the person who made it: as long as they may still see everything in it."""
    row = get(db, user, export_id)
    if row.status in ACTIVE:
        raise Conflict("This file isn't ready yet.", details={"status": row.status})
    if row.status != "ready" or row.filename is None or _over(row):
        raise NotFound(GONE)
    if missing := sorted(p for p in row.permissions if not user.has_permission(p)):
        raise Forbidden(
            "You don't have a permission the numbers in this file need.", details={"missing": missing}
        )
    if row.params.get("seen") != restriction_signature(user):
        raise Conflict(
            "What your account may see has changed since. Make this file again.",
            details={"reason": "changed"},
        )
    if row.params.get("others"):  # from somebody else's report: they may have taken it back
        from sonara.services.insights import report_runs

        report_runs.open_run(db, user, uuid.UUID(str(row.params["ask"]["run_id"])))
    path = safe_join(folder(row.id), row.filename)
    if not path.is_file():
        raise NotFound(GONE)
    return path, row.filename, str(row.params.get("media_type") or "application/octet-stream")


def delete(db: Session, user: User, export_id: uuid.UUID) -> None:
    """Delete a file now; one that is still being made is stopped."""
    row = get(db, user, export_id)
    if row.status in ACTIVE and (job := jobs.active(db, _key(row.id))) is not None:
        jobs.cancel(db, job)
    db.delete(row)
    db.flush()
    _clear(export_id)


def formats(db: Session, user: User) -> list[dict[str, Any]]:
    """The file formats that modules add (``extensions.export_formats``)."""
    try:
        extensions = importlib.import_module("sonara.services.insights.extensions")
        return list(extensions.export_formats(db, user))
    except ImportError:
        return []
    except SonaraError:
        logger.warning("the file formats of modules couldn't be read")
        return []


# --- tidying up -----------------------------------------------------------------------------------------------------------


@tick.step("exports.tidy", every=timedelta(hours=1), order=310, always=True)
def _tidy(db: Session, now: datetime) -> int:
    """Files whose time is over go, and so do folders without a row (of an account that was deleted, of a request that
    failed); a file whose job was lost has failed. Their rows go a month later."""
    row_, count = InsightsExport, 0
    for row in db.scalars(select(row_).where(row_.status == "ready", row_.expires_at <= now).limit(500)):
        row.status = "expired"
        _clear(row.id)
        count += 1
    for row in db.scalars(
        select(row_).where(row_.status.in_(ACTIVE), row_.created_at < now - LOST_AFTER).limit(200)
    ):
        if jobs.active(db, _key(row.id)) is None:
            _failed(db, row, "internal_error", NOT_MADE)
            count += 1
    over = row_.status.in_(("expired", "failed", "cancelled"))
    for row in db.scalars(select(row_).where(over, row_.created_at < now - KEEP_GONE).limit(500)):
        db.delete(row)
        count += 1
    db.flush()
    return count + _orphans(db, now)


def _orphans(db: Session, now: datetime) -> int:
    root = safe_join(get_settings().data_dir, "exports/insights")
    if not root.is_dir():
        return 0
    old: list[uuid.UUID] = []
    for entry in root.iterdir():
        with contextlib.suppress(ValueError, OSError):
            if entry.is_dir() and entry.stat().st_mtime < (now - timedelta(hours=1)).timestamp():
                old.append(uuid.UUID(entry.name))
        if len(old) >= 5000:
            break
    there = set(db.scalars(select(InsightsExport.id).where(InsightsExport.id.in_(old)))) if old else set()
    gone = [export_id for export_id in old if export_id not in there]
    for export_id in gone:
        _clear(export_id)
    return len(gone)
