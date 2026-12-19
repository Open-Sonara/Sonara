"""Runs of reports (decisions §14.2): making the results, keeping them as they were, telling who gets them, and opening them.

:func:`start` makes a run (``insights_report_runs``) and an Insights job of kind ``report`` that fills it. ``run.data``::

    {"config": …, "sections": [{"title": "", "widgets": ["a", "b"]}], "as_of": "2026-03-01T05:00:00+00:00",
     "answers": [<what widget_answers.answer gave>, …], "others": {"answers": […], "left_out": […], "hiding": …, …}}

``others`` is what the people who get the report read (:func:`_for_others`): counted again without what the owner hides from
others (``outside``), never the owner's own numbers. It's there only for a run that went to somebody, and once the owner
hides something more or deletes listening from that time, nobody else opens the run any more.

The definition is kept with the run, so a report that is changed later doesn't change what was made. ``as_of`` is the time the
run is about: the one it was due at, also when the server made it later. While it's being made, the answers so far are in there
too; a job that starts again goes on behind them.

**Failures.** A question that fails for a reason of its own (a permission that is gone, too much to count) leaves its widget
with that reason; the others are made, and the run says it is incomplete (``warnings``). An error of Sonara's is tried again
with growing pauses, three times in all. Nothing at all could be made: the run fails, ``report.last_error`` says why, and the
last good run stays where it is.

**Opening** (:func:`open_run`): the owner, and who got it, with the permissions its numbers needed, held at that moment. What
their account may not see today has no name in it (``frozen.for_reader``). Also a dashboard's snapshot is a run, without a
report (:func:`snapshot`).
"""

from __future__ import annotations

import json
import logging
import time
import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Any

from sqlalchemy import and_, delete, or_, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, Forbidden, NotFound
from sonara.core.timeutil import utc_iso, utcnow
from sonara.models import (
    InsightsDashboard,
    InsightsJob,
    InsightsReport,
    InsightsReportRecipient,
    InsightsReportRun,
    ScheduledTask,
    User,
)
from sonara.services.insights import config as settings
from sonara.services.insights import (
    dashboards,
    frozen,
    jobs,
    outside,
    registry,
    report_schedule,
    reports,
    signals,
    tick,
    widget_answers,
)
from sonara.services.insights.query import datasets, engine
from sonara.services.insights.query.schema import InsightsQuery
from sonara.services.insights.reports import Config
from sonara.services.insights.scope import as_person
from sonara.services.insights.widgets import Frame

__all__ = ["Started", "answers_of", "delete_run", "forget", "history_deleted", "listing", "open_run", "open_to_others", "out", "run_due", "set_keep", "snapshot",
           "start"]  # fmt: skip

logger = logging.getLogger("sonara.insights.reports")

ACTIVE = ("queued", "running")
KEEP_SNAPSHOTS = 50  # a person's dashboard snapshots that aren't kept on purpose
SAVE_EVERY_S = 20.0  # how often what was made so far is stored
LOST_AFTER = timedelta(minutes=30)
NOT_MADE = "This report couldn't be made."
_OPEN_REFUSED = "You don't have a permission the numbers in this report need."
_KEY_REFUSED = "API keys can't read a report with administrative numbers. Sign in instead."
# The codes whose message was written for people (the message of any other is the name of an error)
_FOR_PEOPLE = frozenset({"forbidden", "query_too_heavy", "validation_error", "not_found", "conflict", "not_available",
                         "module_gone", "module_off", "module_not_allowed", "module_failed", "too_large"})  # fmt: skip


@dataclass
class Started:
    """``created`` false: this run was there already (it's still being made, or the same request came twice)."""

    run: InsightsReportRun
    job: InsightsJob | None
    created: bool


def _key(run_id: uuid.UUID) -> str:
    return f"report:{run_id}"


# --- starting -------------------------------------------------------------------------------------------------------------


