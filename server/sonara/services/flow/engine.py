"""The Flow execution engine (contract §6).

State lives in Postgres; Celery tasks on the ``flow`` queue carry ids only.

* An **execution** runs one graph: a published version, or a draft for test runs. It starts ``pending`` (queued
  behind ``max_concurrent`` and the workflow's ``concurrency``), then the trigger's step is recorded and its
  successors are created.
* A **step** is one node run, per For Each iteration (``scope_key``). ``flow.step`` claims a pending step
  (compare-and-set, with a lease), runs the node in its own transaction, and records the result *in that same
  transaction*, so a node's changes and its "done" commit together. A step stuck ``running`` past its lease is
  taken up again: idempotent nodes run again, others fail with ``interrupted`` (retry policies apply).
* **Tokens**: a finished step delivers to every edge of the port it took, and a skip to the edges of the other
  ports. A node runs once every incoming edge has delivered or been skipped and at least one delivered; a node
  that only receives skips is skipped and passes the skip on. ``logic.merge`` in mode ``first`` runs on the first
  delivery. Nodes not reachable from the run's trigger count as skipped.
* **For Each** parks its step and runs the ``item`` branch once per item (``scope_key`` ``loop:index``), at most
  ``max_concurrency`` at a time; ``done`` follows with each item's last output. **Parallel** holds branch heads
  back (``state_data.gate``) while ``max_concurrency`` branches are active.
* **Waits, approvals and sub-workflows** park the step (``waiting``, with ``wake_at`` for time); nothing holds a
  worker. ``flow.tick`` (every minute) wakes due steps; a decision or a child's end wakes the others.
* **Failures** retry with exponential backoff (``backoff_s * 2^n``, at most an hour); then follow the node's
  ``error`` port if connected (the run ends ``partial``), or fail the run (``on_failure: "continue"`` lets
  other branches finish, ending ``partial``).
* **Limits**: actions, running minutes, steps and loop items per execution; daily acquisition actions per
  workflow; auto-suspension after 5 failed runs in a row.

Nothing here raises into the code that emitted an event: matching runs on the worker after commit.
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from sonara.core.logging import redact_text
from sonara.core.timeutil import utcnow
from sonara.db.session import get_sessionmaker, session_scope
from sonara.models import (
    FlowApproval,
    FlowExecution,
    FlowStep,
    FlowWorkflow,
    FlowWorkflowShare,
    FlowWorkflowVersion,
    User,
)
from sonara.services import restrictions
from sonara.services.flow import conditions, expr, nodes
from sonara.services.flow import graph as graphs
from sonara.services.flow.context import (
    EvalContext,
    Origin,
    RootScope,
    SystemMapping,
    TriggerMapping,
    current_origin,
)
from sonara.services.flow.entities import Entities, StepOutput, as_uuid
from sonara.services.flow.expr import LazyMapping
from sonara.services.flow.nodes import NodeResult, NodeType, StepError
from sonara.services.flow.runtime import RunContext
from sonara.services.settings import FlowSettings, get_group
from sonara.worker import dispatch

logger = logging.getLogger(__name__)

TERMINAL = frozenset({"completed", "partial", "failed", "cancelled", "timed_out", "skipped"})
ACTIVE_STEP = ("pending", "running", "waiting")
MAX_STEPS = 10_000
MAX_OUTPUT_BYTES = 512 * 1024
MAX_BACKOFF_S = 3600
LOST_AFTER = timedelta(minutes=2)
REQUEUE_EVERY = timedelta(minutes=5)
_DISPATCH_FLAG = "flow_dispatch_queued"
_START_LOCK = 0x5F10_0001
_SECRET_KEY = re.compile(
    r"^(password|passwd|secret|token|api[_-]?key|authorization|cookie|credentials?|.+_(secret|token|password))$",
    re.IGNORECASE,
)


# --- settings and limits ---------------------------------------------------------------------------------------


def flow_settings(db: Session) -> FlowSettings:
    return get_group(db, "flow", FlowSettings)


@dataclass(frozen=True, slots=True)
class Limits:
    max_runs_per_hour: int
    cooldown_s: int
    chain_events: bool
    timeout_minutes: int
    max_actions: int
    daily_acquisitions: int
    daily_insights: int
    concurrency: int
    retry_attempts: int
    retry_backoff_s: float
    on_failure: str


def limits(workflow: FlowWorkflow, settings: FlowSettings) -> Limits:
    """A workflow's effective limits: its options where set, the server's otherwise; hard limits only lower."""
    options = workflow.options or {}
    raw_retry = options.get("retry")
    retry: dict[str, Any] = raw_retry if isinstance(raw_retry, dict) else {}

    def pick(key: str, default: Any) -> Any:
        value = options.get(key)
        return default if value is None else value

    return Limits(
        max_runs_per_hour=int(pick("max_runs_per_hour", settings.max_runs_per_hour)),
        cooldown_s=int(pick("cooldown_s", 0)),
        chain_events=bool(pick("chain_events", settings.chain_events)),
        timeout_minutes=min(int(pick("timeout_minutes", settings.max_minutes)), settings.max_minutes),
        max_actions=min(int(pick("max_actions", settings.max_actions)), settings.max_actions),
        daily_acquisitions=int(pick("daily_acquisitions", settings.daily_acquisitions)),
        daily_insights=int(pick("daily_insights", settings.daily_insights)),
        concurrency=max(1, int(pick("concurrency", 1))),
        retry_attempts=int(retry.get("attempts", 0) or 0),
        retry_backoff_s=float(retry.get("backoff_s", 30) or 30),
        on_failure=str(pick("on_failure", "stop")),
    )


# --- graphs, scopes and redaction -------------------------------------------------------------------------------


def graph_of(db: Session, execution: FlowExecution) -> dict[str, Any]:
    if execution.graph is not None:
        return execution.graph
    cache: dict[uuid.UUID, dict[str, Any]] = db.info.setdefault("flow_graphs", {})
    if execution.version_id is not None and execution.version_id not in cache:
        version = db.get(FlowWorkflowVersion, execution.version_id)
        cache[execution.version_id] = version.graph if version else graphs.empty_graph()
    return (
        cache.get(execution.version_id, graphs.empty_graph())
        if execution.version_id
        else graphs.empty_graph()
    )


def current_version(db: Session, workflow: FlowWorkflow) -> FlowWorkflowVersion | None:
    if workflow.current_version is None:
        return None
    return db.scalar(select(FlowWorkflowVersion).where(FlowWorkflowVersion.workflow_id == workflow.id,
                                                       FlowWorkflowVersion.number == workflow.current_version))  # fmt: skip


def _parent_scope(scope: str) -> str:
    return scope.rsplit("/", 1)[0] if "/" in scope else ""


def _last_loop(scope: str) -> tuple[str, int] | None:
    if not scope:
        return None
    segment = scope.rsplit("/", 1)[-1]
    node_id, _, index = segment.rpartition(":")
    return (node_id, int(index)) if node_id and index.isdigit() else None


def _scope_chain(scope: str) -> list[str]:
    chain = [scope]
    while scope:
        scope = _parent_scope(scope)
        chain.append(scope)
    return chain


def redact(value: Any, secrets: list[str], depth: int = 0) -> Any:
    """Scrub secrets from a value before it's stored: secret-looking keys, the graph's secret values, credentials
    inside text."""
    if depth > 30:
        return None
    if isinstance(value, dict):
        return {
            k: "[redacted]" if _SECRET_KEY.match(str(k)) else redact(v, secrets, depth + 1)
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v, secrets, depth + 1) for v in value]
    if isinstance(value, str):
        for secret in secrets:
            if secret in value:
                value = value.replace(secret, "[redacted]")
        return redact_text(value)
    return value


def _cap(value: Any) -> Any:
    try:
        size = len(graphs.canonical(value).encode("utf-8")) if value is not None else 0
    except (TypeError, ValueError):
        return {"unserializable": True}
    if size <= MAX_OUTPUT_BYTES:
        return value
    return {"truncated": True, "bytes": size}


def _store(value: Any, secrets: list[str]) -> Any:
    return _cap(redact(expr.to_json(value), secrets))


# --- creating and starting executions --------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Lineage:
    """Where an execution comes from: its correlation, depth and ancestry (workflow ids), and its parent."""

    correlation_id: uuid.UUID | None = None
    depth: int = 0
    ancestry: tuple[uuid.UUID, ...] = ()
    parent_execution_id: uuid.UUID | None = None
    parent_step_id: uuid.UUID | None = None


def _queue_dispatch(db: Session) -> None:
    if not db.info.get(_DISPATCH_FLAG):
        db.info[_DISPATCH_FLAG] = True
        dispatch.after_commit(db, lambda: db.info.pop(_DISPATCH_FLAG, None))
        dispatch.enqueue_after_commit(db, "flow.dispatch", queue="flow")


def _send_step(db: Session, step: FlowStep) -> None:
    dispatch.enqueue_after_commit(db, "flow.step", queue="flow", step_id=str(step.id))


def _limit_reason(db: Session, workflow: FlowWorkflow, lim: Limits, now: datetime) -> str | None:
    counted = (
        FlowExecution.workflow_id == workflow.id,
        FlowExecution.test.is_(False),
        FlowExecution.state != "skipped",
    )
    runs = db.scalar(select(func.count()).select_from(FlowExecution)
                     .where(*counted, FlowExecution.created_at >= now - timedelta(hours=1))) or 0  # fmt: skip
    if runs >= lim.max_runs_per_hour:
        return "rate_limited"
    if lim.cooldown_s > 0:
        last = db.scalar(select(func.max(FlowExecution.created_at)).where(*counted))
        if last is not None and now - last < timedelta(seconds=lim.cooldown_s):
            return "cooldown"
    return None


def record_skip(db: Session, workflow: FlowWorkflow, reason: str, *, trigger_kind: str, trigger_label: str,
                trigger_node_id: str | None, now: datetime, lineage: Lineage | None = None) -> FlowExecution:  # fmt: skip
    """A ``skipped`` execution, or one more count on this minute's skipped row (at most one row per minute)."""
    lineage = lineage or Lineage()
    minute = now.replace(second=0, microsecond=0)
    row = db.scalar(select(FlowExecution).where(FlowExecution.workflow_id == workflow.id,
                                                FlowExecution.state == "skipped", FlowExecution.test.is_(False),
                                                FlowExecution.created_at >= minute)
                    .order_by(FlowExecution.created_at.desc()).limit(1).with_for_update())  # fmt: skip
    workflow.skipped_total += 1
    if reason == "rate_limited":
        _note_rate_limit(db, workflow, now)
    if row is not None:
        row.skip_count += 1
        row.reason = reason
        return row
    row = FlowExecution(workflow_id=workflow.id, version_number=workflow.current_version or 0, state="skipped",
                        reason=reason, trigger_kind=trigger_kind, trigger_label=trigger_label[:200],
                        trigger_node_id=trigger_node_id, correlation_id=lineage.correlation_id or uuid.uuid4(),
                        depth=lineage.depth, ancestry=list(lineage.ancestry), created_at=now, finished_at=now,
                        skip_count=1)  # fmt: skip
    db.add(row)
    db.flush()
    return row


