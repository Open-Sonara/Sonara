"""Sonara Flow playback actions: Connect commands, transfers and the remembered queue, only ever on the acting
person's own connected devices; dry runs send nothing; ``library.stream`` is needed; system workflows name the
person."""

from __future__ import annotations

import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

import sonara.services.flow.nodes.actions_playback  # noqa: F401  (registers the nodes)
from sonara.models import Permission, Role
from sonara.services import connect
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import action_graph, build_library, dry_run, make_user, one_action

pytestmark = pytest.mark.integration
FLOW = "/api/v1/flow"


@pytest.fixture
def sent(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any], str | None]]:
    """Connect events the actions publish: ``(user id, event, target device)``."""
    events: list[tuple[str, dict[str, Any], str | None]] = []

    def publish(user_id: uuid.UUID, event: dict[str, Any], *, to: uuid.UUID | None = None,
                exclude: uuid.UUID | None = None) -> None:  # fmt: skip
        events.append((str(user_id), event, str(to) if to else None))

    monkeypatch.setattr(connect.hub, "publish", publish)
    return events


@pytest.fixture
def lib(client: TestClient, db: Session, music_dir: Path) -> dict[str, Any]:
    admin = complete_setup(client)
    return {"admin": admin, **build_library(admin, db, music_dir)}


def device(api: ApiClient, user_id: str, name: str, *, online: bool = True) -> str:
    r = api.post("/api/v1/devices", json={"name": name})
    assert r.status_code == 201, r.text
    if online:
        connect.mark_online(uuid.UUID(user_id), uuid.UUID(r.json()["id"]), f"conn-{name}")
    return str(r.json()["id"])


def queue(api: ApiClient) -> list[str]:
    return [t["title"] for t in api.get("/api/v1/playback/queue").json()["tracks"]]


def test_playback_on_the_owners_devices(lib: dict[str, Any], client: TestClient, dispatched: list[Any],
                                        sent: list[Any]) -> None:  # fmt: skip
    admin = lib["admin"]
    pat, pat_id = make_user(admin, client, "pat")
    t = {name: track["id"] for name, track in lib["tracks"].items()}
    desk, phone = device(pat, pat_id, "Desk"), device(pat, pat_id, "Phone")
    away = device(pat, pat_id, "Away", online=False)
    admin_id = admin.get("/api/v1/auth/me").json()["user"]["id"]
    theirs = device(admin, admin_id, "Admin's speaker")

    # start: the queue is replaced, then the device is told to load it and play
    wf_body = {"input": {"tracks": [t["Alpha"], t["Bravo"]]}}
    out = one_action(pat, dispatched, "action.playback.start", body=wf_body, source="tracks",
                     track_ids="{{trigger.input.tracks}}", device_id=desk)  # fmt: skip
    assert out["state"] == "completed", out
    assert out["output"] == {"device_id": desk, "device": "Desk", "tracks": 2}
    assert queue(pat) == ["Alpha", "Bravo"]
    transfer = [e for e in sent if e[1]["type"] == "transfer"]
    assert transfer == [(pat_id, {"type": "transfer", "device_id": desk, "play": True, "state": None}, None)]
    assert connect.active_device(uuid.UUID(pat_id)) == uuid.UUID(desk)
    # commands go to the active device by default
    sent.clear()
    for type_name, config, action, value in (
        ("action.playback.pause", {}, "pause", None),
        ("action.playback.resume", {}, "play", None),
        ("action.playback.volume", {"volume": 30}, "volume", 0.3),
        ("action.playback.shuffle", {"enabled": False}, "shuffle", False),
        ("action.playback.repeat", {"mode": "one", "device_id": phone}, "repeat", "one"),
    ):
        result = one_action(pat, dispatched, type_name, **config)
        assert result["state"] == "completed", result
        target = phone if config.get("device_id") else desk
        assert sent[-1] == (
            pat_id,
            {"type": "command", "from": "flow", "action": action, "value": value},
            target,
        )
    # the queue grows; the playing device reloads it where it is
    connect.save_state(uuid.UUID(pat_id), uuid.UUID(desk), {"track_id": t["Alpha"], "position_ms": 5000,
                                                            "playing": True})  # fmt: skip
    sent.clear()
    added = one_action(pat, dispatched, "action.playback.add_to_queue", track_id=t["Charlie"])
    assert added["state"] == "completed" and added["output"] == {
        "added": 1,
        "queue_length": 3,
        "notified": True,
    }
    assert sent[0][1]["type"] == "transfer" and sent[0][1]["play"] is True
    assert sent[0][1]["state"]["track_id"] == t["Alpha"]
    nxt = one_action(pat, dispatched, "action.playback.play_next", track_id=t["Delta"])
    assert nxt["state"] == "completed"
    assert queue(pat) == ["Alpha", "Delta", "Bravo", "Charlie"]
    # transfer to another of pat's devices
    sent.clear()
    moved = one_action(pat, dispatched, "action.playback.transfer", device_id=phone)
    assert moved["state"] == "completed" and sent[0][1]["device_id"] == phone
    assert connect.active_device(uuid.UUID(pat_id)) == uuid.UUID(phone)
    # never someone else's device, never one that isn't connected
    sent.clear()
    for type_name in ("action.playback.pause", "action.playback.transfer"):
        foreign = one_action(pat, dispatched, type_name, device_id=theirs)
        assert foreign["state"] == "failed" and foreign["error"]["code"] == "not_found"
    offline = one_action(pat, dispatched, "action.playback.pause", device_id=away)
    assert offline["state"] == "failed" and offline["error"]["code"] == "device_offline"
    assert sent == []


