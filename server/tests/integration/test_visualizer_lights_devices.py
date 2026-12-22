"""Lights, the administrator's side (Phase 44): looking at a device, pairing a bridge, saving, checking, trying out, deleting; who may,
and that keys never come out again. Devices are stand-ins on this machine (``tests/lights_fakes.py``)."""

from __future__ import annotations

import json
import logging
import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core import crypto
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import AuditLog, User, VisualizerLight
from sonara.services.vault import recovery_mode
from sonara.services.visualizer.lights import devices, network, runtime, store
from tests import lights_fakes as fakes
from tests import visualizer_helpers as v
from tests.helpers import ApiClient
from tests.lights_fakes import Net
from tests.lights_music import Music, the_music  # noqa: F401 - a fixture

DEVICES = f"{v.API}/lights/devices"
TOKEN = fakes.HomeAssistant.TOKEN


@pytest.fixture(autouse=True)
def _quiet(the_music: Music) -> None:  # noqa: F811
    """No session goes on after a test."""


def zone(number: int, *targets: str, **more: Any) -> dict[str, Any]:
    return {"id": f"z{number}", "name": f"Zone {number}", "targets": list(targets), **more}


def add(api: ApiClient, ip: str, kind: str = "wled", *zones: dict[str, Any], **more: Any) -> dict[str, Any]:
    body = {"name": "Shelf", "kind": kind, "address": ip, "zones": list(zones or [zone(1, "seg:0")]), **more}
    made = api.post(DEVICES, json=body)
    assert made.status_code == 201, made.text
    return dict(made.json())


def field_errors(answer: Any) -> dict[str, Any]:
    assert answer.status_code == 422, answer.text
    return dict(answer.json()["error"]["details"]["fields"])


# --- looking --------------------------------------------------------------------------------------------------------------


def test_looking_at_a_wled_before_it_is_saved(api: ApiClient, db: Session, lights_net: Net) -> None:
    strip = fakes.Wled((30, 60))
    ip = lights_net.add(strip)
    seen = api.post(f"{DEVICES}/probe", json={"kind": "wled", "address": f" {ip} "})
    assert seen.status_code == 200, seen.text
    body = seen.json()
    assert body["ok"] is True and body["error"] is None and body["certificate"] is None
    found = body["found"]
    assert (found["name"], found["model"], found["identity"]) == ("Shelf", "WLED 0.15.0", "aabbccddeeff")
    assert found["targets"][0] == {
        "id": "seg:0",
        "name": "Segment 1",
        "kind": "segment",
        "color": True,
        "leds": 30,
    }
    assert {n["code"] for n in found["notes"]} == {"wled_master_brightness", "wled_live"}
    assert all(len(n["message"]) > 20 for n in found["notes"])
    assert found["suggested_zones"] == [
        {"id": "zone-1", "name": "Segment 1", "targets": ["seg:0"], "side": "left", "band": "all"},
        {"id": "zone-2", "name": "Part 1", "targets": ["seg:1"], "side": "right", "band": "all"},
    ]
    assert all(r.method == "GET" for r in strip.requests) and strip.datagrams == []  # it changed nothing
    assert db.scalar(select(VisualizerLight.id)) is None
    # what was suggested can be saved as it is
    add(api, ip, "wled", *found["suggested_zones"])


@pytest.mark.parametrize(
    ("kind", "address", "code"),
    [
        ("wled", "127.0.0.1", "address_loopback"),
        ("wled", "http://[::1]", "address_loopback"),
        ("wled", "169.254.169.254", "address_reserved"),
        ("wled", "224.0.0.251", "address_reserved"),
        ("wled", "0.0.0.0", "address_loopback"),  # noqa: S104 - refused, not listened on
        ("wled", "93.184.216.34", "address_public"),
        ("openrgb", "8.8.8.8", "address_public"),
        ("home_assistant", "http://8.8.8.8:8123", "address_plain_http"),
    ],
)
def test_addresses_that_are_not_contacted(
    api: ApiClient, lights_net: Net, kind: str, address: str, code: str
) -> None:
    more = {"credentials": TOKEN} if kind == "home_assistant" else {}
    seen = api.post(f"{DEVICES}/probe", json={"kind": kind, "address": address, **more})
    assert seen.status_code == 200, seen.text
    assert seen.json()["error"]["code"] == code
    assert lights_net.surprises == []