def _note_rate_limit(db: Session, workflow: FlowWorkflow, now: datetime) -> None:
    """Three hours in a row of hitting the hourly limit suspends the workflow."""
    hour = now.replace(minute=0, second=0, microsecond=0)
    if workflow.limit_hit_hour == hour:
        return
    if workflow.limit_hit_hour is not None and workflow.limit_hit_hour == hour - timedelta(hours=1):
        workflow.limit_hit_streak += 1
    else:
        workflow.limit_hit_streak = 1
    workflow.limit_hit_hour = hour
    if workflow.limit_hit_streak >= 3 and not workflow.suspended:
        suspend(db, workflow, "It hit its hourly run limit three hours in a row.", now=now)


def create_execution(
    db: Session,
    workflow: FlowWorkflow,
    *,
    trigger_node_id: str,
    trigger_kind: str,
    trigger_label: str,
    trigger_data: dict[str, Any],
    settings: FlowSettings,
    now: datetime | None = None,
    event_id: str | None = None,
    dedup_key: str | None = None,
    lineage: Lineage | None = None,
    started_by_id: uuid.UUID | None = None,
    test: bool = False,
    dry_run: bool = False,
    graph: dict[str, Any] | None = None,
    approvals: str | None = None,
    check_limits: bool = True,
) -> FlowExecution | None:
    """A new ``pending`` execution, a ``skipped`` one (rate limit, cooldown), or ``None`` for a duplicate event."""
    now = now or utcnow()
    lineage = lineage or Lineage()
    version = None
    if graph is None:
        version = current_version(db, workflow)
        if version is None:
            raise StepError("not_published", "The workflow has no published version.", retry=False)
    if not test and check_limits:
        reason = _limit_reason(db, workflow, limits(workflow, settings), now)
        if reason is not None:
            return record_skip(db, workflow, reason, trigger_kind=trigger_kind, trigger_label=trigger_label,
                               trigger_node_id=trigger_node_id, now=now, lineage=lineage)  # fmt: skip
    context: dict[str, Any] = {"vars": {}}
    if approvals:
        context["approvals"] = approvals
    execution = FlowExecution(
        workflow_id=workflow.id, version_id=version.id if version else None,
        version_number=version.number if version else 0, graph=graph, state="pending", test=test, dry_run=dry_run,
        trigger_kind=trigger_kind, trigger_node_id=trigger_node_id, trigger_label=trigger_label[:200],
        trigger_data=expr.to_json(trigger_data), event_id=event_id, correlation_id=lineage.correlation_id or uuid.uuid4(),
        parent_execution_id=lineage.parent_execution_id, parent_step_id=lineage.parent_step_id, depth=lineage.depth,
        ancestry=list(lineage.ancestry), context=context, started_by_id=started_by_id, dedup_key=dedup_key,
        created_at=now,
    )  # fmt: skip
    if dedup_key is None:
        db.add(execution)
        db.flush()
        return execution
    try:
        with db.begin_nested():
            db.add(execution)
            db.flush()
    except IntegrityError:
        return None
    return execution


def start(db: Session, execution: FlowExecution, now: datetime | None = None) -> None:
    """Run an execution now: record the trigger's step and create its successors (bypasses the queue)."""
    now = now or utcnow()
    if execution.state != "pending":
        return
    raw = graph_of(db, execution)
    graph = graphs.Graph.of(raw)
    trigger = graph.nodes.get(execution.trigger_node_id or "")
    execution.state = "running"
    execution.started_at = now
    execution.running_since = now
    execution.heartbeat_at = now
    if trigger is None:
        finish(db, execution, "failed", "trigger_missing", now)
        return
    step = FlowStep(execution_id=execution.id, node_id=trigger["id"], node_type=str(trigger.get("type")),
                    scope_key="", state="completed", attempt=1, port="out", started_at=now, finished_at=now,
                    output=_store(execution.trigger_data, graphs.secret_values(raw)))  # fmt: skip
    db.add(step)
    execution.step_count += 1
    db.flush()
    try:
        _propagate(db, execution, graph, [(step.node_id, "")], now)
        _rollup(db, execution, now)
    except _LimitReached as exc:
        finish(db, execution, "failed", exc.code, now)