def start(
    db: Session,
    owner: User,
    report: InsightsReport,
    *,
    by: str = "user",
    deliver: bool = False,
    notify: bool = False,
    formats: Iterable[str] = (),
    keep: bool = False,
    key: str | None = None,
    as_of: datetime | None = None,
    actor_id: uuid.UUID | None = None,
) -> Started:
    """Make a report now, in a job. ``by``: ``user``, ``schedule``, ``flow`` or ``system``. ``deliver``: the people it goes
    to get it. ``notify``: tell the owner when it's done (they always see it in Insights). ``formats``: files made of it
    for the owner (``reports.FORMATS``). ``as_of``: the time it is about. ``key``: the same key gives the same run, so a
    step that is tried again doesn't make a second one.

    One run of a report at a time: while one is being made, that one is returned."""
    db.refresh(report, with_for_update=True)
    if key is not None and (found := _with_key(db, owner.id, key)) is not None:
        return Started(found, jobs.active(db, _key(found.id)), False)
    going = db.scalar(
        select(InsightsReportRun)
        .where(InsightsReportRun.report_id == report.id, InsightsReportRun.status.in_(ACTIVE))
        .order_by(InsightsReportRun.created_at.desc()).limit(1)
    )  # fmt: skip
    if going is not None:
        if (job := jobs.active(db, _key(going.id))) is not None:
            return Started(going, job, False)
        _failed(db, going, "internal_error", NOT_MADE)  # its job was lost
    config = reports.stored(report.config)
    frame = reports.frame_of(db, owner.id, config, report.schedule)
    return _begin(db, owner, config, frame, title=report.name, scope=report.scope, report=report, by=by, deliver=deliver,
                  notify=notify, formats=formats, keep=keep, key=key, as_of=as_of, actor_id=actor_id,
                  sections=[{"title": "", "widgets": [w.id for w in config.widgets]}])  # fmt: skip


def snapshot(
    db: Session,
    owner: User,
    dashboard: InsightsDashboard,
    *,
    title: str | None = None,
    by: str = "user",
    notify: bool = False,
    keep: bool = False,
    key: str | None = None,
    actor_id: uuid.UUID | None = None,
) -> Started:
    """Keep what a dashboard shows now: a run without a report, read and exported like one."""
    if key is not None and (found := _with_key(db, owner.id, key)) is not None:
        return Started(found, jobs.active(db, _key(found.id)), False)
    page = dashboards.stored(dashboard)
    if not page.widgets:
        raise Conflict("There is nothing on this dashboard yet.")
    frame = dashboards.frame_of(engine.context(db, owner), page)
    config = Config(widgets=page.widgets, period=frame.period, compare=page.compare, filters=page.filters)
    needs = reports.needs_of(config)
    scope = "administrative" if needs.administrative or needs.permissions else "personal"
    return _begin(db, owner, config, frame, title=(title or dashboard.name).strip()[:200] or dashboard.name, scope=scope,
                  by=by, notify=notify, keep=keep, key=key, actor_id=actor_id, dashboard_id=dashboard.id,
                  sections=[{"title": s.title, "widgets": [w.id for w in s.widgets]} for s in page.sections])  # fmt: skip