@pytest.mark.parametrize(
    "address",
    ["", " ", "file:///etc/passwd", "http://me:secret@10.0.0.2", "http://10.0.0.2/json?x=1", "10.0.0.2:99999", "a b", "gopher://10.0.0.2",
     "http://10.0.0.2#x", "x" * 301],
)  # fmt: skip
def test_what_is_not_an_address(api: ApiClient, lights_net: Net, address: str) -> None:
    for path in ("/probe", ""):
        answer = api.post(f"{DEVICES}{path}", json={"kind": "wled", "address": address, "name": "x"} if not path
                          else {"kind": "wled", "address": address})  # fmt: skip
        assert answer.status_code == 422, answer.text
        assert "secret" not in answer.text


def test_what_a_stranger_answers_is_never_repeated(api: ApiClient, lights_net: Net) -> None:
    device = fakes.HttpDevice()
    device.fail = (500, {"error": "<script>alert(1)</script> password=hunter2"})
    ip = lights_net.add(device, None)
    lights_net.routes[(ip, 80)] = next(iter(device.ports().values()))
    seen = api.post(f"{DEVICES}/probe", json={"kind": "wled", "address": ip})
    assert seen.status_code == 200
    assert seen.json()["ok"] is False and seen.json()["found"] is None
    assert "hunter2" not in seen.text and "script" not in seen.text


def test_home_assistant_needs_its_token(api: ApiClient, lights_net: Net) -> None:
    hass = fakes.HomeAssistant()
    ip = lights_net.add(hass)
    ask = {"kind": "home_assistant", "address": ip}
    assert "credentials" in field_errors(api.post(f"{DEVICES}/probe", json=ask))
    assert "credentials" in field_errors(api.post(f"{DEVICES}/probe", json={**ask, "credentials": "a b\n"}))
    assert hass.requests == []
    wrong = api.post(f"{DEVICES}/probe", json={**ask, "credentials": "wrong-token"})
    assert wrong.json()["error"] == {"code": "unauthorized", "message": "It refused the key or token."}
    assert "wrong-token" not in wrong.text
    right = api.post(f"{DEVICES}/probe", json={**ask, "credentials": f" {TOKEN} "}).json()
    assert {t["id"] for t in right["found"]["targets"]} >= {"light.sofa", "light.desk"}
    assert "light.closet" not in {t["id"] for t in right["found"]["targets"]}  # it could only blink
    assert right["found"]["suggested_zones"] == []  # lamps of a home are chosen by hand
    assert TOKEN not in json.dumps(right)


def test_a_certificate_of_its_own_is_shown_and_accepted(api: ApiClient, db: Session, lights_net: Net) -> None:
    context, _ = fakes.server_context("home.example")
    hass = fakes.HomeAssistant(context)
    ip = lights_net.add(hass)
    ask = {"kind": "home_assistant", "address": f"https://{ip}:8123", "credentials": TOKEN}
    seen = api.post(f"{DEVICES}/probe", json=ask).json()
    assert seen["error"]["code"] == "certificate_unknown"
    shown = seen["certificate"]
    assert len(shown["fingerprint"]) == 32 * 3 - 1
    assert shown["pem"].startswith("-----BEGIN CERTIFICATE-----")
    assert hass.requests == []  # the token wasn't sent to a stranger
    accepted = api.post(f"{DEVICES}/probe", json={**ask, "certificate": shown["pem"]}).json()
    assert accepted["ok"] is True, accepted
    light = add(
        api,
        ask["address"],
        "home_assistant",
        zone(1, "light.sofa"),
        credentials=TOKEN,
        certificate=shown["pem"],
    )
    assert light["certificate"]["fingerprint"] == shown["fingerprint"]
    assert "PRIVATE" not in json.dumps(light) and "BEGIN" not in json.dumps(light)
    assert api.post(f"{DEVICES}/{light['id']}/check").json()["ok"] is True
    # taken back: checked like everywhere else again
    changed = api.patch(f"{DEVICES}/{light['id']}", json={"certificate": ""})
    assert changed.json()["certificate"] is None
    assert api.post(f"{DEVICES}/{light['id']}/check").json()["error"]["code"] == "certificate_unknown"