def dispatch_pending(db: Session, now: datetime | None = None, *, limit: int = 50) -> int:
    """Start queued executions while the server and their workflows have room (``max_concurrent``,
    ``concurrency``). Runs in the caller's transaction; the advisory lock serializes concurrent dispatchers."""
    now = now or utcnow()
    settings = flow_settings(db)
    if settings.suspended:
        stopped = list(db.scalars(select(FlowExecution).where(FlowExecution.state == "pending")
                                  .limit(500).with_for_update(skip_locked=True)))  # fmt: skip
        for execution in stopped:
            finish(db, execution, "cancelled", "suspended", now)
        return 0
    if not settings.enabled:
        return 0
    from sonara.services.vault import recovery_mode

    if recovery_mode.is_active(db):  # Vault recovery mode: queued runs wait for production activation
        return 0
    db.execute(select(func.pg_advisory_xact_lock(_START_LOCK)))
    running = db.scalar(select(func.count()).select_from(FlowExecution)
                        .where(FlowExecution.state == "running", FlowExecution.test.is_(False))) or 0  # fmt: skip
    capacity = settings.max_concurrent - running
    if capacity <= 0:
        return 0
    queued = list(db.scalars(select(FlowExecution).where(FlowExecution.state == "pending")
                             .order_by(FlowExecution.created_at).limit(max(limit, capacity * 4))
                             .with_for_update(skip_locked=True)))  # fmt: skip
    started = 0
    per_workflow: dict[uuid.UUID, int] = {}
    for execution in queued:
        if capacity <= 0:
            break
        workflow = db.get(FlowWorkflow, execution.workflow_id)
        if workflow is None:
            continue
        if workflow.suspended:
            finish(db, execution, "cancelled", "suspended", now)
            continue
        if workflow.id not in per_workflow:
            per_workflow[workflow.id] = db.scalar(select(func.count()).select_from(FlowExecution).where(
                FlowExecution.workflow_id == workflow.id, FlowExecution.state == "running",
                FlowExecution.test.is_(False))) or 0  # fmt: skip
        if per_workflow[workflow.id] >= limits(workflow, settings).concurrency:
            continue
        start(db, execution, now)
        per_workflow[workflow.id] += 1
        capacity -= 1
        started += 1
    return started


# --- finishing --------------------------------------------------------------------------------------------------


def _stop_clock(execution: FlowExecution, now: datetime) -> None:
    if execution.running_since is not None:
        execution.running_ms += max(0, int((now - execution.running_since).total_seconds() * 1000))
        execution.running_since = None


def elapsed_ms(execution: FlowExecution, now: datetime) -> int:
    extra = (now - execution.running_since).total_seconds() * 1000 if execution.running_since else 0
    return int(execution.running_ms + max(0, extra))


def finish(
    db: Session, execution: FlowExecution, state: str, reason: str | None, now: datetime | None = None
) -> None:
    """End an execution: cancel its pending and waiting steps (a running one finishes its node), its approvals
    and its children; count the outcome; wake a parent waiting for it; start queued executions."""
    now = now or utcnow()
    if execution.state in TERMINAL:
        return
    _stop_clock(execution, now)
    execution.state = state
    execution.reason = reason[:500] if reason else None
    execution.finished_at = now
    db.flush()
    db.execute(update(FlowStep).where(FlowStep.execution_id == execution.id, FlowStep.state.in_(("pending", "waiting")))
               .values(state="cancelled", finished_at=now, wake_at=None))  # fmt: skip
    db.execute(update(FlowApproval).where(FlowApproval.execution_id == execution.id, FlowApproval.state == "pending")
               .values(state="cancelled", decided_at=now))  # fmt: skip
    children = list(db.scalars(select(FlowExecution).where(FlowExecution.parent_execution_id == execution.id,
                                                           FlowExecution.state.notin_(TERMINAL))
                               .with_for_update(skip_locked=True)))  # fmt: skip
    for child in children:
        finish(db, child, "cancelled", "parent_finished", now)
    db.expire_all()
    workflow = db.get(FlowWorkflow, execution.workflow_id)
    if workflow is not None and not execution.test:
        _count_outcome(db, workflow, state, now)
    if execution.parent_step_id is not None and execution.parent_execution_id is not None:
        _resume_parent(db, execution, now)
    _queue_dispatch(db)


def _count_outcome(db: Session, workflow: FlowWorkflow, state: str, now: datetime) -> None:
    if state in ("failed", "timed_out"):
        workflow.consecutive_failures += 1
        if workflow.consecutive_failures >= 5 and not workflow.suspended:
            suspend(db, workflow, "Its last 5 runs failed.", now=now)
    elif state in ("completed", "partial"):
        workflow.consecutive_failures = 0


def _resume_parent(db: Session, child: FlowExecution, now: datetime) -> None:
    parent = db.get(FlowExecution, child.parent_execution_id, with_for_update=True, populate_existing=True)
    step = db.get(FlowStep, child.parent_step_id)
    if parent is None or step is None or parent.state in TERMINAL or step.state != "waiting":
        return
    step.state = "pending"
    step.wake_at = None
    step.state_data = {**(step.state_data or {}), "resume": {"woken_by": "child", "child_state": child.state}}
    _send_step(db, step)
    _rollup(db, parent, now)


def suspend(db: Session, workflow: FlowWorkflow, reason: str, *, now: datetime | None = None,
            by: User | None = None) -> None:  # fmt: skip
    """Suspend a workflow: no new runs; queued runs are cancelled, running ones stop after their current node,
    waiting ones stay until it's resumed. The owner (admins for system workflows) is told why."""
    from sonara.services import notifications
    from sonara.services.flow import intake

    now = now or utcnow()
    workflow.suspended = True
    workflow.suspended_reason = reason[:500]
    workflow.suspended_at = now
    queued = list(db.scalars(select(FlowExecution).where(FlowExecution.workflow_id == workflow.id,
                                                         FlowExecution.state == "pending")
                             .with_for_update(skip_locked=True)))  # fmt: skip
    for execution in queued:
        finish(db, execution, "cancelled", "suspended", now)
    intake.invalidate()
    if by is not None:
        return
    title = f"Workflow suspended: {workflow.name}"[:200]
    body = f"{reason} Check its runs, then resume it."
    data = {"kind": "flow", "workflow_id": str(workflow.id), "event": "suspended"}
    if workflow.owner_id is not None:
        notifications.notify(db, workflow.owner_id, "flow", title, body, data=data,
                             group_key=f"flow-suspended:{workflow.id}")  # fmt: skip
    else:
        notifications.notify_permission(db, "flow.manage", "flow", title, body, data=data,
                                        group_key=f"flow-suspended:{workflow.id}")  # fmt: skip


def cancel(db: Session, execution: FlowExecution, reason: str = "cancelled") -> None:
    """Cancel now: pending, waiting and approval steps stop at once; a running step finishes its node first."""
    locked = db.get(FlowExecution, execution.id, with_for_update=True, populate_existing=True)
    if locked is not None:
        finish(db, locked, "cancelled", reason)


# --- rollup -----------------------------------------------------------------------------------------------------


def _rollup(db: Session, execution: FlowExecution, now: datetime) -> None:
    """Derive the execution's state from its steps (running, waiting, awaiting approval, or finished)."""
    if execution.state in TERMINAL:
        return
    db.flush()
    counts = dict(db.execute(select(FlowStep.state, func.count()).where(FlowStep.execution_id == execution.id,
                                                                        FlowStep.state.in_(ACTIVE_STEP))
                             .group_by(FlowStep.state)).all())  # fmt: skip
    if counts.get("running") or counts.get("pending"):
        if execution.state != "running":
            execution.state = "running"
            execution.running_since = execution.running_since or now
        return
    if counts.get("waiting"):
        approval = db.scalar(select(func.count()).select_from(FlowStep).where(
            FlowStep.execution_id == execution.id, FlowStep.state == "waiting",
            FlowStep.state_data["approval"].as_boolean().is_(True)))  # fmt: skip
        _stop_clock(execution, now)
        execution.state = "awaiting_approval" if approval else "waiting"
        return
    failed = db.scalar(select(func.count()).select_from(FlowStep).where(FlowStep.execution_id == execution.id,
                                                                        FlowStep.state == "failed")) or 0  # fmt: skip
    finish(db, execution, "partial" if failed else "completed", None, now)


# --- token propagation -----------------------------------------------------------------------------------------


class _LimitReached(Exception):
    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


def _run_reach(graph: graphs.Graph, execution: FlowExecution) -> set[str]:
    trigger = execution.trigger_node_id or ""
    return {trigger} | graph.reachable(trigger)


class _Scope:
    """The steps of one scope of an execution, loaded once per propagation."""

    def __init__(self, db: Session, execution_id: uuid.UUID, scope: str) -> None:
        self.scope = scope
        self.steps: dict[str, FlowStep] = {
            s.node_id: s for s in db.scalars(select(FlowStep).where(FlowStep.execution_id == execution_id,
                                                                    FlowStep.scope_key == scope))
        }  # fmt: skip


