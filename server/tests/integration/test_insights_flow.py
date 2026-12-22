"""Sonara Insights in workflows (Phase 43, builder IG; decisions §16): reports as triggers and as steps with their numbers for
the steps behind them, snapshots, files, conditions on numbers; whose rights count, what a workflow's run says about
somebody's listening (nothing), limits, trying again, test runs and no loops."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, func, select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import (
    FlowExecution,
    FlowStep,
    Genre,
    InsightsExport,
    InsightsReport,
    InsightsReportRun,
    Notification,
    Playlist,
    PlaylistEntry,
    Role,
    RolePermission,
    Track,
    User,
)
from sonara.services import hooks
from sonara.services.flow import engine as flow_engine
from sonara.services.insights import dashboards, exports, flow, outside, report_runs, reports
from sonara.services.insights.query import datasets, engine
from sonara.services.insights.query.datasets import Dimension
from tests import insights_helpers as h
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import action_graph, dry_run, make_user
from tests.integration.flow_helpers import create, drain, execution, graph, node, run, steps

pytestmark = pytest.mark.integration

FLOW = "/api/v1/flow"
Queue = list[tuple[str, dict[str, Any]]]
Person = tuple[ApiClient, User]


def _day(ago: int) -> Any:
    return utcnow().date() - timedelta(days=ago)


@pytest.fixture
def numbers() -> Iterator[h.Facts]:
    """In the last 30 days 25 plays (20 red, 5 blue), in the 30 before them 20."""
    with h.facts(h.Fact(_day(3), "red", 20), h.Fact(_day(5), "blue", 5), h.Fact(_day(40), "red", 20)) as ds:
        yield ds


@pytest.fixture
def server_numbers() -> Iterator[h.Facts]:
    """Ten things of the server in the last 30 days: ``secret`` is 70 (seven each)."""
    with h.facts(h.Fact(_day(2), "red", 10, who="server"), admin=True) as ds:
        yield ds


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture
def ana(admin: ApiClient, client: TestClient, db: Session) -> Person:
    api, _ = make_user(admin, client, "ana")
    return api, who(db, "ana")


def who(db: Session, name: str) -> User:
    return db.scalars(select(User).where(User.username == name)).one()


class Songs(h.Facts):
    """Plays of tracks: the color is the track."""

    key = "test_songs"
    dimensions = (*h.Facts.dimensions, Dimension("track", "Track", "entity", entity="track", subject="music"))

    def _ids(self, ctx: Any, fact: h.Fact, key: str) -> tuple[str | None, ...]:
        return super()._ids(ctx, fact, "color" if key == "track" else key)


@pytest.fixture
def songs(db: Session) -> Iterator[tuple[Songs, h.Library]]:
    """In the last 30 days five plays of Alpha 1, three of Beta 1 and two of Delta 1."""
    music = h.small_library(db)
    db.commit()
    ds = Songs(
        [
            h.Fact(_day(2), str(music[title].id), n)
            for title, n in (("Beta 1", 3), ("Alpha 1", 5), ("Delta 1", 2))
        ]
    )
    datasets.load()
    datasets.register(ds)
    yield ds, music
    datasets.unregister(ds.key)


TOTAL_SONGS = {
    "id": "total",
    "type": "stat",
    "title": "Plays",
    "query": {"dataset": "test_songs", "metrics": ["plays"]},
}
TOP_SONGS = {"id": "songs", "type": "table", "title": "Top tracks",
             "query": {"dataset": "test_songs", "metrics": ["plays"], "dimensions": ["track"], "limit": 100}}  # fmt: skip
TOTAL = {"id": "total", "type": "stat", "title": "Plays",
         "query": {"dataset": "test_facts", "metrics": ["plays", "time"]}}  # fmt: skip
COLORS = {"id": "colors", "type": "bar", "title": "Colors",
          "query": {"dataset": "test_facts", "metrics": ["plays"], "dimensions": ["color"]}}  # fmt: skip
SERVER = {"id": "server", "type": "stat", "title": "Server",
          "query": {"dataset": "test_admin", "metrics": ["secret"]}}  # fmt: skip


def a_report(
    db: Session, user: User, *widgets: dict[str, Any], name: str = "My secret pleasures"
) -> InsightsReport:
    config = {
        "widgets": list(widgets) or [TOTAL, COLORS],
        "period": {"preset": "last_30"},
        "compare": "previous",
    }
    row = reports.create(engine.context(db, user), name=name, config=config)
    db.commit()
    return row


def a_run(
    db: Session, user: User, report: InsightsReport, dispatched: Queue, **how: Any
) -> InsightsReportRun:
    made = report_runs.start(db, user, report, **how).run
    db.commit()
    h.run_jobs_inline(dispatched)
    db.refresh(made)
    assert made.status == "ready", made.error
    return made


def a_dashboard(db: Session, user: User, *widgets: dict[str, Any]) -> Any:
    config = {"sections": [{"title": "", "widgets": list(widgets)}], "period": {"preset": "last_30"}}
    row = dashboards.create(engine.context(db, user), name="Mornings", config=config)
    db.commit()
    return row


def settled(api: ApiClient, started: dict[str, Any], dispatched: Queue) -> dict[str, dict[str, Any]]:
    """The steps of a workflow's run once the jobs it waits for are done (under "": the run)."""
    found = started
    for _ in range(4):
        h.run_jobs_inline(dispatched)
        with session_scope() as db:
            db.execute(update(FlowStep).where(FlowStep.state == "waiting", FlowStep.wake_at.isnot(None))
                       .values(wake_at=utcnow() - timedelta(seconds=1)))  # fmt: skip
        flow_engine.wake_due()
        drain(dispatched)
        found = execution(api, started["id"])
        if found["state"] not in ("running", "waiting", "pending"):
            return {**steps(found), "": found}
    raise AssertionError(found)


