"""Logic and control-flow nodes (contract §4): If, Switch, Filter, For Each, Parallel, Merge, Wait, Wait Until,
Approval, Stop and Sub-workflow. The engine gives For Each, Parallel and Merge their scheduling; the nodes here
compute their results."""

from __future__ import annotations

import re
import uuid
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from sonara.services.flow import conditions, expr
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
from sonara.services.flow.nodes.base import Category

if TYPE_CHECKING:
    from sonara.services.flow.runtime import RunContext

LOGIC = "Logic"
FINISHED = frozenset({"completed", "partial", "failed", "cancelled", "timed_out", "skipped"})
MAX_WAIT_S = 30 * 86400


class _Logic(NodeType):
    category: Category = "logic"
    group = LOGIC
    idempotent = True
    dry_run = "safe"


def _items(value: Any, label: str) -> list[Any]:
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return [value]
    if isinstance(value, str) and value.strip():
        return [value]
    raise StepError("config_invalid", f"“{label}” must be a list.", retry=False)


@node
class If(_Logic):
    type = "logic.if"
    label = "If / else"
    description = "Continues on “true” when the condition holds, otherwise on “false”."
    icon = "split"
    outputs = (Port("true", "True"), Port("false", "False"))
    fields = (Field("condition", "Condition", "condition", required=True, expressions=False),)
    produces = (Produced("result", "boolean", "Result"),)

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        result = ctx.condition(config.get("condition"))
        return NodeResult(port="true" if result else "false", output={"result": result})


SWITCH_OPERATORS = (Option("eq", "Equals"), Option("contains", "Contains"), Option("starts_with", "Starts with"),
                    Option("matches", "Matches a pattern"))  # fmt: skip


_CASE_KEY = re.compile(r"[A-Za-z0-9 _-]{1,60}")


def switch_cases(raw: Any) -> list[dict[str, Any]]:
    """Cases as ``[{key, label, condition, value}]`` from any stored form: a list of ``{key, label?, condition |
    value}`` (canonical), a list of keys, or a mapping of key to the value that chooses it."""
    out: list[dict[str, Any]] = []
    if isinstance(raw, dict):
        out = [{"key": str(k), "label": str(k), "condition": None, "value": v} for k, v in raw.items()]
    elif isinstance(raw, list):
        for item in raw[:100]:
            if isinstance(item, dict):
                key = str(item.get("key") or "")
                out.append({"key": key, "label": str(item.get("label") or key), "condition": item.get("condition"),
                            "value": item.get("value", key if item.get("condition") is None else None)})  # fmt: skip
            elif isinstance(item, str | int) and not isinstance(item, bool):
                out.append({"key": str(item), "label": str(item), "condition": None, "value": str(item)})
    return out