def _item_of(db: Session, execution_id: uuid.UUID, scope: str) -> tuple[bool, Any, int | None]:
    last = _last_loop(scope)
    if last is None:
        return False, None, None
    loop_id, index = last
    loop_step = db.scalar(select(FlowStep).where(FlowStep.execution_id == execution_id, FlowStep.node_id == loop_id,
                                                 FlowStep.scope_key == _parent_scope(scope)))  # fmt: skip
    items = ((loop_step.state_data or {}).get("loop") or {}).get("items") if loop_step else None
    if isinstance(items, list) and 0 <= index < len(items):
        return True, items[index], index
    return True, None, index


def _deliveries(db: Session, execution: FlowExecution, graph: graphs.Graph, target: str, scope: _Scope,
                reach: set[str]) -> tuple[list[tuple[str, Any]], bool]:  # fmt: skip
    """(data delivered to ``target`` as [(source, output)], whether an incoming edge is still unsettled)."""
    data: list[tuple[str, Any]] = []
    pending = False
    for edge in graph.in_edges.get(target, []):
        source = edge["source"]
        if source not in reach:
            continue
        port = edge.get("source_port", "out")
        if graph.type_of(source) == "logic.foreach" and port == "item":
            last = _last_loop(scope.scope)
            if last is not None and last[0] == source:
                data.append((source, _item_of(db, execution.id, scope.scope)[1]))
            continue
        step = scope.steps.get(source)
        if step is None or step.state in ACTIVE_STEP:
            pending = True
        elif (step.state == "completed" and step.port == port) or (
            step.state == "failed" and step.handled and port == "error"
        ):
            data.append((source, step.output))
    return data, pending


def _propagate(db: Session, execution: FlowExecution, graph: graphs.Graph, starts: list[tuple[str, str]],
               now: datetime) -> None:  # fmt: skip
    """Settle the successors of finished steps ``[(node_id, scope)]``, iteratively (skips cascade)."""
    reach = _run_reach(graph, execution)
    scopes: dict[str, _Scope] = {}
    queue: deque[tuple[str, str]] = deque()
    for node_id, start_scope in starts:
        is_loop = graph.type_of(node_id) == "logic.foreach"
        for edge in graph.out_edges.get(node_id, []):
            if not (is_loop and edge.get("source_port") == "item"):
                queue.append((edge["target"], start_scope))
    while queue:
        target, scope_key = queue.popleft()
        scope = scopes.get(scope_key) or scopes.setdefault(scope_key, _Scope(db, execution.id, scope_key))
        if target in scope.steps or target not in graph.nodes:
            continue
        node = graph.nodes[target]
        data, pending = _deliveries(db, execution, graph, target, scope, reach)
        first = node.get("type") == "logic.merge" and (node.get("config") or {}).get("mode") == "first"
        if first and data and not node.get("disabled"):
            _create_step(db, execution, graph, node, scope, "pending", data, now)
            continue
        if pending:
            continue
        if not data or node.get("disabled"):
            _create_step(db, execution, graph, node, scope, "skipped", data, now)
            is_loop = node.get("type") == "logic.foreach"
            for edge in graph.out_edges.get(target, []):
                if not (is_loop and edge.get("source_port") == "item"):
                    queue.append((edge["target"], scope_key))
            continue
        _create_step(db, execution, graph, node, scope, "pending", data, now)


def _create_step(db: Session, execution: FlowExecution, graph: graphs.Graph, node: dict[str, Any], scope: _Scope,
                 state: str, data: list[tuple[str, Any]], now: datetime) -> FlowStep:  # fmt: skip
    if execution.step_count >= MAX_STEPS:
        raise _LimitReached("limit_reached:steps")
    node_type = nodes.get(str(node.get("type")), db)
    last = _last_loop(scope.scope)
    step = FlowStep(execution_id=execution.id, node_id=node["id"], node_type=str(node.get("type")),
                    scope_key=scope.scope, item_index=last[1] if last else None, state=state,
                    quota=node_type.quota if node_type else None, input={"from": [s for s, _ in data]},
                    finished_at=now if state == "skipped" else None, created_at=now)  # fmt: skip
    db.add(step)
    db.flush()
    execution.step_count += 1
    scope.steps[step.node_id] = step
    if state == "pending":
        gate = _gate_for(graph, step, scope)
        if gate is not None:
            step.state_data = {"gate": gate}
        else:
            step.state_data = {"enqueued_at": now.isoformat()}
            _send_step(db, step)
    return step


def _branch_active(graph: graphs.Graph, members: set[str], scope: _Scope, exclude: str | None = None) -> bool:
    for node_id in members:
        if node_id == exclude:
            continue
        step = scope.steps.get(node_id)
        if step is None:
            continue
        if step.state in ("running", "waiting") or (
            step.state == "pending" and not (step.state_data or {}).get("gate")
        ):
            return True
    return False


def _gate_for(graph: graphs.Graph, step: FlowStep, scope: _Scope) -> str | None:
    """The parallel node holding this branch head back, if its branches at once are all taken."""
    for parallel, branches in graph.branches.items():
        heads = [head for head, _ in branches]
        if step.node_id not in heads:
            continue
        parallel_step = scope.steps.get(parallel)
        if parallel_step is None or parallel_step.state != "completed":
            continue
        limit = int((parallel_step.output or {}).get("max_concurrency") or 4)
        active = sum(1 for head, members in branches if head != step.node_id
                     and _branch_active(graph, members, scope))  # fmt: skip
        if active >= limit:
            return parallel
    return None


def _release_gates(
    db: Session, graph: graphs.Graph, execution: FlowExecution, scope_key: str, now: datetime
) -> None:
    scope = _Scope(db, execution.id, scope_key)
    for step in scope.steps.values():
        gate = (step.state_data or {}).get("gate")
        if step.state != "pending" or not gate:
            continue
        step.state_data = {}
        if _gate_for(graph, step, scope) is None:
            step.state_data = {"enqueued_at": now.isoformat()}
            _send_step(db, step)
        else:
            step.state_data = {"gate": gate}


# --- loops ------------------------------------------------------------------------------------------------------


def _iteration_scope(loop_step: FlowStep, index: int) -> str:
    prefix = f"{loop_step.scope_key}/" if loop_step.scope_key else ""
    return f"{prefix}{loop_step.node_id}:{index}"


def _start_iteration(db: Session, execution: FlowExecution, graph: graphs.Graph, loop_step: FlowStep, index: int,
                     now: datetime) -> str:  # fmt: skip
    scope = _iteration_scope(loop_step, index)
    if len(scope) > 400:
        raise _LimitReached("limit_reached:nesting")
    heads = list(dict.fromkeys(e["target"] for e in graph.out_edges.get(loop_step.node_id, [])
                               if e.get("source_port") == "item"))  # fmt: skip
    reach = _run_reach(graph, execution)
    holder = _Scope(db, execution.id, scope)
    queue: deque[str] = deque(heads)
    while queue:
        target = queue.popleft()
        if target in holder.steps:
            continue
        node = graph.nodes[target]
        data, pending = _deliveries(db, execution, graph, target, holder, reach)
        if pending:
            continue
        if not data or node.get("disabled"):
            _create_step(db, execution, graph, node, holder, "skipped", data, now)
            is_loop = node.get("type") == "logic.foreach"
            queue.extend(e["target"] for e in graph.out_edges.get(target, [])
                         if not (is_loop and e.get("source_port") == "item"))  # fmt: skip
            continue
        _create_step(db, execution, graph, node, holder, "pending", data, now)
    return scope


def _iteration_active(db: Session, execution_id: uuid.UUID, scope: str) -> bool:
    return db.scalar(select(FlowStep.id).where(
        FlowStep.execution_id == execution_id, FlowStep.state.in_(ACTIVE_STEP),
        (FlowStep.scope_key == scope) | FlowStep.scope_key.startswith(scope + "/", autoescape=True)).limit(1)) is not None  # fmt: skip


def _begin_loop(db: Session, execution: FlowExecution, graph: graphs.Graph, loop_step: FlowStep,
                loop: dict[str, Any], now: datetime) -> None:  # fmt: skip
    items = list(loop.get("items") or [])
    concurrency = max(1, int(loop.get("concurrency") or 1))
    state = {"items": items, "concurrency": concurrency, "started": 0, "done": []}
    loop_step.state_data = {**(loop_step.state_data or {}), "loop": state}
    _advance_loop(db, execution, graph, loop_step, now)