def act(
    api: ApiClient, dispatched: Queue, which: str, *, scope: str = "personal", **config: Any
) -> dict[str, Any]:
    wf = create(api, action_graph(f"action.insights.{which}", **config), scope=scope)
    return settled(api, run(api, wf["id"], dispatched), dispatched)["act"]


def refused(api: ApiClient, scope: str, which: str, **config: Any) -> str:
    """What publishing a workflow with this step says."""
    made = api.post(f"{FLOW}/workflows", json={"name": "x", "scope": scope,
                                               "graph": action_graph(f"action.insights.{which}", **config)})  # fmt: skip
    assert made.status_code == 201, made.text
    r = api.post(f"{FLOW}/workflows/{made.json()['id']}/publish")
    assert r.status_code == 422, r.text
    return str(r.text)


def runs_of(db: Session, report: InsightsReport) -> list[InsightsReportRun]:
    db.expire_all()
    return list(db.scalars(select(InsightsReportRun).where(InsightsReportRun.report_id == report.id)
                           .order_by(InsightsReportRun.created_at)))  # fmt: skip


# --- a report as a step --------------------------------------------------------------------------------------------------


def test_the_next_steps_have_the_numbers_and_the_runs_record_has_none(
    admin: ApiClient, ana: Person, numbers: h.Facts, db: Session, dispatched: Queue
) -> None:
    api, me = ana
    report = a_report(db, me)
    expected = {"total.plays": 25, "total.plays_before": 20, "total.plays_change": 5, "total.plays_percent": 25,
                "colors.rows": 2, "widgets.total.time": 25_000}  # fmt: skip
    tree = {"all": [{"field": f"expr:nodes.make.report.{k}", "op": "eq", "value": v} for k, v in expected.items()]
            + [{"field": "expr:nodes.make.report.total.nothing", "op": "not_exists"}]}  # fmt: skip
    wf = create(api, graph(
        [node("start", "trigger.manual"), node("make", "action.insights.run_report", report_id=str(report.id)),
         node("if", "logic.if", condition=tree), node("link", "transform.template", template="{{nodes.make.url}}")],
        [("start", "make"), ("make", "if"), ("if", "link", "true")]))  # fmt: skip
    found = settled(api, run(api, wf["id"], dispatched), dispatched)
    assert found[""]["state"] == "completed", found
    (made,) = runs_of(db, report)
    assert found["make"]["output"] == {
        "status": "ready", "run_id": str(made.id), "report_id": str(report.id), "warnings": 0, "currency": None,
        "url": f"/insights/reports/{report.id}?run={made.id}"}  # fmt: skip
    assert found["if"]["output"] == {"result": True} and str(made.id) in str(found["link"]["output"])
    assert (
        made.origin["by"] == "flow" and not db.scalars(select(Notification)).all()
    )  # nobody asked to be told
    # people who may open every workflow's runs see that a report was made: no number, not even what it is called
    seen = json.dumps(admin.get(f"{FLOW}/executions/{found['']['id']}").json()["steps"])
    stored = db.scalars(select(FlowStep).where(FlowStep.execution_id == uuid.UUID(found[""]["id"]))).all()
    for text in (seen, json.dumps([[s.output, s.state_data] for s in stored])):
        # 25000 as a number of its own, not the microseconds of a time (".125000")
        assert (
            "pleasures" not in text and not re.search(r"(?<![\d.])25000(?!\d)", text) and '"plays' not in text
        )


