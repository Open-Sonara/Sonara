"""JSON shapes of the Flow API (contract §9): workflows, versions, executions, steps and approvals."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import case, func, select
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    FlowApproval,
    FlowExecution,
    FlowStep,
    FlowTrigger,
    FlowWorkflow,
    FlowWorkflowShare,
    FlowWorkflowVersion,
    Role,
    User,
)
from sonara.services.flow import engine, nodes, service
from sonara.services.flow import graph as graphs


def iso(moment: datetime | None) -> str | None:
    return moment.isoformat().replace("+00:00", "Z") if moment else None


def _user_ref(db: Session, user_id: uuid.UUID | None) -> dict[str, Any] | None:
    if user_id is None:
        return None
    user = db.get(User, user_id)
    return {"id": str(user.id), "name": user.display_name} if user else None


def trigger_summary(graph: dict[str, Any]) -> str | None:
    parts = []
    for node in graphs.Graph.of(graph).triggers():
        node_type = nodes.get(str(node.get("type")))
        if node_type is None:
            continue
        try:
            parts.append(node_type.summarize(node.get("config") or {}))
        except Exception:  # a broken draft config must not break the list
            parts.append(node_type.label)
    return "; ".join(parts)[:300] or None


class SummaryContext:
    """Batched facts for a list of workflows (versions, last runs, counts) so the list is a few queries."""

    def __init__(self, db: Session, user: User, workflows: Sequence[FlowWorkflow]) -> None:
        self.db, self.user = db, user
        ids = [w.id for w in workflows]
        self.versions: dict[uuid.UUID, FlowWorkflowVersion] = {}
        self.last: dict[uuid.UUID, FlowExecution] = {}
        self.counts: dict[uuid.UUID, tuple[int, int]] = {}
        self.warning_cache: dict[str, Any] = {}
        if not ids:
            return
        for version in db.scalars(select(FlowWorkflowVersion).join(
                FlowWorkflow, (FlowWorkflow.id == FlowWorkflowVersion.workflow_id)
                & (FlowWorkflow.current_version == FlowWorkflowVersion.number)).where(FlowWorkflow.id.in_(ids))):  # fmt: skip
            self.versions[version.workflow_id] = version
        for execution in db.scalars(select(FlowExecution).where(FlowExecution.workflow_id.in_(ids),
                                                                FlowExecution.test.is_(False))
                                    .order_by(FlowExecution.workflow_id, FlowExecution.created_at.desc())
                                    .ext(distinct_on(FlowExecution.workflow_id))):  # fmt: skip
            self.last[execution.workflow_id] = execution
        since = utcnow() - timedelta(hours=24)
        rows = db.execute(select(FlowExecution.workflow_id, func.count(),
                                 func.sum(case((FlowExecution.state.in_(("failed", "timed_out")), 1), else_=0)))
                          .where(FlowExecution.workflow_id.in_(ids), FlowExecution.test.is_(False),
                                 FlowExecution.state != "skipped", FlowExecution.created_at >= since)
                          .group_by(FlowExecution.workflow_id)).all()  # fmt: skip
        for workflow_id, runs, failures in rows:
            self.counts[workflow_id] = (int(runs or 0), int(failures or 0))


def workflow_summary(ctx: SummaryContext, workflow: FlowWorkflow, level: str | None = None) -> dict[str, Any]:
    db, user = ctx.db, ctx.user
    level = level or service.access(db, user, workflow)
    version = ctx.versions.get(workflow.id)
    last = ctx.last.get(workflow.id)
    runs, failures = ctx.counts.get(workflow.id, (0, 0))
    has_changes = (version is None and bool(graphs.normalize(workflow.draft)["nodes"])) or (
        version is not None and graphs.checksum(workflow.draft) != version.checksum)  # fmt: skip
    warnings = service.warnings(db, user, workflow, cache=ctx.warning_cache)
    return {
        "id": str(workflow.id), "name": workflow.name, "description": workflow.description, "scope": workflow.scope,
        "owner": _user_ref(db, workflow.owner_id), "enabled": workflow.enabled, "suspended": workflow.suspended,
        "suspended_reason": workflow.suspended_reason, "has_draft_changes": has_changes,
        "version": workflow.current_version,
        "trigger_summary": trigger_summary(version.graph if version else workflow.draft),
        "last_execution": {"id": str(last.id), "state": last.state, "started_at": iso(last.started_at or last.created_at)}
        if last else None,
        "runs_24h": runs, "failures_24h": failures, "can_edit": service.can_edit(level),
        "can_run": service.can_run(level), "origin": workflow.origin, "warnings": len(warnings),
        "skipped_total": workflow.skipped_total,
    }  # fmt: skip


def shares(db: Session, workflow: FlowWorkflow) -> list[dict[str, Any]]:
    out = []
    for share in db.scalars(select(FlowWorkflowShare).where(FlowWorkflowShare.workflow_id == workflow.id)
                            .order_by(FlowWorkflowShare.created_at)):  # fmt: skip
        if share.user_id is not None:
            user = db.get(User, share.user_id)
            out.append({"user_id": str(share.user_id), "role": None, "access": share.access,
                        "name": user.display_name if user else None})  # fmt: skip
        else:
            role = db.scalar(select(Role).where(Role.code == share.role_code))
            out.append({"user_id": None, "role": share.role_code, "access": share.access,
                        "name": role.name if role else share.role_code})  # fmt: skip
    return out


def webhooks(db: Session, workflow: FlowWorkflow) -> list[dict[str, Any]]:
    return [{"node_id": t.node_id, "configured": t.webhook_token_hash is not None, "signed": bool(t.webhook_secret_encrypted),
             "created_at": iso(t.webhook_token_created_at)}
            for t in db.scalars(select(FlowTrigger).where(FlowTrigger.workflow_id == workflow.id,
                                                          FlowTrigger.kind == "webhook"))]  # fmt: skip


def schedules(db: Session, workflow: FlowWorkflow) -> list[dict[str, Any]]:
    return [{"node_id": t.node_id, "next_run_at": iso(t.next_run_at), "last_run_at": iso(t.last_run_at)}
            for t in db.scalars(select(FlowTrigger).where(FlowTrigger.workflow_id == workflow.id,
                                                          FlowTrigger.kind == "schedule"))]  # fmt: skip


def workflow_full(
    db: Session, user: User, workflow: FlowWorkflow, level: str | None = None
) -> dict[str, Any]:
    ctx = SummaryContext(db, user, [workflow])
    out = workflow_summary(ctx, workflow, level)
    version = ctx.versions.get(workflow.id)
    out.update({
        "draft": graphs.mask_secrets(workflow.draft), "draft_revision": workflow.draft_revision,
        "draft_updated_at": iso(workflow.draft_updated_at),
        "draft_updated_by": _user_ref(db, workflow.draft_updated_by_id),
        "published": graphs.mask_secrets(version.graph) if version else None, "options": workflow.options or {},
        "shares": shares(db, workflow), "warnings": service.warnings(db, user, workflow),
        "webhooks": webhooks(db, workflow), "schedules": schedules(db, workflow),
        "created_at": iso(workflow.created_at), "updated_at": iso(workflow.updated_at),
    })  # fmt: skip
    return out


def version_out(db: Session, version: FlowWorkflowVersion, *, with_graph: bool = False) -> dict[str, Any]:
    out: dict[str, Any] = {"number": version.number, "created_at": iso(version.created_at),
                           "created_by": _user_ref(db, version.created_by_id), "checksum": version.checksum}  # fmt: skip
    if with_graph:
        out["graph"] = graphs.mask_secrets(version.graph)
    return out


def _duration(execution: FlowExecution) -> int | None:
    if execution.started_at is None:
        return None
    end = execution.finished_at or utcnow()
    return max(0, int((end - execution.started_at).total_seconds() * 1000))


def execution_summary(db: Session, execution: FlowExecution, names: dict[uuid.UUID, str] | None = None,
                      counts: dict[uuid.UUID, tuple[int, int]] | None = None) -> dict[str, Any]:  # fmt: skip
    name = (names or {}).get(execution.workflow_id)
    if name is None:
        workflow = db.get(FlowWorkflow, execution.workflow_id)
        name = workflow.name if workflow else ""
    if counts is not None:
        total, failed = counts.get(execution.id, (0, 0))
    else:
        total, failed = db.execute(select(func.count(), func.sum(case((FlowStep.state == "failed", 1), else_=0)))
                                   .where(FlowStep.execution_id == execution.id)).one()  # fmt: skip
    return {
        "id": str(execution.id), "workflow": {"id": str(execution.workflow_id), "name": name},
        "version": execution.version_number, "state": execution.state, "reason": execution.reason,
        "test": execution.test, "trigger": {"kind": execution.trigger_kind, "label": execution.trigger_label},
        "started_at": iso(execution.started_at), "finished_at": iso(execution.finished_at),
        "duration_ms": _duration(execution), "steps_total": int(total or 0), "steps_failed": int(failed or 0),
        "depth": execution.depth, "created_at": iso(execution.created_at), "skip_count": execution.skip_count,
        "dry_run": execution.dry_run,
    }  # fmt: skip


def executions_list(db: Session, rows: Sequence[FlowExecution]) -> list[dict[str, Any]]:
    ids = [e.id for e in rows]
    names = dict(db.execute(select(FlowWorkflow.id, FlowWorkflow.name)
                            .where(FlowWorkflow.id.in_({e.workflow_id for e in rows}))).all()) if rows else {}  # fmt: skip
    counts: dict[uuid.UUID, tuple[int, int]] = {}
    if ids:
        for execution_id, total, failed in db.execute(
                select(FlowStep.execution_id, func.count(), func.sum(case((FlowStep.state == "failed", 1), else_=0)))
                .where(FlowStep.execution_id.in_(ids)).group_by(FlowStep.execution_id)):  # fmt: skip
            counts[execution_id] = (int(total or 0), int(failed or 0))
    return [execution_summary(db, e, names, counts) for e in rows]


def step_out(step: FlowStep, labels: dict[str, str]) -> dict[str, Any]:
    data = step.state_data or {}
    raw_wait = data.get("wait")
    wait: dict[str, Any] = raw_wait if isinstance(raw_wait, dict) else {}
    expires: datetime | None = None
    if step.state == "waiting" and data.get("approval"):
        expires = step.wake_at
    elif step.state == "waiting" and not data.get("retry") and isinstance(wait.get("deadline"), str):
        # Wait Until: wakes to check again (wake_at) until its deadline (expires_at).
        try:
            expires = datetime.fromisoformat(wait["deadline"])
        except ValueError:
            expires = None
    duration = None
    if step.started_at and step.finished_at:
        duration = max(0, int((step.finished_at - step.started_at).total_seconds() * 1000))
    return {
        "id": str(step.id), "node_id": step.node_id, "node_type": step.node_type,
        "label": labels.get(step.node_id) or step.node_type, "state": step.state, "attempt": step.attempt,
        "item_index": step.item_index, "scope": step.scope_key, "port": step.port,
        "started_at": iso(step.started_at), "finished_at": iso(step.finished_at), "duration_ms": duration,
        "output": step.output, "error": step.error, "simulated": step.simulated, "handled": step.handled,
        "wake_at": iso(step.wake_at) if step.state == "waiting" else None, "expires_at": iso(expires),
        "approval_id": wait.get("approval_id") if data.get("approval") else None,
        "retrying": bool(data.get("retry")),
    }  # fmt: skip


def execution_full(db: Session, execution: FlowExecution) -> dict[str, Any]:
    out = execution_summary(db, execution)
    raw = engine.graph_of(db, execution)
    labels = {}
    for node in graphs.normalize(raw)["nodes"]:
        node_type = nodes.get(str(node.get("type")))
        labels[str(node.get("id"))] = str(
            node.get("label") or (node_type.label if node_type else node.get("type"))
        )
    steps = list(db.scalars(select(FlowStep).where(FlowStep.execution_id == execution.id)
                            .order_by(FlowStep.created_at, FlowStep.id)))  # fmt: skip
    children = [{"id": str(c.id), "workflow": {"id": str(c.workflow_id), "name": name}, "state": c.state}
                for c, name in db.execute(select(FlowExecution, FlowWorkflow.name)
                                          .join(FlowWorkflow, FlowWorkflow.id == FlowExecution.workflow_id)
                                          .where(FlowExecution.parent_execution_id == execution.id)
                                          .order_by(FlowExecution.created_at))]  # fmt: skip
    out.update({
        "correlation_id": str(execution.correlation_id),
        "parent_execution_id": str(execution.parent_execution_id) if execution.parent_execution_id else None,
        "steps": [step_out(s, labels) for s in steps],
        "variables": (execution.context or {}).get("vars") or {},
        "children": children,
        "action_count": execution.action_count,
        "running_ms": engine.elapsed_ms(execution, utcnow()),
        "started_by": _user_ref(db, execution.started_by_id),
        "event_id": execution.event_id,
    })  # fmt: skip
    return out


def approval_out(db: Session, user: User, approval: FlowApproval) -> dict[str, Any]:
    workflow = db.get(FlowWorkflow, approval.workflow_id)
    return {
        "id": str(approval.id), "execution_id": str(approval.execution_id),
        "workflow": {"id": str(approval.workflow_id), "name": workflow.name if workflow else ""},
        "node_label": approval.node_label, "message": approval.message, "requested_at": iso(approval.requested_at),
        "expires_at": iso(approval.expires_at), "can_decide": engine.can_decide(user, approval),
        "state": approval.state, "decided_by": _user_ref(db, approval.decided_by_id),
        "decided_at": iso(approval.decided_at), "note": approval.note, "permission": approval.permission,
    }  # fmt: skip