@node
class Switch(_Logic):
    type = "logic.switch"
    label = "Switch"
    description = (
        "Chooses a branch: the first case that matches (its value, or its condition), otherwise “default”."
    )
    icon = "signpost"
    outputs = (Port("default", "Default"),)
    fields = (
        Field("value", "Value", "template", help="The value cases compare with, e.g. {{track.genre}}."),
        Field("cases", "Cases", "list", required=True,
              help="A list of {key, label?, value} or {key, label?, condition}; each case is an output case:<key>."),
        Field("operator", "Match", "select", default="eq", options=SWITCH_OPERATORS, expressions=False),
    )  # fmt: skip
    custom_fields = ("cases",)
    produces = (Produced("case", "text", "Chosen case"), Produced("value", "text", "Value"))

    def output_ports(self, config: dict[str, Any] | None = None) -> list[Port]:
        ports = [
            Port(f"case:{c['key']}", c["label"])
            for c in switch_cases((config or {}).get("cases"))
            if c["key"]
        ]
        return [*ports, Port("default", "Default")]

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        raw = config.get("cases")
        if raw is not None and not isinstance(raw, list | dict):
            return [("cases", "“Cases” must be a list of cases.")]
        problems: list[tuple[str | None, str]] = []
        cases = switch_cases(raw)
        keys = [c["key"] for c in cases]
        if any(not _CASE_KEY.fullmatch(k) for k in keys):
            problems.append(("cases", "Case names use letters, digits, spaces, - and _ (at most 60)."))
        if len(set(keys)) != len(keys):
            problems.append(("cases", "Two cases have the same name."))
        uses_value = False
        for case in cases:
            if case["condition"] is not None:
                for problem in conditions.validate(case["condition"]):
                    problems.append(("cases", f"Case {case['key']}: {problem.message}"))
            else:
                uses_value = True
                error = expr.check_template(case["value"]) if isinstance(case["value"], str) else None
                if error is not None:
                    problems.append(("cases", f"Case {case['key']}: {error.message}"))
        if uses_value and config.get("value") in (None, ""):
            problems.append(("value", "“Value” is required for cases that compare with a value."))
        return problems

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        value = config.get("value")
        operator = config.get("operator") or "eq"
        for case in switch_cases(config.get("cases")):
            if case["condition"] is not None:
                matched = ctx.condition(case["condition"])
            else:
                matched = conditions.apply(operator, value, case["value"], None, ctx.eval_ctx)
            if matched:
                return NodeResult(port=f"case:{case['key']}", output={"case": case["key"], "value": value})
        return NodeResult(port="default", output={"case": None, "value": value})


ITEM_ENTITIES = (Option("none", "Anything"), Option("track", "Tracks"))


@node
class Filter(_Logic):
    type = "logic.filter"
    label = "Filter"
    description = (
        "Keeps the items of a list that satisfy the condition (“item” is each one); “empty” when none do."
    )
    icon = "filter"
    outputs = (Port("out", "Kept"), Port("empty", "None kept"))
    fields = (
        Field("items", "List", "template", required=True, help="A list, e.g. {{nodes.find.tracks}}."),
        Field("condition", "Keep items where", "condition", required=True, expressions=False),
        Field("item_entity", "The items are", "select", default="none", options=ITEM_ENTITIES, expressions=False,
              help="Tracks: track fields in the condition read each item."),
    )  # fmt: skip
    produces = (Produced("items", "list", "Kept items"), Produced("count", "number", "Count"))

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        items = _items(config.get("items"), "List")
        limit = ctx.settings.max_loop_items
        if len(items) > limit:
            raise StepError("limit_reached:loop_items", f"The list has {len(items)} items; the limit is {limit}.",
                            retry=False)  # fmt: skip
        entity = config.get("item_entity") or "none"
        kept = []
        for index, item in enumerate(items):
            overrides = {entity: item} if entity != "none" else None
            if ctx.condition(
                config.get("condition"), extra={"item": item, "index": index}, overrides=overrides
            ):
                kept.append(item)
        return NodeResult(port="out" if kept else "empty", output={"items": kept, "count": len(kept)})


@node
class ForEach(_Logic):
    type = "logic.foreach"
    label = "For each"
    description = "Runs the “item” branch once per item (with item and index), then continues on “done” with the " \
                  "results."  # fmt: skip
    icon = "repeat"
    outputs = (Port("item", "Each item"), Port("done", "Done"))
    fields = (
        Field("items", "List", "template", required=True, help="A list, e.g. {{nodes.filter.items}}."),
        Field("max_concurrency", "Items at once", "number", default=1, min=1, max=10, expressions=False),
    )
    produces = (Produced("results", "list", "Results"), Produced("count", "number", "Count"))

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        items = _items(config.get("items"), "List")
        limit = ctx.settings.max_loop_items
        if len(items) > limit:
            raise StepError("limit_reached:loop_items", f"The list has {len(items)} items; the limit is {limit}.",
                            retry=False)  # fmt: skip
        concurrency = int(config.get("max_concurrency") or 1)
        return NodeResult(port=None, wait=Wait(None, {"loop": {"items": items, "concurrency": concurrency}}))