def test_only_ones_own_reports(
    admin: ApiClient, ana: Person, numbers: h.Facts, db: Session, dispatched: Queue
) -> None:
    """The administrator's workflow, too, gets nothing of Ana's: not her report, not a run of it."""
    _, me = ana
    report = a_report(db, me)
    made = a_run(db, me, report, dispatched)
    for which, config in (
        ("run_report", {"report_id": str(report.id)}),
        ("export", {"run_id": str(made.id)}),
    ):
        step = act(admin, dispatched, which, **config)
        assert (step["state"], step["error"]["code"]) == ("failed", "not_found"), step
    wf = create(admin, graph([node("start", "trigger.manual"),
                              node("if", "condition.insights.report_number", run_id="{{trigger.input.run_id}}",
                                   widget="total", metric="plays", amount=1)], [("start", "if")]))  # fmt: skip
    found = steps(run(admin, wf["id"], dispatched, input={"run_id": str(made.id)}))
    assert found["if"]["error"]["code"] == "not_found" and len(runs_of(db, report)) == 1
    assert (
        flow.run_values(db, made.id, who(db, "admin")) is None and flow.run_values(db, made.id, None) is None
    )
    assert flow.run_values(db, uuid.uuid4(), me) is None


def test_without_the_permission_or_with_insights_off(
    admin: ApiClient, ana: Person, numbers: h.Facts, db: Session, dispatched: Queue
) -> None:
    api, me = ana
    report = a_report(db, me)
    made = a_run(db, me, report, dispatched)
    wf = create(api, action_graph("action.insights.run_report", report_id=str(report.id), wait=False))

    def code() -> str:
        return str(steps(run(api, wf["id"], dispatched))["act"]["error"]["code"])

    h.set_preferences(db, me, enabled=False)
    assert code() == "insights_disabled" and flow.run_values(db, made.id, me) is None
    h.set_preferences(db, me, enabled=True)
    h.set_settings(db, enabled=False)
    assert code() == "insights_disabled" and flow.run_values(db, made.id, me) is None
    h.set_settings(db, enabled=True)
    role = db.scalars(
        select(Role.id).where(Role.code == "user")
    ).one()  # the permission goes while the workflow is on
    db.execute(delete(RolePermission).where(RolePermission.role_id == role, RolePermission.permission_code == "insights.use"))  # fmt: skip
    db.commit()
    try:
        assert code() == "permission_missing" and len(runs_of(db, report)) == 1
    finally:  # roles stay from one test to the next
        db.add(RolePermission(role_id=role, permission_code="insights.use"))
        db.commit()


def test_a_report_that_fails_fails_the_step(
    ana: Person, numbers: h.Facts, db: Session, dispatched: Queue
) -> None:
    api, me = ana
    report = a_report(db, me, TOTAL)
    gone = {
        **TOTAL,
        "query": {"dataset": "test_gone", "metrics": ["plays"]},
    }  # its module was removed, for example
    report.config = {**report.config, "widgets": [gone]}
    db.commit()
    wf = create(api, graph(
        [node("start", "trigger.manual"), node("make", "action.insights.run_report", report_id=str(report.id)),
         node("sorry", "transform.template", template="{{nodes.make.error.code}}")],
        [("start", "make"), ("make", "sorry", "error")]))  # fmt: skip
    found = settled(api, run(api, wf["id"], dispatched), dispatched)
    assert found["make"]["state"] == "failed" and [r.status for r in runs_of(db, report)] == ["failed"], (
        found["make"]
    )
    assert found["make"]["error"]["code"] in str(found["sorry"]["output"])


# --- how often ------------------------------------------------------------------------------------------------------------


