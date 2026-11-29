"""The context a node's ``run(ctx, config)`` receives (built by the engine for one step)."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy.orm import Session

from sonara.models import FlowExecution, FlowStep, FlowWorkflow, User
from sonara.services.flow import conditions, expr
from sonara.services.flow.context import EvalContext
from sonara.services.flow.nodes.base import StepError

if TYPE_CHECKING:
    from sonara.services.flow.nodes.base import NodeType
    from sonara.services.settings import FlowSettings


@dataclass
class RunContext:
    """Everything a node may use while it runs. Changes it makes through ``db`` commit with the step's result.

    * ``owner`` — who the run acts as (``None`` for system workflows, which act as the system).
    * ``test`` / ``dry_run`` — a test run: ``simulate`` is called instead of ``run`` for simulated nodes.
    * :meth:`evaluate`, :meth:`render`, :meth:`condition` — expressions and condition trees in this step's scope.
    * :meth:`require` — fail with ``permission_missing`` unless the acting user holds a permission.
    * :meth:`set_var` — set an execution variable (``vars.<name>`` for later nodes).
    """

    db: Session
    workflow: FlowWorkflow
    execution: FlowExecution
    step: FlowStep
    node: dict[str, Any]
    node_type: NodeType
    owner: User | None
    settings: FlowSettings
    now: datetime
    eval_ctx: EvalContext
    graph: dict[str, Any]
    # outputs of the nodes whose connections delivered to this one (logic.merge combines them)
    inputs: dict[str, Any] = field(default_factory=dict)
    var_updates: dict[str, Any] = field(default_factory=dict)

    # --- who and what ------------------------------------------------------------------------------------------

    @property
    def test(self) -> bool:
        return self.execution.test

    @property
    def dry_run(self) -> bool:
        return self.execution.dry_run

    @property
    def scope(self) -> str:
        return self.workflow.scope

    @property
    def is_system(self) -> bool:
        return self.workflow.scope == "system"

    @property
    def label(self) -> str:
        return str(self.node.get("label") or self.node_type.label)

    @property
    def node_id(self) -> str:
        return str(self.node["id"])

    def require(self, permission: str) -> None:
        """The acting user must hold ``permission`` (system workflows act as the system and may)."""
        if self.owner is not None and not self.owner.has_permission(permission):
            raise StepError("permission_missing", f"The workflow's owner doesn't have the permission {permission}.",
                            retry=False)  # fmt: skip

    def entity(self, kind: str, entity_id: Any) -> dict[str, Any] | None:
        """An entity by id as the owner sees it (``None`` when missing or hidden from them)."""
        if self.eval_ctx.entities is None:
            return None
        return self.eval_ctx.entities.get(kind, entity_id)

    # --- expressions -------------------------------------------------------------------------------------------

    def evaluate(self, text: str) -> Any:
        try:
            return expr.evaluate(text, self.eval_ctx.roots)
        except expr.ExprError as exc:
            raise StepError("expression_error", exc.message, retry=False) from exc

    def render(self, value: Any) -> Any:
        try:
            return expr.render_value(value, self.eval_ctx.roots)
        except expr.ExprError as exc:
            raise StepError("expression_error", exc.message, retry=False) from exc

    def condition(self, tree: Any, *, extra: dict[str, Any] | None = None,
                  overrides: dict[str, Any] | None = None) -> bool:  # fmt: skip
        """Evaluate a condition tree; ``extra`` adds roots (``item``), ``overrides`` replaces entities."""
        ctx = self.eval_ctx.derive(extra=extra, overrides=overrides) if extra or overrides else self.eval_ctx
        try:
            return conditions.evaluate(tree, ctx)
        except (conditions.ConditionError, expr.ExprError) as exc:
            raise StepError("condition_error", exc.message, retry=False) from exc

    def set_var(self, name: str, value: Any) -> None:
        self.var_updates[name] = expr.to_json(value)
        roots_vars = self.eval_ctx.roots.roots.get("vars")
        if isinstance(roots_vars, dict):
            roots_vars[name] = self.var_updates[name]

    # --- helpers for nodes -------------------------------------------------------------------------------------

    def notify(self, title: str, body: str = "", *, data: dict[str, Any] | None = None,
               permission: str | None = None) -> int:  # fmt: skip
        """An in-app notification (category ``flow``) to the owner, or for system workflows to everyone holding
        ``permission`` (default ``flow.manage``). Returns how many people got it."""
        from sonara.services import notifications

        payload = {"kind": "flow", "workflow_id": str(self.workflow.id), "execution_id": str(self.execution.id),
                   **(data or {})}  # fmt: skip
        if self.owner is not None and permission is None:
            return 1 if notifications.notify(self.db, self.owner.id, "flow", title, body, data=payload) else 0
        return notifications.notify_permission(self.db, permission or "flow.manage", "flow", title, body,
                                               data=payload)  # fmt: skip

    def start_child(self, workflow_id: uuid.UUID, inputs: dict[str, Any], *, wait: bool) -> FlowExecution:
        """Run another workflow as a child execution (depth, ancestry and limits apply)."""
        from sonara.services.flow import engine

        return engine.start_child(self, workflow_id, inputs, wait=wait)
