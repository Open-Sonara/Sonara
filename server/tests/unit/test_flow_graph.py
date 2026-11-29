"""Sonara Flow graph validation (schema 1) and the trigger schedule's next-run computation."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from sonara.services.flow import graph as graphs
from sonara.services.flow import schedule
from tests.integration.flow_helpers import graph, manual_graph, node


def messages(g: dict[str, Any], scope: str = "personal", **kw: Any) -> tuple[list[str], list[str]]:
    result = graphs.validate(g, scope=scope, **kw)
    return [p["message"] for p in result["errors"]], [p["message"] for p in result["warnings"]]


def test_a_good_graph_has_no_problems() -> None:
    g = manual_graph(
        [node("say", "transform.template", template="Hi {{ trigger.input.name }}")], [("start", "say")]
    )
    assert graphs.validate(g, scope="personal") == {"errors": [], "warnings": []}


def test_structure_errors() -> None:
    errors, _ = messages(graph([node("say", "transform.template", template="x")], []))
    assert "Add a trigger: every workflow starts with one." in errors
    errors, _ = messages(manual_graph([node("a", "transform.template", template="x"),
                                       node("b", "transform.template", template="x")],
                                      [("start", "a"), ("a", "b"), ("b", "a")]))  # fmt: skip
    assert any("form a loop" in e for e in errors)
    errors, _ = messages(manual_graph([node("x", "nope.unknown")], [("start", "x")]))
    assert "Unknown node type “nope.unknown”." in errors
    errors, warnings = messages(manual_graph([node("x", "module.some.thing")], [("start", "x")]))
    assert errors == [] and any("isn't installed" in w for w in warnings)
    errors, _ = messages(manual_graph([node("x", "module.some.thing")], [("start", "x")]), publish=True)
    assert any("isn't installed" in e for e in errors)
    errors, _ = messages(manual_graph([node("a", "transform.template", template="x")], [("a", "start")]))
    assert "Nothing can connect into a trigger." in errors
    errors, _ = messages(manual_graph([node("a", "logic.if", condition={"field": "track.title", "op": "exists"})],
                                      [("start", "a", "maybe")]))  # fmt: skip
    assert "“Run manually” has no output “maybe”." in errors
    bad_ids = graph([node("bad id!", "trigger.manual"), node("dup", "trigger.manual"), node("dup", "trigger.manual")],
                    [])  # fmt: skip
    errors, _ = messages(bad_ids)
    assert (
        "A node id must be 1-64 letters, digits, - or _." in errors and "Two nodes have the id dup." in errors
    )
    g = manual_graph([], [])
    g["edges"] = [
        {"id": "e1", "source": "start", "source_port": "out", "target": "ghost", "target_port": "in"}
    ]
    assert "A connection points to a node that doesn't exist." in messages(g)[0]


def test_limits() -> None:
    many = manual_graph([node(f"n{i}", "transform.template", template="x") for i in range(301)], [])
    assert "A workflow can have at most 300 nodes." in messages(many)[0]
    big = manual_graph([node("a", "transform.template", template="x" * 70_000)], [("start", "a")])
    assert "A node's configuration can be at most 64 KB." in messages(big)[0]
    huge = manual_graph([node(f"n{i}", "transform.template", template="x" * 60_000) for i in range(20)], [])
    assert "The graph is larger than 1024 KB." in messages(huge)[0]
    assert (
        messages({"schema": 2, "nodes": [], "edges": []})[0][0] == "Unknown graph schema; expected schema 1."
    )
    assert messages("nope")[0] == ["The graph must be an object."]  # type: ignore[arg-type]


def test_field_validation() -> None:
    g = manual_graph([
        node("a", "logic.foreach", items="{{ nodes.missing.items }}", max_concurrency=99),
        node("b", "logic.wait", duration="soon"),
        node("c", "logic.merge", mode="sometimes"),
        node("d", "transform.template", template="{{ a + }}"),
        node("e", "transform.pick", value="{{ trigger }}", path=5),
        node("f", "trigger.schedule", mode="cron", cron="nonsense"),
        node("g", "variable.set", name="1bad", value="x"),
        node("h", "logic.parallel", max_concurrency="{{ 3 }}"),
    ], [("start", "a"), ("start", "b"), ("start", "c"), ("start", "d"), ("start", "e"), ("start", "g"),
        ("start", "h")])  # fmt: skip
    result = graphs.validate(g, scope="personal")
    by_node = {(p["node_id"], p["field"]): p for p in result["errors"]}
    assert by_node[("a", "max_concurrency")]["message"] == "“Items at once” must be between 1 and 10."
    assert by_node[("b", "duration")]["message"] == "“Wait for” must be a duration."
    assert by_node[("c", "mode")]["message"] == "“Mode” must be one of the listed choices."
    assert by_node[("d", "template")]["position"] == 6
    assert by_node[("e", "path")]["message"] == "“Path” must be text."
    cron = [p["message"] for p in result["errors"] if p["node_id"] == "f"]
    assert "“Cron expression” isn't a valid cron expression." in cron
    assert ("g", "name") in by_node
    assert by_node[("h", "max_concurrency")]["message"] == "“Branches at once” doesn't take expressions."
    warnings = {(p["node_id"], p["field"]): p["message"] for p in result["warnings"]}
    assert warnings[("a", "items")] == "List refers to a node “missing” that doesn't exist."
    assert any("Connect what to do for each item" in m for m in warnings.values())


def test_required_fields_and_show_if() -> None:
    errors, _ = messages(manual_graph([node("a", "logic.if")], [("start", "a")]))
    assert "“Condition” is required." in errors
    approval = node("ask", "logic.approval", message="ok?", approvers="permission")
    assert messages(manual_graph([approval], [("start", "ask")]))[0] == []  # users hidden, so not required
    approval["config"]["approvers"] = "users"
    assert "Choose who decides." in messages(manual_graph([approval], [("start", "ask")]))[0]


def test_scopes_and_switch_ports() -> None:
    notify = node("n", "action.notify.in_app", title="x", recipient="permission")
    assert (
        "Only system workflows can notify other people."
        in messages(manual_graph([notify], [("start", "n")]))[0]
    )
    assert messages(manual_graph([notify], [("start", "n")]), scope="system")[0] == []
    switch = node("s", "logic.switch", value="{{ trigger.x }}", cases={"rock": "Rock"})
    after = node("t", "transform.template", template="x")
    ok = manual_graph([switch, after], [("start", "s"), ("s", "t", "case:rock")])
    assert messages(ok)[0] == []
    bad = manual_graph([switch, after], [("start", "s"), ("s", "t", "case:pop")])
    assert "“Switch” has no output “case:pop”." in messages(bad)[0]


def test_for_each_body_closure() -> None:
    g = manual_graph(
        [node("loop", "logic.foreach", items="{{ trigger.items }}"), node("inside", "transform.template", template="x"),
         node("outside", "transform.template", template="y")],
        [("start", "loop"), ("loop", "inside", "item"), ("start", "outside"), ("outside", "inside")],
    )  # fmt: skip
    assert "A node inside a For Each loop can only be connected from inside the loop." in messages(g)[0]
    structure = graphs.Graph.of(g)
    assert structure.loops == {"loop": {"inside"}}
    assert structure.enclosing_loops("inside") == ["loop"]


def test_warnings_for_unreachable_nodes_and_merge() -> None:
    g = manual_graph(
        [node("orphan", "transform.template", template="x"), node("m", "logic.merge"),
         node("a", "transform.template", template="x")],
        [("start", "m"), ("a", "orphan")],
    )  # fmt: skip
    _, warnings = messages(g)
    assert "Nothing connects into this node, so it never runs." in warnings
    assert "No trigger leads to this node, so it never runs." in warnings
    assert "Merge combines two or more branches; connect another one." in warnings


def test_variables() -> None:
    g = manual_graph([], [], variables=[{"name": "ok", "type": "text", "value": ""},
                                        {"name": "ok", "type": "text", "value": ""},
                                        {"name": "9no", "type": "text"}, {"name": "t", "type": "weird"}])  # fmt: skip
    errors, _ = messages(g)
    assert "Two variables are called ok." in errors
    assert "A variable name must start with a letter and use letters, digits and _." in errors
    assert "Variable t has an unknown type." in errors


def test_secrets_are_sealed_and_masked() -> None:
    g = graph([node("hook", "trigger.webhook", secret="topsecret")], [])
    sealed = graphs.seal_secrets(g, [])
    stored = sealed["nodes"][0]["config"]["secret"]
    assert graphs.is_encrypted(stored) and graphs.decrypt(stored) == "topsecret"
    masked = graphs.mask_secrets(sealed)
    assert masked is not None and masked["nodes"][0]["config"]["secret"] == "__set__"
    again = graphs.seal_secrets(masked, [sealed])
    assert again["nodes"][0]["config"]["secret"] == stored
    stripped = graphs.mask_secrets(sealed, strip=True)
    assert stripped is not None and stripped["nodes"][0]["config"]["secret"] is None
    assert graphs.secret_values(sealed) == ["topsecret"]


UTC_NOON = datetime(2026, 3, 28, 12, 0, tzinfo=UTC)  # a Saturday, the day before Europe's clocks change


@pytest.mark.parametrize(
    ("config", "expected"),
    [
        ({"mode": "hourly", "minute": 15}, datetime(2026, 3, 28, 12, 15, tzinfo=UTC)),
        ({"mode": "daily", "time": "08:00"}, datetime(2026, 3, 29, 8, 0, tzinfo=UTC)),
        ({"mode": "daily", "time": "13:30"}, datetime(2026, 3, 28, 13, 30, tzinfo=UTC)),
        # 08:00 in Berlin on the day summer time starts is 06:00 UTC
        (
            {"mode": "daily", "time": "08:00", "timezone": "Europe/Berlin"},
            datetime(2026, 3, 29, 6, 0, tzinfo=UTC),
        ),
        (
            {"mode": "weekly", "time": "09:00", "days": ["mon", "wed"]},
            datetime(2026, 3, 30, 9, 0, tzinfo=UTC),
        ),
        ({"mode": "monthly", "day_of_month": 31, "time": "00:00"}, datetime(2026, 3, 31, 0, 0, tzinfo=UTC)),
        ({"mode": "cron", "cron": "0 6 * * 1-5"}, datetime(2026, 3, 30, 6, 0, tzinfo=UTC)),
        ({"mode": "once", "at": "2026-04-01T10:00:00Z"}, datetime(2026, 4, 1, 10, 0, tzinfo=UTC)),
        ({"mode": "once", "at": "2026-01-01T10:00:00Z"}, None),
    ],
)
def test_next_run(config: dict[str, Any], expected: datetime | None) -> None:
    assert schedule.next_run(config, UTC_NOON) == expected


def test_monthly_short_months_and_interval_catch_up() -> None:
    feb = schedule.next_run({"mode": "monthly", "day_of_month": 31, "time": "08:00"},
                            datetime(2026, 2, 2, tzinfo=UTC))  # fmt: skip
    assert feb == datetime(2026, 2, 28, 8, 0, tzinfo=UTC)
    anchor = datetime(2026, 1, 1, tzinfo=UTC)
    after = anchor + timedelta(minutes=47)
    assert schedule.next_run({"mode": "interval", "every_minutes": 15}, after, anchor=anchor) == anchor + timedelta(
        minutes=60)  # fmt: skip
    once_local = schedule.next_run(
        {"mode": "once", "at": "2026-04-01T10:00", "timezone": "Europe/Berlin"}, UTC_NOON
    )
    assert once_local == datetime(2026, 4, 1, 10, 0, tzinfo=ZoneInfo("Europe/Berlin"))


def test_schedule_problems_and_descriptions() -> None:
    assert schedule.problems({"mode": "daily", "time": "25:00"}) == [("time", "Enter a time like 08:00.")]
    assert schedule.problems({"mode": "weekly", "days": []})[0][0] == "days"
    assert schedule.problems({"mode": "cron", "cron": "* * * * * *"})[0][0] == "cron"
    assert schedule.problems({"mode": "daily", "timezone": "Mars/Olympus"})[0][0] == "timezone"
    assert (
        schedule.describe({"mode": "weekly", "days": ["wed", "mon"], "time": "07:05"})
        == "Weekly on Mon, Wed at 07:05"
    )
    assert schedule.describe({"mode": "interval", "every_minutes": 1}) == "Every 1 minute"
