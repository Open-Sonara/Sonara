"""Sonara Insights (Phase 43, builder IE): saved reports, their runs and who gets them. What a report is:
``services/insights/reports.py``; how it is made, kept and opened: ``report_runs.py``.

Reading needs ``library.stream``, making and changing ``insights.use``; numbers that need a permission need it when the report is
saved, made and opened. An API key reads reports and runs (``GET``), but none with administrative numbers.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any

from fastapi import Query, Response

from sonara.api.deps import DB, Limiter
from sonara.api.insights_common import (
    Asking,
    InsightsEditor,
    InsightsUser,
    ViaKey,
    insights_router,
    job_out,
    limit_reports,
    next_time_cursor,
    refuse_demo,
    time_cursor,
)
from sonara.core.errors import Forbidden
from sonara.models import InsightsReport
from sonara.schemas.insights_dashboards import PortableIn, PortableOut
from sonara.schemas.insights_reports import (
    ReportAnswer,
    ReportCopy,
    ReportFromTemplate,
    ReportImported,
    ReportIn,
    ReportList,
    ReportMade,
    ReportOut,
    ReportRecipientIn,
    ReportRecipientList,
    ReportRunAsk,
    ReportRunKeep,
    ReportRunList,
    ReportRunOut,
    ReportRunStarted,
    ReportRunSummary,
    ReportTemplateList,
    ReportUpdate,
    SnapshotIn,
)
from sonara.services.insights import config, dashboards, portable, report_runs, reports
from sonara.services.insights.query import Context

router = insights_router()
KEY_REFUSED = "API keys can't read a report with administrative numbers. Sign in instead."


def _out(ctx: Context, row: InsightsReport) -> ReportOut:
    return ReportOut.model_validate(reports.out(ctx, row))


def _read(ctx: Context, report_id: uuid.UUID, via_key: bool) -> InsightsReport:
    row = reports.get(ctx.db, ctx.user, report_id)
    if via_key and row.scope == "administrative":
        raise Forbidden(KEY_REFUSED, details={"api_key": True})
    return row


def _started(found: report_runs.Started) -> ReportRunStarted:
    return ReportRunStarted.model_validate({
        "run": reports.run_summary(found.run), "job": job_out(found.job) if found.job is not None else None,
        "created": found.created,
    })  # fmt: skip


def _schedule(body: ReportIn | ReportUpdate) -> dict[str, Any] | None:
    return body.schedule.model_dump(exclude_none=True) if body.schedule is not None else None


@router.get("/reports")
def insights_reports(db: DB, user: InsightsUser, via_key: ViaKey) -> ReportList:
    """Your reports with their last run and the next one, and the reports others let you have (``received``)."""
    rows = [row for row in reports.listing(db, user) if not (via_key and row.scope == "administrative")]
    received = [r for r in reports.received(db, user) if not (via_key and r["scope"] == "administrative")]
    return ReportList.model_validate({"items": reports.summaries(db, rows), "received": received,
                                      "limit": config.settings(db).max_reports})  # fmt: skip


@router.post("/reports", status_code=201)
def insights_report_create(body: ReportIn, ctx: Asking, user: InsightsEditor) -> ReportOut:
    """Save a report. 422 names the widget and the field that can't be saved."""
    refuse_demo(user)
    row = reports.create(
        ctx, name=body.name, description=body.description, config=body.config, schedule=_schedule(body),
        enabled=body.enabled, notify=body.notify, formats=body.formats, keep_runs=body.keep_runs,
    )  # fmt: skip
    return _out(ctx, row)


@router.get("/reports/templates")
def insights_report_templates(ctx: Asking) -> ReportTemplateList:
    """The built-in templates, with what each would show you and what of it isn't there."""
    return ReportTemplateList.model_validate({"items": reports.templates(ctx)})


