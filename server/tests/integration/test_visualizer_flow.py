"""Sonara Flow and the Visualizer (Phase 44): commands to the acting person's own devices and what the devices answer, what
is refused when a step runs, events a workflow caused itself, the condition fields, and the evening on the television from
the specification."""

from __future__ import annotations

import threading
import uuid
from dataclasses import replace
from datetime import UTC, datetime
from importlib.util import find_spec
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import FlowExecution, Permission, Role, User, VisualizerCollection
from sonara.services import connect, hooks
from sonara.services.flow import fields as flow_fields
from sonara.services.flow import portable
from sonara.services.visualizer import commands, devices, events, flow_links, refs
from tests import visualizer_helpers as v
from tests.helpers import complete_setup
from tests.integration.flow_action_helpers import action_graph, dry_run, one_action
from tests.integration.flow_helpers import create, drain, graph, node, run, steps

pytestmark = pytest.mark.integration
FLOW = "/api/v1/flow"


class World:
    """Ana with a television and a phone that are connected, a laptop that isn't, and Ben with a speaker."""

    def __init__(self, app: Any, client: TestClient, db: Session) -> None:
        self.app, self.db = app, db
        self.admin = complete_setup(client)
        self.ana_user, self.ben_user = v.make_user(db, "ana"), v.make_user(db, "ben")
        self.ana, self.ben = v.as_user(app, "ana"), v.as_user(app, "ben")
        self.tv, self.phone = (
            self.device(self.ana_user, "TV", "tv"),
            self.device(self.ana_user, "Phone", "mobile"),
        )
        self.laptop = self.device(self.ana_user, "Laptop", "desktop", online=False)
        self.theirs = self.device(self.ben_user, "Ben's speaker", "speaker")

    def device(self, user: User, name: str, kind: str, *, online: bool = True) -> str:
        row = v.make_device(self.db, user, name, kind)
        if online:
            connect.mark_online(user.id, row.id, f"conn-{name}")
        return str(row.id)


@pytest.fixture
def world(app: Any, client: TestClient, db: Session) -> World:
    return World(app, client, db)


class Players:
    """What the devices are told, and what they answer (``None``: nothing, like an older version)."""

    def __init__(self) -> None:
        self.answer: str | None = "done"
        self.told: list[tuple[str, dict[str, Any], str | None]] = []
        self.commands: list[tuple[dict[str, Any], str | None]] = []

    def publish(self, user_id: uuid.UUID, event: dict[str, Any], *, to: uuid.UUID | None = None,
                exclude: uuid.UUID | None = None) -> None:  # fmt: skip
        self.told.append((str(user_id), event, str(to) if to else None))
        if event["type"] != "visualizer":
            return
        body = {k: value for k, value in event.items() if k not in ("type", "id", "by")}
        self.commands.append((body, str(to) if to else None))
        assert event["by"] == "flow"
        if self.answer is not None and to is not None:
            assert commands.answered(user_id, to, {"id": event["id"], "result": self.answer})


@pytest.fixture
def players(monkeypatch: pytest.MonkeyPatch) -> Players:
    found = Players()
    monkeypatch.setattr(connect.hub, "publish", found.publish)
    monkeypatch.setattr(commands, "ANSWER_WAIT_S", 0.0)
    return found


def _links(monkeypatch: pytest.MonkeyPatch, **parts: Any) -> None:
    """Only these parts of the Visualizer are there for Flow."""
    flow_links.connected("lights")  # whatever connects itself has done it
    monkeypatch.setattr(flow_links, "_parts", parts)


def _collection(db: Session, user: User, name: str = "Calm ones", **more: Any) -> VisualizerCollection:
    row = VisualizerCollection(user_id=user.id, name=name, config={"items": [{"ref": "builtin:aurora", "weight": 1}]},
                               **more)  # fmt: skip
    db.add(row)
    db.commit()
    return row


def _strong(db: Session, user: User) -> str:
    value = v.document("Strobe")
    value["accessibility"]["flashing"] = "strong"
    row = v.make_preset(db, user, value=value)
    assert row.flashing == "strong"
    return refs.to_row(row.id)


