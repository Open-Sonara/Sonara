"""Sonara Insights in workflows (Phase 43, decisions §16): make a report, keep a dashboard as it is now, make a file or a
playlist of a report, and go on by a number of it.

Rules on top of the developer guide (``sonara/services/flow/__init__.py``):

* **Somebody's own listening only in personal workflows.** A system workflow makes reports and snapshots for a person it
  names, and only those about the server (``insights.flow.for_system``).
* **The rights of the person it acts for** (``insights.use``, and what the numbers need), when the step runs and again when
  somebody opens the result. Insights turned off, for the server or by the person, is ``insights_disabled``.
* **Outputs have ids, codes and links.** What was counted is read from the report when a later step asks for it:
  ``{{nodes.<step>.report.<widget>.<metric>}}`` (``entities.StepOutput``), so people who may open workflow runs see no
  numbers unless a step writes them somewhere.
* **Jobs** keep the step's origin, so ``insights.report_ready`` of a report that a workflow made stays inside Flow's chain
  limits: a workflow that makes a report whenever one is ready doesn't start itself.
* **At most so many a day** (``quota``: the option ``daily_insights``).
* **Tried again** means one more report, never two: a step's run has the step and its try as its key, and everything it
  does is in the step's own transaction.
* **Test runs simulate** every action. Later steps then have the numbers of the last run, if there is one.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from sonara.core.errors import Conflict
from sonara.models import InsightsReportRun, User
from sonara.services.flow import expr
from sonara.services.flow.entities import as_uuid
from sonara.services.flow.nodes import (
    Field,
    NodeResult,
    NodeType,
    Option,
    Port,
    Produced,
    StepError,
    Wait,
    node,
)
from sonara.services.flow.nodes._common import AS_USER, check_person, person, quote, service_errors

if TYPE_CHECKING:
    from sonara.services.flow.nodes.base import Category, DryRun, Scope
    from sonara.services.flow.runtime import RunContext

GROUP = "Insights"
PERMISSION = "insights.use"
SCOPES: tuple[Scope, ...] = ("personal", "system")
MAX_WAIT_S = 86_400
CHECK_EVERY_S = 60

RUN = Field("run_id", "Report", "text", required=True, default="{{trigger.run_id}}",
            help="The run of a report: from the trigger, or {{nodes.<step>.run_id}} of a step that made one.")  # fmt: skip
WAIT = Field("wait", "Wait until it's done", "boolean", default=True, expressions=False,
             help="On: the next steps have its numbers (this doesn't hold a worker). Off: continue at once, with the "
                  "run's id.")  # fmt: skip
WAIT_FOR = Field("wait_timeout", "Give up waiting after", "duration", default=3600, min=60, max=MAX_WAIT_S,
                 expressions=False, show_if={"field": "wait", "equals": True})  # fmt: skip
NOTIFY = Field("notify", "Send the notification", "boolean", default=False, expressions=False,
               help="“Your report is ready”, with the person's webhooks and quiet hours.")  # fmt: skip
RUN_PRODUCES = (
    Produced("run_id", "text", "Run"), Produced("status", "text", "Status (queued, ready)"),
    Produced("url", "text", "Page"), Produced("warnings", "number", "Parts that couldn't be counted"),
    Produced("currency", "text", "Currency"), Produced("report", "object", "Numbers (report.<widget>.<metric>)"),
)  # fmt: skip


# --- helpers --------------------------------------------------------------------------------------------------------------


@contextmanager
def _errors() -> Iterator[None]:
    """Insights' refusals with their own codes, everything else as for the other actions."""
    with service_errors():
        try:
            yield
        except Conflict as exc:
            reason = (exc.details or {}).get("reason")
            raise StepError(str(reason) if reason else "conflict", exc.message, retry=False) from exc


def _person(ctx: RunContext, config: dict[str, Any]) -> User:
    """Who this is for, with Insights on for them."""
    from sonara.services.insights import flow

    user = person(ctx, config, permission=PERMISSION)
    if not flow.active(ctx.db, user):
        raise StepError("insights_disabled", "Insights is turned off, for this server or for this person.", retry=False)  # fmt: skip
    return user


