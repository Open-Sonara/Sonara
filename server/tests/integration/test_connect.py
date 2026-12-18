"""Phase 8c: devices and Sonara Connect (presence, playback state, remote control, transfer) over WebSockets."""

from __future__ import annotations

import json
import uuid
from typing import Any

import anyio
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session
from starlette.testclient import WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from sonara.api import connect_ws
from sonara.models import Device
from tests.helpers import ApiClient, complete_setup, login
from tests.integration.flow_action_helpers import make_user

pytestmark = pytest.mark.integration


def recv(ws: WebSocketTestSession, timeout: float = 5.0) -> dict[str, Any]:
    """The next message, failing instead of hanging when none arrives."""

    async def get() -> Any:
        with anyio.fail_after(timeout):
            return await ws._send_rx.receive()

    message = ws.portal.call(get)
    ws._raise_on_close(message)
    return json.loads(message["text"])


def recv_type(ws: WebSocketTestSession, kind: str) -> dict[str, Any]:
    """Skip device-list updates and other events until one of ``kind`` arrives."""
    for _ in range(10):
        message = recv(ws)
        if message["type"] == kind:
            return message
    raise AssertionError(f"no {kind!r} message")


def close_code(ws: WebSocketTestSession) -> int:
    """Read until the server closes the socket; the close code."""
    for _ in range(20):
        try:
            recv(ws)
        except WebSocketDisconnect as exc:
            return exc.code
    raise AssertionError("the socket stayed open")


def register(api: ApiClient, name: str, device_type: str = "browser") -> str:
    r = api.post("/api/v1/devices", json={"name": name, "device_type": device_type, "client_name": "Sonara Web",
                                          "client_version": "0.1.0"})  # fmt: skip
    assert r.status_code == 201, r.text
    body = r.json()
    assert (body["online"], body["active"], body["quality_override"]) == (False, False, None)
    return str(body["id"])


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


def test_connect_flow(admin: ApiClient, client: TestClient) -> None:
    laptop, phone = register(admin, "Laptop"), register(admin, "Phone", "mobile")
    assert admin.post("/api/v1/devices", json={"name": "x", "device_type": "toaster"}).status_code == 422
    assert (
        admin.post("/api/v1/devices", json={"name": "x", "capabilities": {"a": "b" * 3000}}).status_code
        == 422
    )
    offline = admin.post("/api/v1/playback/transfer", json={"device_id": phone})
    assert offline.status_code == 409

    with client.websocket_connect(f"/ws/connect?device_id={laptop}") as lap:
        hello = recv(lap)
        assert hello["type"] == "hello" and hello["device_id"] == laptop
        assert hello["active_device_id"] is None and hello["state"] is None and hello["server_time"]
        assert {d["name"]: d["online"] for d in hello["devices"]} == {"Laptop": True, "Phone": False}
        with client.websocket_connect(f"/ws/connect?device_id={phone}") as ph:
            assert {d["name"]: d["online"] for d in recv(ph)["devices"]} == {"Laptop": True, "Phone": True}
            assert {d["name"]: d["online"] for d in recv_type(lap, "devices")["devices"]}["Phone"] is True

            # Playing on the laptop makes it the active device and shares its state.
            track = str(uuid.uuid4())
            lap.send_json({"type": "state", "state": {"track_id": track, "position_ms": 1000, "playing": True,
                                                      "volume": 0.8, "repeat": "all", "evil": "<script>"}})  # fmt: skip
            assert recv_type(ph, "active")["device_id"] == laptop
            state = recv_type(ph, "state")["state"]
            assert {k: state[k] for k in ("track_id", "position_ms", "playing", "volume", "repeat", "device_id")} == {
                "track_id": track, "position_ms": 1000, "playing": True, "volume": 0.8, "repeat": "all",
                "device_id": laptop}  # fmt: skip
            assert "evil" not in state
            status = admin.get("/api/v1/playback/connect").json()
            assert status["active_device_id"] == laptop and status["state"]["position_ms"] == 1000
            assert {d["name"]: d["active"] for d in status["devices"]} == {"Laptop": True, "Phone": False}

            # Remote control from the phone.
            ph.send_json({"type": "command", "target": laptop, "action": "seek", "value": 30000})
            command = recv_type(lap, "command")
            assert command == {"type": "command", "from": phone, "action": "seek", "value": 30000}
            ph.send_json({"type": "command", "target": laptop, "action": "explode"})
            assert recv_type(ph, "error")["code"] == "bad_command"
            ph.send_json({"type": "command", "target": str(uuid.uuid4()), "action": "pause"})
            assert recv_type(ph, "error")["code"] == "unknown_device"
            ph.send_text("not json")
            assert recv_type(ph, "error")["code"] == "bad_message"
            ph.send_json({"type": "ping"})
            assert recv_type(ph, "pong") == {"type": "pong"}

            # A paused, inactive device doesn't overwrite the active device's state.
            ph.send_json({"type": "state", "state": {"track_id": None, "position_ms": 5, "playing": False}})
            ph.send_json({"type": "ping"})
            recv_type(ph, "pong")
            assert admin.get("/api/v1/playback/connect").json()["state"]["position_ms"] == 1000

            # Transfer to the phone: everyone hears it (the laptop pauses, the phone resumes the queue).
            moved = admin.post("/api/v1/playback/transfer", json={"device_id": phone, "play": True})
            assert moved.status_code == 200 and moved.json()["active_device_id"] == phone
            handoff = recv_type(ph, "transfer")
            assert (handoff["device_id"], handoff["play"], handoff["state"]["position_ms"]) == (
                phone,
                True,
                1000,
            )
            assert recv_type(lap, "transfer")["device_id"] == phone

            # Per-device quality and names.
            patched = admin.patch(
                f"/api/v1/devices/{phone}", json={"quality_override": "data_saver", "name": "Pixel"}
            )
            assert patched.json()["quality_override"] == "data_saver" and patched.json()["name"] == "Pixel"
            assert (
                admin.patch(f"/api/v1/devices/{phone}", json={"quality_override": "loud"}).status_code == 422
            )
            cleared = admin.patch(f"/api/v1/devices/{phone}", json={"quality_override": None})
            assert cleared.json()["quality_override"] is None and cleared.json()["name"] == "Pixel"

        # The phone left: it shows offline and is no longer active.
        update = recv_type(lap, "devices")
        while {d["id"]: d["online"] for d in update["devices"]}[phone]:
            update = recv_type(lap, "devices")
        assert update["active_device_id"] is None

        # Removing a connected device closes its socket.
        assert admin.delete(f"/api/v1/devices/{laptop}").status_code == 204
        assert close_code(lap) == 4404
    assert [d["name"] for d in admin.get("/api/v1/devices").json()["items"]] == ["Pixel"]
    assert admin.get("/api/v1/playback/connect").json()["state"] is None  # it came from the removed laptop