def _advance_loop(db: Session, execution: FlowExecution, graph: graphs.Graph, loop_step: FlowStep,
                  now: datetime) -> bool:  # fmt: skip
    """Start iterations while there's room; complete the loop when every item is done. True when completed."""
    while True:
        state = dict((loop_step.state_data or {}).get("loop") or {})
        items, done = state.get("items") or [], list(state.get("done") or [])
        started, concurrency = int(state.get("started") or 0), int(state.get("concurrency") or 1)
        if len(done) >= len(items):
            _complete_loop(db, execution, graph, loop_step, now)
            return True
        if started >= len(items) or started - len(done) >= concurrency:
            return False
        state["started"] = started + 1
        loop_step.state_data = {**(loop_step.state_data or {}), "loop": state}
        scope = _start_iteration(db, execution, graph, loop_step, started, now)
        if not _iteration_active(db, execution.id, scope):
            state = dict(loop_step.state_data["loop"])
            state["done"] = sorted({*state.get("done", []), started})
            loop_step.state_data = {**loop_step.state_data, "loop": state}


def _complete_loop(db: Session, execution: FlowExecution, graph: graphs.Graph, loop_step: FlowStep,
                   now: datetime) -> None:  # fmt: skip
    state = (loop_step.state_data or {}).get("loop") or {}
    count = len(state.get("items") or [])
    sinks = graph.sinks(loop_step.node_id)
    scopes = [_iteration_scope(loop_step, i) for i in range(count)]
    outputs: dict[str, dict[str, Any]] = {}
    if sinks and scopes:
        for step in db.scalars(select(FlowStep).where(FlowStep.execution_id == execution.id,
                                                      FlowStep.scope_key.in_(scopes), FlowStep.node_id.in_(sinks),
                                                      FlowStep.state == "completed")):  # fmt: skip
            outputs.setdefault(step.scope_key, {})[step.node_id] = step.output
    results = []
    for scope in scopes:
        found = outputs.get(scope, {})
        results.append(None if not found else next(iter(found.values())) if len(found) == 1 else found)
    loop_step.state = "completed"
    loop_step.port = "done"
    loop_step.output = _cap({"results": results, "count": count})
    loop_step.finished_at = now
    loop_step.wake_at = None
    db.flush()
    _propagate(db, execution, graph, [(loop_step.node_id, loop_step.scope_key)], now)


def _after_step(
    db: Session, execution: FlowExecution, graph: graphs.Graph, scope: str, now: datetime
) -> None:
    """After a step settles in ``scope``: release parallel gates, and finish iterations (and loops) it completed."""
    _release_gates(db, graph, execution, scope, now)
    while True:
        last = _last_loop(scope)
        if last is None or _iteration_active(db, execution.id, scope):
            return
        loop_id, index = last
        parent = _parent_scope(scope)
        loop_step = db.scalar(select(FlowStep).where(FlowStep.execution_id == execution.id,
                                                     FlowStep.node_id == loop_id, FlowStep.scope_key == parent))  # fmt: skip
        if loop_step is None or loop_step.state != "waiting":
            return
        state = dict((loop_step.state_data or {}).get("loop") or {})
        if index in (state.get("done") or []):
            return
        state["done"] = sorted({*state.get("done", []), index})
        loop_step.state_data = {**loop_step.state_data, "loop": state}
        if not _advance_loop(db, execution, graph, loop_step, now):
            return
        _release_gates(db, graph, execution, parent, now)
        scope = parent


# --- running a step ---------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class _Claim:
    execution_id: uuid.UUID
    resume: bool


def run_step(step_id: uuid.UUID) -> str:
    """Claim and run one step (the ``flow.step`` task). Returns what happened."""
    claim = _claim(step_id)
    if claim is None:
        return "skipped"
    return _execute(step_id, claim)


def _lock(db: Session, execution_id: uuid.UUID) -> FlowExecution | None:
    return db.get(FlowExecution, execution_id, with_for_update=True, populate_existing=True)


def _claim(step_id: uuid.UUID) -> _Claim | None:
    with session_scope() as db:
        execution_id = db.scalar(select(FlowStep.execution_id).where(FlowStep.id == step_id,
                                                                     FlowStep.state == "pending"))  # fmt: skip
        if execution_id is None:
            return None
        execution = _lock(db, execution_id)
        step = db.get(FlowStep, step_id, with_for_update=True, populate_existing=True)
        if (
            execution is None
            or step is None
            or step.state != "pending"
            or (step.state_data or {}).get("gate")
        ):
            return None
        now = utcnow()
        if execution.state in TERMINAL:
            step.state, step.finished_at = "cancelled", now
            return None
        workflow = db.get(FlowWorkflow, execution.workflow_id)
        settings = flow_settings(db)
        if workflow is None:
            return None
        if settings.suspended or workflow.suspended:
            finish(db, execution, "cancelled", "suspended", now)
            return None
        lim = limits(workflow, settings)
        if elapsed_ms(execution, now) > lim.timeout_minutes * 60_000:
            finish(db, execution, "timed_out", "limit_reached:minutes", now)
            return None
        node_type = nodes.get(step.node_type, db)
        resume = bool((step.state_data or {}).get("resume"))
        if node_type is not None and not resume and step.attempt == 0:
            if node_type.category == "action":
                if execution.action_count >= lim.max_actions:
                    finish(db, execution, "failed", "limit_reached:actions", now)
                    return None
                execution.action_count += 1
            if node_type.quota and not execution.test and _quota_used(db, workflow, node_type.quota, now) >= \
                    _quota_limit(lim, node_type.quota):  # fmt: skip
                _fail_step(db, step, StepError(f"limit_reached:{QUOTAS[node_type.quota][0]}",
                                               f"The workflow reached its daily limit of {QUOTAS[node_type.quota][1]}.",
                                               retry=False), now)  # fmt: skip
                return None
        if not resume:
            step.attempt += 1
        step.state = "running"
        step.started_at = step.started_at or now
        step.lease_until = now + timedelta(seconds=node_type.lease_s if node_type else 600)
        if execution.state != "running":
            execution.state = "running"
            execution.running_since = execution.running_since or now
        execution.heartbeat_at = now
        return _Claim(execution.id, resume)


# what a workflow may do so many times a day: a node's ``quota`` → the option that limits it, and what to call it
QUOTAS: dict[str, tuple[str, str]] = {
    "acquisition": ("daily_acquisitions", "acquisition actions"),
    "insights": ("daily_insights", "reports, files, playlists and cards from Insights"),
}


def _quota_limit(lim: Limits, quota: str) -> int:
    return int(getattr(lim, QUOTAS[quota][0]))


def quota_reached(
    db: Session, workflow: FlowWorkflow, settings: FlowSettings, quota: str, now: datetime
) -> bool:
    """Whether the workflow used up its daily ``quota`` today. For a node that counts only some of its runs (it
    declares no ``quota`` and sets ``step.quota`` on the runs that count)."""
    return _quota_used(db, workflow, quota, now) >= _quota_limit(limits(workflow, settings), quota)


def _quota_used(db: Session, workflow: FlowWorkflow, quota: str, now: datetime) -> int:
    return db.scalar(select(func.count()).select_from(FlowStep).join(FlowExecution, FlowExecution.id == FlowStep.execution_id)
                     .where(FlowStep.quota == quota, FlowStep.state == "completed", FlowStep.simulated.is_(False),
                            FlowStep.finished_at >= now - timedelta(days=1), FlowExecution.workflow_id == workflow.id,
                            FlowExecution.test.is_(False))) or 0  # fmt: skip


def _owner_check(workflow: FlowWorkflow, owner: User | None, node_type: NodeType) -> None:
    if workflow.scope not in node_type.scopes:
        raise StepError("scope_not_allowed", f"“{node_type.label}” can't run in a {workflow.scope} workflow.",
                        retry=False)  # fmt: skip
    if workflow.scope == "system":
        return
    if owner is None or not owner.is_active or not owner.has_permission("flow.use"):
        raise StepError(
            "permission_missing", "The workflow's owner can no longer use automations.", retry=False
        )
    if node_type.permission and not owner.has_permission(node_type.permission):
        raise StepError("permission_missing", f"The workflow's owner doesn't have the permission "
                        f"{node_type.permission}.", retry=False)  # fmt: skip