def test_dry_run_sends_nothing(lib: dict[str, Any], client: TestClient, dispatched: list[Any],
                               sent: list[Any]) -> None:  # fmt: skip
    pat, pat_id = make_user(lib["admin"], client, "pat")
    desk = device(pat, pat_id, "Desk")
    album = lib["albums"]["First"]["id"]
    out = dry_run(pat, dispatched, "action.playback.start", source="album", album_id=album, device_id=desk)
    assert out["state"] == "completed" and out["simulated"] is True
    assert out["output"] == {"simulated": True, "would": "Play the album “First” on “Desk”"}
    vol = dry_run(pat, dispatched, "action.playback.volume", volume=80)
    assert vol["output"]["would"] == "Set the volume of the device playing now to 80 %"
    assert sent == [] and queue(pat) == []


def test_permission_and_scopes(lib: dict[str, Any], client: TestClient, db: Session, dispatched: list[Any],
                               sent: list[Any]) -> None:  # fmt: skip
    admin = lib["admin"]
    pat, pat_id = make_user(admin, client, "pat")
    desk = device(pat, pat_id, "Desk")
    # an owner without library.stream
    db.add(Role(code="flow_only", name="Flow only",
                permissions=[db.get(Permission, "flow.use"), db.get(Permission, "library.view")]))  # fmt: skip
    db.commit()
    nora, _ = make_user(admin, client, "nora", roles=["flow_only"])
    out = one_action(nora, dispatched, "action.playback.pause", device_id=desk)
    assert out["state"] == "failed" and out["error"]["code"] == "permission_missing"
    # system workflows must name the person
    wf = admin.post(f"{FLOW}/workflows", json={"name": "S", "scope": "system",
                                                "graph": action_graph("action.playback.pause")}).json()  # fmt: skip
    assert admin.post(f"{FLOW}/workflows/{wf['id']}/publish").status_code == 422
    # ... and then reach only that person's devices
    done = one_action(
        admin, dispatched, "action.playback.pause", scope="system", as_user=pat_id, device_id=desk
    )
    assert done["state"] == "completed", done
    assert sent == [(pat_id, {"type": "command", "from": "flow", "action": "pause", "value": None}, desk)]
    # a playlist the person can't open can't be played
    private = admin.post("/api/v1/playlists", json={"name": "Private"}).json()
    hidden = one_action(pat, dispatched, "action.playback.start", source="playlist", playlist_id=private["id"],
                        device_id=desk)  # fmt: skip
    assert hidden["state"] == "failed" and hidden["error"]["code"] == "not_found"
    assert db.scalar(select(Role.id).where(Role.code == "flow_only")) is not None
