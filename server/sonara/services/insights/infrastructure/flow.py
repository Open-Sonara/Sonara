"""The datasets ``flow`` (runs of workflows) and ``flow_steps`` (their steps), spec §58.31, from the daily numbers Flow keeps after its
old runs are deleted (:mod:`sonara.services.flow.rollup`) with today's from its own tables.

Runs are known by workflow, so somebody who makes their own automations sees those of the workflows they may open in Flow, and
nobody else's. Steps are only kept by their kind for the whole server: they are for those who manage all automations.

Test runs, dry runs and simulated steps don't count. How much time a workflow saved isn't known, so there is no number for it."""

from __future__ import annotations

from datetime import date

from sqlalchemy import select

from sonara.core.errors import ValidationFailed
from sonara.models import FlowWorkflow
from sonara.services import metrics as counted
from sonara.services.insights.infrastructure.cells import (
    DAY_WEEK_MONTH,
    UTC_DAYS,
    Cell,
    Cells,
    Found,
    rate,
    ratio,
    total,
)
from sonara.services.insights.infrastructure.names import labels_for
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.datasets import Dimension, Label, Metric, Plan, register

__all__ = ["MANAGE", "STATES", "TRIGGERS", "Flow", "FlowSteps", "node_label", "visible_workflows"]

MANAGE = "flow.manage"
STATES = (
    ("completed", "Completed"),
    ("partial", "Partly completed"),
    ("failed", "Failed"),
    ("timed_out", "Took too long"),
    ("cancelled", "Cancelled"),
    ("skipped", "Skipped"),
)
TRIGGERS = (
    ("event", "Something happened"),
    ("schedule", "On schedule"),
    ("manual", "Started by hand"),
    ("webhook", "Webhook"),
    ("api", "API"),
    ("subflow", "Another workflow"),
    ("retry", "Run again"),
)
_ENDED = ("completed", "partial", "failed", "timed_out")


def visible_workflows(ctx: Context) -> list[str] | None:
    """The workflows whose runs this person may see (None: all of them)."""
    from sonara.services.flow.service import _visible

    if ctx.has(MANAGE):
        return None
    return [str(i) for i in ctx.db.scalars(select(FlowWorkflow.id).where(_visible(ctx.user)))]


class Flow(Cells):
    key = "flow"
    label = "Automation"
    description = (
        "Runs of Sonara Flow's workflows: yours and those shared with you, or all of them for those who manage automations. "
        f"{UTC_DAYS}"
    )
    permission = (MANAGE, "flow.use")
    scope = "administrative"
    metrics = (
        Metric("runs", "Runs", description="Runs that did something, whatever came of it."),
        Metric("completed", "Completed", definition="", description="Runs in which every step worked."),
        Metric("partial", "Partly completed", definition="", description="Runs that went on although a step had failed."),
        Metric("failures", "Failed", description="Runs that failed or took too long."),
        Metric("cancelled", "Cancelled", description="Runs somebody stopped."),
        Metric("skipped", "Skipped", description="Times a workflow was triggered but didn't run, for example over a limit."),
        Metric("success_rate", "Success rate", "percent", additive=False,
               description="Completed, of the runs that ended by themselves."),
        Metric("average_time", "Time per run", "ms", additive=False, description="Without the time a run waited."),
        Metric("longest_time", "Longest run", "ms", additive=False, description="Without the time it waited."),
    )  # fmt: skip
    dimensions = (
        *DAY_WEEK_MONTH,
        Dimension("workflow", "Workflow", "entity", entity="workflow"),
        Dimension("trigger", "Started by", "choice", values=TRIGGERS),
        Dimension("state", "Result", "choice", values=STATES),
    )
    measures = {
        "runs": total(*_ENDED, "cancelled"),
        "completed": total("completed"),
        "partial": total("partial"),
        "failures": total("failed", "timed_out"),
        "cancelled": total("cancelled"),
        "skipped": total("skipped"),
        "success_rate": rate("completed", "partial", "failed", "timed_out"),
        "average_time": ratio("ms", "timed", digits=0),
        "longest_time": total("top"),
    }
    peaks = frozenset({"top"})

    def first_day(self, ctx: Context) -> date | None:
        return counted.first_day(ctx.db, "flow_run")

    def estimate(self, ctx: Context, plan: Plan) -> int:
        days = self.known(ctx, plan.span)
        return 0 if days is None else 100 * ((days[1] - days[0]).days + 1)

    def cells(self, ctx: Context, plan: Plan, keys: tuple[str, ...], since: date, until: date) -> Found:
        mine = visible_workflows(ctx)
        if mine is not None and not mine:
            return Found([])
        by = ["day", "state", *(k for k in keys if k != "state")]
        rows = counted.days(
            ctx.db, "flow_run", since, until, group_by=by, where=None if mine is None else {"workflow": mine}
        )
        cells = []
        for row in rows:
            sums: dict[str, float] = {row["state"]: row["count"]}
            if row["state"] != "skipped":
                sums |= {"ms": row["sum_ms"], "timed": row["count"], "top": row["max_ms"]}
            cells.append(Cell(row["day"], {k: row[k] for k in keys}, sums))
        labels: dict[tuple[str, str], Label] = {}
        if "workflow" in keys:
            labels = labels_for(
                ctx, "workflow", "workflow", {c.keys["workflow"] for c in cells}, "Deleted workflow"
            )
        return Found(cells, labels=labels)