def _failed(step: dict[str, Any], code: str) -> str:
    assert step["state"] == "failed", step
    assert step["error"]["code"] == code, step["error"]
    return str(step["error"]["message"])


# --- commands ---------------------------------------------------------------------------------------------------------


def test_every_action_reaches_the_device(world: World, players: Players, dispatched: list[Any]) -> None:
    ana, tv, db = world.ana, world.tv, world.db
    mine = refs.to_row(v.make_preset(db, world.ana_user, "Night").id)
    calm = _collection(db, world.ana_user)
    cases: list[tuple[str, dict[str, Any], dict[str, Any]]] = [
        ("start", {}, {"action": "start", "mode": "view"}),
        ("start", {"mode": "ambient", "preset": "builtin:aurora"},
         {"action": "start", "mode": "ambient", "preset": "builtin:aurora"}),
        ("preset", {"preset": mine}, {"action": "preset", "preset": mine}),
        ("collection", {"collection": str(calm.id)}, {"action": "collection", "collection": str(calm.id)}),
        ("next", {}, {"action": "next"}),
        ("next", {"direction": "previous"}, {"action": "previous"}),
        ("palette", {}, {"action": "palette", "source": "artwork", "behavior": "fixed"}),
        ("palette", {"source": "custom", "colors": ["#FF8800", "#102030"], "behavior": "beat"},
         {"action": "palette", "source": "custom", "colors": ["#ff8800", "#102030"], "behavior": "beat"}),
        ("look", {"intensity": 40, "brightness": 25}, {"action": "look", "intensity": 0.4, "brightness": 0.25}),
        ("quality", {"profile": "low"}, {"action": "quality", "profile": "low"}),
        ("stop", {}, {"action": "stop"}),
    ]  # fmt: skip
    for name, config, body in cases:
        out = one_action(ana, dispatched, f"action.visualizer.{name}", device_id=tv, **config)
        assert out["state"] == "completed", (name, out)
        assert players.commands[-1] == (body, tv), name
        said = out["output"]
        assert said["done"] is True and said["result"] == "done"
        assert said["device_id"] == tv and said["device"] == "TV"
    assert {t[0] for t in players.told} == {str(world.ana_user.id)}
    # without a device: the one that plays
    connect.set_active(world.ana_user.id, uuid.UUID(world.phone))
    assert one_action(ana, dispatched, "action.visualizer.stop")["state"] == "completed"
    assert players.commands[-1] == ({"action": "stop"}, world.phone)


def test_what_a_device_answers(world: World, players: Players, dispatched: list[Any]) -> None:
    def say(answer: str | None, **config: Any) -> dict[str, Any]:
        players.answer = answer
        return one_action(world.ana, dispatched, "action.visualizer.start", device_id=world.tv, **config)

    # full screen needs a click there: it is open, so that counts
    clicked = say("needs_click", mode="immersive")
    assert clicked["state"] == "completed"
    assert clicked["output"]["result"] == "needs_click" and clicked["output"]["done"] is True
    for answer, code in ((None, "visualizer_no_answer"), ("off", "visualizer_off"), ("not_open", "visualizer_not_open"),
                         ("unavailable", "visualizer_unavailable"), ("not_found", "visualizer_not_found"),
                         ("failed", "visualizer_failed")):  # fmt: skip
        assert "“TV”" in _failed(say(answer), code)
        # or the workflow goes on, and knows
        went_on = say(answer, on_miss="continue")
        assert went_on["state"] == "completed", went_on
        assert went_on["output"]["done"] is False and went_on["output"]["result"] == (answer or "no_answer")
    # a device that isn't connected is never told anything
    told = len(players.told)
    offline = one_action(world.ana, dispatched, "action.visualizer.stop", device_id=world.laptop)
    assert "“Laptop” isn't connected" in _failed(offline, "device_offline")
    on = one_action(
        world.ana, dispatched, "action.visualizer.stop", device_id=world.laptop, on_miss="continue"
    )
    assert on["output"] == {
        "done": False,
        "result": "device_offline",
        "device_id": world.laptop,
        "device": None,
    }
    nobody = one_action(world.ana, dispatched, "action.visualizer.stop", on_miss="continue")
    assert nobody["output"]["result"] == "device_offline" and nobody["output"]["device_id"] is None
    assert len(players.told) == told