@router.post("/reports/from-template", status_code=201)
def insights_report_from_template(body: ReportFromTemplate, ctx: Asking, user: InsightsEditor) -> ReportMade:
    """A report from a template. ``scheduled``: it runs by itself as the template suggests."""
    refuse_demo(user)
    row, left_out = reports.from_template(ctx, body.template, body.name, scheduled=body.scheduled)
    return ReportMade.model_validate({"report": reports.out(ctx, row), "left_out": left_out})


@router.post("/reports/import", status_code=201)
def insights_report_import(
    body: PortableIn, ctx: Asking, user: InsightsEditor, response: Response
) -> ReportImported:
    """Make a report from a file, or only look at what would happen (``preview``: 200). It doesn't run by itself until you
    turn it on."""
    refuse_demo(user)
    row, review = reports.import_file(ctx, body.file, name=body.name, preview=body.preview)
    if row is None:
        response.status_code = 200
    made = reports.out(ctx, row) if row is not None else None
    return ReportImported.model_validate({"report": made, "review": review})


# --- runs -----------------------------------------------------------------------------------------------------------------


@router.get("/reports/runs")
def insights_report_runs(
    db: DB,
    user: InsightsUser,
    via_key: ViaKey,
    report: uuid.UUID | None = None,
    dashboard: uuid.UUID | None = None,
    cursor: str | None = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
) -> ReportRunList:
    """What was made, the newest first: your reports' runs, your dashboards' snapshots, and what others let you have.
    ``report``, ``dashboard``: only of this one."""
    rows = report_runs.listing(
        db, user, report_id=report, dashboard_id=dashboard, before=time_cursor(cursor), limit=limit
    )
    items = [reports.run_summary(run, user.id) for run in rows
             if not (via_key and (run.scope == "administrative" or run.permissions))]  # fmt: skip
    return ReportRunList.model_validate({"items": items, "next_cursor": next_time_cursor(rows, limit)})


@router.get("/reports/runs/{run_id}", response_model=ReportRunOut, response_model_exclude_unset=True)
def insights_report_run(run_id: uuid.UUID, db: DB, user: InsightsUser, via_key: ViaKey) -> Any:
    """A run as it was made. 403 when you no longer hold a permission its numbers needed."""
    return report_runs.out(db, user, report_runs.open_run(db, user, run_id, via_key=via_key))


@router.patch("/reports/runs/{run_id}")
def insights_report_run_keep(
    run_id: uuid.UUID, body: ReportRunKeep, db: DB, user: InsightsEditor
) -> ReportRunSummary:
    """Keep one of your runs when the older ones are deleted, or not."""
    run = report_runs.set_keep(db, user, run_id, body.keep)
    return ReportRunSummary.model_validate(reports.run_summary(run))


@router.delete("/reports/runs/{run_id}", status_code=204)
def insights_report_run_delete(run_id: uuid.UUID, db: DB, user: InsightsEditor) -> None:
    """Delete one of your runs; nobody who got it can open it any more. One that is being made is stopped."""
    report_runs.delete_run(db, user, run_id)


@router.post("/dashboards/{dashboard_id}/snapshot", status_code=202)
def insights_dashboard_snapshot(
    dashboard_id: uuid.UUID, body: SnapshotIn, db: DB, user: InsightsEditor, limiter: Limiter
) -> ReportRunStarted:
    """Keep what a dashboard shows now. It is made in a job and read like a report's run."""
    refuse_demo(user)
    row = dashboards.get(db, user, dashboard_id)
    limit_reports(limiter, user)
    return _started(report_runs.snapshot(db, user, row, title=body.title, notify=body.notify, keep=body.keep,
                                         actor_id=user.id))  # fmt: skip


# --- one report -----------------------------------------------------------------------------------------------------------


@router.get("/reports/{report_id}")
def insights_report(report_id: uuid.UUID, ctx: Asking, via_key: ViaKey) -> ReportOut:
    """A report's definition, when it runs next, and how its last runs went."""
    return _out(ctx, _read(ctx, report_id, via_key))


