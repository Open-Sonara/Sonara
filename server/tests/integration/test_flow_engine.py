"""Sonara Flow: the execution engine — branches, merge, For Each, parallel, waits, approvals, sub-workflows,
retries, cancel, lease recovery, limits and dry runs."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from datetime import datetime, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import FlowExecution, FlowStep, Notification
from sonara.services.flow import engine, nodes
from sonara.services.flow.nodes import NodeResult, NodeType, Port, StepError
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_helpers import create, drain, execution, manual_graph, node, run, steps

pytestmark = pytest.mark.integration
FLOW = "/api/v1/flow"


class Flaky(NodeType):
    """Fails ``fail_times`` times (retryable), then succeeds."""

    type = "test.flaky"
    category = "action"
    group = "Test"
    label = "Flaky"
    idempotent = True
    dry_run = "safe"
    calls: dict[str, int] = {}

    def run(self, ctx: Any, config: dict[str, Any]) -> NodeResult:
        key = f"{ctx.execution.id}:{ctx.node_id}"
        self.calls[key] = self.calls.get(key, 0) + 1
        if self.calls[key] <= int(ctx.node.get("config", {}).get("fail_times", 0)):
            raise StepError("boom", f"failure {self.calls[key]}")
        return NodeResult(output={"calls": self.calls[key]})


class Fragile(NodeType):
    """Not idempotent: interrupted runs fail instead of running again."""

    type = "test.fragile"
    category = "action"
    group = "Test"
    label = "Fragile"
    idempotent = False

    def run(self, ctx: Any, config: dict[str, Any]) -> NodeResult:
        return NodeResult(output={"ok": True})


class Privileged(NodeType):
    type = "test.privileged"
    category = "action"
    group = "Test"
    label = "Needs system.manage"
    permission = "system.manage"
    idempotent = True
    dry_run = "safe"
    outputs = (Port("out", "Done"),)

    def run(self, ctx: Any, config: dict[str, Any]) -> NodeResult:
        return NodeResult(output={"ok": True})


@pytest.fixture(autouse=True)
def test_nodes() -> Iterator[None]:
    nodes.get("logic.if")  # load the built-ins first
    added = [Flaky(), Fragile(), Privileged()]
    for item in added:
        nodes.register(item)
    Flaky.calls.clear()
    yield
    for item in added:
        nodes.NODES.pop(item.type, None)


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


def _expire_waits(execution_id: str) -> None:
    with session_scope() as db:
        db.execute(update(FlowStep).where(FlowStep.execution_id == uuid.UUID(execution_id),
                                          FlowStep.state == "waiting", FlowStep.wake_at.isnot(None))
                   .values(wake_at=utcnow() - timedelta(seconds=1)))  # fmt: skip


def test_branches_merge_and_variables(admin: ApiClient, dispatched: list[Any]) -> None:
    g = manual_graph(
        [
            node("check", "logic.if", condition={"field": "expr:trigger.input.x", "op": "gt", "value": 1}),
            node("big", "variable.set", name="size", value="big"),
            node("small", "variable.set", name="size", value="small"),
            node("join", "logic.merge", mode="all"),
            node("say", "transform.template", template="{{trigger.input.x}} is {{vars.size}}"),
        ],
        [("start", "check"), ("check", "big", "true"), ("check", "small", "false"), ("big", "join"),
         ("small", "join"), ("join", "say")],
    )  # fmt: skip
    wf = create(admin, g)
    ex = run(admin, wf["id"], dispatched, input={"x": 5})
    assert ex["state"] == "completed", ex
    by = steps(ex)
    assert by["check"]["output"] == {"result": True} and by["check"]["port"] == "true"
    assert by["small"]["state"] == "skipped" and by["big"]["state"] == "completed"
    assert by["join"]["output"]["results"] == [{"name": "size", "value": "big"}]
    assert by["say"]["output"] == {"text": "5 is big"}
    assert ex["variables"] == {"size": "big"}
    assert ex["trigger"]["kind"] == "manual" and ex["version"] == 1

    ex = run(admin, wf["id"], dispatched, input={"x": 0})
    assert steps(ex)["say"]["output"] == {"text": "0 is small"}


def test_only_skips_propagate_and_disabled_nodes_skip(admin: ApiClient, dispatched: list[Any]) -> None:
    g = manual_graph(
        [node("off", "transform.template", template="x", disabled=True),
         node("after", "transform.template", template="after")],
        [("start", "off"), ("off", "after")],
    )  # fmt: skip
    ex = run(admin, create(admin, g)["id"], dispatched)
    assert ex["state"] == "completed"
    assert {s["node_id"]: s["state"] for s in ex["steps"]} == {"start": "completed", "off": "skipped",
                                                                "after": "skipped"}  # fmt: skip


def test_switch_filter_and_transforms(admin: ApiClient, dispatched: list[Any]) -> None:
    g = manual_graph(
        [
            node("route", "logic.switch", value="{{trigger.input.genre}}", cases={"rock": "Rock", "pop": "Pop"}),
            node("rocked", "transform.template", template="rock!"),
            node("other", "transform.template", template="other"),
            node("keep", "logic.filter", items="{{trigger.input.numbers}}",
                 condition={"field": "expr:item", "op": "gte", "value": 3}),
            node("total", "transform.math", operation="max", a="{{nodes.keep.items}}"),
            node("count", "transform.list", items="{{nodes.keep.items}}", operation="join", separator="+"),
            node("pick", "transform.pick", value="{{trigger.input}}", path="nested.list[1].name"),
            node("later", "transform.date", operation="add", date="2026-01-01T00:00:00Z", amount="1d",
                 format="%Y-%m-%d"),
        ],
        [("start", "route"), ("route", "rocked", "case:rock"), ("route", "other", "default"), ("start", "keep"),
         ("keep", "total"), ("keep", "count"), ("start", "pick"), ("start", "later")],
    )  # fmt: skip
    wf = create(admin, g)
    ex = run(admin, wf["id"], dispatched, input={"genre": "ROCK", "numbers": [1, 5, 3, 2],
                                                 "nested": {"list": [{"name": "a"}, {"name": "b"}]}})  # fmt: skip
    by = steps(ex)
    assert ex["state"] == "completed", ex
    assert by["route"]["port"] == "case:rock" and by["other"]["state"] == "skipped"
    assert by["keep"]["output"] == {"items": [5, 3], "count": 2}
    assert by["total"]["output"] == {"value": 5}
    assert by["count"]["output"] == {"value": "5+3"}
    assert by["pick"]["output"] == {"value": "b"}
    assert by["later"]["output"] == {"value": "2026-01-02"}


def test_for_each_with_concurrency_and_results(admin: ApiClient, dispatched: list[Any]) -> None:
    g = manual_graph(
        [
            node("loop", "logic.foreach", items="{{trigger.input.items}}", max_concurrency=2),
            node("label", "transform.template", template="{{item}}-{{index}}"),
            node("upper", "transform.template", template="{{nodes.label.text | upper}}"),
            node("after", "transform.list", items="{{nodes.loop.results}}", operation="join", separator=","),
        ],
        [("start", "loop"), ("loop", "label", "item"), ("label", "upper"), ("loop", "after", "done")],
    )  # fmt: skip
    wf = create(admin, g)
    r = admin.post(f"{FLOW}/workflows/{wf['id']}/run", json={"input": {"items": ["a", "b", "c"]}})
    assert r.status_code == 200
    first = execution(admin, r.json()["id"])
    started = [s for s in first["steps"] if s["node_id"] == "label"]
    assert len(started) == 0  # the loop runs once its step does
    drain(dispatched)
    ex = execution(admin, r.json()["id"])
    assert ex["state"] == "completed", ex
    by = steps(ex)
    assert by["loop"]["output"] == {
        "results": [{"text": "A-0"}, {"text": "B-1"}, {"text": "C-2"}],
        "count": 3,
    }
    assert by["after"]["output"]["value"].count("text") == 3
    assert by["label@loop:1"]["item_index"] == 1 and by["upper@loop:2"]["output"] == {"text": "C-2"}


def test_for_each_limit_and_empty_list(admin: ApiClient, dispatched: list[Any]) -> None:
    g = manual_graph(
        [node("loop", "logic.foreach", items="{{trigger.input.items}}"),
         node("each", "transform.template", template="{{item}}"),
         node("done", "transform.template", template="{{nodes.loop.count}}")],
        [("start", "loop"), ("loop", "each", "item"), ("loop", "done", "done")],
    )  # fmt: skip
    wf = create(admin, g)
    ex = run(admin, wf["id"], dispatched, input={"items": []})
    assert ex["state"] == "completed", (
        ex["reason"],
        [(s["node_id"], s["state"], s["error"]) for s in ex["steps"]],
    )
    assert steps(ex)["done"]["output"] == {"text": "0"}
    admin.put(
        "/api/v1/settings/flow", json={**admin.get("/api/v1/settings/flow").json(), "max_loop_items": 2}
    )
    ex = run(admin, wf["id"], dispatched, input={"items": [1, 2, 3]})
    assert ex["state"] == "failed" and ex["reason"] == "limit_reached:loop_items"


def test_parallel_holds_branches_back(admin: ApiClient, dispatched: list[Any]) -> None:
    g = manual_graph(
        [node("fan", "logic.parallel", max_concurrency=1), node("a", "transform.template", template="a"),
         node("b", "transform.template", template="b"), node("c", "transform.template", template="c")],
        [("start", "fan"), ("fan", "a"), ("fan", "b"), ("fan", "c")],
    )  # fmt: skip
    wf = create(admin, g)
    ex = run(admin, wf["id"], dispatched, settle=False)
    # run the parallel node only
    step_tasks = [k for n, k in dispatched if n == "flow.step"]
    dispatched.clear()
    for task in step_tasks:
        engine.run_step(uuid.UUID(task["step_id"]))
    with session_scope() as db:
        rows = list(db.scalars(select(FlowStep).where(FlowStep.execution_id == uuid.UUID(ex["id"]),
                                                      FlowStep.node_id.in_(["a", "b", "c"]))))  # fmt: skip
        gated = [s for s in rows if (s.state_data or {}).get("gate")]
        assert len(rows) == 3 and len(gated) == 2
    drain(dispatched)
    done = execution(admin, ex["id"])
    assert done["state"] == "completed"
    assert all(s["state"] == "completed" for s in done["steps"])


def test_wait_parks_and_wakes(admin: ApiClient, dispatched: list[Any]) -> None:
    g = manual_graph([node("pause", "logic.wait", duration="5m"), node("then", "transform.template", template="ok")],
                     [("start", "pause"), ("pause", "then")])  # fmt: skip
    wf = create(admin, g)
    ex = run(admin, wf["id"], dispatched)
    assert ex["state"] == "waiting"
    pause = steps(ex)["pause"]
    assert pause["state"] == "waiting" and pause["wake_at"] is not None
    assert engine.wake_due() == 0  # not due yet
    _expire_waits(ex["id"])
    assert engine.wake_due() == 1
    drain(dispatched)
    ex = execution(admin, ex["id"])
    assert ex["state"] == "completed" and steps(ex)["pause"]["output"] == {"waited_s": 300}


def test_wait_until_checks_then_meets_or_times_out(
    admin: ApiClient, dispatched: list[Any], db: Session
) -> None:
    g = manual_graph(
        [node("until", "logic.wait_until", condition={"field": "expr:vars.ready", "op": "eq", "value": True},
              check_every=60, timeout=120),
         node("met", "transform.template", template="met"), node("late", "transform.template", template="late")],
        [("start", "until"), ("until", "met", "met"), ("until", "late", "timeout")],
        variables=[{"name": "ready", "type": "boolean", "value": False, "description": None}],
    )  # fmt: skip
    wf = create(admin, g)
    ex = run(admin, wf["id"], dispatched)
    assert ex["state"] == "waiting"
    until = steps(execution(admin, ex["id"]))["until"]
    # It checks again at wake_at, and gives up at the deadline (expires_at), two minutes from the start.
    assert until["wake_at"] is not None and until["expires_at"] is not None
    wakes, gives_up = (
        datetime.fromisoformat(until[k].replace("Z", "+00:00")) for k in ("wake_at", "expires_at")
    )
    assert wakes < gives_up and (gives_up - wakes).total_seconds() == pytest.approx(60, abs=2)
    _expire_waits(ex["id"])
    engine.wake_due()
    drain(dispatched)
    assert execution(admin, ex["id"])["state"] == "waiting"  # checked again, still not met
    with session_scope() as s:
        step = s.scalar(
            select(FlowStep).where(FlowStep.execution_id == uuid.UUID(ex["id"]), FlowStep.node_id == "until")
        )
        assert step is not None
        step.state_data = {**step.state_data, "wait": {**step.state_data["wait"],
                                                       "deadline": (utcnow() - timedelta(seconds=1)).isoformat()}}  # fmt: skip
    _expire_waits(ex["id"])
    engine.wake_due()
    drain(dispatched)
    ex = execution(admin, ex["id"])
    assert ex["state"] == "completed" and steps(ex)["until"]["port"] == "timeout"
    assert steps(ex)["met"]["state"] == "skipped" and steps(ex)["until"]["output"]["checks"] == 3


def _approval_graph() -> dict[str, Any]:
    return manual_graph(
        [
            node("ask", "logic.approval", message="Download {{trigger.input.title}}?", approvers="permission",
                 permission="flow.manage", timeout="1d"),
            node("yes", "variable.set", name="decision", value="approved"),
            node("no", "variable.set", name="decision", value="rejected"),
            node("gone", "variable.set", name="decision", value="expired"),
        ],
        [("start", "ask"), ("ask", "yes", "approved"), ("ask", "no", "rejected"), ("ask", "gone", "expired")],
    )  # fmt: skip


@pytest.mark.parametrize("decision", ["approve", "reject"])
def test_approvals_decided(admin: ApiClient, dispatched: list[Any], decision: str) -> None:
    wf = create(admin, _approval_graph())
    ex = run(admin, wf["id"], dispatched, input={"title": "Song"})
    assert ex["state"] == "awaiting_approval"
    ask = steps(ex)["ask"]
    assert ask["expires_at"] is not None and ask["approval_id"]
    pending = admin.get(f"{FLOW}/approvals").json()["items"]
    assert len(pending) == 1 and pending[0]["message"] == "Download Song?" and pending[0]["can_decide"]
    assert pending[0]["state"] == "pending"
    notes = admin.get("/api/v1/notifications").json()["items"]
    approval_note = next(n for n in notes if n["category"] == "flow")
    assert approval_note["data"]["kind"] == "flow_approval"
    assert approval_note["data"]["approval_id"] == pending[0]["id"]
    r = admin.post(f"{FLOW}/approvals/{pending[0]['id']}", json={"decision": decision, "note": "fine"})
    assert r.status_code == 200, r.text
    assert r.json()["state"] == ("approved" if decision == "approve" else "rejected")
    assert r.json()["decided_by"]["name"] == "Admin" and r.json()["note"] == "fine"
    again = admin.post(f"{FLOW}/approvals/{pending[0]['id']}", json={"decision": decision})
    assert again.status_code == 409
    drain(dispatched)
    ex = execution(admin, ex["id"])
    assert ex["state"] == "completed"
    assert ex["variables"]["decision"] == ("approved" if decision == "approve" else "rejected")
    assert admin.get(f"{FLOW}/approvals").json()["items"] == []
    history = admin.get(f"{FLOW}/approvals", params={"state": "all"}).json()["items"]
    assert history[0]["state"] != "pending"


def test_approval_expires(admin: ApiClient, dispatched: list[Any]) -> None:
    wf = create(admin, _approval_graph())
    ex = run(admin, wf["id"], dispatched, input={"title": "Song"})
    _expire_waits(ex["id"])
    assert engine.wake_due() == 1
    drain(dispatched)
    ex = execution(admin, ex["id"])
    assert ex["state"] == "completed" and ex["variables"]["decision"] == "expired"
    history = admin.get(f"{FLOW}/approvals", params={"state": "all"}).json()["items"]
    assert history[0]["state"] == "expired"


def test_sub_workflows_return_outputs(admin: ApiClient, dispatched: list[Any]) -> None:
    child = create(admin, manual_graph([node("double", "variable.set", name="out", value="{{trigger.input.v * 2}}")],
                                       [("start", "double")]), name="Doubler", enable=False)  # fmt: skip
    parent = create(admin, manual_graph(
        [node("sub", "logic.subflow", workflow_id=child["id"], inputs={"v": "{{trigger.input.v}}"}),
         node("say", "transform.template", template="{{nodes.sub.outputs.out}}")],
        [("start", "sub"), ("sub", "say")]), name="Parent")  # fmt: skip
    ex = run(admin, parent["id"], dispatched, input={"v": 21})
    assert ex["state"] == "completed", ex
    assert steps(ex)["say"]["output"] == {"text": "42"}
    assert len(ex["children"]) == 1 and ex["children"][0]["workflow"]["name"] == "Doubler"
    kid = execution(admin, ex["children"][0]["id"])
    assert kid["parent_execution_id"] == ex["id"] and kid["depth"] == 1
    assert kid["correlation_id"] == ex["correlation_id"] and kid["trigger"]["kind"] == "subflow"


def test_run_workflow_action_and_loop_prevention(admin: ApiClient, dispatched: list[Any]) -> None:
    target = create(admin, manual_graph([node("x", "transform.template", template="hi")], [("start", "x")]),
                    name="Target", enable=False)  # fmt: skip
    fire = create(admin, manual_graph([node("go", "action.flow.run_workflow", workflow_id=target["id"],
                                            inputs={"a": 1})], [("start", "go")]))  # fmt: skip
    ex = run(admin, fire["id"], dispatched)
    assert ex["state"] == "completed" and steps(ex)["go"]["output"]["state"] in ("running", "completed")
    # a workflow running itself is a loop
    me = admin.post(f"{FLOW}/workflows", json={"name": "Self", "scope": "personal",
                                                "graph": manual_graph([], [])}).json()  # fmt: skip
    g = manual_graph(
        [node("go", "action.flow.run_workflow", workflow_id=me["id"], wait=True)], [("start", "go")]
    )
    r = admin.put(f"{FLOW}/workflows/{me['id']}/draft", json={"graph": g, "revision": me["draft_revision"]})
    assert r.status_code == 200
    assert admin.post(f"{FLOW}/workflows/{me['id']}/publish").status_code == 200
    ex = run(admin, me["id"], dispatched)
    assert ex["state"] == "failed" and ex["reason"] == "loop_prevented"


def test_retries_with_backoff(admin: ApiClient, dispatched: list[Any]) -> None:
    g = manual_graph([node("flaky", "test.flaky", fail_times=2, retry={"attempts": 3, "backoff_s": 10})],
                     [("start", "flaky")])  # fmt: skip
    wf = create(admin, g)
    ex = run(admin, wf["id"], dispatched)
    assert ex["state"] == "waiting"
    flaky = steps(ex)["flaky"]
    assert flaky["retrying"] and flaky["error"]["code"] == "boom" and flaky["attempt"] == 1
    with session_scope() as db:
        step = db.scalar(
            select(FlowStep).where(FlowStep.execution_id == uuid.UUID(ex["id"]), FlowStep.node_id == "flaky")
        )
        assert step is not None and step.wake_at is not None
        assert 5 <= (step.wake_at - utcnow()).total_seconds() <= 11
    _expire_waits(ex["id"])
    engine.wake_due()
    drain(dispatched)
    with session_scope() as db:
        step = db.scalar(
            select(FlowStep).where(FlowStep.execution_id == uuid.UUID(ex["id"]), FlowStep.node_id == "flaky")
        )
        assert step is not None and step.wake_at is not None and step.attempt == 2
        assert 15 <= (step.wake_at - utcnow()).total_seconds() <= 21  # doubled
    _expire_waits(ex["id"])
    engine.wake_due()
    drain(dispatched)
    ex = execution(admin, ex["id"])
    assert ex["state"] == "completed" and steps(ex)["flaky"]["attempt"] == 3
    assert steps(ex)["flaky"]["output"] == {"calls": 3}


def test_failures_follow_the_error_port_or_fail_the_run(admin: ApiClient, dispatched: list[Any]) -> None:
    handled = create(admin, manual_graph(
        [node("flaky", "test.flaky", fail_times=9), node("oops", "transform.template", template="{{nodes.flaky.error.code}}"),
         node("next", "transform.template", template="next")],
        [("start", "flaky"), ("flaky", "oops", "error"), ("flaky", "next")]), name="Handled")  # fmt: skip
    ex = run(admin, handled["id"], dispatched)
    assert ex["state"] == "partial"
    by = steps(ex)
    assert by["flaky"]["state"] == "failed" and by["flaky"]["handled"]
    assert by["oops"]["output"] == {"text": "boom"} and by["next"]["state"] == "skipped"
    assert ex["steps_failed"] == 1

    failing = create(admin, manual_graph([node("flaky", "test.flaky", fail_times=9),
                                          node("next", "transform.template", template="x")],
                                         [("start", "flaky"), ("flaky", "next")]), name="Failing")  # fmt: skip
    ex = run(admin, failing["id"], dispatched)
    assert ex["state"] == "failed" and ex["reason"] == "boom"
    assert steps(ex)["flaky"]["error"] == {"code": "boom", "message": "failure 1"}


def test_on_failure_continue_lets_other_branches_finish(admin: ApiClient, dispatched: list[Any]) -> None:
    wf = create(admin, manual_graph([node("flaky", "test.flaky", fail_times=9), node("other", "transform.template",
                                                                                   template="fine")],
                                    [("start", "flaky"), ("start", "other")]), options={"on_failure": "continue"})  # fmt: skip
    ex = run(admin, wf["id"], dispatched)
    assert ex["state"] == "partial" and steps(ex)["other"]["state"] == "completed"


def test_cancel_stops_waiting_steps(admin: ApiClient, dispatched: list[Any]) -> None:
    wf = create(admin, manual_graph([node("pause", "logic.wait", duration=3600)], [("start", "pause")]))
    ex = run(admin, wf["id"], dispatched)
    r = admin.post(f"{FLOW}/executions/{ex['id']}/cancel")
    assert r.status_code == 200 and r.json()["state"] == "cancelled"
    assert steps(r.json())["pause"]["state"] == "cancelled"
    _expire_waits(ex["id"])
    assert engine.wake_due() == 0


def test_lease_recovery(admin: ApiClient, dispatched: list[Any]) -> None:
    wf = create(admin, manual_graph([node("a", "transform.template", template="a"), node("f", "test.fragile")],
                                    [("start", "a"), ("start", "f")]), options={"on_failure": "continue"})  # fmt: skip
    ex = run(admin, wf["id"], dispatched, settle=False)
    tasks = [k for n, k in dispatched if n == "flow.step"]
    dispatched.clear()
    for task in tasks:  # claimed, then the worker "dies"
        assert engine._claim(uuid.UUID(task["step_id"])) is not None
    with session_scope() as db:
        db.execute(update(FlowStep).where(FlowStep.execution_id == uuid.UUID(ex["id"]), FlowStep.state == "running")
                   .values(lease_until=utcnow() - timedelta(seconds=1)))  # fmt: skip
    counts = engine.recover()
    assert counts["rerun"] == 1 and counts["interrupted"] == 1
    drain(dispatched)
    ex = execution(admin, ex["id"])
    by = steps(ex)
    assert by["a"]["state"] == "completed"
    assert by["f"]["state"] == "failed" and by["f"]["error"]["code"] == "interrupted"
    assert ex["state"] == "partial"


def test_lost_pending_steps_are_sent_again(admin: ApiClient, dispatched: list[Any]) -> None:
    wf = create(admin, manual_graph([node("a", "transform.template", template="a")], [("start", "a")]))
    ex = run(admin, wf["id"], dispatched, settle=False)
    dispatched.clear()  # the broker lost them
    with session_scope() as db:
        db.execute(update(FlowStep).where(FlowStep.execution_id == uuid.UUID(ex["id"]))
                   .values(created_at=utcnow() - timedelta(minutes=10), state_data={}))  # fmt: skip
    assert engine.recover()["resent"] == 1
    drain(dispatched)
    assert execution(admin, ex["id"])["state"] == "completed"


def test_stop_ends_the_run(admin: ApiClient, dispatched: list[Any]) -> None:
    wf = create(admin, manual_graph(
        [node("halt", "logic.stop", outcome="failed", message="nope {{trigger.input.why}}"),
         node("slow", "logic.wait", duration=600)],
        [("start", "halt"), ("start", "slow")]))  # fmt: skip
    ex = run(admin, wf["id"], dispatched, input={"why": "here"})
    assert ex["state"] == "failed" and ex["reason"] == "stopped: nope here"
    assert steps(ex)["slow"]["state"] in ("cancelled", "pending")


def test_action_limit(admin: ApiClient, dispatched: list[Any]) -> None:
    wf = create(admin, manual_graph([node("n1", "action.notify.in_app", title="one"),
                                     node("n2", "action.notify.in_app", title="two")],
                                    [("start", "n1"), ("n1", "n2")]), options={"max_actions": 1})  # fmt: skip
    ex = run(admin, wf["id"], dispatched)
    assert ex["state"] == "failed" and ex["reason"] == "limit_reached:actions"


def test_timeout(admin: ApiClient, dispatched: list[Any]) -> None:
    wf = create(admin, manual_graph([node("a", "transform.template", template="a")], [("start", "a")]),
                options={"timeout_minutes": 1})  # fmt: skip
    ex = run(admin, wf["id"], dispatched, settle=False)
    with session_scope() as db:
        db.execute(update(FlowExecution).where(FlowExecution.id == uuid.UUID(ex["id"]))
                   .values(running_since=utcnow() - timedelta(minutes=5)))  # fmt: skip
    drain(dispatched)
    ex = execution(admin, ex["id"])
    assert ex["state"] == "timed_out" and ex["reason"] == "limit_reached:minutes"


def test_dry_run_simulates_actions(admin: ApiClient, dispatched: list[Any], db: Session) -> None:
    g = manual_graph(
        [node("note", "action.notify.in_app", title="Hello {{trigger.input.name}}"),
         node("pause", "logic.wait", duration=3600),
         node("ask", "logic.approval", message="ok?", approvers="permission", permission="flow.manage"),
         node("yes", "transform.template", template="approved"), node("no", "transform.template", template="rejected")],
        [("start", "note"), ("note", "pause"), ("pause", "ask"), ("ask", "yes", "approved"), ("ask", "no", "rejected")],
    )  # fmt: skip
    wf = create(admin, g, publish=False, enable=False)
    r = admin.post(f"{FLOW}/workflows/{wf['id']}/test",
                   json={"sample": {"payload": {"input": {"name": "Sam"}}}, "approvals": "rejected"})  # fmt: skip
    assert r.status_code == 200, r.text
    assert r.json()["test"] is True and r.json()["version"] == 0
    drain(dispatched)
    ex = execution(admin, r.json()["id"])
    assert ex["state"] == "completed", ex
    by = steps(ex)
    assert by["note"]["simulated"] and by["note"]["output"]["would"] == "Notify you: “Hello Sam”"
    assert by["pause"]["output"]["skipped_in_test"] is True
    assert by["ask"]["port"] == "rejected" and by["yes"]["state"] == "skipped"
    assert db.scalar(select(Notification).where(Notification.category == "flow")) is None
    # test runs never count: no consecutive failures, no rate limits
    assert admin.get(f"{FLOW}/workflows/{wf['id']}").json()["runs_24h"] == 0


def test_nested_for_each(admin: ApiClient, dispatched: list[Any]) -> None:
    g = manual_graph(
        [
            node("outer", "logic.foreach", items="{{trigger.input.groups}}"),
            node("inner", "logic.foreach", items="{{item}}", max_concurrency=3),
            node("each", "transform.math", operation="multiply", a="{{item}}", b=10),
            node("sum", "transform.math", operation="max", a="{{nodes.inner.results | length}}", b=0),
        ],
        [("start", "outer"), ("outer", "inner", "item"), ("inner", "each", "item"), ("inner", "sum", "done")],
    )  # fmt: skip
    ex = run(admin, create(admin, g)["id"], dispatched, input={"groups": [[1, 2], [3], []]})
    assert ex["state"] == "completed", ex
    by = steps(ex)
    assert by["each@outer:0/inner:1"]["output"] == {"value": 20}
    assert by["inner@outer:2"]["output"] == {"results": [], "count": 0}
    assert by["outer"]["output"]["results"] == [{"value": 2}, {"value": 1}, {"value": 0}]


def test_switch_case_forms(admin: ApiClient, dispatched: list[Any]) -> None:
    cases = [
        {
            "key": "long",
            "label": "Long",
            "condition": {"field": "expr:trigger.input.length", "op": "gt", "value": 300},
        },
        {"key": "rock", "label": "Rock", "value": "Rock"},
    ]
    g = manual_graph(
        [node("route", "logic.switch", value="{{trigger.input.genre}}", cases=cases),
         node("a", "transform.template", template="long"), node("b", "transform.template", template="rock"),
         node("c", "transform.template", template="other"),
         node("keys", "logic.switch", value="{{trigger.input.genre}}", cases=["Pop", "Rock"]),
         node("pop", "transform.template", template="pop")],
        [("start", "route"), ("route", "a", "case:long"), ("route", "b", "case:rock"), ("route", "c", "default"),
         ("start", "keys"), ("keys", "pop", "case:Pop")],
    )  # fmt: skip
    wf = create(admin, g)
    catalogue_ports = admin.post(f"{FLOW}/workflows/{wf['id']}/validate", json={"graph": g}).json()
    assert catalogue_ports["errors"] == []
    by = steps(run(admin, wf["id"], dispatched, input={"genre": "rock", "length": 100}))
    assert (
        by["route"]["port"] == "case:rock"
        and by["a"]["state"] == "skipped"
        and by["b"]["state"] == "completed"
    )
    assert by["keys"]["port"] == "case:Rock" and by["pop"]["state"] == "skipped"
    by = steps(run(admin, wf["id"], dispatched, input={"genre": "rock", "length": 400}))
    assert by["route"]["port"] == "case:long"
    by = steps(run(admin, wf["id"], dispatched, input={"genre": "jazz", "length": 1}))
    assert by["route"]["port"] == "default" and by["keys"]["port"] == "default"