class NodeOutputs(LazyMapping):
    """``nodes.<id>``: outputs of finished steps in this scope or an enclosing one."""

    def __init__(self, db: Session, execution_id: uuid.UUID, scope: str, entities: Entities) -> None:
        self.db = db
        self.entities = entities
        self.execution_id = execution_id
        self.chain = _scope_chain(scope)
        self._cache: dict[str, Any] = {}

    def _load(self, node_id: str | None = None) -> list[FlowStep]:
        query = select(FlowStep).where(FlowStep.execution_id == self.execution_id, FlowStep.scope_key.in_(self.chain),
                                       FlowStep.state.in_(("completed", "failed")))  # fmt: skip
        if node_id is not None:
            query = query.where(FlowStep.node_id == node_id)
        return list(self.db.scalars(query))

    def _pick(self, steps: list[FlowStep]) -> Any:
        ranked = sorted(steps, key=lambda s: self.chain.index(s.scope_key))
        for step in ranked:
            if step.state == "completed" or step.handled:
                return (
                    StepOutput(step.output, self.entities) if isinstance(step.output, dict) else step.output
                )
        return None

    def get(self, key: str) -> Any:
        if key not in self._cache:
            self._cache[key] = self._pick(self._load(key))
        return self._cache[key]

    def keys(self) -> list[str]:
        return sorted({s.node_id for s in self._load()})


def _owner_dict(owner: User | None) -> dict[str, Any] | None:
    if owner is None:
        return None
    return {"id": str(owner.id), "name": owner.display_name, "username": owner.username}


def others_decide(db: Session, workflow: FlowWorkflow, execution: FlowExecution | None = None) -> bool:
    """Whether somebody besides its owner decides what a workflow of a person reads: it's shared, somebody else published the
    version that runs (``flow.manage`` may change everybody's), or somebody else tests it. Then it gets nothing of the
    owner's that is ``private``."""
    if workflow.owner_id is None:
        return False
    if workflow.scope == "shared" or (
        execution and execution.test and execution.started_by_id != workflow.owner_id
    ):
        return True
    version = FlowWorkflowVersion.number == workflow.current_version
    if execution is not None:
        if execution.version_id is None:  # a draft the owner tests
            return False
        version = FlowWorkflowVersion.id == execution.version_id
    by = db.scalar(select(FlowWorkflowVersion.created_by_id)
                   .where(FlowWorkflowVersion.workflow_id == workflow.id, version))  # fmt: skip
    return by != workflow.owner_id


def build_eval_context(db: Session, workflow: FlowWorkflow, execution: FlowExecution, owner: User | None,
                       graph_raw: dict[str, Any], scope: str, now: datetime) -> EvalContext:  # fmt: skip
    entities = Entities(db, owner, shared=others_decide(db, workflow, execution))
    variables = {
        v.get("name"): v.get("value") for v in graph_raw.get("variables") or [] if isinstance(v, dict)
    }
    variables.update((execution.context or {}).get("vars") or {})
    roots: dict[str, Any] = {
        "trigger": TriggerMapping(execution.trigger_data or {}, entities),
        "vars": variables,
        "nodes": NodeOutputs(db, execution.id, scope, entities),
        "execution": {"id": str(execution.id), "started_at": (execution.started_at or now).isoformat(),
                      "workflow": {"id": str(workflow.id), "name": workflow.name}, "test": execution.test,
                      "correlation_id": str(execution.correlation_id)},
        "user": _owner_dict(owner),
        "now": now.isoformat(),
    }  # fmt: skip
    in_loop, item, index = _item_of(db, execution.id, scope)
    if in_loop:
        roots["item"], roots["index"] = item, index
    tz = owner.preferences.timezone if owner is not None and owner.preferences is not None else None
    ctx = EvalContext(db, owner, now, RootScope(roots), entities, timezone=tz or "UTC")
    roots["system"] = SystemMapping(ctx)
    return ctx


def trigger_context(db: Session, workflow: FlowWorkflow, owner: User | None, data: dict[str, Any],
                    now: datetime) -> EvalContext:  # fmt: skip
    """The scope a trigger's filter sees before any execution exists: ``trigger``, ``user``, ``now``, ``system``."""
    entities = Entities(db, owner, shared=others_decide(db, workflow))
    roots: dict[str, Any] = {"trigger": TriggerMapping(data, entities), "vars": {}, "nodes": {},
                             "execution": {"workflow": {"id": str(workflow.id), "name": workflow.name}},
                             "user": _owner_dict(owner), "now": now.isoformat()}  # fmt: skip
    tz = owner.preferences.timezone if owner is not None and owner.preferences is not None else None
    ctx = EvalContext(db, owner, now, RootScope(roots), entities, timezone=tz or "UTC")
    roots["system"] = SystemMapping(ctx)
    return ctx


def _coerce(field: nodes.Field, value: Any) -> Any:
    if value is None or value == "":
        return value
    kind = field.type
    if kind == "number":
        number = expr.to_number(value)
        if number is None:
            raise StepError("config_invalid", f"“{field.label}” must be a number.", retry=False)
        if (field.min is not None and number < field.min) or (field.max is not None and number > field.max):
            raise StepError("config_invalid", f"“{field.label}” is out of range.", retry=False)
        return number
    if kind == "duration":
        seconds = conditions.parse_duration(value)
        if seconds is None:
            raise StepError("config_invalid", f"“{field.label}” must be a duration.", retry=False)
        return seconds
    if kind == "boolean":
        return value if isinstance(value, bool) else expr.to_bool(value)
    if kind == "select" and field.options and value not in {o.value for o in field.options}:
        raise StepError(
            "config_invalid", f"“{field.label}” has a value that isn't one of its choices.", retry=False
        )
    return value


def resolve_config(node_type: NodeType, raw: dict[str, Any], ctx: RunContext) -> dict[str, Any]:
    """The node's configuration for this run: defaults filled in, expressions rendered, secrets decrypted,
    values checked against the declared fields. Condition fields stay trees (the node evaluates them)."""
    out: dict[str, Any] = {}
    for field in node_type.fields:
        value = raw.get(field.key)
        if value is None or value == "":
            value = field.default
        if field.secret:
            value = graphs.decrypt(value)
        elif field.type != "condition" and field.expressions:
            value = ctx.render(value)
        value = _coerce(field, value)
        if field.required and field.shown(raw) and (value is None or value == ""):
            raise StepError("config_invalid", f"“{field.label}” is required.", retry=False)
        out[field.key] = value
    if isinstance(raw.get("retry"), dict):
        out["retry"] = raw["retry"]
    return out


def _inputs(db: Session, execution: FlowExecution, graph: graphs.Graph, step: FlowStep) -> dict[str, Any]:
    data, _ = _deliveries(db, execution, graph, step.node_id, _Scope(db, execution.id, step.scope_key),
                          _run_reach(graph, execution))  # fmt: skip
    return dict(data)