@node
class Parallel(_Logic):
    type = "logic.parallel"
    label = "Parallel"
    description = "Runs every branch connected to its output side by side, at most so many at once."
    icon = "git-fork"
    fields = (
        Field("max_concurrency", "Branches at once", "number", default=4, min=1, max=20, expressions=False),
    )
    produces = (Produced("max_concurrency", "number", "Branches at once"),)

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        return NodeResult(output={"max_concurrency": int(config.get("max_concurrency") or 4)})


MERGE_MODES = (Option("all", "Wait for every branch"), Option("first", "Continue on the first"))


@node
class Merge(_Logic):
    type = "logic.merge"
    label = "Merge"
    description = (
        "Combines branches: waits for every branch to finish or be skipped, or continues on the first."
    )
    icon = "git-merge"
    fields = (Field("mode", "Mode", "select", default="all", options=MERGE_MODES, expressions=False),)
    produces = (Produced("results", "list", "Results"), Produced("inputs", "object", "Results by node"))

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        inputs = ctx.inputs
        if (config.get("mode") or "all") == "first":
            first = next(iter(inputs.items()), (None, None))
            return NodeResult(output={"result": first[1], "from": first[0], "results": [first[1]],
                                      "inputs": dict([first]) if first[0] else {}})  # fmt: skip
        return NodeResult(output={"results": list(inputs.values()), "inputs": inputs})