def test_what_is_refused_when_the_step_runs(world: World, players: Players, dispatched: list[Any]) -> None:
    db, tv, ana_user = world.db, world.tv, world.ana_user

    def act(name: str, **config: Any) -> dict[str, Any]:
        return one_action(world.ana, dispatched, f"action.visualizer.{name}", **{"device_id": tv, **config})

    # somebody else's device, preset or collection
    _failed(act("stop", device_id=world.theirs, on_miss="continue"), "not_found")
    private = refs.to_row(v.make_preset(db, world.ben_user, "Ben's").id)
    _failed(act("preset", preset=private), "not_found")
    _failed(act("preset", preset="javascript:alert(1)"), "config_invalid")
    _failed(act("collection", collection=str(_collection(db, world.ben_user).id)), "config_invalid")
    shared = _collection(db, world.ben_user, "Shared", visibility="server")
    assert act("collection", collection=str(shared.id))["state"] == "completed"
    # strong flashing only where she accepted it
    strong = _strong(db, ana_user)
    said = _failed(act("start", preset=strong), "visualizer_strong")
    assert "“Strobe”" in said and "“TV”" in said
    devices.put(db, ana_user, uuid.UUID(tv), {"strong_allowed": True})
    db.commit()
    assert act("start", preset=strong)["state"] == "completed"
    _failed(act("start", device_id=world.phone, preset=strong), "visualizer_strong")
    # a kind she switched off
    mine = v.make_preset(db, ana_user, "Night")
    v.set_preferences(db, ana_user, disabled_categories=[mine.category])
    _failed(act("preset", preset=refs.to_row(mine.id)), "visualizer_kind_off")
    # values out of range, from an expression
    for config in ({"brightness": "{{ 3 }}"}, {"intensity": "{{ 'loud' }}"}):
        _failed(act("look", **config), "config_invalid")
    _failed(act("palette", source="custom", colors=["red"]), "config_invalid")
    # her switch, then the server's
    count = len(players.commands)
    v.set_preferences(db, ana_user, enabled=False)
    _failed(act("stop"), "visualizer_disabled")
    v.set_preferences(db, ana_user, enabled=True)
    v.set_settings(db, enabled=False)
    _failed(act("stop"), "visualizer_disabled")
    offered = _offered(world)["action.visualizer.start"]
    assert offered["available"] is False and "turned off" in offered["unavailable_reason"]
    assert len(players.commands) == count


def _offered(world: World) -> dict[str, dict[str, Any]]:
    answer = world.ana.get(f"{FLOW}/nodes")
    assert answer.status_code == 200, answer.text
    return {n["type"]: n for n in answer.json()["nodes"]}


def test_who_may(world: World, players: Players, dispatched: list[Any]) -> None:
    db, admin = world.db, world.admin
    db.add(Role(code="flow_only", name="Flow only",
                permissions=[db.get(Permission, "flow.use"), db.get(Permission, "library.view")]))  # fmt: skip
    db.commit()
    nora = v.make_user(db, "nora", role="flow_only")
    desk = world.device(nora, "Desk", "browser")
    api = v.as_user(world.app, "nora")
    _failed(one_action(api, dispatched, "action.visualizer.stop", device_id=desk), "permission_missing")
    # a system workflow names the person, and reaches that person's devices only
    wf = admin.post(f"{FLOW}/workflows", json={"name": "S", "scope": "system",
                                                "graph": action_graph("action.visualizer.stop")}).json()  # fmt: skip
    assert admin.post(f"{FLOW}/workflows/{wf['id']}/publish").status_code == 422
    ana_id = str(world.ana_user.id)

    def system(device_id: str) -> dict[str, Any]:
        return one_action(admin, dispatched, "action.visualizer.stop", scope="system", as_user=ana_id,
                          device_id=device_id)  # fmt: skip

    assert system(world.tv)["state"] == "completed"
    assert players.told[-1][0] == ana_id and players.told[-1][2] == world.tv
    _failed(system(world.theirs), "not_found")