def _begin(
    db: Session,
    owner: User,
    config: Config,
    frame: Frame,
    *,
    title: str,
    scope: str,
    sections: list[dict[str, Any]],
    report: InsightsReport | None = None,
    by: str = "user",
    deliver: bool = False,
    notify: bool = False,
    formats: Iterable[str] = (),
    keep: bool = False,
    key: str | None = None,
    as_of: datetime | None = None,
    actor_id: uuid.UUID | None = None,
    dashboard_id: uuid.UUID | None = None,
) -> Started:
    now = utcnow()
    moment = as_of or now
    config = config.model_copy(update={"period": frame.period})  # what it is about is settled now
    with as_person(db, owner):
        span = engine.span_for(engine.context(db, owner, now=moment), None, frame.period)
    origin = {
        "by": by,
        "delivered": deliver and report is not None,
        "notify": notify,
        "formats": list(formats),
    }
    if key is not None:
        origin["key"] = key[:200]
    if dashboard_id is not None:
        origin["dashboard_id"] = str(dashboard_id)
    run = InsightsReportRun(
        report_id=report.id if report is not None else None, user_id=owner.id, scope=scope, title=title, status="queued",
        period=span.out(), origin=origin, keep=keep, calculation_version=registry.CALCULATION_VERSION, permissions=[],
        data={"config": config.dump(), "sections": sections, "as_of": utc_iso(moment), "answers": []},
    )  # fmt: skip
    db.add(run)
    db.flush()
    db.refresh(run)
    job, _ = jobs.create_or_get(
        db, "report", user_id=owner.id, job_key=_key(run.id), params={"run_id": str(run.id)},
        origin=by if by in registry.JOB_ORIGINS else "system", actor_id=actor_id,
    )  # fmt: skip
    return Started(run, job, True)


def _with_key(db: Session, user_id: uuid.UUID, key: str) -> InsightsReportRun | None:
    return db.scalar(
        select(InsightsReportRun)
        .where(InsightsReportRun.user_id == user_id, InsightsReportRun.origin["key"].astext == key[:200])
        .order_by(InsightsReportRun.created_at.desc()).limit(1)
    )  # fmt: skip


def run_due(db: Session, report_id: uuid.UUID, *, now: datetime | None = None) -> InsightsReportRun | None:
    """The schedule's turn (Celery ``insights.report``): make the report for the time it was due. Times that were missed are
    made up for once, for the latest of them."""
    now = now or utcnow()
    report = db.get(InsightsReport, report_id)
    owner = db.get(User, report.user_id) if report is not None else None
    if report is None or owner is None or not report.enabled or report.schedule is None:
        return None
    as_of = report_schedule.slot(db, report, now) or now
    return start(db, owner, report, by="schedule", deliver=True, notify=bool((report.delivery or {}).get("notify", True)),
                 formats=report.formats or (), as_of=as_of, key=f"schedule:{report.id}:{utc_iso(as_of)}").run  # fmt: skip


# --- making ---------------------------------------------------------------------------------------------------------------


def _read(db: Session, raw: Any) -> InsightsReportRun | None:
    return db.get(InsightsReportRun, uuid.UUID(str(raw)), populate_existing=True) if raw else None