def test_connect_security(
    admin: ApiClient, client: TestClient, app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = register(admin, "Desk")
    # Other websites can't open a socket with the listener's cookie.
    evil = {"origin": "https://evil.example"}
    with (
        pytest.raises(WebSocketDisconnect) as refused,
        client.websocket_connect(f"/ws/connect?device_id={mine}", headers=evil),
    ):
        pass
    assert refused.value.code == 4403
    with client.websocket_connect(
        f"/ws/connect?device_id={mine}", headers={"origin": "http://testserver"}
    ) as ok:
        assert recv(ok)["type"] == "hello"
    # Signed out: no socket.
    with TestClient(app, base_url="http://testserver") as anonymous:
        with (
            anonymous.websocket_connect(f"/ws/connect?device_id={mine}") as ws,
            pytest.raises(WebSocketDisconnect) as no,
        ):
            recv(ws)
        assert no.value.code == 4401
    # Another listener's device id is refused.
    assert admin.post("/api/v1/users", json={"username": "listener", "password": "listener-pass-123",
                                             "roles": ["user"]}).status_code == 201  # fmt: skip
    with TestClient(app, base_url="http://testserver") as other:
        listener = login(other, "listener", "listener-pass-123")
        theirs = register(listener, "Their phone")
        assert listener.patch(f"/api/v1/devices/{mine}", json={"name": "mine now"}).status_code == 404
        with (
            other.websocket_connect(f"/ws/connect?device_id={mine}") as ws,
            pytest.raises(WebSocketDisconnect) as nf,
        ):
            recv(ws)
        assert nf.value.code == 4404
        with other.websocket_connect(f"/ws/connect?device_id={theirs}") as ws:
            assert [d["name"] for d in recv(ws)["devices"]] == ["Their phone"]
            ws.send_json({"type": "command", "target": mine, "action": "pause"})
            assert recv_type(ws, "error")["code"] == "unknown_device"
    # Signing out closes open sockets at the next check.
    monkeypatch.setattr(connect_ws, "REVALIDATE_S", 0.1)
    with client.websocket_connect(f"/ws/connect?device_id={mine}") as ws:
        recv(ws)
        assert admin.post("/api/v1/auth/logout").status_code in (200, 204)
        assert close_code(ws) == 4401


def test_device_limit(admin: ApiClient) -> None:
    from sonara.services import devices

    first = register(admin, "Oldest")
    for i in range(devices.MAX_DEVICES - 1):
        register(admin, f"Device {i}")
    register(admin, "Newest")
    names = [d["name"] for d in admin.get("/api/v1/devices").json()["items"]]
    assert len(names) == devices.MAX_DEVICES and "Newest" in names and "Oldest" not in names
    assert first not in {d["id"] for d in admin.get("/api/v1/devices").json()["items"]}


def test_a_device_past_the_limit_is_hidden_and_comes_back_when_it_connects(
    admin: ApiClient, client: TestClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Phase 43: it used to be deleted, and what it had played lost its device."""
    from sonara.services import devices

    monkeypatch.setattr(devices, "MAX_DEVICES", 2)
    oldest, middle = register(admin, "Oldest"), register(admin, "Middle")
    newest = register(admin, "Newest")

    def shown() -> list[str]:
        return [d["id"] for d in admin.get("/api/v1/devices").json()["items"]]

    assert shown() == [newest, middle]
    everything = admin.get("/api/v1/devices", params={"include_hidden": True}).json()["items"]
    assert {d["id"]: d["hidden"] for d in everything} == {newest: False, middle: False, oldest: True}
    # a hidden one can still be renamed and put in a group; that isn't using it
    r = admin.patch(f"/api/v1/devices/{oldest}", json={"name": "Attic", "group_name": " Old  ones "})
    assert r.status_code == 200, r.text
    assert (r.json()["name"], r.json()["group_name"], r.json()["hidden"]) == ("Attic", "Old ones", True)

    with client.websocket_connect(f"/ws/connect?device_id={oldest}") as ws:
        assert {d["name"] for d in recv(ws)["devices"]} == {"Attic", "Newest"}  # Middle made room
    assert set(shown()) == {oldest, newest}

    # with every other device connected it's shown beside them rather than refused
    with (
        client.websocket_connect(f"/ws/connect?device_id={oldest}") as a,
        client.websocket_connect(f"/ws/connect?device_id={newest}") as b,
        client.websocket_connect(f"/ws/connect?device_id={middle}") as c,
    ):
        recv(a), recv(b)
        assert len(recv(c)["devices"]) == 3
        assert admin.post("/api/v1/devices", json={"name": "One more"}).status_code == 409

    # hidden ones don't pile up without end
    monkeypatch.setattr(devices, "MAX_HIDDEN", 2)
    for i in range(5):
        register(admin, f"Browser {i}")
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(Device)) == 4


def test_a_device_group(admin: ApiClient, client: TestClient) -> None:
    device = register(admin, "Kitchen speaker", "speaker")
    grouped = admin.patch(f"/api/v1/devices/{device}", json={"group_name": "Downstairs"})
    assert grouped.json()["group_name"] == "Downstairs" and grouped.json()["name"] == "Kitchen speaker"
    renamed = admin.patch(f"/api/v1/devices/{device}", json={"name": "Speaker"}).json()
    assert renamed["group_name"] == "Downstairs"  # only what was sent changes
    assert admin.patch(f"/api/v1/devices/{device}", json={"group_name": "x" * 65}).status_code == 422
    for empty in (None, "  "):
        admin.patch(f"/api/v1/devices/{device}", json={"group_name": "Again"})
        cleared = admin.patch(f"/api/v1/devices/{device}", json={"group_name": empty})
        assert cleared.status_code == 200 and cleared.json()["group_name"] is None
    other, _ = make_user(admin, client, "sam")
    assert other.patch(f"/api/v1/devices/{device}", json={"group_name": "Mine"}).status_code == 404


def test_events_from_other_api_processes(admin: ApiClient, client: TestClient) -> None:
    """Events published on Redis by another API process reach this process's sockets."""
    from sonara.core.redis import get_redis

    desk = register(admin, "Desk")
    user_id = admin.get("/api/v1/auth/me").json()["user"]["id"]
    event = {"type": "command", "from": "elsewhere", "action": "pause", "value": None}
    envelope = json.dumps({"event": event, "to": desk, "exclude": None, "origin": "another-process"})
    with client.websocket_connect(f"/ws/connect?device_id={desk}") as ws:
        recv(ws)
        for _ in range(20):  # the listener subscribes in the background
            get_redis().publish(f"connect:{user_id}", envelope)
            try:
                message = recv(ws, timeout=0.5)
            except TimeoutError:
                continue
            if message["type"] == "command":
                assert message == event
                break
        else:
            raise AssertionError("the event never arrived")