@router.patch("/reports/{report_id}")
def insights_report_update(
    report_id: uuid.UUID, body: ReportUpdate, ctx: Asking, user: InsightsEditor
) -> ReportOut:
    """Change what you send. 409 when it was saved somewhere else since ``version`` (``details.current_version``)."""
    refuse_demo(user)
    changes = body.model_dump(exclude={"version", "schedule"}, exclude_unset=True)
    if "schedule" in body.model_fields_set:
        changes["schedule"] = _schedule(body)
    return _out(ctx, reports.update_report(ctx, report_id, version=body.version, **changes))


@router.delete("/reports/{report_id}", status_code=204)
def insights_report_delete(report_id: uuid.UUID, ctx: Asking, user: InsightsEditor) -> None:
    """Delete a report and its runs, except for those you keep."""
    refuse_demo(user)
    reports.delete(ctx, report_id)


@router.post("/reports/{report_id}/duplicate", status_code=201)
def insights_report_duplicate(
    report_id: uuid.UUID, body: ReportCopy, ctx: Asking, user: InsightsEditor
) -> ReportOut:
    """A copy to change. Nobody else gets it, and a schedule is off until you turn it on."""
    refuse_demo(user)
    return _out(ctx, reports.duplicate(ctx, report_id, body.name))


@router.get("/reports/{report_id}/file")
def insights_report_file(report_id: uuid.UUID, ctx: Asking, via_key: ViaKey) -> PortableOut:
    """The report as a file for another person or server (as for dashboards)."""
    row = _read(ctx, report_id, via_key)
    file, left_out = reports.export_file(ctx, report_id)
    return PortableOut.model_validate(
        {"file": file, "filename": portable.filename(row.name, "report"), "left_out": left_out}
    )


@router.post("/reports/{report_id}/runs", status_code=202)
def insights_report_start(
    report_id: uuid.UUID, body: ReportRunAsk, db: DB, user: InsightsEditor, limiter: Limiter
) -> ReportRunStarted:
    """Make it now, in a job. Follow the job, or the real-time ``insights.report_completed``."""
    refuse_demo(user)
    row = reports.get(db, user, report_id)
    limit_reports(limiter, user)
    return _started(report_runs.start(db, user, row, deliver=body.deliver, notify=body.notify, keep=body.keep,
                                      actor_id=user.id))  # fmt: skip


# --- who gets it ----------------------------------------------------------------------------------------------------------


def _recipients(ctx: Context, report_id: uuid.UUID) -> ReportRecipientList:
    report = reports.get(ctx.db, ctx.user, report_id)
    return ReportRecipientList.model_validate(
        {"items": reports.recipients(ctx.db, report), "limit": reports.MAX_RECIPIENTS}
    )


@router.get("/reports/{report_id}/recipients")
def insights_report_recipients(report_id: uuid.UUID, ctx: Asking) -> ReportRecipientList:
    """Who else gets this report (yours only)."""
    return _recipients(ctx, report_id)


@router.post("/reports/{report_id}/recipients", status_code=201)
def insights_report_recipient_add(
    report_id: uuid.UUID, body: ReportRecipientIn, ctx: Asking, user: InsightsEditor
) -> ReportRecipientList:
    """Let somebody on this server get this report from its next run on. It shows them what is in it, also about your
    listening. They can decline."""
    refuse_demo(user)
    reports.add_recipient(ctx, report_id, body.user_id)
    return _recipients(ctx, report_id)


@router.delete("/reports/{report_id}/recipients/{user_id}")
def insights_report_recipient_remove(
    report_id: uuid.UUID, user_id: uuid.UUID, ctx: Asking, user: InsightsEditor
) -> ReportRecipientList:
    """They get it no longer and can't open what they got."""
    reports.remove_recipient(ctx, report_id, user_id)
    return _recipients(ctx, report_id)


@router.post("/reports/{report_id}/answer", status_code=204)
def insights_report_answer(report_id: uuid.UUID, body: ReportAnswer, db: DB, user: InsightsUser) -> None:
    """Say whether you want a report that somebody lets you have."""
    reports.answer_invitation(db, user, report_id, body.accept)