@jobs.handler("report")
def _make(job: jobs.JobContext) -> dict[str, Any]:
    db, owner = job.db, job.user
    run = _read(db, job.params.get("run_id"))
    if run is None or run.status not in ACTIVE:
        return {"run_id": str(run.id), "status": run.status} if run is not None else {}
    if not owner.has_permission("library.stream") or not owner.has_permission(registry.USE):
        job.fail("Your account may not make reports any more.", code="forbidden")
    data = dict(run.data or {})
    config = reports.stored(data.get("config"))
    assert config.period is not None
    frame = Frame(config.period, config.compare, config.filters)
    as_of = datetime.fromisoformat(str(data["as_of"]))
    if run.status == "queued":
        run.status = "running"
        signals.send(db, "report_started", owner, run_id=run.id, report_id=run.report_id)
    # what an earlier try made, unless the job began again because history was deleted (then its progress is empty)
    made = {a["id"]: a for a in data.get("answers") or ()} if job.progress.get("done") else {}
    data.pop("others", None)
    permissions = set(run.permissions) if made else set()
    last_try = job.job.failures + 1 >= jobs.MAX_FAILURES
    again, saved = False, time.monotonic()

    def save() -> None:
        run.data = {**data, "answers": frozen.fit([made[w.id] for w in config.widgets if w.id in made])}
        run.permissions = sorted(permissions)

    for number, widget in enumerate(config.widgets, 1):
        if widget.id in made:
            continue
        ctx = engine.context(db, owner, background=True, now=as_of)
        if widget.type == "module":
            job.checkpoint()  # a module is asked with nothing uncommitted
        answer = widget_answers.answer(ctx, widget, frame, fetching=True)
        if answer["state"] == "failed" and answer["error"]["code"] == "internal_error" and not last_try:
            again = True
            continue
        if answer["state"] == "ready" and answer["result"] is not None:
            with as_person(db, owner):
                permissions |= set(
                    engine.prepare(ctx, InsightsQuery.model_validate(answer["query"])).permissions
                )
        made[widget.id] = json.loads(json.dumps(answer, default=str))
        percent = round(95 * number / len(config.widgets), 1)
        if time.monotonic() - saved > SAVE_EVERY_S:
            save()
            saved = time.monotonic()
            job.checkpoint(percent=percent, done=len(made))
        else:
            job.checkpoint(percent=percent)
    if again:
        save()
        job.checkpoint(done=len(made))
        job.retry(NOT_MADE, code="internal_error")
    failures = [a for a in made.values() if a["state"] == "failed"]
    asked = [w for w in config.widgets if w.type != "text"]
    if asked and len(failures) == len(asked):
        error = failures[0]["error"]
        job.fail(error["message"], code=error["code"])
    report = db.get(InsightsReport, run.report_id) if run.report_id is not None else None
    if report is not None and (run.origin or {}).get("delivered") and _getting(db, report):
        save()
        job.checkpoint(percent=95, done=len(made))
        data["others"] = _for_others(db, owner, run, config, frame, as_of)
        run.origin = {**run.origin, "sent": True}
    save()
    _ready(db, owner, run, failures)
    return {"run_id": str(run.id), "warnings": len(run.warnings)}


def _for_others(
    db: Session, owner: User, run: InsightsReportRun, config: Config, frame: Frame, as_of: datetime
) -> dict[str, Any]:
    """What the people who get it read: every question asked again as others may see it (``shared_pages.for_people``), without
    private sessions, hidden artists and playlists, and without what is the owner's alone. ``hiding``: what was hidden then.
    ``listening``: whether it says anything about what somebody played. ``first``, ``last``, ``since``: the days it rests on."""
    from sonara.services.insights import shared_pages

    hiding = outside.hiding(db, owner)  # before counting: what is hidden meanwhile closes it
    page = shared_pages.Page("report", run.title, [], config.widgets, frame, as_of)
    asked = shared_pages.for_people(db, owner, page, background=True)
    listening = False
    for answer in asked.answers:
        ds = datasets.get((answer["query"] or {}).get("dataset") or "")
        listening = listening or (ds is not None and (ds.scope == "personal" or ds.listening))
    return {"answers": json.loads(json.dumps(asked.answers, default=str)), "left_out": asked.left_out, "hiding": hiding,
            "listening": listening, "period": asked.period, "first": asked.first, "last": asked.last,
            "since": asked.since}  # fmt: skip


def answers_of(run: InsightsReportRun, reader_id: uuid.UUID | None) -> list[dict[str, Any]]:
    """The answers of a run for this reader: the owner's own (also for None, a system workflow), or what others may see."""
    data = run.data or {}
    if reader_id is not None and reader_id != run.user_id:
        data = data.get("others") or {}
    return list(data.get("answers") or ())


def open_to_others(db: Session, run: InsightsReportRun) -> bool:
    """Whether others may read a run: its owner still takes part, and what they read leaves out everything the owner hides
    today."""
    others, owner = (run.data or {}).get("others"), db.get(User, run.user_id)
    if not others or owner is None or not outside.takes_part(db, owner):
        return False
    return not others["listening"] or outside.still_fine(db, owner, others["hiding"], explicit=False)