def _execute(step_id: uuid.UUID, claim: _Claim) -> str:
    db = get_sessionmaker()()
    try:
        execution = db.get(FlowExecution, claim.execution_id)
        step = db.get(FlowStep, step_id)
        assert execution is not None
        assert step is not None
        workflow = db.get(FlowWorkflow, execution.workflow_id)
        assert workflow is not None
        raw = graph_of(db, execution)
        graph = graphs.Graph.of(raw)
        node = graph.nodes.get(step.node_id)
        node_type = nodes.get(step.node_type, db)
        if node is None or node_type is None:
            raise StepError("unknown_node", f"The node type {step.node_type} isn't available.", retry=False)
        owner = db.get(User, workflow.owner_id) if workflow.owner_id else None
        _owner_check(workflow, owner, node_type)
        if owner is not None:
            restrictions.apply(db, owner)
        now = utcnow()
        settings = flow_settings(db)
        ctx = RunContext(db=db, workflow=workflow, execution=execution, step=step, node=node, node_type=node_type,
                         owner=owner, settings=settings, now=now, graph=raw,
                         eval_ctx=build_eval_context(db, workflow, execution, owner, raw, step.scope_key, now),
                         inputs=_inputs(db, execution, graph, step))  # fmt: skip
        origin = Origin(execution.id, workflow.id, execution.correlation_id, execution.depth,
                        tuple(execution.ancestry or ()), execution.test)  # fmt: skip
        token = current_origin.set(origin)
        started = time.monotonic()
        try:
            config = resolve_config(node_type, node.get("config") or {}, ctx)
            resume = (step.state_data or {}).get("resume")
            if resume:
                result = node_type.resume(
                    ctx, config, {**((step.state_data or {}).get("wait") or {}), **resume}
                )
            elif execution.dry_run and node_type.dry_run == "simulated":
                result = node_type.simulate(ctx, config)
                result.simulated = True
            elif execution.dry_run and node_type.dry_run == "skipped":
                result = NodeResult(output={"simulated": True, "skipped": True}, simulated=True)
            else:
                result = node_type.run(ctx, config)
        finally:
            current_origin.reset(token)
        _complete(db, execution.id, step.id, result, ctx, graph, graphs.secret_values(raw), started)
        db.commit()
        return "completed"
    except StepError as err:
        db.rollback()
        _fail_in_new_transaction(step_id, err)
        return "failed"
    except Exception as exc:
        db.rollback()
        logger.warning("a flow step failed unexpectedly", extra={"step_id": str(step_id)}, exc_info=True)
        _fail_in_new_transaction(step_id, StepError("error", f"{type(exc).__name__}: {exc}"[:500]))
        return "failed"
    finally:
        db.close()


def _complete(db: Session, execution_id: uuid.UUID, step_id: uuid.UUID, result: NodeResult, ctx: RunContext,
              graph: graphs.Graph, secrets: list[str], started: float) -> None:  # fmt: skip
    now = utcnow()
    execution = _lock(db, execution_id)
    step = db.get(FlowStep, step_id, populate_existing=True)
    assert execution is not None
    assert step is not None
    if ctx.var_updates:
        variables = dict((execution.context or {}).get("vars") or {})
        variables.update(redact(ctx.var_updates, secrets))
        execution.context = {**(execution.context or {}), "vars": _cap(variables)}
    step.simulated = bool(result.simulated)
    step.lease_until = None
    step.error = None
    kept = {k: v for k, v in (step.state_data or {}).items() if k not in ("resume", "retry", "enqueued_at")}
    if execution.state in TERMINAL:
        step.state = "completed" if result.wait is None else "cancelled"
        step.output = _store(result.output, secrets)
        step.finished_at = now
        return
    if result.wait is not None:
        data = dict(result.wait.data)
        loop = data.pop("loop", None)
        step.state = "waiting"
        step.wake_at = result.wait.until
        step.state_data = {**kept, "wait": _store(data, secrets), "approval": result.wait.approval}
        db.flush()
        try:
            if loop is not None:
                step.wake_at = None
                _begin_loop(db, execution, graph, step, loop, now)
                _after_step(db, execution, graph, step.scope_key, now)
            _rollup(db, execution, now)
        except _LimitReached as exc:
            finish(db, execution, "failed", exc.code, now)
        return
    step.state = "completed"
    step.port = result.port
    step.output = _store(result.output, secrets)
    step.finished_at = now
    step.wake_at = None
    step.state_data = {k: v for k, v in kept.items() if k not in ("wait",)}
    db.flush()
    if result.stop is not None:
        execution.context = {**(execution.context or {}), "stop": result.stop}
        finish(db, execution, "failed" if result.stop.get("state") == "failed" else "completed",
               "stopped" + (f": {result.stop['message']}" if result.stop.get("message") else ""), now)  # fmt: skip
        return
    try:
        _propagate(db, execution, graph, [(step.node_id, step.scope_key)], now)
        _after_step(db, execution, graph, step.scope_key, now)
        if elapsed_ms(execution, now) > limits(ctx.workflow, ctx.settings).timeout_minutes * 60_000:
            finish(db, execution, "timed_out", "limit_reached:minutes", now)
            return
        _rollup(db, execution, now)
    except _LimitReached as exc:
        finish(db, execution, "failed", exc.code, now)


def _fail_in_new_transaction(step_id: uuid.UUID, err: StepError) -> None:
    try:
        with session_scope() as db:
            step = db.get(FlowStep, step_id)
            if step is not None:
                _fail_step(db, step, err, utcnow())
    except Exception:
        logger.exception("could not record a flow step's failure", extra={"step_id": str(step_id)})


def _retry_policy(node: dict[str, Any] | None, node_type: NodeType | None, lim: Limits) -> tuple[int, float]:
    retry = (node or {}).get("config", {}).get("retry") if node else None
    if isinstance(retry, dict):
        return int(retry.get("attempts", 0) or 0), float(retry.get("backoff_s", 30) or 30)
    if node_type is not None and node_type.category == "action":
        return lim.retry_attempts, lim.retry_backoff_s
    return 0, 30.0


def _fail_step(db: Session, step: FlowStep, err: StepError, now: datetime) -> None:
    """Record a node failure: retry later, follow the ``error`` port, or fail the run."""
    execution = _lock(db, step.execution_id)
    db.refresh(step)
    if execution is None or step.state not in ("running", "pending"):
        return
    secrets: list[str] = []
    raw = graph_of(db, execution)
    secrets = graphs.secret_values(raw)
    step.error = {"code": err.code[:80], "message": redact(err.message, secrets)[:1000]}
    step.lease_until = None
    if execution.state in TERMINAL:
        step.state, step.finished_at = "failed", now
        return
    workflow = db.get(FlowWorkflow, execution.workflow_id)
    assert workflow is not None
    settings = flow_settings(db)
    lim = limits(workflow, settings)
    graph = graphs.Graph.of(raw)
    node = graph.nodes.get(step.node_id)
    node_type = nodes.get(step.node_type, db)
    attempts, backoff = _retry_policy(node, node_type, lim)
    if err.retry and 0 < step.attempt <= attempts:
        delay = min(backoff * (2 ** (step.attempt - 1)), MAX_BACKOFF_S)
        step.state = "waiting"
        step.wake_at = now + timedelta(seconds=delay)
        step.state_data = {
            **{k: v for k, v in (step.state_data or {}).items() if k != "resume"},
            "retry": True,
        }
        _rollup(db, execution, now)
        return
    step.state = "failed"
    step.finished_at = now
    step.wake_at = None
    config = (node or {}).get("config") or {}
    ports = {p.id for p in node_type.output_ports(config)} if node_type else set()
    handled = "error" in ports and any(
        e.get("source_port") == "error" for e in graph.out_edges.get(step.node_id, [])
    )
    try:
        if handled:
            step.handled = True
            step.port = "error"
            step.output = {"error": step.error}
        elif lim.on_failure != "continue":
            finish(db, execution, "failed", err.code[:120], now)
            return
        db.flush()
        _propagate(db, execution, graph, [(step.node_id, step.scope_key)], now)
        _after_step(db, execution, graph, step.scope_key, now)
        _rollup(db, execution, now)
    except _LimitReached as exc:
        finish(db, execution, "failed", exc.code, now)


# --- children (sub-workflows) -----------------------------------------------------------------------------------


def may_call(db: Session, caller: FlowWorkflow, owner: User | None, target: FlowWorkflow) -> bool:
    """Whether ``caller`` (acting as ``owner``) may run ``target`` as a child."""
    if caller.scope == "system":
        return target.scope == "system"
    if owner is None:
        return False
    if target.owner_id == owner.id:
        return True
    if target.scope == "system":
        return owner.has_permission("flow.manage")
    role_codes = owner.role_codes
    share = db.scalar(select(FlowWorkflowShare).where(
        FlowWorkflowShare.workflow_id == target.id, FlowWorkflowShare.access.in_(("run", "edit")),
        (FlowWorkflowShare.user_id == owner.id) | FlowWorkflowShare.role_code.in_(role_codes)).limit(1))  # fmt: skip
    if share is None:
        return False
    version = current_version(db, target)
    return version is not None and not missing_permissions(owner, version.graph)


