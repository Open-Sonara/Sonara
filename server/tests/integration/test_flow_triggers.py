"""Sonara Flow: event intake and matching (ownership, recursion, dedup, rate limits, cooldowns, concurrency,
auto-suspension), schedules, webhooks, and ``hooks.emit`` staying cheap."""

from __future__ import annotations

import hashlib
import hmac
import json
import time
import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, func, select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.db.session import get_engine, session_scope
from sonara.models import FlowEvent, FlowExecution, FlowTrigger, FlowWorkflow, User
from sonara.services import hooks, notifications
from sonara.services.flow import engine, intake, schedule
from tests.helpers import ApiClient, complete_setup, login
from tests.integration.flow_helpers import create, drain, graph, manual_graph, node, run, set_flow_settings

pytestmark = pytest.mark.integration
FLOW = "/api/v1/flow"


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


def _user(
    admin: ApiClient, client: TestClient, name: str, roles: list[str] | None = None
) -> tuple[ApiClient, str]:
    r = admin.post("/api/v1/users", json={"username": name, "password": f"{name}-password-1", "display_name":
                                          name.capitalize(), "roles": roles or ["user"]})  # fmt: skip
    assert r.status_code == 201, r.text
    other = TestClient(client.app, base_url="http://testserver")
    return login(other, name, f"{name}-password-1"), r.json()["id"]


def _me(api: ApiClient) -> str:
    return str(api.get("/api/v1/auth/me").json()["user"]["id"])


def _emit(event_type: str, payload: dict[str, Any], user_id: str | None = None) -> None:
    with session_scope() as db:
        hooks.emit(db, event_type, payload, user_id=uuid.UUID(user_id) if user_id else None)


def _executions(db: Session, workflow_id: str) -> list[FlowExecution]:
    db.expire_all()
    return list(db.scalars(select(FlowExecution).where(FlowExecution.workflow_id == uuid.UUID(workflow_id))
                           .order_by(FlowExecution.created_at)))  # fmt: skip


def _event_graph(
    event_type: str, *, filter_: dict[str, Any] | None = None, action: dict[str, Any] | None = None
):  # type: ignore[no-untyped-def]
    trigger = node("t", f"trigger.{event_type}", **({"filter": filter_} if filter_ else {}))
    act = action or node("say", "transform.template", template="{{trigger.event.type}}")
    return graph([trigger, act], [("t", act["id"])])


def test_events_start_matching_workflows(admin: ApiClient, dispatched: list[Any], db: Session) -> None:
    wf = create(admin, _event_graph("playlist.created"))
    me = _me(admin)
    _emit("playlist.created", {"playlist_id": str(uuid.uuid4()), "name": "Gym"}, me)
    assert db.scalar(select(func.count()).select_from(FlowEvent)) == 1
    drain(dispatched)
    rows = _executions(db, wf["id"])
    assert len(rows) == 1 and rows[0].state == "completed" and rows[0].trigger_kind == "event"
    assert rows[0].trigger_data["name"] == "Gym" and rows[0].trigger_data["user_id"] == me
    assert rows[0].trigger_label == "Playlist created"
    # the intake row is matched once
    event_row = db.scalar(select(FlowEvent))
    assert event_row is not None and event_row.processed_at is not None
    assert intake.match_event(event_row.id) == 0


def test_trigger_filter_creates_nothing_when_it_fails(
    admin: ApiClient, dispatched: list[Any], db: Session
) -> None:
    wf = create(admin, _event_graph("playlist.created", filter_={"field": "expr:trigger.name", "op": "starts_with",
                                                                 "value": "Work"}))  # fmt: skip
    me = _me(admin)
    _emit("playlist.created", {"playlist_id": str(uuid.uuid4()), "name": "Chill"}, me)
    _emit("playlist.created", {"playlist_id": str(uuid.uuid4()), "name": "workout"}, me)
    drain(dispatched)
    rows = _executions(db, wf["id"])
    assert [r.trigger_data["name"] for r in rows] == ["workout"]