def _ready(db: Session, owner: User, run: InsightsReportRun, failures: Sequence[Mapping[str, Any]]) -> None:
    """The run is done: keep it, tell who gets it, let go of older ones."""
    run.status, run.finished_at, run.error = "ready", utcnow(), None
    run.calculation_version = registry.CALCULATION_VERSION
    run.warnings = [{"code": "widget_failed", "widget": f["id"], "title": f["title"], "reason": f["error"]["code"],
                     "message": f["error"]["message"]} for f in failures]  # fmt: skip
    origin = run.origin or {}
    report = db.get(InsightsReport, run.report_id) if run.report_id is not None else None
    if report is not None:
        report.last_run_at, report.last_error = run.finished_at, None
    db.flush()
    if origin.get("formats"):
        from sonara.services.insights import exports

        exports.of_run(db, owner, run, origin["formats"])
    tell = {"run_id": run.id, "report_id": run.report_id, "scope": run.scope, "warnings": len(run.warnings)}
    signals.send(db, "report_finished", owner, **tell, notify=bool(origin.get("notify")))
    theirs = ((run.data or {}).get("others") or {}).get("answers") or ()
    if report is not None and any(a["result"] is not None for a in theirs):
        for person in _getting(db, report):
            if reports.can_open(person, run.permissions):
                signals.send(
                    db, "report_finished", person, **{**tell, "warnings": 0}, recipient=True, notify=True
                )
    _let_go(db, run, report)


def _getting(db: Session, report: InsightsReport) -> list[User]:
    stmt = (
        select(User).join(InsightsReportRecipient, InsightsReportRecipient.user_id == User.id)
        .where(InsightsReportRecipient.report_id == report.id, InsightsReportRecipient.status == "active")
        .order_by(User.id)
    )  # fmt: skip
    return list(db.scalars(stmt))


def _failed(db: Session, run: InsightsReportRun, code: str, message: str, *, cancelled: bool = False) -> None:
    run.status, run.finished_at = "cancelled" if cancelled else "failed", utcnow()
    run.error, run.data = {"code": code, "message": message}, None
    report = db.get(InsightsReport, run.report_id) if run.report_id is not None else None
    if report is not None and not cancelled:
        report.last_error = {"code": code, "message": message, "at": utc_iso(run.finished_at)}
    db.flush()


@jobs.on_end("report")
def _ended(db: Session, job: InsightsJob) -> None:
    """The job failed for good or was cancelled."""
    run = _read(db, (job.params or {}).get("run_id"))
    if run is None or run.status not in ACTIVE:
        return
    if job.status == "cancelled":
        off = job.error == jobs.DISABLED
        _failed(
            db,
            run,
            "insights_disabled" if off else "cancelled",
            job.error or "It was cancelled.",
            cancelled=True,
        )
        return
    code = str((job.result or {}).get("code") or "internal_error")
    known = code in _FOR_PEOPLE
    _failed(db, run, code if known else "internal_error", job.error or NOT_MADE if known else NOT_MADE)
    owner = db.get(User, run.user_id)
    if owner is not None:
        signals.send(db, "report_failed", owner, run_id=run.id, report_id=run.report_id, scope=run.scope,
                     code=run.error["code"] if run.error else "failed",
                     notify=bool((run.origin or {}).get("notify")))  # fmt: skip


# --- older runs -----------------------------------------------------------------------------------------------------------