def missing_permissions(user: User, graph: dict[str, Any]) -> list[str]:
    """Permissions the graph's nodes need that ``user`` lacks."""
    needed: set[str] = set()
    for node in graphs.normalize(graph)["nodes"]:
        node_type = nodes.get(str(node.get("type")))
        if node_type is not None and node_type.permission:
            needed.add(node_type.permission)
    return sorted(p for p in needed if not user.has_permission(p))


def entry_trigger(graph: dict[str, Any]) -> dict[str, Any] | None:
    """The trigger a child (or a manual run) starts from: the manual trigger, else the first trigger."""
    triggers = graphs.Graph.of(graph).triggers()
    manual = [t for t in triggers if t.get("type") == "trigger.manual"]
    candidates = manual or triggers
    return candidates[0] if candidates else None


def start_child(
    ctx: RunContext, workflow_id: uuid.UUID, inputs: dict[str, Any], *, wait: bool
) -> FlowExecution:
    db, parent = ctx.db, ctx.execution
    target = db.get(FlowWorkflow, workflow_id)
    if target is None:
        raise StepError("not_found", "That workflow doesn't exist any more.", retry=False)
    if not may_call(db, ctx.workflow, ctx.owner, target):
        raise StepError("permission_missing", "This workflow may not run that one.", retry=False)
    if target.suspended:
        raise StepError("suspended", f"“{target.name}” is suspended.", retry=False)
    ancestry = (*(parent.ancestry or ()), ctx.workflow.id)
    if target.id in ancestry:
        raise StepError(
            "loop_prevented", f"“{target.name}” is already running further up this chain.", retry=False
        )
    depth = parent.depth + 1
    if depth > ctx.settings.max_depth:
        raise StepError("depth_exceeded", f"Workflows can call each other at most {ctx.settings.max_depth} deep.",
                        retry=False)  # fmt: skip
    version = current_version(db, target)
    if version is None:
        raise StepError("not_published", f"“{target.name}” has no published version.", retry=False)
    trigger = entry_trigger(version.graph)
    if trigger is None:
        raise StepError("config_invalid", f"“{target.name}” has no trigger to start it with.", retry=False)
    data = {"input": expr.to_json(inputs), "parent": {"execution_id": str(parent.id), "workflow": {
        "id": str(ctx.workflow.id), "name": ctx.workflow.name}}}  # fmt: skip
    lineage = Lineage(parent.correlation_id, depth, tuple(ancestry), parent.id, ctx.step.id if wait else None)
    child = create_execution(db, target, trigger_node_id=trigger["id"], trigger_kind="subflow",
                             trigger_label=f"Run by “{ctx.workflow.name}”", trigger_data=data, settings=ctx.settings,
                             now=ctx.now, lineage=lineage, test=parent.test, dry_run=parent.dry_run,
                             approvals=(parent.context or {}).get("approvals"))  # fmt: skip
    assert child is not None
    if child.state == "skipped":
        raise StepError(
            child.reason or "skipped", f"“{target.name}” didn't start ({child.reason}).", retry=False
        )
    start(db, child, ctx.now)
    return child


# --- waking, recovery and decisions -----------------------------------------------------------------------------


def wake_due(now: datetime | None = None, *, limit: int = 500) -> int:
    """Wake parked steps whose time has come (waits, Wait Until checks, approval expiry, retries)."""
    now = now or utcnow()
    with session_scope() as db:
        settings = flow_settings(db)
        if not settings.enabled or settings.suspended:
            return 0
        rows = db.execute(select(FlowStep.id, FlowStep.execution_id).where(
            FlowStep.state == "waiting", FlowStep.wake_at.isnot(None), FlowStep.wake_at <= now)
            .order_by(FlowStep.wake_at).limit(limit)).all()  # fmt: skip
    by_execution: dict[uuid.UUID, list[uuid.UUID]] = {}
    for step_id, execution_id in rows:
        by_execution.setdefault(execution_id, []).append(step_id)
    woken = 0
    for execution_id, step_ids in by_execution.items():
        with session_scope() as db:
            execution = _lock(db, execution_id)
            if execution is None or execution.state in TERMINAL:
                continue
            workflow = db.get(FlowWorkflow, execution.workflow_id)
            if workflow is None or workflow.suspended:
                continue
            for step_id in step_ids:
                step = db.get(FlowStep, step_id, with_for_update=True, populate_existing=True)
                if step is None or step.state != "waiting" or step.wake_at is None or step.wake_at > now:
                    continue
                data = dict(step.state_data or {})
                if data.pop("retry", None):
                    step.state_data = data
                else:
                    step.state_data = {**data, "resume": {"woken_by": "time"}}
                step.state = "pending"
                step.wake_at = None
                _send_step(db, step)
                woken += 1
            _rollup(db, execution, now)
    return woken


def recover(now: datetime | None = None, *, limit: int = 200) -> dict[str, int]:
    """Take up steps left ``running`` past their lease, re-send pending steps whose task was lost."""
    now = now or utcnow()
    counts = {"rerun": 0, "interrupted": 0, "resent": 0}
    with session_scope() as db:
        stale = db.execute(select(FlowStep.id, FlowStep.execution_id).where(
            FlowStep.state == "running", FlowStep.lease_until < now).limit(limit)).all()  # fmt: skip
    for step_id, execution_id in stale:
        with session_scope() as db:
            execution = _lock(db, execution_id)
            step = db.get(FlowStep, step_id, with_for_update=True, populate_existing=True)
            if execution is None or step is None or step.state != "running" or not step.lease_until \
                    or step.lease_until >= now:  # fmt: skip
                continue
            if execution.state in TERMINAL:
                step.state, step.finished_at, step.lease_until = "cancelled", now, None
                continue
            node_type = nodes.get(step.node_type, db)
            if node_type is not None and node_type.idempotent:
                step.state = "pending"
                step.lease_until = None
                step.state_data = {**(step.state_data or {}), "enqueued_at": now.isoformat()}
                _send_step(db, step)
                counts["rerun"] += 1
            else:
                _fail_step(db, step, StepError("interrupted", "Sonara stopped while this was running."), now)
                counts["interrupted"] += 1
    with session_scope() as db:
        lost = list(db.scalars(select(FlowStep).where(FlowStep.state == "pending", FlowStep.created_at < now - LOST_AFTER)
                               .limit(limit).with_for_update(skip_locked=True)))  # fmt: skip
        for step in lost:
            data = dict(step.state_data or {})
            if data.get("gate"):
                continue
            sent = expr.parse_date(data.get("enqueued_at"))
            if sent is not None and now - sent < REQUEUE_EVERY:
                continue
            step.state_data = {**data, "enqueued_at": now.isoformat()}
            _send_step(db, step)
            counts["resent"] += 1
    return counts


def decide(db: Session, approval: FlowApproval, user: User, decision: str, note: str | None) -> FlowApproval:
    """Record an approval decision and resume its step (the caller checked ``can_decide``)."""
    from sonara.core.errors import Conflict

    execution = _lock(db, approval.execution_id)
    db.refresh(approval)
    if approval.state != "pending" or execution is None or execution.state in TERMINAL:
        raise Conflict("This approval was already decided, expired or cancelled.")
    now = utcnow()
    approval.state = "approved" if decision == "approve" else "rejected"
    approval.decided_by_id = user.id
    approval.decided_at = now
    approval.note = (note or "").strip()[:2000] or None
    step = db.get(FlowStep, approval.step_id, with_for_update=True, populate_existing=True)
    if step is not None and step.state == "waiting":
        step.state = "pending"
        step.wake_at = None
        step.state_data = {
            **(step.state_data or {}),
            "resume": {"woken_by": "decision", "decision": approval.state},
        }
        _send_step(db, step)
        _rollup(db, execution, now)
    return approval


def can_decide(user: User, approval: FlowApproval) -> bool:
    if approval.state != "pending":
        return False
    if user.has_permission("flow.manage"):
        return True
    if approval.permission and user.has_permission(approval.permission):
        return True
    return user.id in (approval.user_ids or [])


__all__ = ["Lineage", "as_uuid", "cancel", "create_execution", "decide", "dispatch_pending", "finish", "run_step",
           "start", "start_child", "suspend", "wake_due"]  # fmt: skip