@node
class Delay(_Logic):
    type = "logic.wait"
    category = "delay"
    group = LOGIC
    label = "Wait"
    description = "Pauses for a while (nothing is held while it waits). Test runs don't wait."
    icon = "timer"
    fields = (Field("duration", "Wait for", "duration", required=True, default=300, min=1, max=MAX_WAIT_S),)
    produces = (Produced("waited_s", "number", "Seconds waited"),)

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        seconds = conditions.parse_duration(config.get("duration"))
        if seconds is None or not 1 <= seconds <= MAX_WAIT_S:
            raise StepError("config_invalid", "Choose how long to wait (up to 30 days).", retry=False)
        if ctx.test:
            return NodeResult(output={"waited_s": 0, "skipped_in_test": True}, simulated=True)
        until = ctx.now + timedelta(seconds=seconds)
        return NodeResult(wait=Wait(until, {"seconds": seconds}))

    def resume(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> NodeResult:
        return NodeResult(output={"waited_s": data.get("seconds")})


@node
class WaitUntil(_Logic):
    type = "logic.wait_until"
    category = "delay"
    label = "Wait until"
    description = "Waits until the condition holds (“met”), checking every so often, or until the deadline " \
                  "(“timeout”)."  # fmt: skip
    icon = "hourglass"
    outputs = (Port("met", "Met"), Port("timeout", "Timed out"))
    fields = (
        Field("condition", "Until", "condition", required=True, expressions=False),
        Field("check_every", "Check every", "duration", default=300, min=60, max=86400),
        Field("timeout", "Give up after", "duration", default=86400, min=60, max=MAX_WAIT_S),
    )
    produces = (Produced("met", "boolean", "Met"), Produced("checks", "number", "Checks"))

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        timeout = conditions.parse_duration(config.get("timeout")) or 86400
        deadline = ctx.now + timedelta(seconds=min(max(timeout, 60), MAX_WAIT_S))
        return self._check(ctx, config, {"deadline": deadline.isoformat(), "checks": 0})

    def resume(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> NodeResult:
        return self._check(ctx, config, data)

    def _check(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> NodeResult:
        checks = int(data.get("checks") or 0) + 1
        if ctx.condition(config.get("condition")):
            return NodeResult(port="met", output={"met": True, "checks": checks})
        deadline = expr.parse_date(data.get("deadline")) or ctx.now
        if ctx.test or ctx.now >= deadline:
            return NodeResult(port="timeout", output={"met": False, "checks": checks}, simulated=ctx.test)
        every = max(60, conditions.parse_duration(config.get("check_every")) or 300)
        until = min(ctx.now + timedelta(seconds=every), deadline)
        return NodeResult(wait=Wait(until, {"deadline": deadline.isoformat(), "checks": checks}))


APPROVERS = (Option("permission", "People with a permission"), Option("users", "Chosen people"))


def _permission_options() -> tuple[Option, ...]:
    from sonara.services.permissions import PERMISSIONS

    return tuple(Option(code, code) for code in PERMISSIONS)


@node
class Approval(_Logic):
    type = "logic.approval"
    category = "approval"
    label = "Approval"
    description = "Asks people to approve or reject before continuing; “expired” when nobody decides in time."
    icon = "user-check"
    outputs = (Port("approved", "Approved"), Port("rejected", "Rejected"), Port("expired", "Expired"))
    fields = (
        Field("message", "Message", "template", required=True, placeholder="Download {{track.title}}?"),
        Field("approvers", "Who decides", "select", default="permission", options=APPROVERS, expressions=False),
        Field("permission", "Permission", "select", default="flow.manage", options=_permission_options(),
              expressions=False, show_if={"field": "approvers", "equals": "permission"}),
        Field("users", "People", "users", show_if={"field": "approvers", "equals": "users"},
              help="The people who may decide (or values from the workflow that give a person's id)."),
        Field("timeout", "Expires after", "duration", default=3 * 86400, min=60, max=MAX_WAIT_S),
    )  # fmt: skip
    produces = (Produced("decision", "text", "Decision"), Produced("decided_by", "text", "Decided by"),
                Produced("note", "text", "Note"))  # fmt: skip

    def check(self, config: dict[str, Any], scope: str) -> list[tuple[str | None, str]]:
        if config.get("approvers") == "users" and not config.get("users"):
            return [("users", "Choose who decides.")]
        return []

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        message = expr.to_text(config.get("message"))[:2000]
        if ctx.test:
            decision = str(ctx.execution.context.get("approvals") or "approved")
            port = "approved" if decision == "approved" else "rejected"
            return NodeResult(
                port=port, output={"decision": port, "test": True, "message": message}, simulated=True
            )
        from sonara.models import FlowApproval, User

        users: list[uuid.UUID] = []
        permission: str | None = None
        if config.get("approvers") == "users":
            for value in config.get("users") or []:
                user_id = as_uuid(value)
                if user_id is not None and ctx.db.get(User, user_id) is not None:
                    users.append(user_id)
            if not users:
                raise StepError("config_invalid", "None of the chosen people exist.", retry=False)
        else:
            permission = str(config.get("permission") or "flow.manage")
        seconds = conditions.parse_duration(config.get("timeout")) or 3 * 86400
        expires = ctx.now + timedelta(seconds=min(max(seconds, 60), MAX_WAIT_S))
        approval = FlowApproval(execution_id=ctx.execution.id, step_id=ctx.step.id, workflow_id=ctx.workflow.id,
                                node_label=ctx.label[:200], message=message, permission=permission,
                                user_ids=users, requested_at=ctx.now, expires_at=expires)  # fmt: skip
        ctx.db.add(approval)
        ctx.db.flush()
        _notify_approvers(ctx, approval.id, message, permission, users)
        return NodeResult(
            wait=Wait(expires, {"approval_id": str(approval.id), "message": message}, approval=True)
        )

    def resume(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> NodeResult:
        from sonara.models import FlowApproval

        approval = ctx.db.get(FlowApproval, as_uuid(data.get("approval_id")))
        if approval is None:
            raise StepError("not_found", "The approval request is gone.", retry=False)
        if approval.state == "pending":
            approval.state = "expired"
            approval.decided_at = ctx.now
        port = {"approved": "approved", "rejected": "rejected"}.get(approval.state, "expired")
        return NodeResult(port=port, output={"decision": port, "decided_by": str(approval.decided_by_id)
                                             if approval.decided_by_id else None, "note": approval.note})  # fmt: skip


def _notify_approvers(ctx: RunContext, approval_id: uuid.UUID, message: str, permission: str | None,
                      users: list[uuid.UUID]) -> None:  # fmt: skip
    from sonara.services import notifications

    title = f"Approval needed: {ctx.workflow.name}"[:200]
    data = {"kind": "flow_approval", "approval_id": str(approval_id), "workflow_id": str(ctx.workflow.id),
            "execution_id": str(ctx.execution.id)}  # fmt: skip
    if permission:
        notifications.notify_permission(ctx.db, permission, "flow", title, message, data=data,
                                        group_key=f"flow-approval:{approval_id}")  # fmt: skip
    for user_id in users:
        notifications.notify(
            ctx.db, user_id, "flow", title, message, data=data, group_key=f"flow-approval:{approval_id}"
        )


STOP_OUTCOMES = (Option("completed", "Finish as completed"), Option("failed", "Finish as failed"))


@node
class Stop(_Logic):
    type = "logic.stop"
    label = "Stop"
    description = "Ends the workflow here: other branches are cancelled."
    icon = "octagon"
    outputs = ()
    fields = (
        Field("outcome", "Outcome", "select", default="completed", options=STOP_OUTCOMES, expressions=False),
        Field("message", "Message", "template"),
    )

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        outcome = "failed" if config.get("outcome") == "failed" else "completed"
        message = expr.to_text(config.get("message"))[:500] or None
        return NodeResult(port=None, output={"outcome": outcome, "message": message},
                          stop={"state": outcome, "message": message})  # fmt: skip


@node
class Subflow(_Logic):
    type = "logic.subflow"
    category = "subflow"
    label = "Sub-workflow"
    description = "Runs another workflow with inputs and waits for it; its variables come back as outputs."
    icon = "workflow"
    outputs = (Port("out", "Done"), Port("error", "Failed", optional=True))
    fields = (
        Field("workflow_id", "Workflow", "workflow", required=True, expressions=False),
        Field("inputs", "Inputs", "key_value", help="Given to it as trigger.input."),
    )
    produces = (Produced("execution_id", "text", "Execution"), Produced("state", "text", "State"),
                Produced("outputs", "object", "Outputs"))  # fmt: skip
    permission = "flow.use"

    def run(self, ctx: RunContext, config: dict[str, Any]) -> NodeResult:
        workflow_id = as_uuid(config.get("workflow_id"))
        if workflow_id is None:
            raise StepError("config_invalid", "Choose a workflow.", retry=False)
        inputs = config.get("inputs") if isinstance(config.get("inputs"), dict) else {}
        child = ctx.start_child(workflow_id, inputs or {}, wait=True)
        if child.state in FINISHED:  # it had nothing to do
            return child_result(ctx, {"child": str(child.id)})
        return NodeResult(wait=Wait(None, {"child": str(child.id)}))

    def resume(self, ctx: RunContext, config: dict[str, Any], data: dict[str, Any]) -> NodeResult:
        return child_result(ctx, data)


def child_result(ctx: RunContext, data: dict[str, Any]) -> NodeResult:
    from sonara.models import FlowExecution

    child = ctx.db.get(FlowExecution, as_uuid(data.get("child")))
    if child is None:
        raise StepError("not_found", "The sub-workflow's run is gone.", retry=False)
    output = {"execution_id": str(child.id), "state": child.state,
              "outputs": (child.context or {}).get("vars") or {}}  # fmt: skip
    if child.state in ("completed", "partial"):
        return NodeResult(output=output)
    raise StepError(f"subflow_{child.state}", f"The sub-workflow ended as {child.state}"
                    + (f" ({child.reason})." if child.reason else "."), retry=False)  # fmt: skip