class FlowSteps(Cells):
    key = "flow_steps"
    label = "Automation steps"
    description = f"Steps of all workflows by their kind: which fail, why, and how often they are tried again. {UTC_DAYS}"
    permission = MANAGE
    scope = "administrative"
    metrics = (
        Metric("steps", "Steps", description="Steps that ended, without the ones that were skipped."),
        Metric("failed_steps", "Failed steps", description="Steps that gave up."),
        Metric("failure_rate", "Failed share", "percent", additive=False, description="Failed, of completed and failed steps."),
        Metric("step_time", "Time per step", "ms", additive=False, description="Average of completed and failed steps."),
        Metric("retries", "Retries", description="Attempts after a step's first."),
    )  # fmt: skip
    dimensions = (
        *DAY_WEEK_MONTH,
        Dimension("node", "Step"),
        Dimension("error", "Error", description="The error's code. Completed steps have none."),
    )
    measures = {
        "steps": total("completed", "failed", "cancelled"),
        "failed_steps": total("failed"),
        "failure_rate": rate("failed", "completed"),
        "step_time": ratio("ms", "timed", digits=0),
        "retries": total("retries"),
    }

    def first_day(self, ctx: Context) -> date | None:
        return counted.first_day(ctx.db, "flow_node")

    def check(self, ctx: Context, plan: Plan) -> None:
        if "retries" in plan.metrics and "error" in self.needed(plan):
            raise ValidationFailed({"metrics": ["retries aren't known by error, only by step"]})

    def estimate(self, ctx: Context, plan: Plan) -> int:
        days = self.known(ctx, plan.span)
        return 0 if days is None else 200 * ((days[1] - days[0]).days + 1)

    def cells(self, ctx: Context, plan: Plan, keys: tuple[str, ...], since: date, until: date) -> Found:
        names = {"node": "node", "error": "code"}
        cells = []
        by = list(dict.fromkeys(("day", "state", *(names[k] for k in keys))))
        for row in counted.days(ctx.db, "flow_node", since, until, group_by=by):
            sums: dict[str, float] = {row["state"]: row["count"]}
            if row["state"] in ("completed", "failed"):
                sums |= {"ms": row["sum_ms"], "timed": row["count"]}
            cells.append(Cell(row["day"], {k: row[names[k]] or None for k in keys}, sums))
        if "retries" in plan.metrics:
            by = ["day", *(["node"] if "node" in keys else [])]
            for row in counted.days(ctx.db, "flow_retry", since, until, group_by=by):
                cells.append(Cell(row["day"], {"node": row.get("node")}, {"retries": row["count"]}))
        labels: dict[tuple[str, str], Label] = {}
        if "node" in keys:
            labels = {
                ("node", n): Label(node_label(ctx, n)) for c in cells if (n := c.keys["node"]) is not None
            }
        if "error" in keys:
            labels |= {
                ("error", e): Label(e.replace("_", " ").capitalize())
                for c in cells
                if (e := c.keys.get("error"))
            }
        return Found(cells, labels=labels)


def node_label(ctx: Context, node_type: str) -> str:
    """What a kind of step is called in the editor."""
    from sonara.services.flow import nodes

    found = nodes.get(node_type, ctx.db)
    return found.label if found is not None else node_type


register(Flow())
register(FlowSteps())
