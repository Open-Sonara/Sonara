"""Sonara Flow: the REST API — catalogue, workflows, drafts, publishing, sharing, permissions, runs and history."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import FlowExecution, FlowTrigger, FlowWorkflow
from sonara.services.flow import nodes
from sonara.services.flow.nodes import NodeResult, NodeType
from tests.helpers import ApiClient, complete_setup, login
from tests.integration.flow_helpers import (
    create,
    drain,
    execution,
    graph,
    manual_graph,
    node,
    run,
    set_flow_settings,
)

pytestmark = pytest.mark.integration
FLOW = "/api/v1/flow"


class Privileged(NodeType):
    type = "test.privileged"
    category = "action"
    group = "Test"
    label = "Needs system.manage"
    permission = "system.manage"
    idempotent = True
    dry_run = "safe"

    def run(self, ctx: Any, config: dict[str, Any]) -> NodeResult:
        return NodeResult(output={"ok": True})


@pytest.fixture(autouse=True)
def privileged() -> Any:
    nodes.get("logic.if")
    nodes.register(Privileged())
    yield
    nodes.NODES.pop("test.privileged", None)


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


def _user(
    admin: ApiClient, client: TestClient, name: str, roles: list[str] | None = None
) -> tuple[ApiClient, str]:
    r = admin.post("/api/v1/users", json={"username": name, "password": f"{name}-password-1", "display_name":
                                          name.capitalize(), "roles": roles or ["user"]})  # fmt: skip
    assert r.status_code == 201, r.text
    return login(TestClient(client.app, base_url="http://testserver"), name, f"{name}-password-1"), r.json()[
        "id"
    ]


def test_catalogue(admin: ApiClient, client: TestClient) -> None:
    r = admin.get(f"{FLOW}/nodes")
    assert r.status_code == 200
    data = r.json()
    types = {n["type"]: n for n in data["nodes"]}
    for name in ("logic.if", "logic.switch", "logic.filter", "logic.foreach", "logic.parallel", "logic.merge",
                 "logic.wait", "logic.wait_until", "logic.approval", "logic.stop", "logic.subflow", "variable.set",
                 "transform.template", "transform.pick", "transform.list", "transform.math", "transform.date",
                 "action.notify.in_app", "action.flow.run_workflow", "trigger.schedule", "trigger.manual",
                 "trigger.webhook", "trigger.track.imported", "trigger.playback.started"):  # fmt: skip
        assert name in types, name
    imported = types["trigger.track.imported"]
    assert imported["inputs"] == [] and imported["category"] == "trigger"
    assert {"path": "track.title", "type": "text", "label": "Track title"} in imported["produces"]
    notify = types["action.notify.in_app"]
    assert {"id": "error", "label": "Failed", "optional": True} in notify["outputs"]
    assert notify["dry_run"] == "simulated" and notify["emits"] == ["notification.created"]
    switch = types["logic.switch"]
    assert switch["outputs"] == [{"id": "default", "label": "Default"}]
    fields = {f["id"]: f for f in data["fields"]}
    assert fields["track.genre"]["type"] == "list" and "contains" in fields["track.genre"]["operators"]
    assert fields["system.day_of_week"]["options"][0] == {"value": "mon", "label": "Monday"}
    assert "matches" in data["operators"]["text"] and "in_last" in data["operators"]["date"]
    assert "default" in data["filters"]
    sam, _ = _user(admin, client, "sam")
    sams = {n["type"]: n for n in sam.get(f"{FLOW}/nodes").json()["nodes"]}
    assert sams["trigger.user.created"]["available"] is False
    assert sams["test.privileged"]["unavailable_reason"] == "Needs the permission system.manage."
    restricted, _ = _user(admin, client, "rita", ["restricted"])
    assert restricted.get(f"{FLOW}/nodes").status_code == 403


def test_workflow_lifecycle(admin: ApiClient, dispatched: list[Any]) -> None:
    r = admin.post(f"{FLOW}/workflows", json={"name": "Tidy", "scope": "personal"})
    assert r.status_code == 201, r.text
    wf = r.json()
    assert wf["enabled"] is False and wf["version"] is None and wf["draft_revision"] == 1
    assert (
        wf["draft"]["nodes"] == []
        and wf["owner"]["name"] == "Admin"
        and wf["can_edit"]
        and wf["origin"] == "user"
    )
    wid = wf["id"]
    # enabling needs a published version
    assert admin.patch(f"{FLOW}/workflows/{wid}", json={"enabled": True}).status_code == 409
    # an invalid draft saves, with its problems
    bad = graph([node("x", "logic.if")], [])
    r = admin.put(f"{FLOW}/workflows/{wid}/draft", json={"graph": bad, "revision": 1})
    assert r.status_code == 200 and r.json()["revision"] == 2
    messages = [p["message"] for p in r.json()["validation"]["errors"]]
    assert any("trigger" in m for m in messages) and any("Condition" in m for m in messages)
    # a stale revision is refused with the current draft
    stale = admin.put(f"{FLOW}/workflows/{wid}/draft", json={"graph": bad, "revision": 1})
    assert stale.status_code == 409 and stale.json()["error"]["details"]["revision"] == 2
    published = admin.post(f"{FLOW}/workflows/{wid}/publish")
    assert published.status_code == 422 and published.json()["error"]["details"]["errors"]
    good = manual_graph([node("say", "transform.template", template="hi {{user.name}}")], [("start", "say")])
    assert admin.put(f"{FLOW}/workflows/{wid}/draft", json={"graph": good, "revision": 2}).status_code == 200
    assert admin.post(f"{FLOW}/workflows/{wid}/validate", json={"graph": good}).json() == {
        "errors": [],
        "warnings": [],
    }
    r = admin.post(f"{FLOW}/workflows/{wid}/publish")
    assert r.status_code == 200, r.text
    assert r.json()["version"] == 1 and r.json()["workflow"]["has_draft_changes"] is False
    assert r.json()["workflow"]["trigger_summary"] == "Manually"
    r = admin.patch(f"{FLOW}/workflows/{wid}", json={"enabled": True, "name": "Tidy up",
                                                      "options": {"cooldown_s": 0, "retry": {"attempts": 2}}})  # fmt: skip
    assert r.status_code == 200 and r.json()["enabled"] and r.json()["name"] == "Tidy up"
    assert r.json()["options"]["retry"] == {"attempts": 2, "backoff_s": 30.0}
    # editing after publishing shows draft changes; the next publish is version 2
    changed = manual_graph([node("say", "transform.template", template="bye")], [("start", "say")])
    admin.put(f"{FLOW}/workflows/{wid}/draft", json={"graph": changed, "revision": 3})
    assert admin.get(f"{FLOW}/workflows/{wid}").json()["has_draft_changes"] is True
    assert admin.post(f"{FLOW}/workflows/{wid}/publish").json()["version"] == 2
    versions = admin.get(f"{FLOW}/workflows/{wid}/versions").json()["items"]
    assert [v["number"] for v in versions] == [2, 1] and versions[0]["created_by"]["name"] == "Admin"
    v1 = admin.get(f"{FLOW}/workflows/{wid}/versions/1").json()
    assert v1["graph"]["nodes"][1]["config"]["template"] == "hi {{user.name}}"
    assert admin.get(f"{FLOW}/workflows/{wid}/versions/9").status_code == 404
    # runs use the current version
    ex = run(admin, wid, dispatched)
    assert ex["version"] == 2 and ex["steps"][-1]["output"] == {"text": "bye"}
    listed = admin.get(f"{FLOW}/workflows", params={"scope": "personal"}).json()["items"]
    assert listed[0]["runs_24h"] == 1 and listed[0]["last_execution"]["id"] == ex["id"]
    assert admin.get(f"{FLOW}/workflows", params={"q": "nothing"}).json()["items"] == []
    last = admin.get(f"{FLOW}/workflows/{wid}/last-results").json()["nodes"]
    assert last["say"]["state"] == "completed"
    # duplicate and delete
    copy = admin.post(f"{FLOW}/workflows/{wid}/duplicate")
    assert (
        copy.status_code == 201
        and copy.json()["name"] == "Tidy up (copy)"
        and copy.json()["enabled"] is False
    )
    assert admin.delete(f"{FLOW}/workflows/{wid}").status_code == 204
    assert admin.get(f"{FLOW}/workflows/{wid}").status_code == 404
    assert admin.get(f"{FLOW}/executions/{ex['id']}").status_code == 404


def test_secrets_are_masked_and_kept(admin: ApiClient, db: Session) -> None:
    g = graph([node("hook", "trigger.webhook", secret="hunter2-secret")], [])
    wf = create(admin, g, publish=False, enable=False)
    assert wf["draft"]["nodes"][0]["config"]["secret"] == "__set__"
    stored = db.get(FlowWorkflow, uuid.UUID(wf["id"]))
    assert stored is not None
    raw = stored.draft["nodes"][0]["config"]["secret"]
    assert raw.startswith("enc:v1:") and "hunter2" not in raw
    masked = wf["draft"]
    r = admin.put(
        f"{FLOW}/workflows/{wf['id']}/draft", json={"graph": masked, "revision": wf["draft_revision"]}
    )
    assert r.status_code == 200
    db.refresh(stored)
    assert stored.draft["nodes"][0]["config"]["secret"] == raw  # "__set__" kept the stored value


def test_options_limits(admin: ApiClient, client: TestClient) -> None:
    sam, _ = _user(admin, client, "sam")
    r = sam.post(f"{FLOW}/workflows", json={"name": "Greedy", "options": {"max_runs_per_hour": 1000}})
    assert r.status_code == 403 and r.json()["error"]["details"]["fields"] == ["max_runs_per_hour"]
    assert (
        sam.post(
            f"{FLOW}/workflows", json={"name": "Modest", "options": {"max_runs_per_hour": 5}}
        ).status_code
        == 201
    )
    assert (
        sam.post(f"{FLOW}/workflows", json={"name": "Bad", "options": {"concurrency": 99}}).status_code == 422
    )
    assert sam.post(f"{FLOW}/workflows", json={"name": "Sys", "scope": "system"}).status_code == 403


def test_access_rules_and_sharing(admin: ApiClient, client: TestClient, dispatched: list[Any]) -> None:
    sam, sam_id = _user(admin, client, "sam")
    kim, _ = _user(admin, client, "kim")
    wf = create(sam, manual_graph([node("say", "transform.template", template="hi")], [("start", "say")]))
    wid = wf["id"]
    # others don't see it; admins (flow.manage) do
    assert kim.get(f"{FLOW}/workflows/{wid}").status_code == 404
    assert kim.get(f"{FLOW}/workflows").json()["items"] == []
    assert admin.get(f"{FLOW}/workflows/{wid}").json()["can_edit"] is True
    kim_id = kim.get("/api/v1/auth/me").json()["user"]["id"]
    r = sam.put(f"{FLOW}/workflows/{wid}/shares", json=[{"user_id": kim_id, "access": "view"}])
    assert r.status_code == 200 and r.json()["scope"] == "shared"
    assert r.json()["shares"] == [{"user_id": kim_id, "role": None, "access": "view", "name": "Kim"}]
    seen = kim.get(f"{FLOW}/workflows/{wid}").json()
    assert seen["can_run"] is False and seen["can_edit"] is False
    assert kim.post(f"{FLOW}/workflows/{wid}/run", json={}).status_code == 403
    assert (
        kim.put(f"{FLOW}/workflows/{wid}/draft", json={"graph": wf["draft"], "revision": 1}).status_code
        == 403
    )
    sam.put(f"{FLOW}/workflows/{wid}/shares", json=[{"role": "user", "access": "run"}])
    ex = run(kim, wid, dispatched)
    assert ex["state"] == "completed" and ex["trigger"]["label"] == "Run by Kim"
    assert kim.delete(f"{FLOW}/workflows/{wid}").status_code == 403  # only the owner or flow.manage
    assert kim.put(f"{FLOW}/workflows/{wid}/shares", json=[]).status_code == 403
    assert kim.get(f"{FLOW}/executions", params={"workflow_id": wid}).json()["items"][0]["id"] == ex["id"]
    # shares aren't copied: a copy of a shared workflow is personal; unsharing makes it personal again
    copy = sam.post(f"{FLOW}/workflows/{wid}/duplicate").json()
    assert copy["scope"] == "personal" and copy["shares"] == []
    assert sam.put(f"{FLOW}/workflows/{wid}/shares", json=[]).json()["scope"] == "personal"
    assert kim.get(f"{FLOW}/workflows/{wid}").status_code == 404
    # a system workflow is for flow.manage only
    system = create(admin, manual_graph([], []), scope="system", name="System")
    assert sam.get(f"{FLOW}/workflows/{system['id']}").status_code == 404
    assert admin.put(f"{FLOW}/workflows/{system['id']}/shares", json=[]).status_code == 409
    assert sam_id


def test_sharee_needs_the_nodes_permissions(
    admin: ApiClient, client: TestClient, dispatched: list[Any]
) -> None:
    g = manual_graph([node("p", "test.privileged")], [("start", "p")])
    wf = create(admin, g)
    sam, sam_id = _user(admin, client, "sam")
    admin.put(f"{FLOW}/workflows/{wf['id']}/shares", json=[{"user_id": sam_id, "access": "run"}])
    r = sam.post(f"{FLOW}/workflows/{wf['id']}/run", json={})
    assert r.status_code == 403 and r.json()["error"]["details"]["missing"] == ["system.manage"]
    assert run(admin, wf["id"], dispatched)["state"] == "completed"
    # an owner without the permission: the step fails when it runs
    mine = create(sam, g, name="Mine")
    ex = run(sam, mine["id"], dispatched)
    assert ex["state"] == "failed" and ex["reason"] == "permission_missing"


def test_manual_runs_on_items(admin: ApiClient, dispatched: list[Any], db: Session) -> None:
    from sonara.models import Playlist

    g = graph([node("start", "trigger.manual", entity="playlist"),
               node("say", "transform.template", template="{{trigger.entity_name}}")], [("start", "say")])  # fmt: skip
    wf = create(admin, g, name="On playlists")
    create(admin, manual_graph([], []), name="Plain")
    items = admin.get(f"{FLOW}/manual", params={"entity_type": "playlist"}).json()["items"]
    assert items == [{"id": wf["id"], "name": "On playlists"}]
    assert admin.get(f"{FLOW}/manual", params={"entity_type": "track"}).json()["items"] == []
    playlist = admin.post("/api/v1/playlists", json={"name": "Gym"}).json()
    ex = run(admin, wf["id"], dispatched, entity_type="playlist", entity_id=playlist["id"])
    assert ex["state"] == "completed" and ex["steps"][-1]["output"] == {"text": "Gym"}
    assert ex["trigger"]["label"] == "Run by Admin on “Gym”"
    missing = admin.post(f"{FLOW}/workflows/{wf['id']}/run", json={"entity_type": "playlist",
                                                                  "entity_id": str(uuid.uuid4())})  # fmt: skip
    assert missing.status_code == 404
    wrong = admin.post(
        f"{FLOW}/workflows/{wf['id']}/run", json={"entity_type": "track", "entity_id": str(uuid.uuid4())}
    )
    assert wrong.status_code == 409
    assert db.scalar(select(Playlist).where(Playlist.name == "Gym")) is not None


def test_api_key_scope(admin: ApiClient, client: TestClient, dispatched: list[Any]) -> None:
    wf = create(
        admin, manual_graph([node("say", "transform.template", template="via api")], [("start", "say")])
    )
    key = admin.post("/api/v1/me/api-keys", json={"name": "bot", "scopes": ["flow:run"]}).json()["token"]
    other = admin.post("/api/v1/me/api-keys", json={"name": "reader", "scopes": ["library:read"]}).json()[
        "token"
    ]
    bare = TestClient(client.app, base_url="http://testserver")
    r = bare.post(f"{FLOW}/workflows/{wf['id']}/run", json={"input": {"a": 1}},
                  headers={"Authorization": f"Bearer {key}"})  # fmt: skip
    assert r.status_code == 200, r.text
    assert r.json()["trigger"]["kind"] == "api"
    denied = bare.post(
        f"{FLOW}/workflows/{wf['id']}/run", json={}, headers={"Authorization": f"Bearer {other}"}
    )
    assert denied.status_code == 403 and denied.json()["error"]["details"]["missing_scope"] == "flow:run"
    assert bare.get(f"{FLOW}/workflows", headers={"Authorization": f"Bearer {key}"}).status_code == 403
    drain(dispatched)
    assert execution(admin, r.json()["id"])["state"] == "completed"


def test_executions_list_retry_and_cursor(admin: ApiClient, dispatched: list[Any]) -> None:
    wf = create(admin, manual_graph([node("say", "transform.template", template="hi")], [("start", "say")]),
                options={"max_runs_per_hour": 100})  # fmt: skip
    ids = [run(admin, wf["id"], dispatched)["id"] for _ in range(3)]
    page = admin.get(f"{FLOW}/executions", params={"limit": 2}).json()
    assert [e["id"] for e in page["items"]] == ids[::-1][:2] and page["next_cursor"]
    assert page["items"][0]["steps_total"] == 2 and page["items"][0]["workflow"]["name"] == "Test flow"
    rest = admin.get(f"{FLOW}/executions", params={"limit": 2, "cursor": page["next_cursor"]}).json()
    assert [e["id"] for e in rest["items"]] == [ids[0]] and rest["next_cursor"] is None
    assert admin.get(f"{FLOW}/executions", params={"state": "failed"}).json()["items"] == []
    r = admin.post(f"{FLOW}/executions/{ids[0]}/retry")
    assert r.status_code == 200 and r.json()["trigger"]["kind"] == "retry"
    drain(dispatched)
    assert execution(admin, r.json()["id"])["state"] == "completed"


def test_test_runs_use_the_draft_and_respect_validation(admin: ApiClient, dispatched: list[Any]) -> None:
    wf = create(
        admin, manual_graph([node("a", "transform.template", template="published")], [("start", "a")])
    )
    draft = manual_graph(
        [node("a", "transform.template", template="draft {{trigger.input.x}}")], [("start", "a")]
    )
    r = admin.post(
        f"{FLOW}/workflows/{wf['id']}/test", json={"graph": draft, "sample": {"payload": {"input": {"x": 1}}}}
    )
    assert r.status_code == 200, r.text
    drain(dispatched)
    ex = execution(admin, r.json()["id"])
    assert ex["test"] is True and ex["steps"][-1]["output"] == {"text": "draft 1"}
    bad = admin.post(f"{FLOW}/workflows/{wf['id']}/test", json={"graph": graph([], [])})
    assert bad.status_code == 422
    assert admin.post(f"{FLOW}/executions/{ex['id']}/retry").status_code == 409


def test_suspend_and_resume(admin: ApiClient, dispatched: list[Any], db: Session) -> None:
    wf = create(admin, manual_graph([node("a", "transform.template", template="a")], [("start", "a")]))
    r = admin.post(f"{FLOW}/workflows/{wf['id']}/suspend")
    assert (
        r.status_code == 200
        and r.json()["suspended"]
        and r.json()["suspended_reason"] == "Suspended by Admin."
    )
    assert admin.post(f"{FLOW}/workflows/{wf['id']}/run", json={}).status_code == 409
    assert (
        admin.patch(f"{FLOW}/workflows/{wf['id']}", json={"enabled": True}).status_code == 200
    )  # already on
    r = admin.post(f"{FLOW}/workflows/{wf['id']}/resume")
    assert r.json()["suspended"] is False
    assert run(admin, wf["id"], dispatched)["state"] == "completed"


def test_settings_group_and_trigger_index(admin: ApiClient, client: TestClient, db: Session) -> None:
    r = admin.get("/api/v1/settings/flow")
    assert r.status_code == 200 and r.json()["max_concurrent"] == 4 and r.json()["history_days"] == 30
    set_flow_settings(admin, max_depth=5)
    assert admin.get("/api/v1/settings/flow").json()["max_depth"] == 5
    bad = admin.put("/api/v1/settings/flow", json={**r.json(), "max_concurrent": 0})
    assert bad.status_code == 422
    sam, _ = _user(admin, client, "sam")
    assert sam.get("/api/v1/settings/flow").status_code == 403
    g = graph([node("t1", "trigger.track.imported"), node("t2", "trigger.manual", entity="track"),
               node("t3", "trigger.schedule", mode="interval", every_minutes=15), node("t4", "trigger.webhook"),
               node("t5", "trigger.track.discovered", disabled=True)], [])  # fmt: skip
    wf = create(admin, g)
    rows = {
        t.node_id: t
        for t in db.scalars(select(FlowTrigger).where(FlowTrigger.workflow_id == uuid.UUID(wf["id"])))
    }
    assert set(rows) == {"t1", "t2", "t3", "t4"}
    assert rows["t1"].kind == "event" and rows["t1"].event_type == "track.imported"
    assert rows["t2"].entity_type == "track" and rows["t3"].next_run_at is not None
    assert rows["t4"].webhook_token_hash is not None


def test_demo_guests_cannot_use_flow(app: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.core.config import get_settings
    from sonara.services import demo

    monkeypatch.setattr(get_settings(), "demo_mode", True)
    with TestClient(app, base_url="https://testserver", client=("203.0.113.20", 4000)) as c:
        complete_setup(c)
    guest_client = TestClient(app, base_url="https://testserver", client=("203.0.113.21", 4000))
    guest = ApiClient(guest_client)
    assert guest.post("/api/v1/auth/demo").status_code == 201
    r = guest.post(f"{FLOW}/workflows", json={"name": "Guest flow"})
    assert r.status_code == 403
    assert r.json()["error"]["code"] in ("forbidden", "demo_restricted")
    assert "automations" in demo.RESTRICTED


def test_executions_are_private(
    admin: ApiClient, client: TestClient, dispatched: list[Any], db: Session
) -> None:
    wf = create(admin, manual_graph([node("a", "transform.template", template="a")], [("start", "a")]))
    ex = run(admin, wf["id"], dispatched)
    sam, _ = _user(admin, client, "sam")
    assert sam.get(f"{FLOW}/executions/{ex['id']}").status_code == 404
    assert sam.get(f"{FLOW}/executions").json()["items"] == []
    assert sam.post(f"{FLOW}/executions/{ex['id']}/cancel").status_code == 404
    assert db.scalar(select(FlowExecution).where(FlowExecution.id == uuid.UUID(ex["id"]))) is not None


def test_people_and_picker_field_types(admin: ApiClient, client: TestClient) -> None:
    """Step settings that choose people use a picker fed by GET /flow/people (you included; ids name earlier picks),
    an approval's deciders are a list of people, and a subscription is picked from your subscriptions."""
    sam, sam_id = _user(admin, client, "sam")
    _user(admin, client, "samantha")
    me = admin.get("/api/v1/auth/me").json()
    me = me.get("user", me)
    found = sam.get(f"{FLOW}/people", params={"q": "SAM"}).json()["items"]
    assert {p["username"] for p in found} == {"sam", "samantha"}  # the caller is listed too
    assert set(found[0]) == {"id", "username", "display_name"}
    named = admin.get(f"{FLOW}/people", params={"ids": f"{sam_id},{me['id']},not-an-id"}).json()["items"]
    assert {p["id"] for p in named} == {sam_id, me["id"]}
    assert admin.get(f"{FLOW}/people", params={"ids": ""}).json()["items"] == []
    assert admin.get(f"{FLOW}/people", params={"q": "100%_"}).json()["items"] == []
    restricted, _ = _user(admin, client, "rita", ["restricted"])
    assert restricted.get(f"{FLOW}/people").status_code == 403
    types = {n["type"]: n for n in admin.get(f"{FLOW}/nodes").json()["nodes"]}
    approval = {f["key"]: f for f in types["logic.approval"]["fields"]}
    assert approval["users"]["type"] == "users"
    sync = {f["key"]: f for f in types["action.acquisition.sync_subscription"]["fields"]}
    assert sync["subscription_id"]["type"] == "subscription" and sync["as_user"]["type"] == "user"
    # A list of people validates as one: ids or templates, nothing else.
    ok = graph([node("t", "trigger.manual"), node("a", "logic.approval", message="Go?", approvers="users",
                                                  users=[sam_id, "{{trigger.input.who}}"])], [("t", "a")])  # fmt: skip
    bad = graph([node("t", "trigger.manual"), node("a", "logic.approval", message="Go?", approvers="users",
                                                   users=[sam_id, 7])], [("t", "a")])  # fmt: skip
    workflow = create(admin, ok, name="People", enable=False)
    assert (
        admin.post(f"{FLOW}/workflows/{workflow['id']}/validate", json={"graph": ok}).json()["errors"] == []
    )
    errors = admin.post(f"{FLOW}/workflows/{workflow['id']}/validate", json={"graph": bad}).json()["errors"]
    assert any(e["field"] == "users" for e in errors)
    # Export keeps the people given by expressions and drops the literal ones.
    exported = admin.get(f"{FLOW}/workflows/{workflow['id']}/export").json()
    ask = next(n for n in exported["graph"]["nodes"] if n["id"] == "a")
    assert ask["config"]["users"] == ["{{trigger.input.who}}"]
    assert {"node_id": "a", "field": "users"} in exported["needs_setup"]