@pytest.mark.parametrize("pem", ["hello", "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----"])
def test_what_is_not_a_certificate(api: ApiClient, lights_net: Net, pem: str) -> None:
    body = {
        "kind": "home_assistant",
        "address": "https://10.0.0.5",
        "credentials": TOKEN,
        "certificate": pem,
        "name": "Home",
    }
    assert "certificate" in field_errors(api.post(DEVICES, json=body))
    other = {"kind": "wled", "address": "10.0.0.5", "certificate": fakes.authority().pem, "name": "Shelf"}
    assert "certificate" in field_errors(api.post(DEVICES, json=other))


# --- pairing a bridge -----------------------------------------------------------------------------------------------------


@pytest.fixture
def bridge(lights_net: Net, monkeypatch: pytest.MonkeyPatch) -> tuple[fakes.HueBridge, str]:
    from sonara.services.visualizer.lights.adapters import hue

    maker = fakes.authority()
    monkeypatch.setattr(hue, "ROOTS", maker.pem)
    device = fakes.HueBridge(by=maker)
    return device, lights_net.add(device)


def test_a_bridge_is_paired_with_its_button(
    api: ApiClient, db: Session, bridge: tuple[fakes.HueBridge, str]
) -> None:
    device, ip = bridge
    first = api.post(f"{DEVICES}/pair", json={"address": ip}).json()
    assert first == {
        "state": "press_button",
        "bridge_id": device.bridge_id,
        "verified": True,
        "pairing": None,
        "error": None,
        "certificate": None,
    }
    device.pressed = True
    done = api.post(f"{DEVICES}/pair", json={"address": ip})
    assert done.json()["state"] == "paired"
    assert device.KEY not in done.text
    pairing = done.json()["pairing"]
    raw = get_redis().get(f"visualizer:lights:pairing:{pairing}")
    assert device.KEY not in raw  # encrypted there too

    seen = api.post(f"{DEVICES}/probe", json={"kind": "hue", "address": ip, "pairing": pairing}).json()
    assert seen["found"]["identity"] == device.bridge_id
    assert device.room in {t["id"] for t in seen["found"]["targets"]}

    # nobody else can use it, nor for another address
    v.make_user(db, "vera", role="admin")
    other = v.as_user(api.client.app, "vera")
    assert "pairing" in field_errors(
        other.post(f"{DEVICES}/probe", json={"kind": "hue", "address": ip, "pairing": pairing})
    )
    away = {"kind": "hue", "address": "192.168.7.200", "pairing": pairing}
    assert "pairing" in field_errors(api.post(f"{DEVICES}/probe", json=away))

    light = add(api, ip, "hue", zone(1, device.target("Ceiling")), pairing=pairing)
    assert (light["bridge_id"], light["has_credentials"], light["certificate"]) == (
        device.bridge_id,
        True,
        None,
    )
    assert device.KEY not in json.dumps(light)
    row = db.get(VisualizerLight, uuid.UUID(light["id"]))
    assert row is not None and row.credentials_encrypted is not None
    assert crypto.decrypt_secret(row.credentials_encrypted) == device.KEY
    assert get_redis().get(f"visualizer:lights:pairing:{pairing}") is None  # used
    assert api.post(f"{DEVICES}/{light['id']}/check").json()["ok"] is True