def _let_go(db: Session, run: InsightsReportRun, report: InsightsReport | None) -> None:
    """Delete the runs a report no longer keeps (of a person's snapshots, all but the newest). Those kept on purpose and the
    last good one stay."""
    stmt = select(InsightsReportRun.id, InsightsReportRun.status).where(
        InsightsReportRun.user_id == run.user_id, InsightsReportRun.keep.is_(False),
        InsightsReportRun.status.not_in(ACTIVE),
        InsightsReportRun.report_id == report.id if report is not None else and_(
            InsightsReportRun.report_id.is_(None), InsightsReportRun.origin["dashboard_id"].astext.is_not(None)),
    ).order_by(InsightsReportRun.created_at.desc(), InsightsReportRun.id.desc())  # fmt: skip
    rows = db.execute(stmt).all()
    most = report.keep_runs if report is not None else KEEP_SNAPSHOTS
    good = next((row.id for row in rows if row.status == "ready"), None)
    old = [row.id for row in rows[most:] if row.id != good]
    if old:
        db.execute(delete(InsightsReportRun).where(InsightsReportRun.id.in_(old)))


def forget(db: Session, report: InsightsReport) -> None:
    """The report is being deleted: its runs go too, except for those kept on purpose."""
    for run in db.scalars(select(InsightsReportRun).where(InsightsReportRun.report_id == report.id,
                                                          InsightsReportRun.status.in_(ACTIVE))):  # fmt: skip
        if (job := jobs.active(db, _key(run.id))) is not None:
            jobs.cancel(db, job)
    db.execute(delete(InsightsReportRun).where(InsightsReportRun.report_id == report.id, InsightsReportRun.keep.is_(False)))  # fmt: skip


DELETED = "The listening this was counted from was deleted."


def history_deleted(
    db: Session,
    user_id: uuid.UUID,
    *,
    first: date | None,
    last: date | None,
    since: datetime | None = None,
    before: datetime | None = None,
    dry_run: bool = False,
) -> int:
    """Listening of these days (None: open) was deleted, in the deleting transaction: what the person's own finished runs
    counted from them goes, also where they are the earlier period of a comparison, and the widget says why. A run with
    nothing left in it is deleted. The rest of it stays: other days, the library, texts. ``since``: no run from before the
    first deleted play can hold it; ``before``: only runs made by then (an old deletion applied again after a restore).
    What others read is ``outside.history_deleted``'s. Returns how many runs lose something."""
    runs = InsightsReportRun
    mine = [runs.user_id == user_id, runs.status == "ready"]
    if since is not None:
        mine.append(runs.created_at >= since)
    if before is not None:
        mine.append(runs.created_at <= before)
    touched = 0
    for run_id in db.scalars(select(runs.id).where(*mine)).all():  # one at a time: a run can be 2 MB
        data = db.scalar(select(runs.data).where(runs.id == run_id)) or {}
        answers = list(data.get("answers") or ())
        gone = {a["id"] for a in answers if _rests_on(a, first, last)}
        if not gone:
            continue
        touched += 1
        if dry_run:
            continue
        error = {"code": "history_deleted", "message": DELETED, "details": None}
        answers = [{**a, "state": "failed", "result": None, "module": None, "error": error} if a["id"] in gone else a
                   for a in answers]  # fmt: skip
        if not any(a.get("result") is not None or a.get("module") is not None for a in answers):
            db.execute(delete(runs).where(runs.id == run_id))
            continue
        run = db.get_one(runs, run_id, populate_existing=True)
        run.data = {**data, "answers": answers}
        run.warnings = [*run.warnings, *({"code": "widget_failed", "widget": a["id"], "title": a["title"],
                                          "reason": error["code"], "message": DELETED} for a in answers if a["id"] in gone)]  # fmt: skip
        db.flush()
        db.expunge(run)
    return touched


def _rests_on(answer: Mapping[str, Any], first: date | None, last: date | None) -> bool:
    """Whether an answer was counted from plays of these days. What a module said about somebody may be about any."""
    if answer.get("module") is not None:
        return True
    result = answer.get("result")
    if result is None:
        return False
    ds = datasets.get((answer.get("query") or {}).get("dataset") or "")
    if ds is not None and ds.scope != "personal" and not ds.listening:
        return False
    earlier = result.get("comparison")
    for period in (result["period"], earlier["period"] if earlier else None):
        if period is None:
            continue
        a, b = date.fromisoformat(period["from"]), date.fromisoformat(period["to"])
        if (last is None or a <= last) and (first is None or b >= first):
            return True
    return False