def test_a_test_run_tells_nobody(world: World, players: Players, dispatched: list[Any]) -> None:
    calm = _collection(world.db, world.ana_user)
    said: dict[str, tuple[dict[str, Any], str]] = {
        "start": ({"mode": "ambient", "preset": "builtin:aurora"},
                  "Open the Visualizer as a calm display with “Aurora” on “TV”"),
        "stop": ({}, "Close the Visualizer on “TV”"),
        "collection": ({"collection": str(calm.id)}, "Let the presets of “Calm ones” take turns on “TV”"),
        "look": ({"brightness": 20}, "Set brightness 20 % on “TV”"),
        "palette": ({"source": "artwork"}, "Set the Visualizer's colors (from the cover) on “TV”"),
        "quality": ({"profile": "high"}, "Set the quality to High on “TV”"),
        "next": ({}, "Change to the next preset on “TV”"),
    }  # fmt: skip
    for name, (config, would) in said.items():
        out = dry_run(world.ana, dispatched, f"action.visualizer.{name}", device_id=world.tv, **config)
        assert out["state"] == "completed" and out["output"] == {"simulated": True, "would": would}, out
    out = dry_run(world.ana, dispatched, "action.visualizer.stop")
    assert out["output"]["would"] == "Close the Visualizer on the device playing now"
    assert players.told == []


def test_a_step_that_changes_nothing_cant_be_published(world: World) -> None:
    for name in ("look", "preset", "collection"):
        made = world.ana.post(f"{FLOW}/workflows", json={
            "name": "W", "scope": "personal", "graph": action_graph(f"action.visualizer.{name}")}).json()  # fmt: skip
        assert world.ana.post(f"{FLOW}/workflows/{made['id']}/publish").status_code == 422, name


# --- lights and displays ----------------------------------------------------------------------------------------------