def test_a_bridge_without_pairing_is_not_saved(api: ApiClient, lights_net: Net) -> None:
    body = {"kind": "hue", "address": "10.0.0.9", "name": "Hue"}
    assert "pairing" in field_errors(api.post(DEVICES, json=body))
    assert "pairing" in field_errors(api.post(DEVICES, json={**body, "pairing": "made-up"}))
    assert field_errors(api.post(DEVICES, json={**body, "pairing": "a:b*"}))


def test_a_bridge_nobody_vouches_for_says_so(api: ApiClient, lights_net: Net) -> None:
    """Very old bridges made their own certificate, and so would somebody in between. It's shown first, the bridge is asked for a
    key only once somebody accepted it, and Sonara accepts no other from then on."""
    old = fakes.HueBridge()
    ip = lights_net.add(old)
    answer = api.post(f"{DEVICES}/pair", json={"address": ip}).json()
    assert (answer["state"], answer["verified"], answer["bridge_id"], answer["pairing"]) == (
        "failed",
        False,
        old.bridge_id,
        None,
    )
    assert answer["error"]["code"] == "certificate_unknown"
    shown = answer["certificate"]
    assert shown["fingerprint"] and shown["expires_at"] and "BEGIN CERTIFICATE" in shown["pem"]
    assert old.said("POST", "/api") == []  # nothing that would give out a key
    other = fakes.HueBridge("ecb5fafffe654321")
    lights_net.add(other)
    wrong = api.post(
        f"{DEVICES}/pair", json={"address": ip, "certificate": network.to_pem(other.certificate)}
    ).json()
    assert (wrong["state"], wrong["error"]["code"]) == ("failed", "certificate_unknown")
    assert old.said("POST", "/api") == []
    answer = api.post(f"{DEVICES}/pair", json={"address": ip, "certificate": shown["pem"]}).json()
    assert (answer["state"], answer["verified"], answer["bridge_id"], answer["certificate"]) == (
        "press_button",
        False,
        old.bridge_id,
        None,
    )
    assert len(old.said("POST", "/api")) == 1
    assert "certificate" in field_errors(
        api.post(f"{DEVICES}/pair", json={"address": ip, "certificate": "not one"})
    )


def test_something_else_at_the_address_is_not_paired(api: ApiClient, lights_net: Net) -> None:
    ip = lights_net.add(fakes.HueBridge(speaks_as="ecb5fafffe999999"))  # its certificate is another one's
    answer = api.post(f"{DEVICES}/pair", json={"address": ip}).json()
    assert (answer["state"], answer["pairing"], answer["error"]["code"]) == (
        "failed",
        None,
        "certificate_unknown",
    )
    # Even with its certificate accepted, it isn't the bridge it says it is.
    answer = api.post(
        f"{DEVICES}/pair", json={"address": ip, "certificate": answer["certificate"]["pem"]}
    ).json()
    assert (answer["state"], answer["pairing"]) == ("failed", None)
    assert answer["error"]["code"] in ("certificate_other", "wrong_device")


# --- saving ---------------------------------------------------------------------------------------------------------------


def test_a_new_light_is_for_administrators_and_was_not_contacted(
    api: ApiClient, db: Session, lights_net: Net
) -> None:
    light = add(api, "192.168.7.77")
    assert light["address"] == "http://192.168.7.77:80"
    assert (light["allowed"], light["enabled"], light["status"]) == ("admins", True, "unchecked")
    assert (light["max_brightness"], light["pulse"], light["mode"], light["gamma"]) == (
        0.8,
        True,
        "live",
        True,
    )
    assert light["has_credentials"] is False
    assert light["zones"][0] == {**zone(1, "seg:0"), "side": "center", "band": "all"}
    assert api.get(DEVICES).json()["items"] == [light]
    assert api.get(f"{DEVICES}/{light['id']}").json() == light
    assert api.get(f"{DEVICES}/{uuid.uuid4()}").status_code == 404