def test_ownership_rules(admin: ApiClient, client: TestClient, dispatched: list[Any], db: Session) -> None:
    sam, sam_id = _user(admin, client, "sam")
    sams = create(sam, _event_graph("playback.started"), name="Sam's")
    sams_system_event = create(sam, _event_graph("user.created"), name="Sam's users")
    admins = create(admin, _event_graph("user.created"), name="Admin's users")
    track = str(uuid.uuid4())
    _emit("playback.started", {"track_id": track}, _me(admin))  # someone else's playback
    _emit("playback.started", {"track_id": track}, sam_id)
    _emit("user.created", {"user_id": sam_id, "username": "sam"})
    drain(dispatched)
    assert len(_executions(db, sams["id"])) == 1  # only Sam's own playback
    assert _executions(db, sams_system_event["id"]) == []  # needs users.manage
    assert len(_executions(db, admins["id"])) == 1


def test_emit_stays_cheap_without_listeners(admin: ApiClient, db: Session) -> None:
    db.commit()
    _emit("track.imported", {"track_id": str(uuid.uuid4()), "source": "inbox"})  # warms both caches
    statements: list[str] = []

    def count(conn: Any, cursor: Any, statement: str, *args: Any) -> None:
        statements.append(statement)

    event.listen(get_engine(), "before_cursor_execute", count)
    try:
        with session_scope() as s:
            hooks.emit(s, "track.imported", {"track_id": str(uuid.uuid4()), "source": "inbox"})
    finally:
        event.remove(get_engine(), "before_cursor_execute", count)
    assert statements == [], statements
    assert db.scalar(select(func.count()).select_from(FlowEvent)) == 0


def test_listened_types_follow_enable_and_settings(admin: ApiClient, db: Session) -> None:
    wf = create(admin, _event_graph("track.imported"), enable=False)
    with session_scope() as s:
        assert "track.imported" not in intake.listened_types(s)
    admin.patch(f"{FLOW}/workflows/{wf['id']}", json={"enabled": True})
    with session_scope() as s:
        assert "track.imported" in intake.listened_types(s)
    set_flow_settings(admin, suspended=True)
    with session_scope() as s:
        assert intake.listened_types(s) == frozenset()
    set_flow_settings(admin, suspended=False, enabled=False)
    with session_scope() as s:
        assert intake.listened_types(s) == frozenset()


def _notify_loop(name: str) -> dict[str, Any]:
    return _event_graph(
        "notification.created", action=node("say", "action.notify.in_app", title=f"{name} ran")
    )


def test_workflow_caused_events_are_ignored_by_default(
    admin: ApiClient, dispatched: list[Any], db: Session
) -> None:
    wf = create(admin, _notify_loop("A"))
    with session_scope() as s:
        notifications.notify(s, uuid.UUID(_me(admin)), "flow", "hello")
    drain(dispatched)
    rows = _executions(db, wf["id"])
    assert len(rows) == 1 and rows[0].state == "completed" and rows[0].depth == 0
    events = list(db.scalars(select(FlowEvent).order_by(FlowEvent.created_at)))
    assert len(events) == 2 and events[1].origin_workflow_id == uuid.UUID(wf["id"])


def test_chained_events_prevent_loops_and_depth(admin: ApiClient, dispatched: list[Any], db: Session) -> None:
    set_flow_settings(admin, max_depth=1)
    a = create(admin, _notify_loop("A"), name="A", options={"chain_events": True})
    b = create(admin, _notify_loop("B"), name="B", options={"chain_events": True})
    with session_scope() as s:
        notifications.notify(s, uuid.UUID(_me(admin)), "flow", "hello")
    drain(dispatched)
    runs_a = [r for r in _executions(db, a["id"]) if r.state != "skipped"]
    runs_b = [r for r in _executions(db, b["id"]) if r.state != "skipped"]
    # the first event starts both (depth 0); each one's notification starts the other (depth 1); then depth 2 is
    # over the limit and each workflow already sits in its own chain
    assert sorted(r.depth for r in runs_a) == [0, 1] and sorted(r.depth for r in runs_b) == [0, 1]
    deep = next(r for r in runs_b if r.depth == 1)
    assert (
        deep.ancestry == [uuid.UUID(a["id"])]
        and deep.correlation_id == next(r for r in runs_a if r.depth == 0).correlation_id
    )
    skipped = [r for r in _executions(db, a["id"]) + _executions(db, b["id"]) if r.state == "skipped"]
    reasons = {r.reason for r in skipped}
    assert reasons <= {"loop_prevented", "depth_exceeded"} and reasons
    warnings = admin.get(f"{FLOW}/workflows/{a['id']}/warnings").json()["items"]
    kinds = {w["kind"] for w in warnings}
    assert "cycle" in kinds
    assert kinds & {"loop_prevented", "depth_exceeded"}