def _id(value: Any, what: str) -> Any:
    found = as_uuid(value)
    if found is None:
        raise StepError("config_invalid", f"Choose {what}.", retry=False)
    return found


def _key(ctx: RunContext) -> str:
    """The same try of the same step makes the same thing once."""
    return f"flow:{ctx.step.id}:{ctx.step.attempt}"


# --- bases ----------------------------------------------------------------------------------------------------------------


class _Action(NodeType):
    category: Category = "action"
    group = GROUP
    permission = PERMISSION
    scopes = SCOPES
    idempotent = True
    dry_run: DryRun = "simulated"
    quota = "insights"
    icon = "chart-no-axes-combined"

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        return check_person(config, scope)


class _Waits(_Action):
    """An action that has a job do it: continues at once, or when it's done."""

    lease_s = 900

    def begin(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> NodeResult:
        """The job was asked for: ``data`` has the ids (kept while waiting, and in the output)."""
        from sonara.services.flow import conditions

        if not config.get("wait"):
            return NodeResult(output=self.state(ctx, config, data)[1])
        seconds = conditions.parse_duration(config.get("wait_timeout")) or 3600
        deadline = ctx.now + timedelta(seconds=max(60, min(int(seconds), MAX_WAIT_S)))
        return self._check(ctx, config, {**data, "deadline": deadline.isoformat()})

    def resume(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> NodeResult:
        return self._check(ctx, config, data)

    def _check(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> NodeResult:
        done, output = self.state(ctx, config, data)
        if done:
            return NodeResult(output=output)
        deadline = expr.parse_date(data.get("deadline")) or ctx.now
        if ctx.now >= deadline:
            raise StepError("timeout", "It wasn't done when the wait ended.", retry=False)
        return NodeResult(wait=Wait(min(ctx.now + timedelta(seconds=CHECK_EVERY_S), deadline), dict(data)))

    def state(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> tuple[bool, dict[str, Any]]:  # fmt: skip
        """Whether it's done, and the output. A failure is a StepError."""
        raise NotImplementedError


class _Run(_Waits):
    """Makes a run of a report."""

    produces: tuple[Produced, ...] = RUN_PRODUCES
    emits = ("insights.report_ready", "insights.report_failed")

    def state(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> tuple[bool, dict[str, Any]]:  # fmt: skip
        from sonara.services.insights import flow

        user = _person(ctx, config)
        run = ctx.db.scalar(select(InsightsReportRun).where(
            InsightsReportRun.id == as_uuid(data.get("run_id")), InsightsReportRun.user_id == user.id))  # fmt: skip
        if run is None:
            raise StepError("not_found", "The report was deleted while this waited for it.", retry=False)
        if run.status in ("failed", "cancelled"):
            error = run.error or {}
            raise StepError(str(error.get("code") or "job_failed"),
                            str(error.get("message") or "The report couldn't be made."),
                            retry=error.get("code") == "internal_error")  # fmt: skip
        output = {"status": run.status, "run_id": str(run.id), "url": flow.link(run), **self.ids(run)}
        if run.status != "ready":
            return False, output
        numbers = flow.numbers_of(run, None if ctx.is_system else user)
        return True, {**output, "warnings": len(run.warnings or []), "currency": flow.currency(numbers)}

    def ids(self, run: InsightsReportRun) -> dict[str, Any]:
        return {"report_id": str(run.report_id) if run.report_id is not None else None}

    def last(self, ctx: RunContext, run: InsightsReportRun | None) -> dict[str, Any]:
        """What a test run gives the next steps: the last run, if there is one."""
        from sonara.services.insights import flow

        if run is None:
            return {}
        return {"status": run.status, "run_id": str(run.id), "url": flow.link(run), **self.ids(run)}


# --- making ---------------------------------------------------------------------------------------------------------------


@node
class RunReport(_Run):
    type = "action.insights.run_report"
    label = "Make a report"
    description = "Makes one of your saved reports now. With “Wait until it's done” the next steps can use its " \
                  "numbers, as {{nodes.<step>.report.<widget>.<metric>}}. System workflows make reports about the " \
                  "server for the person you choose."  # fmt: skip
    icon = "file-chart-column"
    fields = (
        Field("report_id", "Report", "insights_report", required=True, default="{{trigger.report_id}}"),
        AS_USER,
        Field("deliver", "Send it to everybody who gets it", "boolean", default=False, expressions=False,
              help="The people you added to the report get it now too."),
        NOTIFY, WAIT, WAIT_FOR,
    )  # fmt: skip
    produces = (*RUN_PRODUCES, Produced("report_id", "text", "Report's id"))

    def _report(self, ctx: RunContext, config: dict[str, Any]) -> tuple[User, Any]:
        from sonara.services.insights import flow, reports

        user = _person(ctx, config)
        with _errors():
            report = reports.get(ctx.db, user, _id(config.get("report_id"), "a report"))
            if ctx.is_system:
                flow.for_system(reports.stored(report.config).widgets)
        return user, report

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.insights import report_runs

        user, report = self._report(ctx, config)
        with _errors():
            started = report_runs.start(
                ctx.db, user, report, by="flow", deliver=bool(config.get("deliver")), notify=bool(config.get("notify")),
                key=_key(ctx), actor_id=user.id)  # fmt: skip
        return self.begin(ctx, config, {"run_id": str(started.run.id)})

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Make the report {quote(self._report(ctx, config)[1].name)}"

    def simulate(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        _, report = self._report(ctx, config)
        run = ctx.db.scalar(
            select(InsightsReportRun).where(InsightsReportRun.report_id == report.id, InsightsReportRun.status == "ready")
            .order_by(InsightsReportRun.created_at.desc()).limit(1)
        )  # fmt: skip
        return NodeResult(output={"simulated": True, "would": self.describe(ctx, config), **self.last(ctx, run)},
                          simulated=True)  # fmt: skip


@node
class DashboardSnapshot(_Run):
    type = "action.insights.dashboard_snapshot"
    label = "Keep a dashboard as it is now"
    description = "Keeps what one of your dashboards shows now, to read or export later. System workflows do it with " \
                  "dashboards about the server, for the person you choose."  # fmt: skip
    icon = "camera"
    fields = (
        Field("dashboard_id", "Dashboard", "insights_dashboard", required=True),
        AS_USER,
        Field("title", "Name", "template", help="Empty: the dashboard's name."),
        Field("keep", "Keep it until I delete it", "boolean", default=False, expressions=False,
              help="Off: the newest 50 are kept."),
        NOTIFY, WAIT, WAIT_FOR,
    )  # fmt: skip
    produces = (*RUN_PRODUCES, Produced("dashboard_id", "text", "Dashboard's id"))

    def ids(self, run: InsightsReportRun) -> dict[str, Any]:
        return {"dashboard_id": (run.origin or {}).get("dashboard_id")}

    def _dashboard(self, ctx: RunContext, config: dict[str, Any]) -> tuple[User, Any]:
        from sonara.services.insights import dashboards, flow

        user = _person(ctx, config)
        with _errors():
            dashboard = dashboards.get(ctx.db, user, _id(config.get("dashboard_id"), "a dashboard"))
            if ctx.is_system:
                flow.for_system(dashboards.stored(dashboard).widgets)
        return user, dashboard

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.insights import report_runs

        user, dashboard = self._dashboard(ctx, config)
        with _errors():
            started = report_runs.snapshot(
                ctx.db, user, dashboard, title=expr.to_text(config.get("title")).strip() or None, by="flow",
                notify=bool(config.get("notify")), keep=bool(config.get("keep")), key=_key(ctx), actor_id=user.id)  # fmt: skip
        return self.begin(ctx, config, {"run_id": str(started.run.id)})

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return f"Keep the dashboard {quote(self._dashboard(ctx, config)[1].name)} as it is now"

    def simulate(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        user, dashboard = self._dashboard(ctx, config)
        run = ctx.db.scalar(
            select(InsightsReportRun)
            .where(InsightsReportRun.user_id == user.id, InsightsReportRun.status == "ready",
                   InsightsReportRun.origin["dashboard_id"].astext == str(dashboard.id))
            .order_by(InsightsReportRun.created_at.desc()).limit(1)
        )  # fmt: skip
        return NodeResult(output={"simulated": True, "would": self.describe(ctx, config), **self.last(ctx, run)},
                          simulated=True)  # fmt: skip


# --- files ----------------------------------------------------------------------------------------------------------------

FORMATS = (Option("pdf", "PDF"), Option("csv", "CSV"), Option("json", "JSON"), Option("jsonl", "JSON Lines"),
           Option("png", "PNG picture"), Option("svg", "SVG picture"))  # fmt: skip
PERIODS = (Option("lifetime", "Everything"), Option("last_month", "Last month"), Option("last_year", "Last year"),
           Option("month", "This month"), Option("year", "This year"), Option("last_30", "The last 30 days"))  # fmt: skip


@node
class Export(_Waits):
    type = "action.insights.export"
    label = "Make a file from Insights"
    description = "Writes a report, what a dashboard shows now or your listening history to a file. It's on your " \
                  "Exports page until it's deleted (after a week by default). Files aren't sent anywhere."  # fmt: skip
    icon = "file-down"
    fields = (
        Field("source", "Of", "select", default="report", expressions=False,
              options=(Option("report", "A report that was made"), Option("dashboard", "A dashboard, as it is now"),
                       Option("history", "My listening history"))),
        Field("run_id", "Report", "text", default="{{trigger.run_id}}", show_if={"field": "source", "equals": "report"},
              help=RUN.help),
        Field("dashboard_id", "Dashboard", "insights_dashboard", show_if={"field": "source", "equals": "dashboard"}),
        Field("period", "Time", "select", default="last_month", expressions=False, options=PERIODS,
              show_if={"field": "source", "equals": "history"}),
        AS_USER,
        Field("format", "Format", "select", default="pdf", expressions=False, options=FORMATS,
              help="A picture needs a widget. A history is written as CSV, JSON or JSON Lines."),
        Field("widget", "Only this widget", "text", help="A widget's id. Empty: everything in it."),
        Field("notify", "Send the notification", "boolean", default=False, expressions=False,
              help="“Your file is ready”, with the person's webhooks and quiet hours."),
        WAIT, WAIT_FOR,
    )  # fmt: skip
    produces = (Produced("export_id", "text", "File's id"), Produced("status", "text", "Status (queued, ready)"),
                Produced("format", "text", "Format"), Produced("size_bytes", "bytes", "Size"),
                Produced("url", "text", "Page"))  # fmt: skip
    emits = ("insights.export_ready",)

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        problems = super().check(config, scope)
        source, fmt = str(config.get("source") or "report"), str(config.get("format") or "pdf")
        if source == "dashboard" and not config.get("dashboard_id"):
            problems.append(("dashboard_id", "Choose a dashboard."))
        if source == "history":
            if scope == "system":
                problems.append(
                    ("source", "Only personal workflows can export somebody's listening history.")
                )
            if fmt not in ("csv", "json", "jsonl"):
                problems.append(("format", "A listening history is written as CSV, JSON or JSON Lines."))
        elif fmt in ("png", "svg") and not config.get("widget"):
            problems.append(("widget", "A picture shows one widget: give its id."))
        return problems

    def _ask(self, ctx: RunContext, config: dict[str, Any]) -> tuple[User, Any, str]:
        """Who it's for, what they want, and that in words."""
        from sonara.services.insights import dashboards, exports, flow, report_runs

        user = _person(ctx, config)
        source, fmt = str(config.get("source") or "report"), str(config.get("format") or "pdf")
        asked: dict[str, Any] = {"kind": "report", "format": fmt}
        if widget := expr.to_text(config.get("widget")).strip():
            asked["widget"] = widget
        with _errors():
            if source == "history":
                if ctx.is_system:
                    raise Conflict(flow.PERSONAL, details={"reason": "personal_data"})
                asked = {"kind": "history", "format": fmt, "period": {"preset": str(config.get("period") or "last_month")}}  # fmt: skip
                what = "your listening history"
            elif source == "dashboard":
                dashboard = dashboards.get(ctx.db, user, _id(config.get("dashboard_id"), "a dashboard"))
                if ctx.is_system:
                    flow.for_system(dashboards.stored(dashboard).widgets)
                asked["dashboard_id"], what = str(dashboard.id), f"the dashboard {quote(dashboard.name)}"
            else:
                run = report_runs.open_run(ctx.db, user, _id(config.get("run_id"), "a run of a report"))
                if ctx.is_system:
                    flow.for_system(flow.widgets_of(run))
                asked["run_id"], what = str(run.id), f"the report {quote(run.title)}"
        return user, exports.Ask.model_validate(asked), f"Write {what} to a file ({fmt.upper()})"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.insights import exports
        from sonara.services.insights.query import engine

        user, ask, _ = self._ask(ctx, config)
        notify = bool(config.get("notify"))
        with _errors():
            # a small one is written now; the notification belongs to the job
            row = exports.create(engine.context(ctx.db, user, background=True), ask, at_once=not notify, notify=notify,
                                 origin="flow", actor_id=user.id)  # fmt: skip
        return self.begin(ctx, config, {"export_id": str(row.id)})

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        return self._ask(ctx, config)[2]

    def state(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> tuple[bool, dict[str, Any]]:  # fmt: skip
        from sonara.services.insights import exports

        user = _person(ctx, config)
        with _errors():
            row = exports.get(ctx.db, user, _id(data.get("export_id"), "a file"))
        if row.status not in ("queued", "running", "ready"):
            error = row.error or {}
            raise StepError(str(error.get("code") or "job_failed"),
                            str(error.get("message") or "The file couldn't be made."),
                            retry=error.get("code") == "internal_error")  # fmt: skip
        output = {"status": row.status, "export_id": str(row.id), "format": row.format, "size_bytes": row.size_bytes,
                  "url": "/insights/exports"}  # fmt: skip
        return row.status == "ready", output


# --- a playlist -----------------------------------------------------------------------------------------------------------


@node
class PlaylistFromReport(_Action):
    type = "action.insights.playlist_from_report"
    label = "Make a playlist from a report"
    description = "Puts the tracks a report lists into a playlist, in the report's order, as they were counted then. It's yours " \
                  "and private. Tracks without a file here are open places in it."  # fmt: skip
    icon = "list-music"
    scopes: tuple[Scope, ...] = ("personal",)
    fields = (
        RUN,
        Field("widget", "Widget", "text", help="The id of the widget that lists the tracks. Empty: the first that does."),
        Field("playlist_id", "Playlist to fill again", "playlist",
              help="Its tracks are replaced, and its history keeps what it was. Empty: a new playlist each time."),
        Field("name", "Name of the new playlist", "template", help="Empty: the widget's title and the time it is about."),
        Field("limit", "At most", "number", default=100, min=1, max=500),
    )  # fmt: skip
    produces = (
        Produced("playlist_id", "text", "Playlist's id"), Produced("created", "boolean", "Is a new playlist"),
        Produced("changed", "boolean", "Its tracks changed"), Produced("added", "number", "Tracks in it"),
        Produced("without_file", "number", "Of them without a file here"), Produced("url", "text", "Page"),
    )  # fmt: skip
    emits = ("playlist.created", "playlist.updated")

    def _parts(self, ctx: RunContext, config: dict[str, Any]) -> tuple[User, InsightsReportRun, Any]:
        """Who it's for, the run, and the playlist to fill again."""
        from sonara.services.insights import report_runs

        user = _person(ctx, config)
        if not user.has_permission("playlists.create"):
            raise StepError("permission_missing", "The workflow's owner may not make playlists.", retry=False)
        with _errors():
            run = report_runs.open_run(ctx.db, user, _id(config.get("run_id"), "a run of a report"))
        into = config.get("playlist_id") or None
        return user, run, _id(into, "a playlist") if into is not None else None

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.insights import playlists

        user, run, into = self._parts(ctx, config)
        with _errors():
            made = playlists.from_run(
                ctx.db, user, run, expr.to_text(config.get("widget")).strip() or None, into=into,
                name=expr.to_text(config.get("name")).strip() or None, limit=int(expr.to_number(config.get("limit")) or 100),
            )  # fmt: skip
        return NodeResult(output={
            "playlist_id": str(made.playlist_id), "created": made.created, "changed": made.changed, "added": made.added,
            "without_file": made.without_file, "url": f"/playlists/{made.playlist_id}"})  # fmt: skip

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        _, run, into = self._parts(ctx, config)
        return f"{'Fill a playlist' if into is not None else 'Make a playlist'} from the report {quote(run.title)}"


# --- going on by a number -------------------------------------------------------------------------------------------------

OPERATORS = (Option("gt", "More than"), Option("gte", "At least"), Option("lt", "Less than"), Option("lte", "At most"),
             Option("eq", "Exactly"))  # fmt: skip
_COMPARE = {"gt": lambda a, b: a > b, "gte": lambda a, b: a >= b, "lt": lambda a, b: a < b, "lte": lambda a, b: a <= b,
            "eq": lambda a, b: a == b}  # fmt: skip


@node
class ReportNumber(NodeType):
    type = "condition.insights.report_number"
    category: Category = "condition"
    group = GROUP
    label = "A number of a report"
    description = "Compares a total of a report, or how it changed since the period it is compared with. Continues on " \
                  "“Unknown” when the report doesn't have the number: a part that couldn't be counted, or too little " \
                  "to compare with."  # fmt: skip
    icon = "scale"
    permission = PERMISSION
    scopes = SCOPES
    idempotent = True
    dry_run: DryRun = "safe"
    outputs = (Port("true", "True"), Port("false", "False"), Port("unknown", "Unknown"))
    fields = (
        RUN,
        Field("widget", "Widget", "text", required=True, help="The widget's id in the report."),
        Field("metric", "Number", "text", required=True, placeholder="plays"),
        Field("measure", "Compare", "select", default="value", expressions=False,
              options=(Option("value", "The number"), Option("change", "How much it changed"),
                       Option("percent", "How much it changed, in %"))),
        Field("operator", "Is", "select", default="gt", expressions=False, options=OPERATORS),
        Field("amount", "Amount", "number", required=True),
    )  # fmt: skip
    produces = (
        Produced("result", "boolean", "Result (empty: unknown)"),
        Produced("known", "boolean", "Is known"),
    )

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        from sonara.services.insights import flow

        values = ctx.entity("report", _id(config.get("run_id"), "a run of a report"))
        if values is None:
            raise StepError("not_found", "That report isn't there, or the workflow's owner can't open it.", retry=False)  # fmt: skip
        if values["status"] != "ready":
            raise StepError("not_ready", f"The report is {values['status']}.", retry=values["status"] in ("queued", "running"))  # fmt: skip
        measure = str(config.get("measure") or "value")
        found = flow.number(values, expr.to_text(config.get("widget")).strip(),
                            expr.to_text(config.get("metric")).strip(), measure)  # fmt: skip
        wanted = expr.to_number(config.get("amount"))
        if found is None or wanted is None:
            return NodeResult(port="unknown", output={"result": None, "known": False})
        result = bool(_COMPARE[str(config.get("operator") or "gt")](found, wanted))
        return NodeResult(port="true" if result else "false", output={"result": result, "known": True})