@pytest.mark.parametrize(
    "change",
    [
        {"name": ""}, {"name": "two\u0007bells"}, {"name": "x" * 101}, {"name": None}, {"kind": "strobe"}, {"max_brightness": 1.5},
        {"max_brightness": 0}, {"max_brightness": "NaN"}, {"mode": "strobe"}, {"allowed": "nobody"}, {"unknown": 1}, {"bridge_id": "x"},
        {"zones": [zone(1, "seg:0"), zone(1, "seg:1")]}, {"zones": [zone(1, "seg:0"), zone(2, "seg:0")]}, {"zones": [zone(1)]},
        {"zones": [zone(1, "../../state")]}, {"zones": [zone(1, "a b")]}, {"zones": [zone(n, f"seg:{n}") for n in range(17)]},
        {"zones": [{**zone(1, "seg:0"), "id": "Übel"}]}, {"zones": [{**zone(1, "seg:0"), "side": "up"}]}, {"zones": "all"},
        {"allowed_users": ["me"]}, {"allowed_users": [str(uuid.UUID(int=7))]}, {"credentials": "secret-key"}, {"pairing": "abc"},
        {"credentials": 7}, {"address": None}, {"enabled": "maybe"},
    ],
)  # fmt: skip
def test_what_cannot_be_saved(api: ApiClient, db: Session, lights_net: Net, change: dict[str, Any]) -> None:
    body = {"name": "Shelf", "kind": "wled", "address": "10.0.0.2", "zones": [zone(1, "seg:0")], **change}
    answer = api.post(DEVICES, json=body)
    assert answer.status_code == 422, answer.text
    assert "secret-key" not in answer.text
    assert db.scalar(select(VisualizerLight.id)) is None