@tick.step("reports.tidy", every=timedelta(hours=1), order=300, always=True)
def _tidy(db: Session, now: datetime) -> int:
    """Runs whose job was lost have failed; runs older than the server keeps them go; schedules of reports that are gone
    (with their owner) too."""
    count = 0
    stuck = select(InsightsReportRun).where(InsightsReportRun.status.in_(ACTIVE),
                                            InsightsReportRun.created_at < now - LOST_AFTER).limit(200)  # fmt: skip
    for run in db.scalars(stuck):
        if jobs.active(db, _key(run.id)) is None:
            _failed(db, run, "internal_error", NOT_MADE)
            count += 1
    if (days := settings.settings(db).retention.report_runs) is not None:
        newest = (
            select(InsightsReportRun.id).where(InsightsReportRun.status == "ready", InsightsReportRun.report_id.is_not(None))
            .ext(distinct_on(InsightsReportRun.report_id))
            .order_by(InsightsReportRun.report_id, InsightsReportRun.created_at.desc(), InsightsReportRun.id.desc())
        )  # fmt: skip
        result = db.execute(delete(InsightsReportRun).where(
            InsightsReportRun.created_at < now - timedelta(days=days), InsightsReportRun.keep.is_(False),
            InsightsReportRun.status.not_in(ACTIVE), InsightsReportRun.id.not_in(newest)
        ))  # fmt: skip
        count += int(getattr(result, "rowcount", 0) or 0)
    result = db.execute(delete(ScheduledTask).where(
        ScheduledTask.task_name == report_schedule.TASK, ScheduledTask.entity_id.not_in(select(InsightsReport.id))
    ))  # fmt: skip
    return count + int(getattr(result, "rowcount", 0) or 0)


# --- opening --------------------------------------------------------------------------------------------------------------


def _shared(user: User) -> Any:
    """Runs of somebody else's report that this person got."""
    return and_(
        InsightsReportRecipient.report_id == InsightsReportRun.report_id, InsightsReportRecipient.user_id == user.id,
        InsightsReportRecipient.status == "active", InsightsReportRun.created_at >= InsightsReportRecipient.added_at,
        InsightsReportRun.status == "ready", InsightsReportRun.origin["sent"].as_boolean().is_(True),
    )  # fmt: skip


def open_run(db: Session, user: User, run_id: uuid.UUID, *, via_key: bool = False) -> InsightsReportRun:
    """A run this person may read now: their own, or one they got. NotFound for anybody else, and when its owner hides
    something now that it still has; Forbidden when they lack a permission its numbers needed."""
    run = db.scalar(
        select(InsightsReportRun).where(
            InsightsReportRun.id == run_id,
            or_(InsightsReportRun.user_id == user.id, select(InsightsReportRecipient.user_id).where(_shared(user)).exists()),
        )
    )  # fmt: skip
    if run is None or (run.user_id != user.id and not open_to_others(db, run)):
        raise NotFound("Report not found.")
    if via_key and (run.scope == "administrative" or run.permissions):
        raise Forbidden(_KEY_REFUSED, details={"api_key": True})
    if missing := frozen.permissions_missing(user, run.permissions):
        raise Forbidden(_OPEN_REFUSED, details={"missing": missing})
    return run


def mine(db: Session, user: User, run_id: uuid.UUID) -> InsightsReportRun:
    """One of the person's own runs, to keep or delete."""
    run = db.scalar(
        select(InsightsReportRun).where(InsightsReportRun.id == run_id, InsightsReportRun.user_id == user.id)
    )
    if run is None:
        raise NotFound("Report not found.")
    return run