def test_static_cycle_warning_is_inactive_without_chaining(admin: ApiClient) -> None:
    a = create(admin, _notify_loop("A"), name="A")
    warnings = admin.get(f"{FLOW}/workflows/{a['id']}/warnings").json()["items"]
    assert [w["kind"] for w in warnings] == ["cycle_inactive"]
    assert "“A” can cause notification.created" in warnings[0]["message"]
    listed = admin.get(f"{FLOW}/workflows").json()["items"]
    assert listed[0]["warnings"] == 1


def test_static_cycle_warnings_know_what_built_in_actions_cause(admin: ApiClient) -> None:
    """The loop analysis uses the real actions' ``emits`` and the events triggers listen to: adding to a playlist
    causes playlist.track_added, "don't recommend" feedback causes track.disliked, a backup causes backup.completed,
    pausing playback causes playback.paused."""
    playlist = admin.post("/api/v1/playlists", json={"name": "Loop target"}).json()
    adder = create(admin, graph([node("t", "trigger.playlist.track_added"),
                                 node("add", "action.playlist.add_track", playlist_id=playlist["id"])], [("t", "add")]),
                   name="Adder", options={"chain_events": True})  # fmt: skip
    warnings = admin.get(f"{FLOW}/workflows/{adder['id']}/warnings").json()["items"]
    assert [w["kind"] for w in warnings] == ["cycle"]
    assert "“Adder” can cause playlist.track_added" in warnings[0]["message"]
    # Two workflows that start each other: a dislike pauses playback, a pause dislikes the track.
    pauser = create(admin, graph([node("t", "trigger.track.disliked"), node("p", "action.playback.pause")],
                                 [("t", "p")]), name="Pauser")  # fmt: skip
    disliker = create(admin, graph([node("t", "trigger.playback.paused"),
                                    node("f", "action.system.discovery_feedback", subject="track", feedback="hide")],
                                   [("t", "f")]), name="Disliker")  # fmt: skip
    warnings = admin.get(f"{FLOW}/workflows/{pauser['id']}/warnings").json()["items"]
    assert [w["kind"] for w in warnings] == ["cycle_inactive"]
    assert {w["id"] for w in warnings[0]["workflows"]} == {pauser["id"], disliker["id"]}
    assert (
        "can cause playback.paused" in warnings[0]["message"]
        and "can cause track.disliked" in warnings[0]["message"]
    )
    backups = create(admin, graph([node("t", "trigger.backup.completed"), node("b", "action.system.backup")],
                                  [("t", "b")]), name="Backups", scope="system")  # fmt: skip
    warnings = admin.get(f"{FLOW}/workflows/{backups['id']}/warnings").json()["items"]
    assert [w["kind"] for w in warnings] == ["cycle_inactive"]
    assert "can cause backup.completed" in warnings[0]["message"]


def test_dedup_rate_limit_and_cooldown(admin: ApiClient, dispatched: list[Any], db: Session) -> None:
    wf = create(admin, manual_graph([node("a", "transform.template", template="a")], [("start", "a")]),
                options={"max_runs_per_hour": 2})  # fmt: skip
    states = [run(admin, wf["id"], dispatched)["state"] for _ in range(4)]
    assert states == ["completed", "completed", "skipped", "skipped"]
    rows = _executions(db, wf["id"])
    skipped = [r for r in rows if r.state == "skipped"]
    assert len(skipped) == 1 and skipped[0].skip_count == 2 and skipped[0].reason == "rate_limited"
    workflow = db.get(FlowWorkflow, uuid.UUID(wf["id"]))
    assert workflow is not None and workflow.skipped_total == 2

    cool = create(admin, manual_graph([node("a", "transform.template", template="a")], [("start", "a")]),
                  name="Cool", options={"cooldown_s": 3600})  # fmt: skip
    assert run(admin, cool["id"], dispatched)["state"] == "completed"
    second = run(admin, cool["id"], dispatched)
    assert second["state"] == "skipped" and second["reason"] == "cooldown"

    with session_scope() as s:
        target = s.get(FlowWorkflow, uuid.UUID(cool["id"]))
        assert target is not None
        settings = engine.flow_settings(s)
        kwargs: dict[str, Any] = {
            "trigger_node_id": "start",
            "trigger_kind": "event",
            "trigger_label": "x",
            "trigger_data": {},
            "settings": settings,
            "dedup_key": "same",
            "check_limits": False,
        }
        assert engine.create_execution(s, target, **kwargs) is not None
        assert engine.create_execution(s, target, **kwargs) is None