def test_the_same_device_once_and_not_without_end(
    api: ApiClient, db: Session, lights_net: Net, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = add(api, "10.0.0.2")
    again = api.post(DEVICES, json={"name": "Again", "kind": "wled", "address": "http://10.0.0.2:80/"})
    assert again.status_code == 409
    assert again.json()["error"]["details"] == {"reason": "exists", "light_id": first["id"]}
    monkeypatch.setattr(devices, "MAX_LIGHTS", 2)
    add(api, "10.0.0.3")
    more = api.post(DEVICES, json={"name": "More", "kind": "wled", "address": "10.0.0.4"})
    assert more.json()["error"]["details"] == {"reason": "too_many", "max": 2}
    moved = api.patch(f"{DEVICES}/{first['id']}", json={"address": "10.0.0.3"})
    assert moved.json()["error"]["details"]["reason"] == "exists"


def test_only_what_is_named_changes(api: ApiClient, db: Session, lights_net: Net) -> None:
    ana = v.make_user(db, "ana")
    light = add(api, "10.0.0.2")
    row = db.get(VisualizerLight, uuid.UUID(light["id"]))
    assert row is not None
    row.status, row.failures, row.last_error = "paused", 5, "timeout"
    row.snapshot, row.snapshot_at = {"x": 1}, utcnow()
    db.commit()
    url = f"{DEVICES}/{light['id']}"
    named = api.patch(url, json={"name": "  Wall   behind the TV ", "max_brightness": 0.3}).json()
    assert named["name"] == "Wall behind the TV" and named["max_brightness"] == 0.3
    assert (named["status"], named["message"]) == ("paused", "It didn't answer in time.")
    assert named["zones"] == light["zones"] and named["to_be_put_back"] is True
    opened = api.patch(url, json={"allowed": "chosen", "allowed_users": [str(ana.id), str(ana.id)]}).json()
    assert (opened["allowed"], opened["allowed_users"]) == ("chosen", [str(ana.id)])
    moved = api.patch(url, json={"address": "10.0.0.8"}).json()
    assert moved["address"] == "http://10.0.0.8:80"
    assert (moved["status"], moved["failures"], moved["last_error"]) == ("unchecked", 0, None)
    assert moved["to_be_put_back"] is False  # that was how the other one looked
    off = api.patch(url, json={"enabled": False}).json()
    assert off["enabled"] is False
    assert api.patch(url, json={"kind": "openrgb"}).status_code == 422  # it's another device then
    assert api.patch(url, json={}).json()["name"] == "Wall behind the TV"
    db.delete(db.get(User, ana.id))
    db.commit()
    # an account that is gone is dropped quietly when the page sends the list as it was
    kept = api.patch(url, json={"allowed_users": [str(ana.id)]})
    assert kept.status_code == 200 and kept.json()["allowed_users"] == []


def test_a_token_only_goes_where_it_was_entered_for(api: ApiClient, db: Session, lights_net: Net) -> None:
    hass = fakes.HomeAssistant()
    ip = lights_net.add(hass)
    light = add(api, ip, "home_assistant", zone(1, "light.sofa"), credentials=TOKEN)
    url = f"{DEVICES}/{light['id']}"
    assert "credentials" in field_errors(api.patch(url, json={"address": "http://192.168.7.66:8123"}))
    same = api.patch(url, json={"address": f"http://{ip}:8123/"})  # written differently, the same place
    assert same.status_code == 200, same.text
    moved = api.patch(url, json={"address": "http://192.168.7.66:8123", "credentials": "new-token"})
    assert moved.status_code == 200
    row = db.get(VisualizerLight, uuid.UUID(light["id"]), populate_existing=True)
    assert row is not None and row.credentials_encrypted is not None
    assert crypto.decrypt_secret(row.credentials_encrypted) == "new-token"
    assert "new-token" not in moved.text


# --- checking and trying out ----------------------------------------------------------------------------------------------


def test_checking_a_saved_light(api: ApiClient, db: Session, lights_net: Net) -> None:
    strip = fakes.Wled((30,))
    ip = lights_net.add(strip)
    light = add(api, ip)
    url = f"{DEVICES}/{light['id']}"
    fine = api.post(f"{url}/check").json()
    assert fine["ok"] is True and fine["light"]["status"] == "ok" and fine["light"]["checked_at"]
    assert fine["found"]["targets"][0]["id"] == "seg:0"
    strip.state["seg"][0]["id"] = 4  # somebody arranged it anew
    gone = api.post(f"{url}/check").json()
    assert gone["ok"] is False and gone["error"]["code"] == "zones_gone" and gone["found"]["targets"]
    strip.fail = (500, None)
    failed = api.post(f"{url}/check").json()
    assert failed["found"] is None and failed["light"]["status"] == "failing"
    assert failed["light"]["message"] == failed["error"]["message"]
    assert api.get(url).json()["last_error"] == failed["error"]["code"]


def test_trying_a_light_out_and_back(
    api: ApiClient, db: Session, lights_net: Net, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(devices, "SWEEP_S", 1.2)
    strip = fakes.Wled((30,))
    before = json.loads(json.dumps(strip.state))
    light = add(api, lights_net.add(strip), mode="calm", max_brightness=0.5)
    done = api.post(f"{DEVICES}/{light['id']}/test")
    assert done.json()["ok"] is True, done.text
    assert (done.json()["light"]["to_be_put_back"], done.json()["light"]["in_use"]) == (False, False)
    assert strip.state == before
    colors = [
        c["seg"][0]["col"][0]
        for c in strip.said("POST", "/json/state")
        if c.get("seg") and c["seg"][0].get("col")
    ]
    assert len({tuple(c) for c in colors}) > 2  # it did show something

    # not while somebody's music has it
    runtime.Holding("other:somebody").take([uuid.UUID(light["id"])])
    refused = api.post(f"{DEVICES}/{light['id']}/test")
    assert refused.status_code == 409 and refused.json()["error"]["details"]["reason"] == "in_use"


def test_trying_out_what_cannot_be(api: ApiClient, lights_net: Net) -> None:
    empty = api.post(DEVICES, json={"name": "Empty", "kind": "wled", "address": "10.0.0.2"}).json()
    refused = api.post(f"{DEVICES}/{empty['id']}/test")
    assert refused.status_code == 409 and refused.json()["error"]["details"]["reason"] == "no_zones"
    strip = fakes.Wled((30,))
    strip.fail = (500, None)
    light = add(api, lights_net.add(strip))
    failed = api.post(f"{DEVICES}/{light['id']}/test").json()
    assert failed["ok"] is False and failed["light"]["status"] == "failing"


def test_deleting_a_light(api: ApiClient, db: Session, lights_net: Net) -> None:
    light = add(api, "10.0.0.2")
    assert api.delete(f"{DEVICES}/{light['id']}").status_code == 204
    assert api.delete(f"{DEVICES}/{light['id']}").status_code == 404
    assert api.get(DEVICES).json() == {"items": []}


def test_in_recovery_mode_nothing_is_contacted(
    api: ApiClient, lights_net: Net, monkeypatch: pytest.MonkeyPatch
) -> None:
    strip = fakes.Wled((30,))
    ip = lights_net.add(strip)
    light = add(api, ip)
    monkeypatch.setattr(recovery_mode, "is_active", lambda db: True)
    asks = (("/probe", {"kind": "wled", "address": ip}), ("/pair", {"address": ip}), (f"/{light['id']}/check", None),
            (f"/{light['id']}/test", None))  # fmt: skip
    for path, body in asks:
        answer = api.post(f"{DEVICES}{path}", json=body)
        assert answer.status_code == 409, path
        assert answer.json()["error"]["details"]["reason"] == "recovery"
    assert strip.requests == []
    assert api.get(DEVICES).status_code == 200  # looking at the list is fine


# --- who may --------------------------------------------------------------------------------------------------------------


def _every_route(light_id: str) -> list[tuple[str, str, Any]]:
    device = f"{DEVICES}/{light_id}"
    return [
        ("get", DEVICES, None), ("post", DEVICES, {"name": "x", "kind": "wled", "address": "10.0.0.3"}),
        ("post", f"{DEVICES}/probe", {"kind": "wled", "address": "10.0.0.3"}), ("post", f"{DEVICES}/pair", {"address": "10.0.0.3"}),
        ("get", device, None), ("patch", device, {"name": "y"}), ("post", f"{device}/check", None), ("post", f"{device}/test", None),
        ("delete", device, None),
    ]  # fmt: skip


def test_only_administrators_who_are_signed_in(
    api: ApiClient, db: Session, app: Any, lights_net: Net, monkeypatch: pytest.MonkeyPatch
) -> None:
    light = add(api, "10.0.0.2", allowed="everyone")
    for name, role in (("ana", "user"), ("rob", "restricted"), ("lee", "library_manager")):
        v.make_user(db, name, role=role)
        person = v.as_user(app, name)
        for method, url, body in _every_route(light["id"]):
            answer = getattr(person, method)(url, **({"json": body} if body is not None else {}))
            assert answer.status_code == 403, f"{name}: {method} {url}"
            assert "10.0.0.2" not in answer.text
    key = v.api_key(api, "library:read")
    guest = v.demo_guest(app, monkeypatch)
    for method, url, body in _every_route(light["id"]):
        more = {"json": body} if body is not None else {}
        assert getattr(api.client, method)(url, headers=key, **more).status_code in (401, 403)
        assert getattr(guest, method)(url, **more).status_code == 403
    assert db.scalar(select(VisualizerLight.name)) == "Shelf"
    assert lights_net.surprises == []


def test_administrators_set_up_while_lights_and_the_visualizer_are_off(
    api: ApiClient, db: Session, lights_net: Net
) -> None:
    v.set_settings(db, enabled=False, lights_enabled=False)
    ip = lights_net.add(fakes.Wled((30,)))
    light = add(api, ip)
    assert api.post(f"{DEVICES}/{light['id']}/check").json()["ok"] is True


def test_devices_are_not_asked_without_end(api: ApiClient, lights_net: Net) -> None:
    body = {"kind": "wled", "address": "127.0.0.1"}
    answers = [api.post(f"{DEVICES}/probe", json=body).status_code for _ in range(31)]
    assert answers == [200] * 30 + [429]


def test_bodies_that_are_too_large_or_too_deep(api: ApiClient, lights_net: Net) -> None:
    large = api.post(
        DEVICES, json={"name": "x", "kind": "wled", "address": "10.0.0.2", "zones": ["x" * 40_000]}
    )
    assert large.status_code == 413
    deep = "[" * 60 + "]" * 60
    raw = api.client.post(
        DEVICES,
        content=f'{{"zones": {deep}}}',
        headers={"content-type": "application/json", "X-CSRF-Token": api.csrf or ""},
    )
    assert raw.status_code == 422


# --- what is written down -------------------------------------------------------------------------------------------------


def test_no_key_in_answers_entries_or_logs(
    api: ApiClient, db: Session, lights_net: Net, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    hass = fakes.HomeAssistant()
    ip = lights_net.add(hass)
    said = []
    light = add(api, ip, "home_assistant", zone(1, "light.sofa"), credentials=TOKEN)
    url = f"{DEVICES}/{light['id']}"
    said += [api.get(DEVICES).text, api.get(url).text, api.post(f"{url}/check").text]
    hass.fail = (500, {"message": f"Bearer {TOKEN}"})
    said += [api.post(f"{url}/check").text, api.post(f"{url}/test").text]
    said.append(api.patch(url, json={"credentials": TOKEN, "name": "Living room lamp"}).text)
    said.append(api.patch(url, json={"credentials": f"{TOKEN} "}).text)
    api.delete(url)
    entries = list(
        db.scalars(select(AuditLog).where(AuditLog.action.like("visualizer.light.%")).order_by(AuditLog.id))
    )
    assert [e.action.rsplit(".", 1)[-1] for e in entries] == [
        "created",
        "checked",
        "checked",
        "tested",
        "updated",
        "updated",
        "deleted",
    ]
    assert entries[4].details == {"kind": "home_assistant", "fields": ["credentials", "name"]}
    said += [json.dumps(e.details) for e in entries]
    secret = TOKEN.split(".")[1]
    assert not [s for s in [*said, caplog.text] if secret in s]
    assert not [e for e in entries if ip in json.dumps(e.details) or "Living" in json.dumps(e.details)]


def test_what_nobody_needs_any_more_is_forgotten(api: ApiClient, db: Session, lights_net: Net) -> None:
    old, new = add(api, "10.0.0.2"), add(api, "10.0.0.3")
    for light, age in ((old, 2.0), (new, 0.5)):
        row = db.get(VisualizerLight, uuid.UUID(light["id"]))
        assert row is not None
        row.snapshot, row.snapshot_at = {"seg": []}, utcnow() - timedelta(hours=age)
    db.commit()
    from sonara.services.visualizer import tick

    tick.run()
    assert api.get(f"{DEVICES}/{old['id']}").json()["to_be_put_back"] is False
    assert api.get(f"{DEVICES}/{new['id']}").json()["to_be_put_back"] is True
    assert timedelta(hours=1) == store.STALE


def test_no_test_contacts_a_network(lights_net: Net) -> None:
    """The stand-ins' own guard: without a route there is an error, never a packet."""
    with pytest.raises(AssertionError):
        network.redirect("192.168.7.250", 80)  # type: ignore[misc]
    lights_net.surprises.clear()
