"""Lights for the people who use them (Phase 44): who may, on and off, their settings, other people, what an administrator changes
meanwhile, Sonara Flow, a server that stops or crashes. The player and the devices are stand-ins (``tests/lights_music.py``,
``tests/lights_fakes.py``); everything between them is the real thing, with its thread and its messages."""

from __future__ import annotations

import json
import threading
import time
import uuid
from datetime import timedelta
from typing import Any

import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound, ServiceUnavailable, SonaraError, VisualizerDisabled
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import Notification, User, VisualizerLight
from sonara.services import events
from sonara.services.vault import recovery_mode
from sonara.services.visualizer import capabilities, preferences
from sonara.services.visualizer.lights import runtime, service, session, store
from tests import lights_fakes as fakes
from tests import visualizer_helpers as v
from tests.helpers import ApiClient
from tests.lights_fakes import Net, wait_for
from tests.lights_music import Music, Player, the_music  # noqa: F401 - a fixture

LIGHTS = f"{v.API}/lights"


@pytest.fixture(autouse=True)
def _brisk(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, seconds in {"STEADY_S": 0.3, "WATCH_S": 0.05, "CHECK_S": 0.4, "REST_S": 0.3}.items():
        monkeypatch.setattr(session, name, seconds)


class Home:
    """An administrator, ana and ben, and a strip everybody may use."""

    def __init__(self, app: Any, api: ApiClient, db: Session, net: Net, music: Music) -> None:
        self.app, self.admin, self.db, self.net, self.music = app, api, db, net, music
        self.ana, self.ben = v.make_user(db, "ana"), v.make_user(db, "ben")
        self.as_ana, self.as_ben = v.as_user(app, "ana"), v.as_user(app, "ben")
        v.set_settings(db, lights_enabled=True)
        self.strip = fakes.Wled((30,))
        self.light = self.add(self.strip)

    def add(
        self, device: Any, kind: str = "wled", *targets: str, allowed: str = "everyone", **more: Any
    ) -> VisualizerLight:
        ip = self.net.add(device)
        zones = [
            {"id": f"z{n}", "name": f"Zone {n}", "targets": [t]}
            for n, t in enumerate(targets or ("seg:0",), 1)
        ]
        made = self.admin.post(f"{LIGHTS}/devices", json={"name": more.pop("name", "Shelf"), "kind": kind, "address": ip, "zones": zones,
                                                          "allowed": allowed, **more})  # fmt: skip
        assert made.status_code == 201, made.text
        row = self.db.get(VisualizerLight, uuid.UUID(made.json()["id"]))
        assert row is not None
        self.db.commit()
        return row

    def on(self, person: ApiClient | None = None, **body: Any) -> dict[str, Any]:
        answer = (person or self.as_ana).put(f"{LIGHTS}/session", json=body)
        assert answer.status_code == 200, answer.text
        return dict(answer.json()["session"])

    def reason(self, answer: Any, status: int = 409) -> str:
        assert answer.status_code == status, answer.text
        return str(answer.json()["error"]["details"]["reason"])

    def ended(self, person: User | None = None) -> str:
        """Why it ended, once it has (as the page reads it)."""
        whose = person or self.ana
        wait_for(lambda: runtime.current(whose.id) is None and runtime.ended(whose.id), 10)
        client = self.as_ana if whose is self.ana else self.as_ben
        return str(client.get(f"{LIGHTS}/session").json()["ended"]["reason"])

    def row(self) -> VisualizerLight:
        self.db.rollback()
        row = self.db.get(VisualizerLight, self.light.id, populate_existing=True)
        assert row is not None
        return row


@pytest.fixture
def home(app: Any, api: ApiClient, db: Session, lights_net: Net, the_music: Music) -> Home:  # noqa: F811
    return Home(app, api, db, lights_net, the_music)


# --- off by default, and who may ------------------------------------------------------------------------------------------


def test_lights_are_off_until_an_administrator_turns_them_on(
    app: Any,
    api: ApiClient,
    db: Session,
    lights_net: Net,
    the_music: Music,  # noqa: F811
) -> None:
    v.make_user(db, "ana")
    ana = v.as_user(app, "ana")
    seen = ana.get(LIGHTS).json()
    assert (seen["enabled"], seen["reason"], seen["lights"], seen["session"]) == (
        False,
        "lights_off",
        [],
        None,
    )
    answer = ana.put(f"{LIGHTS}/session")
    assert answer.status_code == 409 and answer.json()["error"]["details"]["reason"] == "lights_off"
    assert ana.get(f"{v.API}/capabilities").json()["lights"] is False
    assert runtime.running() is None  # no thread, nothing listens
    v.set_settings(db, lights_enabled=True)
    assert ana.get(LIGHTS).json()["enabled"] is True
    assert ana.get(f"{v.API}/capabilities").json()["lights"] is False  # on, but there are none for them
    answer = ana.put(f"{LIGHTS}/session")
    assert answer.status_code == 409 and answer.json()["error"]["details"]["reason"] == "none"


def test_who_may_use_a_light(home: Home, db: Session) -> None:
    url = f"{LIGHTS}/devices/{home.light.id}"

    def names(person: ApiClient) -> list[str]:
        return [light["name"] for light in person.get(LIGHTS).json()["lights"]]

    assert names(home.as_ana) == ["Shelf"]
    home.admin.patch(url, json={"allowed": "chosen", "allowed_users": [str(home.ben.id)]})
    assert (names(home.as_ana), names(home.as_ben), names(home.admin)) == ([], ["Shelf"], ["Shelf"])
    assert (
        home.as_ana.put(f"{LIGHTS}/session", json={"lights": [str(home.light.id)]}).status_code == 404
    )  # not even that it's there
    home.admin.patch(url, json={"allowed": "admins"})
    assert (names(home.as_ben), names(home.admin)) == ([], ["Shelf"])
    home.admin.patch(url, json={"allowed": "everyone", "enabled": False})
    assert names(home.admin) == []
    home.admin.patch(url, json={"enabled": True, "zones": []})
    assert names(home.admin) == []  # nothing of it is chosen


def test_people_see_no_address_and_no_key(home: Home) -> None:
    hass = home.add(
        fakes.HomeAssistant(),
        "home_assistant",
        "light.sofa",
        credentials=fakes.HomeAssistant.TOKEN,
        name="Sofa",
    )
    seen = home.as_ana.get(LIGHTS)
    assert (
        "192.168" not in seen.text
        and fakes.HomeAssistant.TOKEN not in seen.text
        and "light.sofa" not in seen.text
    )
    lights = {light["id"]: light for light in seen.json()["lights"]}
    assert set(lights[str(hass.id)]) == {
        "id",
        "name",
        "kind",
        "zones",
        "max_brightness",
        "follows_beats",
        "status",
        "message",
        "in_use",
    }
    assert lights[str(hass.id)]["follows_beats"] is False  # Home Assistant is too slow
    assert lights[str(home.light.id)]["follows_beats"] is True


def test_who_may_not_use_lights_at_all(home: Home, db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    v.make_user(db, "rob", role="restricted")
    rob, guest = v.as_user(home.app, "rob"), v.demo_guest(home.app, monkeypatch)
    keys = [v.api_key(home.as_ana, *scopes) for scopes in (["visualizer:read"], ["library:read"])]
    routes = [("get", LIGHTS, None), ("patch", f"{LIGHTS}/settings", {}), ("get", f"{LIGHTS}/session", None),
              ("put", f"{LIGHTS}/session", {}), ("delete", f"{LIGHTS}/session", None)]  # fmt: skip
    for method, url, body in routes:
        more = {"json": body} if body is not None else {}
        assert getattr(rob, method)(url, **more).status_code == 403
        refused = getattr(guest, method)(url, **more)
        assert refused.status_code == 403 and refused.json()["error"]["code"] == "demo_restricted"
        for key in keys:
            assert getattr(home.as_ana.client, method)(url, headers=key, **more).status_code in (401, 403)
    assert home.strip.requests == []


# --- on and off -----------------------------------------------------------------------------------------------------------


def test_on_and_off(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    device = v.make_device(home.db, home.ana, "Kitchen")
    before = json.loads(json.dumps(home.strip.state))
    told: list[tuple[uuid.UUID, str, dict[str, Any]]] = []
    publish = events.publish
    monkeypatch.setattr(events, "publish", lambda *a, **k: told.append(a) or publish(*a, **k))
    now = home.on(device_id=str(device.id))
    assert (now["origin"], now["follows"], now["state"]) == ("person", "device", "playing")
    assert now["lights"] == [{"id": str(home.light.id), "status": "on", "code": None, "message": None}]
    assert home.music.player.asked_for == [(home.ana.id, device.id)]
    wait_for(lambda: len(home.strip.shown) > 20)
    wait_for(lambda: (runtime.current(home.ana.id) or {}).get("basis"))
    seen = home.as_ana.get(LIGHTS).json()
    assert seen["session"]["id"] == now["id"] and seen["session"]["basis"] == "live" and seen["ended"] is None
    assert seen["lights"][0]["in_use"] is False  # by oneself doesn't count
    assert wait_for(lambda: home.row().status == "ok")
    off = home.as_ana.delete(f"{LIGHTS}/session")
    assert off.json() == {"lights": 1, "put_back": True}
    done = home.as_ana.get(f"{LIGHTS}/session").json()
    assert (
        done["session"] is None and done["ended"]["reason"] == "stopped" and done["ended"]["put_back"] is True
    )
    assert home.as_ana.delete(f"{LIGHTS}/session").json() == {
        "lights": 0,
        "put_back": True,
    }  # twice does no harm
    assert told and all(e == (home.ana.id, "visualizer.settings.updated", {"what": "lights"}) for e in told)
    assert not home.strip.live
    assert home.strip.state == before
    assert home.music.player.closed == 1
    assert home.strip.problems == []


def test_on_again_goes_on(home: Home) -> None:
    """Pressing the button twice, or choosing another light, doesn't turn anything off in between."""
    first = home.on()
    other = home.add(fakes.Wled((20,), udpport=21399), name="Desk")
    asked = len(home.strip.requests)
    again = home.on()
    assert again["id"] == first["id"]
    assert {light["id"] for light in again["lights"]} == {str(home.light.id), str(other.id)}
    only = home.on(lights=[str(other.id)])
    assert only["id"] == first["id"] and [light["id"] for light in only["lights"]] == [str(other.id)]
    wait_for(lambda: not home.strip.live)
    assert len(home.strip.requests) <= asked + 4
    # another player: the music comes from elsewhere, so it begins again
    device = v.make_device(home.db, home.ana, "Phone")
    moved = home.on(device_id=str(device.id))
    assert moved["id"] != first["id"] and moved["follows"] == "device"


@pytest.mark.parametrize(
    ("body", "status"),
    [({"device_id": "nope"}, 422), ({"lights": []}, 422), ({"lights": ["x"]}, 422), ({"lights": [str(uuid.UUID(int=1))]}, 404),
     ({"device_id": str(uuid.UUID(int=1))}, 404), ({"user_id": "x"}, 422), ({"lights": [str(uuid.UUID(int=n)) for n in range(40)]}, 422)],
)  # fmt: skip
def test_what_cannot_be_turned_on(home: Home, body: dict[str, Any], status: int) -> None:
    assert home.as_ana.put(f"{LIGHTS}/session", json=body).status_code == status
    assert runtime.current(home.ana.id) is None and home.strip.requests == []


def test_the_player_of_somebody_else_is_not_followed(home: Home) -> None:
    theirs = v.make_device(home.db, home.ben, "Ben's phone")
    assert home.as_ana.put(f"{LIGHTS}/session", json={"device_id": str(theirs.id)}).status_code == 404
    assert home.as_ben.put(f"{LIGHTS}/session", json={"device_id": str(theirs.id)}).status_code == 200


def test_one_persons_lights_at_a_time(home: Home) -> None:
    home.on()
    assert home.as_ben.get(LIGHTS).json()["lights"][0]["in_use"] is True
    assert home.as_ben.get(LIGHTS).json()["session"] is None  # whose they are isn't said
    refused = home.as_ben.put(f"{LIGHTS}/session")
    assert home.reason(refused) == "in_use"
    assert "ana" not in refused.text.lower()
    assert home.as_ben.delete(f"{LIGHTS}/session").json()["lights"] == 0  # nor can they turn them off
    assert runtime.current(home.ana.id) is not None
    home.as_ana.delete(f"{LIGHTS}/session")
    assert home.on(home.as_ben)["lights"][0]["status"] == "on"


def test_a_light_that_is_free_later_joins_in(home: Home) -> None:
    home.add(fakes.Wled((20,), udpport=21399), name="Desk")
    home.on(lights=[str(home.light.id)])
    theirs = home.on(home.as_ben)
    assert {light["status"] for light in theirs["lights"]} == {"on", "in_use"}
    home.as_ana.delete(f"{LIGHTS}/session")
    wait_for(
        lambda: (
            {light["status"] for light in home.as_ben.get(f"{LIGHTS}/session").json()["session"]["lights"]}
            == {"on"}
        )
    )


def test_a_device_that_does_not_answer_does_not_hold_up_the_answer(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime, "FIRST_ANSWERS_S", 0.5)
    home.strip.hang = True
    began = time.monotonic()
    now = home.on()
    assert time.monotonic() - began < 3
    assert now["lights"][0]["status"] == "starting"


def test_one_switch_at_a_time_and_nobody_waits_behind_it(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(runtime, "FIRST_ANSWERS_S", 3.0)
    home.strip.hang = True
    asked = len(home.strip.requests)
    first: list[Any] = []
    switching = threading.Thread(target=lambda: first.append(home.as_ana.put(f"{LIGHTS}/session", json={})))
    switching.start()
    wait_for(lambda: len(home.strip.requests) > asked, 10)  # the first one is talking to the lamps
    began = time.monotonic()
    assert home.reason(v.as_user(home.app, "ana").put(f"{LIGHTS}/session", json={})) == "busy"
    assert time.monotonic() - began < 1.5
    switching.join(20)
    assert first and first[0].status_code == 200, first


# --- their settings -------------------------------------------------------------------------------------------------------


def test_settings_are_kept_and_followed_at_once(home: Home) -> None:
    seen = home.as_ana.get(LIGHTS).json()
    assert seen["settings"]["react"] == "energy" and seen["gentle"] is False
    home.on()
    changed = home.as_ana.patch(
        f"{LIGHTS}/settings",
        json={"colors": "own", "own_colors": ["#0000FF"], "react": "calm", "show": "whole"},
    )
    assert changed.status_code == 200, changed.text
    assert changed.json()["settings"]["own_colors"] == ["#0000ff"]
    wait_for(lambda: home.strip.shown[-1][1][2] > 30 and max(home.strip.shown[-1][1][:2]) < 6)
    dark = home.as_ana.patch(f"{LIGHTS}/settings", json={"brightness": 0.1}).json()["settings"]
    assert dark["brightness"] == 0.1 and dark["react"] == "calm"  # the others stay
    wait_for(lambda: max(home.strip.shown[-1][1]) < 6)
    back = home.as_ana.patch(f"{LIGHTS}/settings", json=dict.fromkeys(dark)).json()["settings"]
    assert back == preferences.LightChoices().model_dump(mode="json")
    assert home.as_ben.get(LIGHTS).json()["settings"]["colors"] == "song"


def test_reduced_flashing_makes_the_lights_gentle(home: Home) -> None:
    v.set_preferences(home.db, home.ana, safety={"flashing": "reduced"})
    assert home.as_ana.get(LIGHTS).json()["gentle"] is True
    home.as_ana.patch(f"{LIGHTS}/settings", json={"gentle": False})
    assert home.as_ana.get(LIGHTS).json()["gentle"] is False


@pytest.mark.parametrize(
    "change",
    [{"brightness": 1.01}, {"brightness": 0}, {"brightness": "NaN"}, {"react": "strobe"}, {"own_colors": ["red"]}, {"rise_ms": -1},
     {"own_colors": ["#000000"] * 7}, {"use": ["x"]}, {"use": "all"}, {"use": [str(uuid.UUID(int=5))]}, {"use": [None]}, {"flash": True},
     {"use": {"a": 1}}, {"on_pause": "off"}, {"quiet": "perhaps"}, {"fall_ms": 10**9}],
)  # fmt: skip
def test_settings_that_do_not_exist(home: Home, change: dict[str, Any]) -> None:
    answer = home.as_ana.patch(f"{LIGHTS}/settings", json=change)
    assert answer.status_code == 422, answer.text
    assert next(iter(answer.json()["error"]["details"]["fields"])).split(".")[0] == next(iter(change))


def test_which_lights_are_used(home: Home) -> None:
    desk = home.add(fakes.Wled((20,), udpport=21399), name="Desk")
    chosen = home.as_ana.patch(f"{LIGHTS}/settings", json={"use": [str(desk.id)]})
    assert chosen.status_code == 200, chosen.text
    assert [light["id"] for light in home.on()["lights"]] == [str(desk.id)]
    home.admin.delete(f"{LIGHTS}/devices/{desk.id}")
    # the one that is gone doesn't stand in the way of the page, which sends the list as it was
    kept = home.as_ana.patch(f"{LIGHTS}/settings", json={"use": [str(desk.id), str(home.light.id)]})
    assert kept.status_code == 200, kept.text
    assert [light["id"] for light in home.on()["lights"]] == [str(home.light.id)]


# --- what changes meanwhile -----------------------------------------------------------------------------------------------


def test_turned_off_on_the_server(home: Home) -> None:
    home.on()
    current = home.admin.get("/api/v1/settings/visualizer").json()
    answer = home.admin.put("/api/v1/settings/visualizer", json={**current, "lights_enabled": False})
    assert answer.status_code == 200, answer.text
    assert home.ended() == "lights_off"
    wait_for(lambda: not home.strip.live)


def test_turned_off_by_the_person(home: Home) -> None:
    home.on()
    v.set_preferences(home.db, home.ana, enabled=False)
    wait_for(lambda: runtime.current(home.ana.id) is None)
    assert (runtime.ended(home.ana.id) or {})["reason"] == "person"
    assert home.as_ana.get(LIGHTS).status_code == 409


def test_an_account_that_is_closed(home: Home) -> None:
    home.on()
    v.deactivate(home.db, home.ana)
    wait_for(lambda: runtime.current(home.ana.id) is None)
    assert (runtime.ended(home.ana.id) or {})["reason"] == "account"
    assert not home.strip.live


def test_a_light_that_is_taken_away(home: Home) -> None:
    home.on()
    home.admin.patch(f"{LIGHTS}/devices/{home.light.id}", json={"allowed": "admins"})
    assert home.ended() == "none"
    home.admin.patch(f"{LIGHTS}/devices/{home.light.id}", json={"allowed": "everyone"})
    home.on()
    assert home.admin.delete(f"{LIGHTS}/devices/{home.light.id}").status_code == 204
    wait_for(lambda: runtime.current(home.ana.id) is None)
    wait_for(lambda: not home.strip.live)


def test_a_new_brightness_cap_holds_at_once(home: Home) -> None:
    home.on()
    home.admin.patch(f"{LIGHTS}/devices/{home.light.id}", json={"max_brightness": 0.1})
    wait_for(lambda: home.strip.shown and home.strip.live and 0 < max(home.strip.shown[-1][1]) <= 4)


def test_nobody_listens_any_more(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session, "GONE_S", 0.4)
    home.on()
    home.music.player.leave()
    assert home.ended() == "player_gone"
    wait_for(lambda: not home.strip.live)


# --- a device that fails --------------------------------------------------------------------------------------------------


def test_administrators_are_told_once_and_nothing_personal(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session, "MAX_FAILURES", 2)
    monkeypatch.setattr(session, "PAUSED_S", 0.2)
    home.on()
    home.strip.fail = (500, None)
    home.strip.live_until = 0
    home.strip.receives_live = False
    wait_for(lambda: home.row().status == "paused", 15)
    time.sleep(1)
    notices = list(home.db.scalars(select(Notification).where(Notification.title == "A light was paused")))
    assert len(notices) == 1  # one administrator, one notice, however often it fails
    assert notices[0].data == {
        "kind": "visualizer_light",
        "light_id": str(home.light.id),
        "code": home.row().last_error,
    }
    text = f"{notices[0].title} {notices[0].body}"
    assert "ana" not in text.lower().split() and "Shelf" not in text and "192.168" not in text
    light = home.as_ana.get(f"{LIGHTS}/session").json()["session"]["lights"][0]
    assert light["status"] in ("paused", "retrying") and light["message"]
    home.strip.fail, home.strip.receives_live = None, True
    wait_for(lambda: home.row().status == "ok", 15)


# --- a server that stops, or crashes --------------------------------------------------------------------------------------


def _calm(home: Home) -> dict[str, Any]:
    """The strip as single colors, which have to be written back."""
    home.admin.patch(f"{LIGHTS}/devices/{home.light.id}", json={"mode": "calm"})
    return dict(json.loads(json.dumps(home.strip.state)))


def test_a_server_that_stops_puts_the_lamps_back(home: Home) -> None:
    before = _calm(home)
    home.on()
    wait_for(lambda: home.strip.state != before)
    runtime.finish()
    assert home.strip.state == before
    assert (runtime.ended(home.ana.id) or {})["reason"] == "server"
    assert home.row().snapshot is None
    assert runtime.held([home.light.id]) == set()


def test_after_a_crash_the_lamps_are_put_back_on_the_next_start(home: Home) -> None:
    before = _calm(home)
    home.on()
    wait_for(lambda: home.strip.state != before)
    row = home.row()
    kept, kept_at = row.snapshot, row.snapshot_at
    assert kept is not None and kept_at is not None
    colored = json.loads(json.dumps(home.strip.state))
    runtime.finish()
    # as if the process had just been killed: its colors, and what it remembered
    home.strip.state.update(colored)
    row = home.row()
    row.snapshot, row.snapshot_at = kept, kept_at
    home.db.commit()
    assert home.admin.get(f"{LIGHTS}/devices/{home.light.id}").json()["to_be_put_back"] is True
    runtime.begin()
    wait_for(lambda: home.strip.state == before)
    wait_for(lambda: home.row().snapshot is None)


def test_what_is_too_old_is_not_put_back(home: Home) -> None:
    row = home.row()
    row.snapshot, row.snapshot_at = {"on": True, "bri": 1, "seg": []}, utcnow() - timedelta(hours=3)
    home.db.commit()
    home.strip.requests.clear()
    assert store.left_behind() == []
    runtime.begin()
    time.sleep(0.5)
    assert home.strip.requests == []  # somebody has changed it by hand since


def test_the_same_person_takes_over_from_a_process_that_is_gone(
    home: Home, monkeypatch: pytest.MonkeyPatch
) -> None:
    ask = runtime.ask
    monkeypatch.setattr(runtime, "ask", lambda op, request, seconds=1.0: ask(op, request, 0.2))
    gone = {"id": str(uuid.uuid4()), "process": "dead", "started_at": utcnow().isoformat(), "origin": "person", "device_id": None,
            "follows": "any", "state": "playing", "basis": "live", "lights": [{"id": str(home.light.id), "status": "on"}]}  # fmt: skip
    get_redis().set(f"visualizer:lights:session:{home.ana.id}", json.dumps(gone), ex=30)
    get_redis().set(f"visualizer:lights:held:{home.light.id}", f"dead:{home.ana.id}", ex=30)
    assert home.reason(home.as_ben.put(f"{LIGHTS}/session")) == "in_use"  # it could still be there
    assert home.on()["lights"][0]["status"] == "on"


def test_nothing_in_recovery_mode(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    home.on()
    monkeypatch.setattr(recovery_mode, "is_active", lambda db: True)
    assert home.ended() == "recovery"
    assert home.reason(home.as_ana.put(f"{LIGHTS}/session")) == "recovery"
    seen = home.as_ana.get(LIGHTS).json()
    assert (seen["enabled"], seen["reason"], seen["lights"]) == (False, "recovery", [])
    row = home.row()
    row.snapshot, row.snapshot_at = {"on": True}, utcnow()
    home.db.commit()
    assert store.left_behind() == []


# --- Sonara Flow, in another process --------------------------------------------------------------------------------------


@pytest.fixture
def worker(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    """Calls from the test are those of a worker: the lights run elsewhere, and only messages reach them."""
    runtime.begin()  # the API process
    there = runtime.running()
    assert there is not None and there.listening.wait(5)
    start, stop = runtime.start, runtime.stop

    def as_worker(call: Any) -> Any:
        def go(*args: Any, **more: Any) -> Any:
            if threading.current_thread() is not threading.main_thread():
                return call(*args, **more)
            runtime._runtime = None
            try:
                return call(*args, **more)
            finally:
                runtime._runtime = there

        return go

    monkeypatch.setattr(runtime, "start", as_worker(start))
    monkeypatch.setattr(runtime, "stop", as_worker(stop))


def flow(home: Home, **more: Any) -> dict[str, Any]:
    with session_scope() as db:
        user = db.get(User, home.ana.id)
        assert user is not None
        return service.for_flow(db, user, **more)


def test_a_workflow_turns_lights_on_and_off(home: Home, worker: None) -> None:
    desk = home.add(fakes.Wled((20,), udpport=21399), name="Desk")
    both = sorted([str(home.light.id), str(desk.id)])
    assert flow(home, on=False) == {"lights": 0, "light_ids": [], "code": "nothing_on"}
    done = flow(home, on=True)
    assert (done["lights"], sorted(done["light_ids"]), done["code"]) == (2, both, "on")
    now = home.as_ana.get(f"{LIGHTS}/session").json()["session"]
    assert now["origin"] == "flow" and now["follows"] == "any"
    one = flow(home, on=False, light_id=desk.id)
    assert one == {"lights": 1, "light_ids": [str(desk.id)], "code": "off"}
    assert [light["id"] for light in home.as_ana.get(f"{LIGHTS}/session").json()["session"]["lights"]] == [
        str(home.light.id)
    ]
    assert flow(home, on=False, light_id=desk.id)["code"] == "nothing_on"
    more = flow(home, on=True, light_id=desk.id)  # joins what is on
    assert sorted(more["light_ids"]) == both
    assert sorted(flow(home, on=False)["light_ids"]) == both
    assert home.as_ana.get(f"{LIGHTS}/session").json()["ended"]["reason"] == "stopped"
    wait_for(lambda: not home.strip.live)


def test_a_workflow_gets_the_same_errors(home: Home, worker: None, monkeypatch: pytest.MonkeyPatch) -> None:
    with pytest.raises(NotFound):
        flow(home, on=True, light_id=uuid.uuid4())
    with pytest.raises(NotFound):
        flow(home, on=True, device_id=v.make_device(home.db, home.ben, "Ben's").id)
    home.on(home.as_ben)
    with pytest.raises(SonaraError) as busy:  # decided over there, told here
        flow(home, on=True)
    assert (busy.value.status_code, (busy.value.details or {})["reason"]) == (409, "in_use")
    v.set_preferences(home.db, home.ana, enabled=False)
    with pytest.raises(VisualizerDisabled):
        flow(home, on=True)
    v.set_preferences(home.db, home.ana, enabled=True)
    v.set_settings(home.db, lights_enabled=False)
    with pytest.raises(Conflict) as off:
        flow(home, on=True)
    assert (off.value.details or {})["reason"] == "lights_off"


def test_a_workflow_when_no_api_process_answers(home: Home, monkeypatch: pytest.MonkeyPatch) -> None:
    runtime.finish()
    with pytest.raises(ServiceUnavailable) as nobody:
        flow(home, on=True)
    assert (nobody.value.details or {})["reason"] == "nobody"
    assert home.strip.requests == []


def test_nonsense_on_the_channel_is_ignored(home: Home) -> None:
    home.on()
    for text in ("", "{", "[]", '{"op": "start"}', '{"op": "stop", "request": {"user_id": "x"}}', '{"op": 1, "request": 2}',
                 json.dumps({"op": "explode", "request": {"user_id": str(home.ana.id)}})):  # fmt: skip
        get_redis().publish("visualizer:lights", text)
    get_redis().publish(
        "visualizer:lights", json.dumps({"op": "stop", "id": "1", "request": {"user_id": str(home.ana.id)}})
    )
    assert home.ended() == "stopped"  # it still listens


# --- what others are told -------------------------------------------------------------------------------------------------


def test_capabilities_and_the_tick(home: Home) -> None:
    assert capabilities.of(home.db, home.ana)["lights"] is True
    assert home.as_ana.get(f"{v.API}/capabilities").json()["lights"] is True
    v.set_settings(home.db, lights_enabled=False)
    assert capabilities.of(home.db, home.ana)["lights"] is False


def test_many_people_at_once(home: Home) -> None:
    """Requests of two people from many threads end in one session each, and one device each at most."""
    ben = Player()
    home.music.players[home.ben.id] = ben
    home.add(fakes.Wled((20,), udpport=21399), name="Desk")
    problems: list[str] = []

    def press(person: ApiClient) -> None:
        for _ in range(4):
            answer = person.put(f"{LIGHTS}/session")
            if answer.status_code not in (200, 409):
                problems.append(answer.text)

    threads = [
        threading.Thread(target=press, args=(p,))
        for p in (home.as_ana, home.as_ben, home.as_ana, home.as_ben)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(60)
    assert problems == []
    running = runtime.running()
    assert running is not None and len(running._sessions) <= 2
    home.as_ana.delete(f"{LIGHTS}/session")
    home.as_ben.delete(f"{LIGHTS}/session")
    wait_for(lambda: not home.strip.live)
    assert runtime.held([home.light.id]) == set()