def test_lights_and_displays_say_when_they_arent_there(
    world: World, players: Players, dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    _links(monkeypatch)
    offered = _offered(world)
    for name in ("lights_on", "lights_off", "display"):
        shown = offered[f"action.visualizer.{name}"]
        assert shown["available"] is False and shown["unavailable_reason"], name
        config = {"do": "stop"} if name == "display" else {}
        _failed(one_action(world.ana, dispatched, f"action.visualizer.{name}", **config), "not_available")


def test_lights_and_displays_when_they_are(
    world: World, players: Players, dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Any] = []

    def lights(db: Session, user: User, *, on: bool, light_id: uuid.UUID | None = None,
               device_id: uuid.UUID | None = None) -> dict[str, Any]:  # fmt: skip
        calls.append((user.id, on, light_id, device_id))
        return {"lights": 2}

    def displays(db: Session, user: User, body: dict[str, Any], *, device_id: uuid.UUID | None = None) -> int:
        calls.append((user.id, body, device_id))
        return 0 if device_id else 1

    _links(monkeypatch, lights=lights, displays=displays)
    ana_id = world.ana_user.id
    # the server's switch comes first
    _failed(one_action(world.ana, dispatched, "action.visualizer.lights_on"), "lights_disabled")
    v.set_settings(world.db, lights_enabled=True)
    offered = _offered(world)
    assert (
        offered["action.visualizer.lights_on"]["available"]
        and offered["action.visualizer.display"]["available"]
    )
    out = one_action(world.ana, dispatched, "action.visualizer.lights_on", device_id=world.tv)
    assert out["state"] == "completed" and out["output"] == {"lights": 2}
    assert calls[-1] == (ana_id, True, None, uuid.UUID(world.tv))
    assert one_action(world.ana, dispatched, "action.visualizer.lights_off")["state"] == "completed"
    assert calls[-1] == (ana_id, False, None, None)
    dim = one_action(world.ana, dispatched, "action.visualizer.display", do="look", brightness=30)
    assert dim["output"] == {"done": True, "displays": 1}
    assert calls[-1][1] == {"action": "look", "brightness": 0.3}
    assert one_action(world.ana, dispatched, "action.visualizer.display", do="follow")["state"] == "completed"
    assert calls[-1][1] == {"action": "preset", "preset": None}
    none = one_action(world.ana, dispatched, "action.visualizer.display", do="stop", device_id=world.tv)
    _failed(none, "visualizer_no_display")
    strong = _strong(world.db, world.ana_user)
    _failed(
        one_action(world.ana, dispatched, "action.visualizer.display", preset=strong), "visualizer_strong"
    )
    assert players.told == []


@pytest.mark.skipif(find_spec("sonara.services.visualizer.live") is None, reason="nothing is live here")
def test_displays_that_are_really_connected(world: World, dispatched: list[Any]) -> None:
    """From the step to the screen, and conditions about what a player shows."""
    from sonara.services.visualizer import live
    from tests.visualizer_live_helpers import FakeSource, Wire, eventually

    track = v.covered_song(world.db, "Low Tide")
    ana_id, tv, phone = world.ana_user.id, uuid.UUID(world.tv), uuid.UUID(world.phone)
    connect.mark_online(ana_id, tv, "tv")
    connect.set_active(ana_id, tv)

    def change(**config: Any) -> dict[str, Any]:
        return one_action(world.ana, dispatched, "action.visualizer.display", **config)

    try:
        with FakeSource(ana_id, phone) as closed, FakeSource(ana_id, tv) as source:
            closed.state(track.id, mode="off")
            source.state(track.id, mode="ambient")
            source.preset("builtin:aurora")
            open_now = eventually(lambda: flow_links.current(ana_id))
            assert (open_now["device_id"], open_now["mode"]) == (world.tv, "ambient")
            assert eventually(
                lambda: (flow_links.current(ana_id) or {}).get("preset_ref") == "builtin:aurora"
            )
            assert flow_links.current(ana_id, phone) is None  # connected, and nothing is open there
            assert flow_links.current(world.ben_user.id) is None
            _failed(change(preset="builtin:aurora"), "visualizer_no_display")
            with Wire(world.ana.client, role="display", id=str(uuid.uuid4()), name="Hall") as hall:
                hall.next("session")
                assert eventually(lambda: live.hub.displays(ana_id))
                assert change(preset="builtin:aurora")["output"] == {"done": True, "displays": 1}
                assert hall.next("command")["ref"] == "builtin:aurora"
                change(do="look", brightness=30)
                assert hall.next("command") == {"type": "command", "action": "brightness", "value": 0.3}
                change(do="follow")
                assert hall.next("command")["ref"] is None
                _failed(change(do="stop", device_id=world.phone), "visualizer_no_display")
                assert change(do="stop")["output"] == {"done": True, "displays": 1}
                assert hall.closed() == live.messages.CUT_OFF
    finally:
        live.hub.reset()


# --- answers ----------------------------------------------------------------------------------------------------------


def test_only_the_device_that_was_told_can_answer(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    ana_id, tv, phone = world.ana_user.id, uuid.UUID(world.tv), uuid.UUID(world.phone)
    seen: list[str] = []
    monkeypatch.setattr(
        connect.hub, "publish", lambda user_id, event, *, to=None, exclude=None: seen.append(event["id"])
    )
    assert commands.send(ana_id, tv, commands.clean("stop"), wait_s=0) == commands.NO_ANSWER
    command = seen[0]
    for user_id, device_id, message in (
        (ana_id, phone, {"id": command, "result": "done"}),
        (world.ben_user.id, tv, {"id": command, "result": "done"}),
        (ana_id, tv, {"id": command, "result": "great"}),
        (ana_id, tv, {"id": command, "result": ["done"]}),
        (ana_id, tv, {"id": command}),
        (ana_id, tv, {"id": "f" * 32, "result": "done"}),
        (ana_id, tv, {"id": ["x"], "result": "done"}),
        (ana_id, tv, {"id": "../" + command, "result": "done"}),
    ):
        assert commands.answered(user_id, device_id, message) is False, message
    assert commands.answered(ana_id, tv, {"id": command, "result": "off"}) is True
    assert (
        commands.answered(ana_id, tv, {"id": command, "result": "done"}) is False
    )  # the first answer counts


def test_a_command_over_the_real_socket(world: World) -> None:
    """The browser's side: the command arrives on that device's Connect socket, and its answer ends the wait."""
    from tests.integration.test_connect import recv_type

    with world.ana.client.websocket_connect(f"/ws/connect?device_id={world.tv}") as ws:
        recv_type(ws, "hello")
        result: list[str] = []
        body = commands.clean("start", mode="immersive")
        sender = threading.Thread(target=lambda: result.append(
            commands.send(world.ana_user.id, uuid.UUID(world.tv), body, wait_s=5)))  # fmt: skip
        sender.start()
        message = recv_type(ws, "visualizer")
        ws.send_json({"type": "visualizer", "id": message["id"], "result": "needs_click"})
        sender.join()
        assert result == ["needs_click"]
        assert message == {"type": "visualizer", "id": message["id"], "by": "flow", "action": "start",
                           "mode": "immersive"}  # fmt: skip
        # nonsense is ignored, and the socket stays open
        ws.send_json({"type": "visualizer", "id": 7, "result": {"a": 1}})
        ws.send_json({"type": "ping"})
        assert recv_type(ws, "pong") == {"type": "pong"}


# --- whose doing it was -----------------------------------------------------------------------------------------------


def _told(world: World, device_id: str, name: str = "visualizer.preset.changed", **more: Any) -> None:
    events.emit(world.db, world.ana_user.id, name, {"device_id": device_id, "device_type": "tv",
                                                    "preset_ref": "builtin:aurora", **more})  # fmt: skip
    world.db.commit()


def _runs(db: Session, workflow: dict[str, Any]) -> list[FlowExecution]:
    db.expire_all()
    return list(db.scalars(select(FlowExecution).where(FlowExecution.workflow_id == uuid.UUID(workflow["id"]))
                           .order_by(FlowExecution.created_at)))  # fmt: skip


def test_a_workflow_doesnt_start_itself(world: World, players: Players, dispatched: list[Any]) -> None:
    loop = graph([node("start", "trigger.visualizer.preset.changed"),
                  node("act", "action.visualizer.next", device_id=world.tv)], [("start", "act")])  # fmt: skip
    mine = create(world.ana, loop)
    _told(world, world.tv)  # somebody chose a preset
    drain(dispatched)
    assert len(_runs(world.db, mine)) == 1
    # the television says that its preset changed: that was the workflow's doing. It doesn't start itself; one that
    # listens to other workflows starts, and isn't started by what it did itself in turn
    chained = create(world.ana, loop, name="Chained", options={"chain_events": True})
    _told(world, world.tv)
    drain(dispatched)
    assert len(_runs(world.db, mine)) == 1 and len(_runs(world.db, chained)) == 1
    _told(world, world.tv)
    drain(dispatched)
    assert len(_runs(world.db, mine)) == 1
    assert [r.state for r in _runs(world.db, chained)][1:] in ([], ["skipped"])
    # a change on another device is somebody's own again
    _told(world, world.phone)
    drain(dispatched)
    assert len(_runs(world.db, mine)) == 2


def test_an_error_answered_with_another_preset_doesnt_go_round(
    world: World, players: Players, dispatched: list[Any]
) -> None:
    other = graph([node("start", "trigger.visualizer.error"),
                   node("act", "action.visualizer.next", device_id=world.tv)], [("start", "act")])  # fmt: skip
    replace_it = create(world.ana, other)
    for _ in range(4):  # the next one fails as well, and the one after it
        _told(world, world.tv, "visualizer.error", code="shader_failed", backend="webgl2")
        drain(dispatched)
    assert len(_runs(world.db, replace_it)) == 1


# --- condition fields -------------------------------------------------------------------------------------------------


def _report(world: World, track: Any, event_id: str, *, device_id: str | None) -> None:
    body = {"client_event_id": event_id, "track_id": str(track.id), "started_at": datetime.now(UTC).isoformat(),
            "played_ms": 0, "final": False}  # fmt: skip
    if device_id:
        body["device_id"] = device_id
    r = world.ana.post("/api/v1/playback/events", json=body)
    assert r.status_code == 200, r.text


def test_playback_says_which_device(world: World, dispatched: list[Any]) -> None:
    track = v.covered_song(world.db, "Low Tide")
    world.db.commit()
    wf = create(world.ana, graph([node("start", "trigger.playback.started")], []))
    _report(world, track, "one", device_id=world.tv)
    _report(world, track, "two", device_id=world.theirs)  # not hers: not said
    _report(world, track, "three", device_id=None)
    drain(dispatched)
    said = {r.trigger_data["event_id"]: r.trigger_data for r in _runs(world.db, wf)}
    assert set(said) == {"one", "two", "three"}
    assert (said["one"]["device_id"], said["one"]["device_type"]) == (world.tv, "tv")
    assert "device_id" not in said["two"] and "device_type" not in said["three"]


def test_condition_fields(
    world: World, players: Players, dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    track = v.covered_song(world.db, "Low Tide")
    world.db.commit()

    def holds(field: str, op: str, value: Any) -> bool:
        wf = create(world.ana, graph(
            [node("start", "trigger.manual", entity="track"),
             node("if", "logic.if", condition={"field": field, "op": op, "value": value}),
             node("yes", "logic.stop")],
            [("start", "if"), ("if", "yes", "true")]))  # fmt: skip
        ex = run(world.ana, wf["id"], dispatched, entity_type="track", entity_id=str(track.id))
        found = steps(ex)
        assert found["if"]["state"] == "completed", ex
        return found.get("yes", {}).get("state") == "completed"

    _links(monkeypatch)
    # nothing plays anywhere: the kind of device isn't known
    assert holds("device.type", "eq", "tv") is False
    connect.set_active(world.ana_user.id, uuid.UUID(world.tv))
    assert holds("device.type", "eq", "tv") is True
    assert holds("user.theme", "eq", "Sonara") is True
    assert holds("user.appearance", "eq", "dark") is True
    # what the Visualizer shows comes from the player that is open
    assert holds("visualizer.mode", "eq", "ambient") is False
    session = {"device_id": world.tv, "preset_ref": "builtin:aurora", "mode": "ambient", "backend": "webgl2"}
    ana_id = world.ana_user.id
    _links(monkeypatch, sessions=lambda user_id, device_id=None: [session] if user_id == ana_id else [])
    assert holds("visualizer.mode", "eq", "ambient") is True
    assert holds("visualizer.preset", "eq", "builtin:aurora") is True
    assert holds("visualizer.backend", "ne", "webgl2") is False


def test_the_catalogue_describes_them(world: World) -> None:
    answer = world.ana.get(f"{FLOW}/nodes").json()
    fields = {f["id"]: f for f in answer["fields"]}
    for name in ("track.energy", "track.loudness", "track.danceability"):
        assert fields[name]["type"] == "number" and fields[name]["group"] == "Audio characteristics"
    assert "tv" in {o["value"] for o in fields["device.type"]["options"]}
    assert fields["visualizer.preset"]["entity"] == "visualizer_preset"
    assert {f["group"] for k, f in fields.items() if k.startswith("visualizer.")} == {"Visualizer"}
    playing = {
        p["path"] for n in answer["nodes"] if n["type"] == "trigger.playback.started" for p in n["produces"]
    }
    assert {"device_id", "device_type", "device.type", "track.energy", "track.loudness"} <= playing


# --- files ------------------------------------------------------------------------------------------------------------


def test_what_leaves_with_a_file(world: World) -> None:
    """A preset that comes with Sonara stays in the file; one of this server and a device don't."""
    mine = refs.to_row(v.make_preset(world.db, world.ana_user, "Night").id)
    made = create(world.ana, graph(
        [node("start", "trigger.manual"),
         node("a", "action.visualizer.start", preset="builtin:aurora", device_id=world.tv),
         node("b", "action.visualizer.preset", preset=mine),
         node("c", "action.visualizer.collection", collection=str(_collection(world.db, world.ana_user).id))],
        [("start", "a"), ("a", "b"), ("b", "c")]))  # fmt: skip
    answer = world.ana.get(f"{FLOW}/workflows/{made['id']}/export")
    assert answer.status_code == 200, answer.text
    file = answer.json()
    config = {n["id"]: n["config"] for n in file["graph"]["nodes"]}
    assert config["a"].get("preset") == "builtin:aurora" and not config["a"].get("device_id")
    assert not config["b"].get("preset") and not config["c"].get("collection")
    assert {(s["node_id"], s["field"]) for s in file["needs_setup"]} == {("a", "device_id"), ("b", "preset"),
                                                                          ("c", "collection")}  # fmt: skip
    assert portable._UUID.fullmatch(mine)


# --- the evening from the specification -------------------------------------------------------------------------------


def test_an_evening_at_the_television(
    world: World, players: Players, dispatched: list[Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    """After 22:00, on a television: the calm display with little light and the cover's colors, the lights with it; when the
    queue ends, the lights are as they were."""
    db, tv = world.db, world.tv
    lights: list[bool] = []

    def switch(
        db: Session, user: User, *, on: bool, light_id: Any = None, device_id: Any = None
    ) -> dict[str, Any]:
        lights.append(on)
        return {"lights": 1}

    _links(monkeypatch, lights=switch)
    v.set_settings(db, lights_enabled=True)
    here = "{{trigger.device_id}}"
    begin = graph(
        [node("start", "trigger.playback.started"),
         node("if", "logic.if", condition={"all": [
             {"field": "system.time_of_day", "op": "gte", "value": "22:00"},
             {"field": "device.type", "op": "eq", "value": "tv"}]}),
         node("open", "action.visualizer.start", mode="ambient", preset="builtin:aurora", device_id=here),
         node("dim", "action.visualizer.look", brightness=30, device_id=here),
         node("colors", "action.visualizer.palette", source="artwork", device_id=here),
         node("lamp", "action.visualizer.lights_on", device_id=here)],
        [("start", "if"), ("if", "open", "true"), ("open", "dim"), ("dim", "colors"), ("colors", "lamp")])  # fmt: skip
    end = graph([node("start", "trigger.playback.queue_finished"), node("lamp", "action.visualizer.lights_off")],
                [("start", "lamp")])  # fmt: skip
    evening, over = create(world.ana, begin, name="Evening"), create(world.ana, end, name="Over")
    clock = {"now": "21:30"}
    spec = flow_fields.FIELDS["system.time_of_day"]
    monkeypatch.setitem(
        flow_fields.FIELDS, "system.time_of_day", replace(spec, loader=lambda ctx: clock["now"])
    )
    track = v.covered_song(db, "Low Tide")
    db.commit()
    # too early, then the wrong device
    _report(world, track, "early", device_id=tv)
    drain(dispatched)
    clock["now"] = "22:40"
    _report(world, track, "phone", device_id=world.phone)
    drain(dispatched)
    assert players.commands == [] and lights == []
    assert [r.state for r in _runs(db, evening)] == ["completed", "completed"]
    _report(world, track, "late", device_id=tv)
    drain(dispatched)
    assert [r.state for r in _runs(db, evening)] == ["completed"] * 3
    assert players.commands == [
        ({"action": "start", "mode": "ambient", "preset": "builtin:aurora"}, tv),
        ({"action": "look", "brightness": 0.3}, tv),
        ({"action": "palette", "source": "artwork", "behavior": "fixed"}, tv),
    ]
    assert lights == [True]
    hooks.emit(
        db, "playback.queue_finished", {"track_id": str(track.id), "tracks": 1}, user_id=world.ana_user.id
    )
    db.commit()
    drain(dispatched)
    assert lights == [True, False] and [r.state for r in _runs(db, over)] == ["completed"]
