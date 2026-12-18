"""Automation (58.31): the runs of Sonara Flow's workflows, one's own and shared ones, or all of them for those who manage
automations. Time saved isn't here: nothing Sonara records says how long something would have taken by hand."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, func, select
from sqlalchemy.orm import InstrumentedAttribute

from sonara.models import (
    DownloadJob,
    FlowExecution,
    FlowStep,
    FlowWorkflow,
    QualityJob,
    StorageMigrationJob,
    StorageReplicationJob,
)
from sonara.services.insights.infrastructure.flow import MANAGE, node_label, visible_workflows
from sonara.services.insights.infrastructure.sections import Nothing, Page, known
from sonara.services.insights.query import Period
from sonara.services.insights.query.context import Context
from sonara.services.insights.query.schema import Compare

__all__ = ["page"]

RUNS = ["runs", "completed", "partial", "failures", "skipped", "success_rate"]
RECENT = 20


def page(ctx: Context, period: Period, compare: Compare | None) -> dict[str, Any]:
    found = Page(ctx, "automation", dataset="flow", period=period, compare=compare)
    found.add("runs", lambda: _runs(found))
    found.add("workflows", lambda: _workflows(found))
    found.add("steps", lambda: _steps(ctx, found))
    found.add("recent", lambda: _recent(ctx))
    found.add("effects", lambda: _effects(ctx, found))
    return {"scope": "everyone" if ctx.has(MANAGE) else "own", **found.out()}


def _runs(page: Page) -> dict[str, Any] | None:
    total = page.ask("flow", RUNS, compare=True)
    if not known(total):
        return None
    return {
        "total": total,
        "times": page.ask("flow", ["average_time", "longest_time"], compare=True),
        "over_time": page.ask(
            "flow", ["completed", "partial", "failures", "cancelled", "skipped"], [page.grain]
        ),
        "by_trigger": page.ask("flow", RUNS, ["trigger"]),
    }


def _workflows(page: Page) -> dict[str, Any] | None:
    """The busiest and the ones that fail most."""
    metrics = ["runs", "failures", "success_rate", "average_time", "skipped"]
    most = page.ask("flow", metrics, ["workflow"], limit=20, other=True)
    if not known(most):
        return None
    failing = page.ask("flow", metrics, ["workflow"], limit=10, sort=[{"by": "failures", "direction": "desc"}],
                       filters={"field": "state", "op": "in", "value": ["failed", "timed_out"]})  # fmt: skip
    return {"most_runs": most, "most_failures": failing}


def _steps(ctx: Context, page: Page) -> dict[str, Any]:
    """Which steps fail. All of them are counted per day; for one's own workflows the runs that are still kept are read."""
    if ctx.has(MANAGE):
        nodes = page.ask("flow_steps", ["steps", "failed_steps", "failure_rate", "retries", "step_time"], ["node"], limit=20,
                         sort=[{"by": "failed_steps", "direction": "desc"}])  # fmt: skip
        if not known(nodes):
            raise Nothing("No steps ran in this period.")
        return {
            "by_step": nodes,
            "by_error": page.ask("flow_steps", ["failed_steps"], ["node", "error"], limit=20),
            "failing": None,
        }
    start, end = _moments(page)
    rows = ctx.db.execute(
        select(FlowStep.node_type, func.count(), func.count().filter(FlowStep.state == "failed"))
        .join(FlowExecution, FlowExecution.id == FlowStep.execution_id)
        .where(FlowExecution.workflow_id.in_(visible_workflows(ctx) or []), FlowExecution.finished_at >= start,
               FlowExecution.finished_at < end, ~FlowExecution.test, ~FlowExecution.dry_run, ~FlowStep.simulated,
               FlowStep.state.in_(("completed", "failed")))
        .group_by(FlowStep.node_type).order_by(func.count().filter(FlowStep.state == "failed").desc(), FlowStep.node_type).limit(20)
    ).all()  # fmt: skip
    if not rows:
        raise Nothing("No steps ran in this period.")
    failing = [{"node": node, "label": node_label(ctx, node), "steps": steps, "failed": failed,
                "failure_rate": round(100 * failed / steps, 1)} for node, steps, failed in rows]  # fmt: skip
    return {"by_step": None, "by_error": None, "failing": failing}


def _recent(ctx: Context) -> list[dict[str, Any]]:
    """The last runs, to be opened in Flow. What started one isn't named here: it can be a song somebody plays."""
    from sonara.services.flow import service

    runs, _more = service.executions_page(
        ctx.db, ctx.user, workflow_id=None, state=None, limit=RECENT, cursor=None
    )
    if not runs:
        raise Nothing("No workflow has run yet.")
    names = dict(
        ctx.db.execute(
            select(FlowWorkflow.id, FlowWorkflow.name).where(
                FlowWorkflow.id.in_({r.workflow_id for r in runs})
            )
        ).all()
    )
    return [
        {"id": r.id, "workflow_id": r.workflow_id, "workflow": names.get(r.workflow_id, ""), "state": r.state, "reason": r.reason,
         "started_by": r.trigger_kind, "test": r.test or r.dry_run, "started_at": r.started_at, "finished_at": r.finished_at,
         "running_ms": r.running_ms}
        for r in runs
    ]  # fmt: skip


def _effects(ctx: Context, page: Page) -> dict[str, Any]:
    """What workflows set in motion elsewhere, from the lists of downloads and jobs that are still kept."""
    start, end = _moments(page)
    mine = visible_workflows(ctx)

    def of_flow(
        origin: InstrumentedAttribute[Any], created: InstrumentedAttribute[Any]
    ) -> list[ColumnElement[bool]]:
        workflow = origin["workflow_id"].astext
        return [
            created >= start,
            created < end,
            workflow.is_not(None) if mine is None else workflow.in_(mine),
        ]

    job = DownloadJob
    states = {
        state: (n, int(size or 0))
        for state, n, size in ctx.db.execute(
            select(job.state, func.count(), func.sum(job.bytes_done))
            .where(*of_flow(job.origin, job.created_at))
            .group_by(job.state)
        )
    }
    storage = [0, 0, 0]
    for kind in (StorageMigrationJob, StorageReplicationJob):
        found = ctx.db.execute(
            select(func.count(), func.coalesce(func.sum(kind.items_done), 0), func.coalesce(func.sum(kind.bytes_done), 0))
            .where(*of_flow(kind.origin, kind.created_at))
        ).one()  # fmt: skip
        storage = [a + int(b) for a, b in zip(storage, found, strict=True)]
    quality = ctx.db.scalar(
        select(func.count()).select_from(QualityJob).where(*of_flow(QualityJob.origin, QualityJob.created_at))
    )
    if not states and not storage[0] and not quality:
        raise Nothing("Workflows started no downloads and no storage or quality jobs in this period.")
    return {
        "downloads": sum(n for n, _size in states.values()), "downloads_completed": states.get("completed", (0, 0))[0],
        "downloads_failed": states.get("failed", (0, 0))[0], "downloaded_bytes": sum(size for _n, size in states.values()),
        "storage_jobs": storage[0], "storage_files": storage[1], "storage_bytes": storage[2], "quality_jobs": quality or 0,
    }  # fmt: skip


def _moments(page: Page) -> tuple[datetime, datetime]:
    assert page.span is not None
    return page.span.instants(page.ctx.tz)
