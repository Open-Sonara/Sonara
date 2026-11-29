"""Sonara Flow (Phase 29): workflows, their immutable versions, the trigger index, the event intake, executions,
steps and approvals. See ``sonara.services.flow`` for how they're used."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, UUID
from sqlalchemy.orm import Mapped, mapped_column

from sonara.db.base import Base, CreatedAt, Timestamps, UUIDPrimaryKey

EXECUTION_STATES = ("pending", "running", "waiting", "awaiting_approval", "completed", "partial", "failed",
                    "cancelled", "timed_out", "skipped")  # fmt: skip
STEP_STATES = ("pending", "running", "waiting", "completed", "failed", "skipped", "cancelled")


def _in(column: str, values: tuple[str, ...]) -> str:
    return f"{column} IN ({', '.join(repr(v) for v in values)})"


class FlowWorkflow(UUIDPrimaryKey, Timestamps, Base):
    """A workflow: an autosaved draft graph, the number of its current published version and its switches."""

    __tablename__ = "flow_workflows"

    # personal and shared workflows act as their owner; system workflows have none and act as the system
    owner_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    scope: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str | None] = mapped_column(Text)
    draft: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    draft_revision: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    draft_updated_at: Mapped[datetime | None]
    draft_updated_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    current_version: Mapped[int | None] = mapped_column(Integer)
    enabled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    suspended: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    suspended_reason: Mapped[str | None] = mapped_column(Text)
    suspended_at: Mapped[datetime | None]
    options: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    origin: Mapped[str] = mapped_column(String(16), nullable=False, server_default="user")
    # protection counters: consecutive failed executions, skips counted instead of stored, and the streak of
    # consecutive hours in which the hourly limit was hit (both suspend the workflow)
    consecutive_failures: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    skipped_total: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    limit_hit_hour: Mapped[datetime | None]
    limit_hit_streak: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    __table_args__ = (
        CheckConstraint(_in("scope", ("personal", "shared", "system")), name="scope"),
        CheckConstraint("(scope = 'system') = (owner_id IS NULL)", name="owner_scope"),
        CheckConstraint(_in("origin", ("user", "template", "import", "registry")), name="origin"),
        Index("ix_flow_workflows_owner", "owner_id"),
        Index("ix_flow_workflows_scope", "scope", "name"),
    )


class FlowWorkflowShare(UUIDPrimaryKey, CreatedAt, Base):
    """A workflow shared with a person or a role, to view, run or edit. Never changes who a run acts as."""

    __tablename__ = "flow_workflow_shares"

    workflow_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("flow_workflows.id", ondelete="CASCADE"), nullable=False
    )
    user_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    role_code: Mapped[str | None] = mapped_column(
        ForeignKey("roles.code", ondelete="CASCADE", onupdate="CASCADE")
    )
    access: Mapped[str] = mapped_column(String(8), nullable=False)

    __table_args__ = (
        CheckConstraint(_in("access", ("view", "run", "edit")), name="access"),
        CheckConstraint("(user_id IS NULL) <> (role_code IS NULL)", name="one_target"),
        Index("uq_flow_workflow_shares_user", "workflow_id", "user_id", unique=True,
              postgresql_where=text("user_id IS NOT NULL")),
        Index("uq_flow_workflow_shares_role", "workflow_id", "role_code", unique=True,
              postgresql_where=text("role_code IS NOT NULL")),
        Index("ix_flow_workflow_shares_user", "user_id"),
    )  # fmt: skip


class FlowWorkflowVersion(UUIDPrimaryKey, CreatedAt, Base):
    """An immutable published graph. Executions reference the version they started on."""

    __tablename__ = "flow_workflow_versions"

    workflow_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("flow_workflows.id", ondelete="CASCADE"), nullable=False
    )
    number: Mapped[int] = mapped_column(Integer, nullable=False)
    graph: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False)
    checksum: Mapped[str] = mapped_column(String(64), nullable=False)
    created_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))

    __table_args__ = (Index("uq_flow_workflow_versions_number", "workflow_id", "number", unique=True),)


class FlowTrigger(UUIDPrimaryKey, CreatedAt, Base):
    """The trigger index: one row per trigger node of a workflow's current version, rebuilt on publish.

    Event triggers are found by ``event_type``, schedules by ``next_run_at``, webhooks by the SHA-256 of their
    token (the token itself is shown once). Rows of disabled workflows stay; matching checks the workflow."""

    __tablename__ = "flow_triggers"

    workflow_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("flow_workflows.id", ondelete="CASCADE"), nullable=False
    )
    node_id: Mapped[str] = mapped_column(String(64), nullable=False)
    kind: Mapped[str] = mapped_column(String(16), nullable=False)
    event_type: Mapped[str | None] = mapped_column(String(120))
    config: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    next_run_at: Mapped[datetime | None]
    last_run_at: Mapped[datetime | None]
    webhook_token_hash: Mapped[bytes | None] = mapped_column(LargeBinary(32))
    webhook_token_created_at: Mapped[datetime | None]
    webhook_secret_encrypted: Mapped[str | None] = mapped_column(Text)
    entity_type: Mapped[str | None] = mapped_column(String(16))

    __table_args__ = (
        CheckConstraint(_in("kind", ("event", "schedule", "manual", "webhook", "module")), name="kind"),
        Index("uq_flow_triggers_node", "workflow_id", "node_id", unique=True),
        Index("ix_flow_triggers_event", "event_type", postgresql_where=text("kind IN ('event', 'module')")),
        Index("ix_flow_triggers_due", "next_run_at", postgresql_where=text("next_run_at IS NOT NULL")),
        Index("uq_flow_triggers_webhook", "webhook_token_hash", unique=True,
              postgresql_where=text("webhook_token_hash IS NOT NULL")),
    )  # fmt: skip


class FlowEvent(UUIDPrimaryKey, CreatedAt, Base):
    """The event intake: an event an enabled workflow listens to, written in the transaction that emitted it and
    matched to workflows on the ``flow`` queue after commit. ``origin_*`` is set when a workflow caused it."""

    __tablename__ = "flow_events"

    event_id: Mapped[str] = mapped_column(String(64), nullable=False)
    event_type: Mapped[str] = mapped_column(String(120), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    user_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    origin_execution_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    origin_workflow_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    correlation_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    depth: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    ancestry: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, server_default=text("'{}'::uuid[]")
    )
    processed_at: Mapped[datetime | None]

    __table_args__ = (
        Index("uq_flow_events_event_id", "event_id", unique=True),
        Index("ix_flow_events_unprocessed", "created_at", postgresql_where=text("processed_at IS NULL")),
    )


class FlowExecution(UUIDPrimaryKey, CreatedAt, Base):
    """One run of a workflow version (or, for test runs, of a draft graph in ``graph``)."""

    __tablename__ = "flow_executions"

    workflow_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("flow_workflows.id", ondelete="CASCADE"), nullable=False
    )
    version_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("flow_workflow_versions.id", ondelete="CASCADE")
    )
    version_number: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # the graph of a test run of a draft (not a published version)
    graph: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    state: Mapped[str] = mapped_column(String(20), nullable=False, server_default="pending")
    reason: Mapped[str | None] = mapped_column(Text)
    test: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    dry_run: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    trigger_kind: Mapped[str] = mapped_column(String(16), nullable=False)
    trigger_node_id: Mapped[str | None] = mapped_column(String(64))
    trigger_label: Mapped[str] = mapped_column(String(200), nullable=False, server_default="")
    trigger_data: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    event_id: Mapped[str | None] = mapped_column(String(64))
    correlation_id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), nullable=False)
    parent_execution_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("flow_executions.id", ondelete="SET NULL")
    )
    parent_step_id: Mapped[uuid.UUID | None] = mapped_column(UUID(as_uuid=True))
    depth: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    ancestry: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, server_default=text("'{}'::uuid[]")
    )
    # {"vars": {...}, "approvals": "approved"|"rejected" (test runs), "stop": {...}}; node outputs live on steps
    context: Mapped[dict[str, Any]] = mapped_column(JSONB, nullable=False, server_default=text("'{}'::jsonb"))
    started_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]
    action_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    step_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    # running time (waits and approvals excluded): accumulated, plus the current stretch since running_since
    running_ms: Mapped[int] = mapped_column(BigInteger, nullable=False, server_default="0")
    running_since: Mapped[datetime | None]
    heartbeat_at: Mapped[datetime | None]
    # one execution per (workflow, trigger node, event): duplicates of an event never start twice
    dedup_key: Mapped[str | None] = mapped_column(String(240))
    # skipped executions: at most one row per workflow per minute, counting the rest
    skip_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")

    __table_args__ = (
        CheckConstraint(_in("state", EXECUTION_STATES), name="state"),
        Index("uq_flow_executions_dedup", "dedup_key", unique=True, postgresql_where=text("dedup_key IS NOT NULL")),
        Index("ix_flow_executions_workflow", "workflow_id", "created_at"),
        Index("ix_flow_executions_pending", "created_at", postgresql_where=text("state = 'pending'")),
        Index("ix_flow_executions_active", "workflow_id", "state",
              postgresql_where=text("state IN ('running', 'waiting', 'awaiting_approval')")),
        Index("ix_flow_executions_finished", "finished_at", postgresql_where=text("finished_at IS NOT NULL")),
        Index("ix_flow_executions_parent", "parent_execution_id",
              postgresql_where=text("parent_execution_id IS NOT NULL")),
        Index("ix_flow_executions_created", "created_at"),
    )  # fmt: skip


class FlowStep(UUIDPrimaryKey, CreatedAt, Base):
    """One node run: per execution, node and scope (``scope_key`` names the For Each iteration, "" at the top)."""

    __tablename__ = "flow_steps"

    execution_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("flow_executions.id", ondelete="CASCADE"), nullable=False
    )
    node_id: Mapped[str] = mapped_column(String(64), nullable=False)
    node_type: Mapped[str] = mapped_column(String(160), nullable=False)
    scope_key: Mapped[str] = mapped_column(String(400), nullable=False, server_default="")
    item_index: Mapped[int | None] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    attempt: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    port: Mapped[str | None] = mapped_column(String(80))
    wake_at: Mapped[datetime | None]
    lease_until: Mapped[datetime | None]
    # what the node keeps between runs: a wait's deadline, an approval's id, a For Each's items, a retry flag
    state_data: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )
    input: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    output: Mapped[Any | None] = mapped_column(JSONB)
    error: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    handled: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    simulated: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default=text("false"))
    quota: Mapped[str | None] = mapped_column(String(32))
    started_at: Mapped[datetime | None]
    finished_at: Mapped[datetime | None]

    __table_args__ = (
        CheckConstraint(_in("state", STEP_STATES), name="state"),
        Index("uq_flow_steps_node", "execution_id", "node_id", "scope_key", unique=True),
        Index("ix_flow_steps_wake", "wake_at", postgresql_where=text("state = 'waiting' AND wake_at IS NOT NULL")),
        Index("ix_flow_steps_lease", "lease_until", postgresql_where=text("state = 'running'")),
        Index("ix_flow_steps_pending", "created_at", postgresql_where=text("state = 'pending'")),
        Index("ix_flow_steps_quota", "quota", "finished_at", postgresql_where=text("quota IS NOT NULL")),
    )  # fmt: skip


class FlowApproval(UUIDPrimaryKey, Base):
    """A pending decision for an Approval node: people holding ``permission`` or listed in ``user_ids`` decide."""

    __tablename__ = "flow_approvals"

    execution_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("flow_executions.id", ondelete="CASCADE"), nullable=False
    )
    step_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("flow_steps.id", ondelete="CASCADE"), nullable=False
    )
    workflow_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("flow_workflows.id", ondelete="CASCADE"), nullable=False
    )
    node_label: Mapped[str] = mapped_column(String(200), nullable=False)
    message: Mapped[str | None] = mapped_column(Text)
    permission: Mapped[str | None] = mapped_column(String(64))
    user_ids: Mapped[list[uuid.UUID]] = mapped_column(
        ARRAY(UUID(as_uuid=True)), nullable=False, server_default=text("'{}'::uuid[]")
    )
    state: Mapped[str] = mapped_column(String(16), nullable=False, server_default="pending")
    requested_at: Mapped[datetime] = mapped_column(server_default=func.now(), nullable=False)
    expires_at: Mapped[datetime | None]
    decided_by_id: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    decided_at: Mapped[datetime | None]
    note: Mapped[str | None] = mapped_column(Text)

    __table_args__ = (
        CheckConstraint(_in("state", ("pending", "approved", "rejected", "expired", "cancelled")), name="state"),
        Index("ix_flow_approvals_pending", "requested_at", postgresql_where=text("state = 'pending'")),
        Index("ix_flow_approvals_execution", "execution_id"),
    )  # fmt: skip
