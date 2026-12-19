"""Phase 43: what somebody listens to stays theirs in Sonara Flow, too. Who manages Flow may open, change and test everybody's
workflows, which act with their owners' rights, and runs workflows of the whole server: neither gives them the numbers of
somebody's reports or the events about their listening."""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import FlowStep, FlowTrigger, InsightsReportRun, User, UserTrackStatistics
from sonara.services import hooks
from sonara.services.insights import report_runs, reports
from sonara.services.insights.query import engine
from tests import insights_helpers as h
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import make_user
from tests.integration.flow_helpers import create, drain, execution, graph, node, steps

pytestmark = pytest.mark.integration

FLOW = "/api/v1/flow"
LISTENING = ("milestone_reached", "streak_reached", "favorite_artist_changed", "genre_discovered")
Queue = list[tuple[str, dict[str, Any]]]


@pytest.fixture
def numbers() -> Iterator[h.Facts]:
    with h.facts(h.Fact(utcnow().date() - timedelta(days=2), "red", 4321)) as ds:
        yield ds


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture
def ana(admin: ApiClient, client: TestClient, db: Session) -> tuple[ApiClient, User]:
    api, _ = make_user(admin, client, "ana")
    return api, db.scalars(select(User).where(User.username == "ana")).one()


def a_run(db: Session, user: User, dispatched: Queue) -> InsightsReportRun:
    widget = {
        "id": "total",
        "type": "stat",
        "title": "Plays",
        "query": {"dataset": "test_facts", "metrics": ["plays"]},
    }
    config = {"widgets": [widget], "period": {"preset": "last_30"}}
    report = reports.create(engine.context(db, user), name="My secret pleasures", config=config)
    db.commit()
    made = report_runs.start(db, user, report).run
    db.commit()
    h.run_jobs_inline(dispatched)
    db.refresh(made)
    assert made.status == "ready", made.error
    return made


def says(trigger: str, text: str) -> dict[str, Any]:
    return graph(
        [node("start", trigger), node("say", "transform.template", template=text)], [("start", "say")]
    )


def answer_of(
    api: ApiClient, workflow: str, dispatched: Queue, trigger: str, text: str, **payload: Any
) -> str:
    """What a test run of this graph in the workflow says."""
    r = api.post(
        f"{FLOW}/workflows/{workflow}/test",
        json={"graph": says(trigger, text), "sample": {"payload": payload}},
    )
    assert r.status_code == 200, r.text
    drain(dispatched)
    return json.dumps(steps(execution(api, r.json()["id"]))["say"]["output"])


def last_said(db: Session) -> str:
    db.expire_all()
    steps_ = db.scalars(
        select(FlowStep).where(FlowStep.node_id == "say").order_by(FlowStep.created_at.desc())
    )
    return json.dumps([s.output for s in steps_])


def republish(api: ApiClient, workflow: str, changed: dict[str, Any]) -> None:
    revision = api.get(f"{FLOW}/workflows/{workflow}").json()["draft_revision"]
    r = api.put(f"{FLOW}/workflows/{workflow}/draft", json={"graph": changed, "revision": revision})
    assert r.status_code == 200, r.text
    r = api.post(f"{FLOW}/workflows/{workflow}/publish")
    assert r.status_code == 200, r.text


def test_who_manages_flow_cant_have_a_report_read_out(
    admin: ApiClient, ana: tuple[ApiClient, User], numbers: h.Facts, db: Session, dispatched: Queue
) -> None:
    """Ana's workflow acts as Ana. Somebody who may change everybody's workflows tests a graph of their own in it, or publishes
    one, and would read those numbers in the run."""
    api, me = ana
    made, text = a_run(db, me, dispatched), "said {{trigger.report.total.plays}} {{trigger.report.title}}"
    wf = create(api, says("trigger.insights.report_ready", text))["id"]
    assert "4321 My secret" in answer_of(api, wf, dispatched, "trigger.manual", text, run_id=str(made.id))
    answer = answer_of(admin, wf, dispatched, "trigger.manual", text, run_id=str(made.id))
    assert "said" in answer and "4321" not in answer and "pleasures" not in answer

    asks = node(
        "say",
        "condition.insights.report_number",
        run_id=str(made.id),
        widget="total",
        metric="plays",
        amount=4000,
    )
    body = {
        "graph": graph([node("start", "trigger.manual"), asks], [("start", "say")]),
        "sample": {"payload": {}},
    }
    for by, state in ((api, "completed"), (admin, "failed")):  # nor a yes or no
        r = by.post(f"{FLOW}/workflows/{wf}/test", json=body)
        drain(dispatched)
        assert execution(by, r.json()["id"])["state"] == state

    a_run(db, me, dispatched)
    drain(dispatched)
    assert "4321 My secret" in last_said(db)  # the own workflow has them
    quiet = says("trigger.insights.report_ready", f"changed {text}")
    republish(admin, wf, quiet)
    a_run(db, me, dispatched)
    drain(dispatched)
    assert "changed said" in last_said(db) and "changed said 4321" not in last_said(db)
    republish(api, wf, says("trigger.insights.report_ready", f"mine {text}"))
    a_run(db, me, dispatched)
    drain(dispatched)
    assert "mine said 4321" in last_said(db)