def test_trying_a_step_again_makes_one_report(
    ana: Person, numbers: h.Facts, db: Session, dispatched: Queue, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It breaks behind the report's creation, before the step is recorded: nothing is left over, the next try makes it."""
    api, me = ana
    report = a_report(db, me)
    real, broken = flow_engine._complete, []

    def breaks(session: Session, execution_id: uuid.UUID, step_id: uuid.UUID, *rest: Any) -> None:
        step = session.get(FlowStep, step_id)
        if step is not None and step.node_id == "act" and not broken:
            broken.append(len(list(session.scalars(select(InsightsReportRun)))))
            raise RuntimeError("the cable was pulled")
        real(session, execution_id, step_id, *rest)

    monkeypatch.setattr(flow_engine, "_complete", breaks)
    wf = create(api, action_graph("action.insights.run_report", report_id=str(report.id), wait=False,
                                  retry={"attempts": 2, "backoff_s": 1}))  # fmt: skip
    started = run(api, wf["id"], dispatched)
    assert broken == [1] and steps(started)["act"]["retrying"] and runs_of(db, report) == []
    found = settled(api, started, dispatched)
    assert found["act"]["state"] == "completed", found["act"]
    assert len(runs_of(db, report)) == 1


def test_the_daily_limit(
    admin: ApiClient, ana: Person, numbers: h.Facts, db: Session, dispatched: Queue
) -> None:
    api, me = ana
    report = a_report(db, me)
    made = a_run(db, me, report, dispatched)
    g = graph([node("start", "trigger.manual"),
               node("a", "action.insights.run_report", report_id=str(report.id), wait=False),
               node("b", "action.insights.export", run_id=str(made.id), format="json")],
              [("start", "a"), ("a", "b")])  # fmt: skip
    body = {"name": "x", "scope": "personal", "graph": g, "options": {"daily_insights": 26}}
    r = api.post(f"{FLOW}/workflows", json=body)  # 25 is the server's
    assert r.status_code == 403 and r.json()["error"]["details"]["fields"] == ["daily_insights"]
    wf = create(api, g, options={"daily_insights": 1})
    found = settled(api, run(api, wf["id"], dispatched), dispatched)
    assert (
        found["a"]["state"] == "completed" and found["b"]["error"]["code"] == "limit_reached:daily_insights"
    )
    assert "Insights" in found["b"]["error"]["message"]
    # the server's own counts when a workflow says nothing
    settings = admin.get("/api/v1/settings/flow").json()
    assert settings["daily_insights"] == 25 and settings["daily_acquisitions"] == 25
    assert admin.put("/api/v1/settings/flow", json={**settings, "daily_insights": 0}).status_code == 200
    wf = create(api, action_graph("action.insights.run_report", report_id=str(report.id), wait=False))
    assert steps(run(api, wf["id"], dispatched))["act"]["error"]["code"] == "limit_reached:daily_insights"


def test_a_report_for_every_report_doesnt_go_round(
    ana: Person, numbers: h.Facts, db: Session, dispatched: Queue
) -> None:
    """A workflow makes a report whenever one is ready. Somebody makes one: there are two in the end, not two hundred."""
    api, me = ana
    report = a_report(db, me)
    make = node("act", "action.insights.run_report", report_id="{{trigger.report_id}}", wait=False)
    wf = create(api, graph([node("start", "trigger.insights.report_ready"), make], [("start", "act")]))

    def all_of_it() -> list[str]:
        for _ in range(5):
            drain(dispatched)
            h.run_jobs_inline(dispatched)
        db.expire_all()
        return list(db.scalars(select(FlowExecution.state).where(FlowExecution.workflow_id == uuid.UUID(wf["id"]))
                               .order_by(FlowExecution.created_at)))  # fmt: skip

    a_run(db, me, report, dispatched)
    assert all_of_it() == ["completed"] and len(runs_of(db, report)) == 2
    # also when the workflow asks for chains: the run that would start itself is skipped
    r = api.patch(f"{FLOW}/workflows/{wf['id']}", json={"options": {"chain_events": True}})
    assert r.status_code == 200, r.text
    a_run(db, me, report, dispatched)
    assert all_of_it() == ["completed", "completed", "skipped"] and len(runs_of(db, report)) == 4


# --- a report as a trigger ------------------------------------------------------------------------------------------------


def test_a_report_that_is_ready_starts_a_workflow_by_its_numbers(
    ana: Person, numbers: h.Facts, db: Session, dispatched: Queue
) -> None:
    api, me = ana
    both, colors = a_report(db, me), a_report(db, me, COLORS, name="Colors")

    def when(op: str) -> dict[str, Any]:
        only = {"field": "expr:report.total.plays", "op": op, "value": 25}
        return create(api, graph([node("start", "trigger.insights.report_ready", filter=only),
                                  node("say", "transform.template", template="{{report.title}} from {{report.from}}")],
                                 [("start", "say")]))  # fmt: skip

    enough, more = when("gte"), when("gt")
    for report in (
        both,
        colors,
    ):  # the second one doesn't have the number: what isn't known is never more than anything
        a_run(db, me, report, dispatched)
        drain(dispatched)
    db.expire_all()
    ran = [str(w) for w in db.scalars(select(FlowExecution.workflow_id))]
    assert ran == [enough["id"]] and more["id"] not in ran
    said = db.scalars(select(FlowStep).where(FlowStep.node_id == "say")).one()
    assert f"My secret pleasures from {_day(29).isoformat()}" in json.dumps(said.output)


def test_who_gets_a_report_has_it_in_their_workflow(
    admin: ApiClient, ana: Person, numbers: h.Facts, client: TestClient, db: Session, dispatched: Queue,
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    monkeypatch.setattr(
        outside, "DATASETS", frozenset({*outside.DATASETS, "test_facts"})
    )  # as if others may see it
    _, me = ana
    ben, ben_id = make_user(admin, client, "ben")
    cleo, _ = make_user(admin, client, "cleo")
    report = a_report(db, me)
    reports.add_recipient(engine.context(db, me), report.id, uuid.UUID(ben_id))
    db.commit()
    g = graph([node("start", "trigger.insights.report_ready"),
               node("if", "condition.insights.report_number", widget="total", metric="plays", operator="eq", amount=25)],
              [("start", "if")])  # fmt: skip
    of_ben, of_cleo = create(ben, g), create(cleo, g)
    a_run(db, me, report, dispatched, deliver=True)
    drain(dispatched)
    ran = [str(w) for w in db.scalars(select(FlowExecution.workflow_id))]
    assert ran == [of_ben["id"]] and of_cleo["id"] not in ran
    assert db.scalars(select(FlowStep).where(FlowStep.node_id == "if")).one().port == "true"


def test_a_workflow_shared_with_others_has_no_numbers(
    admin: ApiClient, ana: Person, numbers: h.Facts, client: TestClient, db: Session, dispatched: Queue
) -> None:
    """Ben may edit Ana's workflow, which acts as Ana: he could have it tell him what she listens to."""
    api, me = ana
    _, ben = make_user(admin, client, "ben")
    report = a_report(db, me)
    wf = create(api, graph([node("start", "trigger.insights.report_ready"),
                            node("say", "transform.template", template="{{report.total.plays}} {{trigger.report.title}}!")],
                           [("start", "say")]))  # fmt: skip
    for people, said in (([], "25 My secret pleasures!"), ([{"user_id": ben, "access": "edit"}], " !")):
        assert api.put(f"{FLOW}/workflows/{wf['id']}/shares", json=people).status_code == 200
        a_run(db, me, report, dispatched)
        drain(dispatched)
        db.expire_all()
        last = db.scalars(
            select(FlowStep).where(FlowStep.node_id == "say").order_by(FlowStep.created_at.desc())
        ).first()
        assert last is not None and said in last.output.values(), last.output
    assert "shared" in refused(api, "shared", "run_report", report_id=str(report.id))


@pytest.mark.parametrize(
    ("measure", "operator", "amount", "metric", "port"),
    [("value", "gt", 24, "plays", "true"), ("value", "gt", 25, "plays", "false"), ("change", "eq", 5, "plays", "true"),
     ("percent", "gte", 25.5, "plays", "false"), ("percent", "lte", 25, "plays", "true"),
     ("value", "lt", 1, "secret", "unknown"), ("value", "lt", 10**6, "hm", "unknown")],
)  # fmt: skip
def test_going_on_by_a_number(
    ana: Person, numbers: h.Facts, db: Session, dispatched: Queue, measure: str, operator: str, amount: float,
    metric: str, port: str,
) -> None:  # fmt: skip
    api, me = ana
    made = a_run(db, me, a_report(db, me), dispatched)
    look = node("if", "condition.insights.report_number", run_id=str(made.id), widget="total", metric=metric,
                measure=measure, operator=operator, amount=amount)  # fmt: skip
    wf = create(api, graph([node("start", "trigger.manual"), look], [("start", "if")]))
    step = steps(run(api, wf["id"], dispatched))["if"]
    assert step["port"] == port, step
    assert step["output"] == {
        "result": None if port == "unknown" else port == "true",
        "known": port != "unknown",
    }


def test_what_isnt_known_is_no_zero(ana: Person, db: Session, dispatched: Queue) -> None:
    """Five plays, ever: how much more that is in percent isn't known."""
    _, me = ana
    with h.facts(h.Fact(_day(1), "red", 5)):
        made = a_run(db, me, a_report(db, me), dispatched)
    values = flow.run_values(db, made.id, me)
    assert values is not None and values["total"]["plays"] == 5
    assert flow.number(values, "total", "plays", "percent") is None
    assert flow.number(values, "gone", "plays") is None and flow.number(None, "total", "plays") is None


# --- workflows of the whole server ------------------------------------------------------------------------------------------


def test_system_workflows_get_reports_about_the_server_alone(
    admin: ApiClient, ana: Person, numbers: h.Facts, server_numbers: h.Facts, db: Session, dispatched: Queue
) -> None:
    boss, (_, me) = who(db, "admin"), ana
    mixed = a_report(db, boss, SERVER, TOTAL, name="Both")
    alone = a_report(db, boss, SERVER, name="Server")
    own = a_report(db, me)
    assert (mixed.scope, alone.scope, own.scope) == ("administrative", "administrative", "personal")

    def system(which: str, person: User, **config: Any) -> dict[str, Any]:
        return act(admin, dispatched, which, scope="system", as_user=str(person.id), **config)

    for report, person in ((mixed, boss), (own, me)):
        step = system("run_report", person, report_id=str(report.id))
        assert (step["state"], step["error"]["code"]) == ("failed", "personal_data"), step
        assert runs_of(db, report) == []
    step = system("run_report", boss, report_id=str(alone.id))
    assert step["state"] == "completed", step
    made = uuid.UUID(step["output"]["run_id"])
    values = flow.run_values(db, made, None)
    assert values is not None and values["server"]["secret"] == 70 and values["id"] == str(made)
    # of a report with both, a system workflow's trigger has the server's part
    both = a_run(db, boss, mixed, dispatched)
    values, whole = flow.run_values(db, both.id, None), flow.run_values(db, both.id, boss)
    assert values is not None and set(values["widgets"]) == {"server"} and "total" not in values
    assert whole is not None and set(whole["widgets"]) == {"server", "total"}
    # files
    assert system("export", boss, run_id=str(both.id), format="json")["error"]["code"] == "personal_data"
    step = system("export", boss, run_id=str(made), format="json")
    assert step["state"] == "completed", step
    # it says for whom, and never takes somebody's history
    assert "person" in refused(admin, "system", "run_report", report_id=str(alone.id))
    assert "personal" in refused(
        admin, "system", "export", source="history", format="csv", as_user=str(me.id)
    )


def test_numbers_of_the_server_need_the_permission_when_they_are_read(
    ana: Person, server_numbers: h.Facts, db: Session, dispatched: Queue
) -> None:
    _, me = ana
    boss = who(db, "admin")
    made = a_run(db, boss, a_report(db, boss, SERVER), dispatched)
    db.execute(update(InsightsReportRun).where(InsightsReportRun.id == made.id).values(user_id=me.id))
    db.commit()
    db.expire_all()
    assert flow.run_values(db, made.id, me) is None  # hers now, but she may not see what the storage holds


# --- snapshots and files --------------------------------------------------------------------------------------------------


def test_keeping_a_dashboard_as_it_is_now(
    admin: ApiClient, ana: Person, numbers: h.Facts, db: Session, dispatched: Queue
) -> None:
    api, me = ana
    board = a_dashboard(db, me, TOTAL)
    step = act(api, dispatched, "dashboard_snapshot", dashboard_id=str(board.id), title="First", keep=True)
    assert step["state"] == "completed", step
    made = db.get(InsightsReportRun, uuid.UUID(step["output"]["run_id"]))
    assert made is not None and (made.title, made.keep, made.report_id) == ("First", True, None)
    assert step["output"]["dashboard_id"] == str(board.id) and "First" not in json.dumps(step["output"])
    numbers.facts.append(h.Fact(_day(1), "red", 100))  # it stays as it was
    values = flow.run_values(db, made.id, me)
    assert values is not None and values["total"]["plays"] == 25
    step = act(
        admin,
        dispatched,
        "dashboard_snapshot",
        scope="system",
        dashboard_id=str(board.id),
        as_user=str(me.id),
    )
    assert step["error"]["code"] == "personal_data"


def test_files(ana: Person, numbers: h.Facts, db: Session, dispatched: Queue) -> None:
    api, me = ana
    made = a_run(db, me, a_report(db, me), dispatched)
    step = act(api, dispatched, "export", run_id=str(made.id), format="csv", widget="colors")
    assert step["state"] == "completed", step
    assert set(step["output"]) == {"status", "export_id", "format", "size_bytes", "url"}
    file = uuid.UUID(step["output"]["export_id"])
    path, name, _ = exports.download(db, me, file)
    assert name.endswith(".csv") and path.stat().st_size == step["output"]["size_bytes"]
    lines = path.read_text("utf-8-sig").lower().splitlines()
    assert any("red" in line and "20" in line for line in lines) and any(
        "blue" in line and "5" in line for line in lines
    )
    with pytest.raises(Exception, match="not found"):
        exports.download(db, who(db, "admin"), file)
    # the notification comes from the job
    step = act(api, dispatched, "export", run_id=str(made.id), format="json", notify=True)
    assert step["state"] == "completed", step
    (told,) = db.scalars(select(Notification).where(Notification.user_id == me.id)).all()
    assert told.data["export_id"] == step["output"]["export_id"]
    # a dashboard as it is now, and the history
    board = a_dashboard(db, me, TOTAL)
    for config in ({"source": "dashboard", "dashboard_id": str(board.id), "format": "json"},
                   {"source": "history", "format": "jsonl", "period": "lifetime"}):  # fmt: skip
        step = act(api, dispatched, "export", **config)
        assert step["state"] == "completed", step
    # what can't be written is said while the workflow is made
    assert "widget" in refused(api, "personal", "export", format="png")
    assert "JSON Lines" in refused(api, "personal", "export", source="history", format="pdf")
    assert "Choose a dashboard" in refused(api, "personal", "export", source="dashboard")


def test_a_playlist_of_what_a_report_lists(
    admin: ApiClient, ana: Person, songs: tuple[Songs, h.Library], db: Session, dispatched: Queue
) -> None:
    api, me = ana
    ds, music = songs
    report = a_report(db, me, TOTAL_SONGS, TOP_SONGS)

    def made(step: dict[str, Any]) -> tuple[Playlist, list[str]]:
        assert step["state"] == "completed", step
        found = db.get(Playlist, uuid.UUID(step["output"]["playlist_id"]), populate_existing=True)
        assert found is not None
        titles = db.scalars(select(Track.title).join(PlaylistEntry, PlaylistEntry.track_id == Track.id)
                            .where(PlaylistEntry.playlist_id == found.id).order_by(PlaylistEntry.position))  # fmt: skip
        return found, list(titles)

    def put(**config: Any) -> dict[str, Any]:
        run_id = str(a_run(db, me, report, dispatched).id)
        return act(api, dispatched, "playlist_from_report", **{"run_id": run_id, "widget": "songs", **config})

    step = put(name="Most played", widget="")  # the first widget that lists tracks
    playlist, titles = made(step)
    assert titles == ["Alpha 1", "Beta 1", "Delta 1"]
    assert (playlist.name, playlist.owner_id, playlist.visibility) == ("Most played", me.id, "private")
    out = {k: step["output"][k] for k in ("created", "changed", "added", "without_file", "url")}
    assert out == {
        "created": True,
        "changed": True,
        "added": 3,
        "without_file": 0,
        "url": f"/playlists/{playlist.id}",
    }
    # the same playlist again, with what is most played then
    ds.facts.append(h.Fact(_day(1), str(music["Gamma 2"].id), 50))
    step = put(playlist_id=str(playlist.id), limit=2)
    assert made(step) == (playlist, ["Gamma 2", "Alpha 1"]) and step["output"]["created"] is False
    assert db.scalar(select(func.count()).select_from(Playlist)) == 1
    # nothing that can't be one, and nobody else's
    assert put(widget="total")["error"]["code"] == "no_recordings"
    assert put(widget="gone")["error"]["code"] == "not_found"
    assert put(playlist_id=str(uuid.uuid4()))["error"]["code"] == "not_found"
    theirs = Playlist(name="Not Ana's", owner_id=who(db, "admin").id, position="a0")
    ruled = Playlist(name="By rules", owner_id=me.id, kind="smart", position="a1")
    db.add_all([theirs, ruled])
    db.commit()
    assert put(playlist_id=str(theirs.id))["error"]["code"] == "not_found"
    assert put(playlist_id=str(ruled.id))["error"]["code"] == "not_fillable"
    step = dry_run(
        api, dispatched, "action.insights.playlist_from_report", run_id=str(runs_of(db, report)[0].id)
    )
    assert step["output"]["simulated"] and "Make a playlist" in step["output"]["would"]
    assert db.scalar(select(func.count()).select_from(Playlist)) == 3
    assert "system" in refused(admin, "system", "playlist_from_report")


def test_test_runs_make_nothing(ana: Person, numbers: h.Facts, db: Session, dispatched: Queue) -> None:
    api, me = ana
    report, board = a_report(db, me), a_dashboard(db, me, TOTAL)
    step = dry_run(api, dispatched, "action.insights.run_report", report_id=str(report.id))
    assert step["state"] == "completed" and step["output"]["simulated"], step
    assert "run_id" not in step["output"]  # there is none yet
    made = a_run(db, me, report, dispatched)
    # the last run stands in for the one it would make, so the steps behind it can be tried
    g = graph([node("start", "trigger.manual"), node("make", "action.insights.run_report", report_id=str(report.id)),
               node("if", "condition.insights.report_number", run_id="{{nodes.make.run_id}}", widget="total",
                    metric="plays", amount=24)], [("start", "make"), ("make", "if")])  # fmt: skip
    r = api.post(f"{FLOW}/workflows/{create(api, g, enable=False)['id']}/test", json={})
    drain(dispatched)
    found = steps(execution(api, r.json()["id"]))
    assert found["make"]["output"]["run_id"] == str(made.id) and found["if"]["port"] == "true", found
    for which, config in (("dashboard_snapshot", {"dashboard_id": str(board.id)}),
                          ("export", {"run_id": str(made.id), "format": "pdf"})):  # fmt: skip
        step = dry_run(api, dispatched, f"action.insights.{which}", **config)
        assert step["output"]["simulated"] and step["output"]["would"], step
    h.run_jobs_inline(dispatched)
    assert (
        len(runs_of(db, report)) == 1 and db.scalar(select(func.count()).select_from(InsightsReportRun)) == 1
    )
    assert db.scalar(select(func.count()).select_from(InsightsExport)) == 0


# --- the other events -----------------------------------------------------------------------------------------------------


def test_what_the_events_name(ana: Person, db: Session, dispatched: Queue) -> None:
    """A new genre, and a new favorite artist with the one before."""
    api, me = ana
    family = Genre(name="Night music", slug="night-music")
    db.add(family)
    db.flush()
    house = Genre(name="Very deep house", slug="very-deep-house", parent_id=family.id)
    db.add(house)
    db.commit()
    music = h.small_library(db)
    song, ((first, first_id), (second, second_id), *_) = music["Alpha 1"], music.artists.items()
    texts = {"genre_discovered": "{{genre.name}} ({{genre.family}}): {{track.title}}",
             "favorite_artist_changed": "{{artist.name}} after {{previous_artist.name}}"}  # fmt: skip
    for event, text in texts.items():
        create(api, graph([node("start", f"trigger.insights.{event}"), node("say", "transform.template", template=text)],
                          [("start", "say")]))  # fmt: skip
    hooks.emit(db, "insights.genre_discovered",
               {"genre_id": str(house.id), "track_id": str(song.id), "date": "2026-12-01"}, user_id=me.id)  # fmt: skip
    hooks.emit(db, "insights.favorite_artist_changed",
               {"artist_id": str(first_id), "previous_artist_id": str(second_id), "plays": 12}, user_id=me.id)  # fmt: skip
    db.commit()
    drain(dispatched)
    db.expire_all()
    said = json.dumps([s.output for s in db.scalars(select(FlowStep).where(FlowStep.node_id == "say"))])
    assert f"Very deep house (Night music): {song.title}" in said and f"{first} after {second}" in said


def test_the_editor_is_told_what_there_is(ana: Person) -> None:
    api, _ = ana
    found = {n["type"]: n for n in api.get(f"{FLOW}/nodes").json()["nodes"] if n["group"] == "Insights"}
    events = ("milestone_reached", "streak_reached", "favorite_artist_changed", "genre_discovered", "report_ready",
              "report_failed", "export_ready", "completeness_dropped")  # fmt: skip
    assert {t for t, n in found.items() if n["category"] == "trigger"} == {
        f"trigger.insights.{e}" for e in events
    }
    ready = {p["path"] for p in found["trigger.insights.report_ready"]["produces"]}
    assert {"run_id", "report_id", "warnings", "report.url", "report.currency", "report.widgets"} <= ready
    assert {p["path"] for p in found["trigger.insights.genre_discovered"]["produces"]} >= {
        "genre.name",
        "track.title",
    }
    make = found["action.insights.run_report"]
    assert (
        make["scopes"] == ["personal", "system"]
        and make["available"]
        and make["permission"] == "insights.use"
    )
    assert next(f for f in make["fields"] if f["key"] == "report_id")["type"] == "insights_report"