def test_hourly_limit_three_hours_running_suspends(admin: ApiClient, db: Session) -> None:
    wf = create(admin, manual_graph([], []))
    with session_scope() as s:
        workflow = s.get(FlowWorkflow, uuid.UUID(wf["id"]))
        assert workflow is not None
        now = utcnow().replace(minute=30)
        for hours_ago in (2, 1, 0):
            engine.record_skip(s, workflow, "rate_limited", trigger_kind="event", trigger_label="x",
                               trigger_node_id="start", now=now - timedelta(hours=hours_ago))  # fmt: skip
        assert workflow.suspended and workflow.limit_hit_streak == 3
    listed = admin.get(f"{FLOW}/workflows/{wf['id']}").json()
    assert listed["suspended"] and "hourly run limit" in listed["suspended_reason"]


def test_five_failures_in_a_row_suspend_and_notify(
    admin: ApiClient, dispatched: list[Any], db: Session
) -> None:
    g = manual_graph([node("halt", "logic.stop", outcome="failed")], [("start", "halt")])
    wf = create(admin, g)
    for _ in range(5):
        run(admin, wf["id"], dispatched)
    detail = admin.get(f"{FLOW}/workflows/{wf['id']}").json()
    assert detail["suspended"] and detail["suspended_reason"] == "Its last 5 runs failed."
    note = next(n for n in admin.get("/api/v1/notifications").json()["items"] if n["category"] == "flow")
    assert note["data"]["kind"] == "flow" and note["data"]["workflow_id"] == wf["id"]
    r = admin.post(f"{FLOW}/workflows/{wf['id']}/run", json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "workflow_suspended"
    assert admin.post(f"{FLOW}/workflows/{wf['id']}/resume").json()["suspended"] is False


def test_concurrency_queues_runs(admin: ApiClient, dispatched: list[Any], db: Session) -> None:
    set_flow_settings(admin, max_concurrent=1)
    wf = create(admin, manual_graph([node("a", "transform.template", template="a")], [("start", "a")]),
                options={"max_runs_per_hour": 100})  # fmt: skip
    first = run(admin, wf["id"], dispatched, settle=False)
    second = run(admin, wf["id"], dispatched, settle=False)
    assert first["state"] == "running" and second["state"] == "pending"
    drain(dispatched)
    states = [r.state for r in _executions(db, wf["id"])]
    assert states == ["completed", "completed"]


def test_emergency_stop_cancels_running_runs(admin: ApiClient, dispatched: list[Any], db: Session) -> None:
    wf = create(admin, manual_graph([node("a", "transform.template", template="a")], [("start", "a")]))
    ex = run(admin, wf["id"], dispatched, settle=False)
    set_flow_settings(admin, suspended=True)
    drain(dispatched)
    row = db.get(FlowExecution, uuid.UUID(ex["id"]))
    db.refresh(row)
    assert row is not None and row.state == "cancelled" and row.reason == "suspended"
    r = admin.post(f"{FLOW}/workflows/{wf['id']}/run", json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "flow_suspended"
    set_flow_settings(admin, suspended=False, enabled=False)
    r = admin.post(f"{FLOW}/workflows/{wf['id']}/run", json={})
    assert r.status_code == 409 and r.json()["error"]["code"] == "flow_disabled"
    assert r.json()["error"]["details"]["reason"] == "flow_disabled"


def test_schedule_fires_once_after_downtime(admin: ApiClient, dispatched: list[Any], db: Session) -> None:
    g = graph([node("tick", "trigger.schedule", mode="daily", time="08:00", timezone="Europe/Berlin"),
               node("say", "transform.template", template="{{trigger.scheduled_for}}")], [("tick", "say")])  # fmt: skip
    wf = create(admin, g)
    row = db.scalar(select(FlowTrigger).where(FlowTrigger.workflow_id == uuid.UUID(wf["id"])))
    assert (
        row is not None
        and row.kind == "schedule"
        and row.next_run_at is not None
        and row.next_run_at > utcnow()
    )
    db.execute(
        update(FlowTrigger).where(FlowTrigger.id == row.id).values(next_run_at=utcnow() - timedelta(days=3))
    )
    db.commit()
    assert schedule.fire_due() == 1
    assert schedule.fire_due() == 0  # caught up once, not three times
    drain(dispatched)
    rows = _executions(db, wf["id"])
    assert len(rows) == 1 and rows[0].state == "completed" and rows[0].trigger_kind == "schedule"
    db.refresh(row)
    assert row.next_run_at is not None and row.next_run_at > utcnow()
    assert row.next_run_at.astimezone(schedule.ZoneInfo("Europe/Berlin")).strftime("%H:%M") == "08:00"
    detail = admin.get(f"{FLOW}/workflows/{wf['id']}").json()
    assert detail["trigger_summary"] == "Daily at 08:00 (Europe/Berlin)"
    assert detail["schedules"][0]["next_run_at"] is not None


def _sign(secret: str, body: bytes, timestamp: int | None = None) -> dict[str, str]:
    ts = str(timestamp or int(time.time()))
    signature = "sha256=" + hmac.new(secret.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    return {"X-Sonara-Timestamp": ts, "X-Sonara-Signature": signature, "Content-Type": "application/json"}


def test_webhooks(admin: ApiClient, client: TestClient, dispatched: list[Any], db: Session) -> None:
    g = graph([node("hook", "trigger.webhook", secret="s3cret-value"),
               node("say", "transform.template", template="{{trigger.body.song}}")], [("hook", "say")])  # fmt: skip
    wf = create(admin, g)
    assert len(wf["webhooks"]) == 1
    token = wf["webhooks"][0]["token"]
    assert wf["webhooks"][0]["url"].endswith(f"/api/v1/flow/hooks/{token}")
    detail = admin.get(f"{FLOW}/workflows/{wf['id']}").json()
    assert detail["draft"]["nodes"][0]["config"]["secret"] == "__set__"
    assert detail["webhooks"] == [{"node_id": "hook", "configured": True, "signed": True,
                                   "created_at": detail["webhooks"][0]["created_at"]}]  # fmt: skip
    anonymous = TestClient(client.app, base_url="http://testserver")
    body = json.dumps({"song": "Midnight City"}).encode()
    assert anonymous.post(f"{FLOW}/hooks/not-a-token", content=body).status_code == 404
    assert anonymous.post(f"{FLOW}/hooks/{token}", content=body).status_code == 401
    assert anonymous.post(f"{FLOW}/hooks/{token}", content=body,
                          headers=_sign("wrong", body)).status_code == 401  # fmt: skip
    old = _sign("s3cret-value", body, int(time.time()) - 3600)
    assert anonymous.post(f"{FLOW}/hooks/{token}", content=body, headers=old).status_code == 401
    headers = {**_sign("s3cret-value", body), "X-Sonara-Delivery": "d-1"}
    r = anonymous.post(f"{FLOW}/hooks/{token}", content=body, headers=headers)
    assert r.status_code == 202 and "execution_id" in r.json()
    again = anonymous.post(f"{FLOW}/hooks/{token}", content=body, headers=headers)
    assert again.status_code == 202 and again.json() == {"skipped": "duplicate"}
    big = json.dumps({"x": "y" * 70000}).encode()
    assert (
        anonymous.post(f"{FLOW}/hooks/{token}", content=big, headers=_sign("s3cret-value", big)).status_code
        == 413
    )
    drain(dispatched)
    ex = admin.get(f"{FLOW}/executions/{r.json()['execution_id']}").json()
    assert ex["state"] == "completed" and ex["trigger"]["kind"] == "webhook"
    say = next(s for s in ex["steps"] if s["node_id"] == "say")
    assert say["output"] == {"text": "Midnight City"}
    start = next(s for s in ex["steps"] if s["node_id"] == "hook")
    assert "s3cret-value" not in json.dumps(start["output"])
    # a new address replaces the old one
    fresh = admin.post(f"{FLOW}/workflows/{wf['id']}/webhooks/hook/token").json()
    assert fresh["token"] != token
    assert (
        anonymous.post(f"{FLOW}/hooks/{token}", content=body, headers=_sign("s3cret-value", body)).status_code
        == 404
    )
    # disabled workflows answer with a reason
    admin.patch(f"{FLOW}/workflows/{wf['id']}", json={"enabled": False})
    off = anonymous.post(f"{FLOW}/hooks/{fresh['token']}", content=body, headers=_sign("s3cret-value", body))
    assert off.status_code == 202 and off.json() == {"skipped": "disabled"}


def test_webhook_rate_limit(admin: ApiClient, client: TestClient) -> None:
    wf = create(admin, graph([node("hook", "trigger.webhook")], []))
    token = wf["webhooks"][0]["token"]
    anonymous = TestClient(client.app, base_url="http://testserver")
    codes = [anonymous.post(f"{FLOW}/hooks/{token}", content=b"{}").status_code for _ in range(61)]
    assert codes[:60].count(202) == 60 and codes[60] == 429


def test_owner_losing_flow_use_stops_runs(admin: ApiClient, client: TestClient, dispatched: list[Any],
                                         db: Session) -> None:  # fmt: skip
    sam, sam_id = _user(admin, client, "sam")
    wf = create(sam, _event_graph("playback.started"))
    r = admin.patch(f"/api/v1/users/{sam_id}", json={"roles": ["restricted"]})
    assert r.status_code == 200, r.text
    _emit("playback.started", {"track_id": str(uuid.uuid4())}, sam_id)
    drain(dispatched)
    assert _executions(db, wf["id"]) == []
    assert db.get(User, uuid.UUID(sam_id)) is not None


def test_entities_resolve_as_the_owner_sees_them(
    setup: dict[str, Any], dispatched: list[Any], db: Session
) -> None:
    from sonara.models import Track

    admin = setup["admin"]
    track = db.scalar(select(Track).where(Track.title == "Midnight City"))
    assert track is not None
    g = _event_graph(
        "track.imported",
        filter_={"all": [{"field": "track.artist", "op": "eq", "value": "m83"},
                         {"field": "listening.play_count", "op": "eq", "value": 0}]},
        action=node("say", "transform.template",
                    template="Imported {{track.title}} by {{track.artist}} into {{library.name}}."),
    )  # fmt: skip
    wf = create(admin, g)
    _emit("track.imported", {"track_id": str(track.id), "source": "inbox"})
    _emit("track.imported", {"track_id": str(uuid.uuid4()), "source": "inbox"})  # unknown: the filter fails
    drain(dispatched)
    rows = _executions(db, wf["id"])
    assert len(rows) == 1
    ex = admin.get(f"{FLOW}/executions/{rows[0].id}").json()
    say = next(s for s in ex["steps"] if s["node_id"] == "say")
    assert say["output"] == {"text": "Imported Midnight City by M83 into Existing."}


def test_history_cleanup(admin: ApiClient, dispatched: list[Any], db: Session) -> None:
    from sonara.services.flow import maintenance

    wf = create(admin, manual_graph([node("a", "transform.template", template="a")], [("start", "a")]),
                options={"max_runs_per_hour": 100})  # fmt: skip
    old, recent = run(admin, wf["id"], dispatched), run(admin, wf["id"], dispatched)
    failed = run(admin, create(admin, manual_graph([node("halt", "logic.stop", outcome="failed")],
                                                   [("start", "halt")]), name="F")["id"], dispatched)  # fmt: skip
    db.execute(update(FlowExecution).where(FlowExecution.id.in_([uuid.UUID(old["id"]), uuid.UUID(failed["id"])]))
               .values(finished_at=utcnow() - timedelta(days=45)))  # fmt: skip
    db.commit()
    counts = maintenance.cleanup()
    assert counts["executions"] == 1
    remaining = {str(r.id) for r in db.scalars(select(FlowExecution))}
    assert remaining == {recent["id"], failed["id"]}  # failures are kept twice as long
    assert maintenance.tick()["started"] == 0