def test_events_about_listening_stay_in_ones_own_workflows(
    admin: ApiClient, ana: tuple[ApiClient, User], db: Session, dispatched: Queue
) -> None:
    api, me = ana
    track = h.song(db, "Alpha", artist="One")
    artist = str(track.artist_links[0].artist_id)
    for event in LISTENING:
        for scope in ("system", "shared"):
            by = admin if scope == "system" else api
            wf = create(by, says(f"trigger.insights.{event}", "x"), scope=scope, publish=False, enable=False)
            refused = by.post(f"{FLOW}/workflows/{wf['id']}/publish")
            assert refused.status_code == 422 and scope in refused.text, refused.text

    def changes() -> str:
        payload = {"artist_id": artist, "previous_artist_id": None, "plays": 12}
        hooks.emit(db, "insights.favorite_artist_changed", payload, user_id=me.id)
        db.commit()
        drain(dispatched)
        return last_said(db)

    wf = create(api, says("trigger.insights.favorite_artist_changed", "{{artist.name}} now"))["id"]
    assert "One now" in changes()
    republish(admin, wf, says("trigger.insights.favorite_artist_changed", "{{artist.name}} for me"))
    assert "for me" not in changes()
    republish(api, wf, says("trigger.insights.favorite_artist_changed", "{{artist.name}} again"))
    assert "One again" in changes()


def test_a_system_workflow_from_before_gets_no_events_about_listening(
    admin: ApiClient, ana: tuple[ApiClient, User], db: Session, dispatched: Queue
) -> None:
    """What was stored past the check (an older version, a restore) gets nothing either."""
    _, me = ana
    create(admin, says("trigger.insights.report_failed", "heard"), scope="system")
    db.execute(update(FlowTrigger).values(event_type="insights.streak_reached"))
    db.commit()
    hooks.emit(db, "insights.streak_reached", {"days": 7, "date": "2026-12-01"}, user_id=me.id)
    db.commit()
    drain(dispatched)
    assert "heard" not in last_said(db)


@pytest.mark.xfail(
    strict=True, reason="Phase 29: a workflow acts with its owner's rights for whoever changes or tests it, and the track's "
    "fields (play_count, last_played, rating…) are the owner's. Keeping them from others would also take them from shared "
    "workflows; a decision of the maintainer")  # fmt: skip
def test_who_manages_flow_cant_ask_how_often_somebody_played_a_track(
    admin: ApiClient, ana: tuple[ApiClient, User], db: Session, dispatched: Queue
) -> None:
    api, me = ana
    track = h.song(db, "Alpha", artist="One")
    db.add(UserTrackStatistics(user_id=me.id, track_id=track.id, play_count=7))
    db.commit()
    wf = create(api, says("trigger.manual", "hello"))["id"]
    found = answer_of(
        admin, wf, dispatched, "trigger.manual", "played {{trigger.track.play_count}}", track_id=str(track.id)
    )
    assert "played" in found and "played 7" not in found


@pytest.mark.xfail(
    strict=True, reason="Phase 29: a system workflow's listening fields are the sums of everybody. With two people that is the "
    "other one's listening; Insights itself asks for three (MIN_PEOPLE). A decision of the maintainer")  # fmt: skip
def test_a_system_workflow_doesnt_tell_what_the_only_other_person_played(
    admin: ApiClient, ana: tuple[ApiClient, User], db: Session, dispatched: Queue
) -> None:
    _, me = ana
    track = h.song(db, "Alpha", artist="One")
    db.add(UserTrackStatistics(user_id=me.id, track_id=track.id, play_count=7))
    db.commit()
    wf = create(admin, says("trigger.manual", "hello"), scope="system")["id"]
    found = answer_of(
        admin, wf, dispatched, "trigger.manual", "played {{trigger.track.play_count}}", track_id=str(track.id)
    )
    assert "played" in found and "played 7" not in found