def listing(
    db: Session,
    user: User,
    *,
    report_id: uuid.UUID | None = None,
    dashboard_id: uuid.UUID | None = None,
    before: tuple[datetime, uuid.UUID] | None = None,
    limit: int = 20,
) -> list[InsightsReportRun]:
    """Runs, the newest first: the person's own and those they got (``report_id``: of one report, ``dashboard_id``: snapshots
    of one dashboard). Those they can't open now aren't listed."""
    stmt = select(InsightsReportRun).where(
        or_(InsightsReportRun.user_id == user.id, select(InsightsReportRecipient.user_id).where(_shared(user)).exists()),
        InsightsReportRun.permissions.contained_by(sorted(user.permission_codes)),
    )  # fmt: skip
    if report_id is not None:
        stmt = stmt.where(InsightsReportRun.report_id == report_id)
    if dashboard_id is not None:
        stmt = stmt.where(InsightsReportRun.origin["dashboard_id"].astext == str(dashboard_id))
    stmt = stmt.order_by(InsightsReportRun.created_at.desc(), InsightsReportRun.id.desc())
    found: list[InsightsReportRun] = []
    while True:
        page = stmt
        if before is not None:
            page = stmt.where(or_(InsightsReportRun.created_at < before[0],
                                  and_(InsightsReportRun.created_at == before[0], InsightsReportRun.id < before[1])))  # fmt: skip
        wanted = limit - len(found)
        rows = db.scalars(page.limit(wanted)).all()
        found += [run for run in rows if run.user_id == user.id or open_to_others(db, run)]
        if len(rows) < wanted or len(found) == limit:
            return found
        before = (rows[-1].created_at, rows[-1].id)


def out(db: Session, reader: User, run: InsightsReportRun) -> dict[str, Any]:
    """A run to read, as ``reader`` may see it (:func:`open_run` has let them in): its sections and what each widget
    answered, with the size and the words it has on the page. ``for_others`` tells the owner what those who got it don't
    see."""
    data = run.data or {}
    own = reader.id == run.user_id
    others = data.get("others") if own else None
    owner = reader if own else db.get(User, run.user_id)
    shown = {w.id: w for w in reports.stored(data.get("config")).widgets}
    answers = (
        frozen.for_reader(db, reader, run.user_id, answers_of(run, reader.id))
        if run.status == "ready"
        else []
    )
    for answer in answers:
        widget = shown.get(answer["id"])
        if widget is not None:
            answer.update(size=widget.size.model_dump(), text=widget.options.text, note=widget.options.note,
                          metric=widget.options.metric)  # fmt: skip
    job = jobs.active(db, _key(run.id)) if own and run.status in ACTIVE else None
    sections = data.get("sections") or []
    if not own:
        there = {a["id"] for a in answers}
        sections = [{**s, "widgets": [w for w in s["widgets"] if w in there]} for s in sections]
    return {**reports.run_summary(run, reader.id), "own": own, "owner": owner, "as_of": data.get("as_of"),  # type: ignore[dict-item]
            "for_others": None if others is None else {
                "open": open_to_others(db, run), "left_out": others["left_out"],
                "hidden": outside.sentences(db, owner, include_imported=True, explicit=False)
                if others["listening"] and owner is not None else []},
            "sections": sections, "widgets": answers, "calculation_version": run.calculation_version,
            "current_calculation_version": registry.CALCULATION_VERSION, "job_id": job.id if job is not None else None}  # fmt: skip


def set_keep(db: Session, user: User, run_id: uuid.UUID, keep: bool) -> InsightsReportRun:
    run = mine(db, user, run_id)
    run.keep = keep
    db.flush()
    return run


def delete_run(db: Session, user: User, run_id: uuid.UUID) -> None:
    """Delete one of the person's own runs (one that is being made is stopped)."""
    run = mine(db, user, run_id)
    if run.status in ACTIVE and (job := jobs.active(db, _key(run.id))) is not None:
        jobs.cancel(db, job)
    db.delete(run)
    db.flush()
