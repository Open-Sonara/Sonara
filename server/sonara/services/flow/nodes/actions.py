"""Reference actions: ``action.notify.in_app`` and ``action.flow.run_workflow``. The actions builder adds the
library, playlist, acquisition, playback, discovery and system actions next to them, following the same shape."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from sonara.services.flow import expr
from sonara.services.flow.entities import as_uuid
from sonara.services.flow.nodes import Field, NodeResult, NodeType, Option, Produced, StepError, Wait, node
from sonara.services.flow.nodes.logic import FINISHED, child_result

if TYPE_CHECKING:
    from sonara.services.flow.runtime import RunContext


RECIPIENTS = (
    Option("owner", "Me (the workflow's owner)"),
    Option("permission", "Everyone with a permission"),
)


def _permissions() -> tuple[Option, ...]:
    from sonara.services.permissions import PERMISSIONS

    return tuple(Option(code, code) for code in PERMISSIONS)


@node
class NotifyInApp(NodeType):
    type = "action.notify.in_app"
    category = "action"
    group = "Notifications"
    label = "Send in-app notification"
    description = "Adds a notification to the notification center. System workflows can notify everyone with a " \
                  "permission; personal ones notify their owner."  # fmt: skip
    icon = "bell"
    fields = (
        Field("title", "Title", "template", required=True, placeholder="Imported {{track.title}}"),
        Field("body", "Message", "textarea", placeholder="By {{track.artist}} into {{library.name}}."),
        Field("recipient", "To", "select", default="owner", options=RECIPIENTS, expressions=False),
        Field("permission", "Permission", "select", default="flow.manage", options=_permissions(), expressions=False,
              show_if={"field": "recipient", "equals": "permission"}),
    )  # fmt: skip
    produces = (Produced("sent", "number", "People notified"), Produced("title", "text", "Title"))
    idempotent = True  # the notification is written in the step's own transaction
    emits = ("notification.created",)

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        if config.get("recipient") == "permission" and scope != "system":
            return [("recipient", "Only system workflows can notify other people.")]
        return []

    def _texts(self, config: dict[str, Any]) -> tuple[str, str]:
        title = expr.to_text(config.get("title")).strip()[:200]
        if not title:
            raise StepError("config_invalid", "The notification needs a title.", retry=False)
        return title, expr.to_text(config.get("body"))[:2000]

    def describe(self, ctx: RunContext, config: dict[str, Any]) -> str:
        title, _ = self._texts(config)
        who = (
            "you" if config.get("recipient") != "permission" else f"everyone with {config.get('permission')}"
        )
        if ctx.is_system and config.get("recipient") != "permission":
            who = "everyone with flow.manage"
        return f"Notify {who}: “{title}”"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        title, body = self._texts(config)
        if config.get("recipient") == "permission":
            if not ctx.is_system:
                raise StepError(
                    "permission_missing", "Only system workflows can notify other people.", retry=False
                )
            sent = ctx.notify(title, body, permission=str(config.get("permission") or "flow.manage"))
        else:
            sent = ctx.notify(title, body)
        return NodeResult(output={"sent": sent, "title": title})


@node
class RunWorkflow(NodeType):
    type = "action.flow.run_workflow"
    category = "action"
    group = "Automation"
    label = "Run another workflow"
    description = "Starts another workflow with inputs (trigger.input). Optionally waits for it and returns its " \
                  "variables."  # fmt: skip
    icon = "workflow"
    fields = (
        Field("workflow_id", "Workflow", "workflow", required=True, expressions=False),
        Field("inputs", "Inputs", "key_value"),
        Field("wait", "Wait for it to finish", "boolean", default=False, expressions=False),
    )
    produces = (Produced("execution_id", "text", "Execution"), Produced("state", "text", "State"),
                Produced("outputs", "object", "Outputs (when waiting)"))  # fmt: skip
    permission = "flow.use"
    idempotent = True  # the child execution is created in the step's own transaction
    dry_run = "safe"  # in a test run the child is a test run too

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        workflow_id = as_uuid(config.get("workflow_id"))
        if workflow_id is None:
            raise StepError("config_invalid", "Choose a workflow.", retry=False)
        inputs = config.get("inputs") if isinstance(config.get("inputs"), dict) else {}
        wait = bool(config.get("wait"))
        child = ctx.start_child(workflow_id, inputs or {}, wait=wait)
        if wait and child.state in FINISHED:  # it had nothing to do
            return child_result(ctx, {"child": str(child.id)})
        if wait:
            return NodeResult(wait=Wait(None, {"child": str(child.id)}))
        return NodeResult(output={"execution_id": str(child.id), "state": child.state}, simulated=ctx.dry_run)

    def resume(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> NodeResult:
        return child_result(ctx, data)
