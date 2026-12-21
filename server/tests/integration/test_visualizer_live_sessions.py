"""What is connected now, and what becomes of the picture (Phase 44): the list of players and what follows them, telling and ending
displays, reports in codes, the events for people's own pages, workflows and modules, and the server's numbers."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.services import metrics
from sonara.services.visualizer import live, registry
from sonara.services.visualizer.live import reports
from tests import visualizer_helpers as v
from tests.visualizer_live_helpers import Studio, Wire, eventually

pytestmark = pytest.mark.integration

URL = f"{v.API}/sessions"


@pytest.fixture
def studio(app: Any, client: TestClient, db: Session) -> Iterator[Studio]:
    made = Studio(app, client, db)
    yield made
    live.hub.reset()


def _ok(answer: Any, status: int = 200) -> Any:
    assert answer.status_code == status, answer.text
    return answer.json() if answer.content else None


def _fails(answer: Any, status: int, code: str) -> dict[str, Any]:
    assert answer.status_code == status, answer.text
    error: dict[str, Any] = answer.json()["error"]
    assert error["code"] == code, error
    return error


# --- the list ---------------------------------------------------------------------------------------------------------------


def test_players_and_what_follows_them(studio: Studio) -> None:
    empty = _ok(studio.api.get(URL))
    assert empty["players"] == [] and empty["companions"] == []
    assert empty["limits"] == {"display": 5, "overlay": 5, "reader": 5}
    source, overlay, inside = studio.plays(mode="immersive"), studio.overlay(), uuid.uuid4()
    source.preset("builtin:aurora")
    source.companions((inside, "Second window"))
    with (
        studio.display("Living room") as tv,
        studio.shows(overlay) as obs,
        studio.reads(studio.key(), name="Lamp", streams=["beats"], hz=5) as lamp,
    ):
        for wire in (tv, obs, lamp):
            wire.next("session")
        tv.say({"type": "status", "preset_ref": "builtin:aurora", "basis": "measured"})
        assert eventually(lambda: _by_name(studio, "Living room")["preset_ref"])
        found = _ok(studio.api.get(URL))
        player = found["players"][0]
        assert (
            player["session"] == str(studio.laptop.id)
            and player["name"] == "Laptop"
            and player["followers"] == 4
        )
        assert player["live"] and player["active"] and player["playing"] and player["mode"] == "immersive"
        assert player["preset_ref"] == "builtin:aurora" and player["track_id"] == str(studio.tune.id)
        by = {c["name"]: c for c in found["companions"]}
        assert set(by) == {"Living room", "Stream", "Lamp", "Second window"}
        assert by["Living room"]["role"] == "display" and by["Living room"]["basis"] == "measured"
        assert by["Living room"]["automatic"] and not by["Living room"]["same_browser"]
        assert by["Stream"]["overlay_id"] == overlay["id"] and by["Stream"]["api_key_id"] is None
        assert by["Lamp"]["api_key_id"] and by["Lamp"]["streams"] == ["beats"] and by["Lamp"]["hz"] == 5
        assert by["Second window"]["same_browser"] and by["Second window"]["id"] == str(inside)
        assert "viz_" not in str(found) and "snr_" not in str(found)
        for api in (studio.ben_api, studio.admin):  # nobody sees another person's
            assert _ok(api.get(URL))["companions"] == []
    source.gone()


def _by_name(studio: Studio, name: str) -> dict[str, Any]:
    items = [c for c in _ok(studio.api.get(URL))["companions"] if c["name"] == name]
    assert items, name
    return dict(items[0])


def test_who_may_see_and_end(studio: Studio) -> None:
    with TestClient(studio.app, base_url="http://testserver") as nobody:
        assert nobody.get(URL).status_code == 401
        key = {"Authorization": f"Bearer {studio.key()}"}
        assert nobody.get(URL, headers=key).status_code == 403  # a program doesn't see the others
        assert nobody.delete(URL, headers=key).status_code == 403
    v.set_settings(studio.db, enabled=False)
    _fails(studio.api.get(URL), 409, "visualizer_disabled")
    assert _ok(studio.api.delete(URL)) == {"ended": 0}  # cleaning up works always


# --- telling and ending --------------------------------------------------------------------------------------------------------


def test_a_display_is_told_from_afar(studio: Studio) -> None:
    source = studio.plays()
    phone = studio.plays(studio.other, studio.phone)
    with studio.display("TV") as tv:
        tv.until("state", lambda s: s["state"])
        ident = _by_name(studio, "TV")["id"]
        url = f"{URL}/{ident}"
        assert studio.api.patch(url, json={"name": " Living   room "}).status_code == 204
        assert tv.next("command") == {"type": "command", "action": "name", "name": "Living room"}
        assert eventually(
            lambda: [c["name"] for c in _ok(studio.api.get(URL))["companions"]] == ["Living room"]
        )
        assert studio.api.patch(url, json={"session": str(studio.laptop.id)}).status_code == 204
        assert tv.next("command") == {"type": "command", "action": "follow", "session": str(studio.laptop.id)}
        tv.until("state", lambda s: (s["track"] or {}).get("title") == "Night Drive")
        assert _by_name(studio, "Living room")["automatic"] is False
        assert studio.api.patch(url, json={"session": None}).status_code == 204
        tv.until("state", lambda s: (s["track"] or {}).get("title") == "Morning")
        assert (
            studio.api.patch(url, json={"preset_ref": "builtin:aurora", "brightness": 0.4}).status_code == 204
        )
        assert tv.until("command", lambda c: c["action"] == "preset")["ref"] == "builtin:aurora"
        assert tv.next("command") == {"type": "command", "action": "brightness", "value": 0.4}
        assert studio.api.patch(url, json={"preset_ref": None, "reload": True}).status_code == 204
        assert tv.next("command")["ref"] is None and tv.next("command")["action"] == "reload"
        for body in ({"name": ""}, {"name": "\n"}, {"session": str(uuid.uuid4())}, {"preset_ref": "builtin:nope"},
                     {"brightness": 0}, {"preset_ref": "https://example.com"}):  # fmt: skip
            _fails(studio.api.patch(url, json=body), 422, "validation_error")
        tv.quiet("command")
        for api in (studio.ben_api, studio.admin):
            _fails(api.patch(url, json={"name": "Mine now"}), 404, "not_found")
        with studio.reads(studio.key(), name="Lamp") as lamp:  # only displays do as they are told
            lamp.next("session")
            _fails(
                studio.api.patch(f"{URL}/{_by_name(studio, 'Lamp')['id']}", json={"name": "x"}),
                404,
                "not_found",
            )
    source.gone()
    phone.gone()


def test_ending_one_and_all(studio: Studio) -> None:
    source, inside = studio.plays(), uuid.uuid4()
    with (
        studio.display("TV") as tv,
        studio.reads(studio.key(), name="Lamp") as lamp,
        studio.display(api=studio.ben_api) as his,
        Wire(studio.api.client, role="source", device_id=str(studio.phone.id)) as player,
    ):
        for wire in (tv, lamp, his):
            wire.next("session")
        player.say({"type": "companions", "items": [{"id": str(inside), "name": "Second window"}]})
        assert eventually(lambda: len(live.hub.displays(studio.ana.id)) == 3)
        ident = _by_name(studio, "TV")["id"]
        for api in (studio.ben_api, studio.admin):
            _fails(api.delete(f"{URL}/{ident}"), 404, "not_found")
        assert studio.api.delete(f"{URL}/{ident}").status_code == 204
        assert tv.next("bye")["reason"] == "cut_off" and tv.closed() == 4410
        assert eventually(lambda: len(live.hub.displays(studio.ana.id)) == 2)
        _fails(studio.api.delete(f"{URL}/{ident}"), 404, "not_found")
        assert _ok(studio.api.delete(URL)) == {"ended": 2}
        assert lamp.next("bye")["reason"] == "cut_off" and lamp.closed() == 4410
        # a display in the player's own browser has no socket: the player's page passes it on
        assert player.next("relay") == {
            "type": "relay",
            "to": [str(inside)],
            "message": {"type": "bye", "reason": "cut_off"},
        }
        his.say({"type": "ping", "t": 1})
        assert his.next("pong")  # another person's display goes on
    source.gone()


# --- reports ---------------------------------------------------------------------------------------------------------------------


def _counted() -> dict[tuple[str, str, str], int]:
    from sonara.db.session import get_sessionmaker

    with get_sessionmaker()() as db:
        today = utcnow().date()
        return {
            (r["event"], r["backend"], r["client"]): r["count"]
            for r in metrics.days(db, "visualizer", today, today)
        }


def _hooks(seen: Any, name: str) -> list[dict[str, Any]]:
    return [payload for event, payload, _ in seen.hooks if event == name]


def test_what_a_player_reports(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    source_id = str(studio.laptop.id)
    where = {"device_id": source_id, "device_type": "browser"}
    player = Wire(studio.api.client, role="source", device_id=source_id)
    with v.recorded_events(monkeypatch) as seen, player:
        player.next("wanted")
        player.say({"type": "report", "event": "started", "preset_ref": "builtin:aurora", "mode": "immersive",
                    "backend": "webgl2"})  # fmt: skip
        assert eventually(lambda: _hooks(seen, "visualizer.started"))
        player.say(
            {"type": "report", "event": "started", "preset_ref": "builtin:aurora"}
        )  # the same once more
        player.say({"type": "report", "event": "preset", "preset_ref": "builtin:pulse", "cause": "person"})
        player.say({"type": "report", "event": "preset", "preset_ref": "builtin:aurora", "cause": "rotation"})
        player.say({"type": "report", "event": "fallback", "backend": "canvas2d"})
        player.say({"type": "report", "event": "context_lost", "backend": "webgl2"})
        player.say({"type": "report", "event": "slow", "preset_ref": "builtin:aurora", "backend": "webgl2"})
        player.say({"type": "report", "event": "error", "preset_ref": "builtin:aurora", "backend": "webgl2",
                    "code": "shader_compile", "message": "ERROR: 0:12 void main secret"})  # fmt: skip
        player.say({"type": "report", "event": "ended", "seconds": 90})
        assert eventually(lambda: _hooks(seen, "visualizer.stopped"))
    assert _hooks(seen, "visualizer.started") == [
        {**where, "preset_ref": "builtin:aurora", "mode": "immersive"}
    ]
    # only what somebody chose starts workflows
    assert _hooks(seen, "visualizer.preset.changed") == [
        {**where, "preset_ref": "builtin:pulse", "previous_preset_ref": "builtin:aurora"}]  # fmt: skip
    changes = [p for _, t, p in seen.realtime if t == "visualizer.preset.changed"]
    assert [c["cause"] for c in changes] == ["person", "rotation"]
    assert _hooks(seen, "visualizer.error") == [
        {**where, "preset_ref": "builtin:aurora", "backend": "webgl2", "code": "too_slow"},
        {**where, "preset_ref": "builtin:aurora", "backend": "webgl2", "code": "shader_compile"}]  # fmt: skip
    assert _hooks(seen, "visualizer.stopped") == [
        {**where, "preset_ref": "builtin:aurora", "mode": "immersive", "seconds": 90}]  # fmt: skip
    assert "secret" not in str(seen.hooks) + str(seen.realtime)
    assert _counted() == {("started", "webgl2", "web"): 1, ("started", "other", "web"): 1,
                          ("fallback", "canvas2d", "web"): 1, ("context_lost", "webgl2", "web"): 1,
                          ("stopped", "webgl2", "web"): 1, ("error", "webgl2", "web"): 1}  # fmt: skip


def test_a_report_without_a_socket(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    url, body = (
        f"{URL}/report",
        {"device_id": str(studio.laptop.id), "event": "started", "preset_ref": "builtin:aurora"},
    )
    with v.recorded_events(monkeypatch) as seen:
        assert (
            studio.api.post(url, json={**body, "client": "desktop", "backend": "webgl2"}).status_code == 204
        )
        assert _hooks(seen, "visualizer.started") and seen.hooks[0][2] == studio.ana.id
        assert ("started", "webgl2", "desktop") in _counted()
        for bad in ({"event": "dance"}, {"code": "Not A Code"}, {"code": "<script>"}, {"seconds": -1}, {"text": "hello"},
                    {"client": "toaster"}, {"backend": "metal"}):  # fmt: skip
            answer = studio.api.post(url, json={**body, **bad})
            assert answer.status_code == 422, bad
        for device in (str(uuid.uuid4()), str(v.make_device(studio.db, studio.ben, "His").id)):
            _fails(studio.api.post(url, json={**body, "device_id": device}), 404, "not_found")
        assert studio.api.client.post(url, json=body).status_code == 403  # no CSRF header
    assert studio.api.post(url, json={**body, "event": "ended", "seconds": 5}).status_code == 204
    for _ in range(70):
        answer = studio.api.post(url, json={**body, "event": "fallback"})
    _fails(answer, 429, "rate_limited")


def test_too_many_reports_over_the_socket(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.api import visualizer_ws

    monkeypatch.setattr(visualizer_ws, "MAX_REPORTS", 2)
    with Wire(studio.api.client, role="source", device_id=str(studio.laptop.id)) as player:
        for _ in range(3):
            player.say({"type": "report", "event": "error", "preset_ref": "builtin:aurora", "code": "x"})
        assert player.next("error")["code"] == "too_many"


def test_a_page_that_goes_without_a_word(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    """A closed laptop doesn't report: the server notices, and a page that comes back at once never left."""
    monkeypatch.setattr(reports, "LEFT_S", 0.3)
    source_id = str(studio.laptop.id)
    with v.recorded_events(monkeypatch) as seen:
        for _ in range(2):
            with Wire(studio.api.client, role="source", device_id=source_id) as player:
                player.say({"type": "report", "event": "started", "preset_ref": "builtin:aurora"})
                assert eventually(lambda: reports.is_open(studio.ana.id, studio.laptop.id))
        assert eventually(lambda: _hooks(seen, "visualizer.stopped"))
    assert len(_hooks(seen, "visualizer.started")) == 1 and len(_hooks(seen, "visualizer.stopped")) == 1
    assert not reports.is_open(studio.ana.id, studio.laptop.id)


def test_a_picture_that_is_closed_without_a_report(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    with (
        v.recorded_events(monkeypatch) as seen,
        Wire(studio.api.client, role="source", device_id=str(studio.laptop.id)) as player,
    ):
        player.say({"type": "report", "event": "started", "preset_ref": "builtin:aurora"})
        for mode in ("view", "off", "off"):
            player.say({"type": "state", "state": {"track_id": None, "mode": mode}})
        assert eventually(lambda: _hooks(seen, "visualizer.stopped"))
        player.say({"type": "ping", "t": 1})
        player.next("pong")
    assert len(_hooks(seen, "visualizer.stopped")) == 1


def test_displays_that_come_and_go(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reports, "BACK_S", 1)
    source, overlay, ident = studio.plays(), studio.overlay(), uuid.uuid4()
    with v.recorded_events(monkeypatch) as seen:
        for _ in range(2):  # a reconnect isn't news
            with studio.display(ident=ident) as tv:
                tv.next("session")
        with studio.shows(overlay) as obs, studio.reads(studio.key()) as program:
            obs.next("session")
            program.next("session")
        assert eventually(lambda: len(_hooks(seen, "visualizer.companion.disconnected")) == 2, seconds=8)
    came = _hooks(seen, "visualizer.companion.connected")
    assert [c["role"] for c in came] == ["display", "overlay"]  # programs aren't pictures
    assert came[0] == {"session_id": str(ident), "device_id": str(studio.laptop.id), "role": "display"}
    assert {t for _, t, _ in seen.realtime} >= {
        "visualizer.companion.connected",
        "visualizer.companion.disconnected",
    }
    source.gone()


def test_every_event_is_sent_somewhere(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    """The six of the registry, with exactly the keys Flow offers for them."""
    monkeypatch.setattr(reports, "BACK_S", 1)
    with v.recorded_events(monkeypatch) as seen:
        with (
            Wire(studio.api.client, role="source", device_id=str(studio.laptop.id)) as player,
            studio.display() as tv,
        ):
            tv.next("session")
            for event in ("started", "preset", "error", "ended"):
                player.say({"type": "report", "event": event, "preset_ref": "builtin:aurora"})
            assert eventually(lambda: _hooks(seen, "visualizer.stopped"))
        assert eventually(lambda: {name for name, _, _ in seen.hooks} >= set(registry.EVENTS), seconds=8), (
            seen.hooks
        )
    for name, payload, user_id in seen.hooks:
        if name in registry.EVENTS:
            assert set(payload) == set(registry.EVENTS[name].payload), name
            assert user_id == studio.ana.id


# --- realtime ----------------------------------------------------------------------------------------------------------------------


def test_colors_are_told_rarely(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.api import visualizer_ws

    told: list[Any] = []
    monkeypatch.setattr(visualizer_ws, "tell", lambda *said: told.append(said[1:]))
    with Wire(studio.api.client, role="source", device_id=str(studio.laptop.id)) as player:
        for color in ("#111111", "#222222", "#333333"):
            player.say({"type": "palette", "colors": [color], "source": "artwork"})
        player.say({"type": "palette", "colors": ["#444444"], "source": "theme"})
        player.say({"type": "ping", "t": 1})
        player.next("pong")
    assert told == [("visualizer.palette.changed", {"device_id": studio.laptop.id, "source": s})
                    for s in ("artwork", "theme")]  # fmt: skip


def test_nothing_is_left_in_redis_for_long(studio: Studio) -> None:
    source, overlay = studio.plays(), studio.overlay()
    source.preset("builtin:aurora")
    with studio.shows(overlay) as obs:
        obs.next("session")
        assert eventually(lambda: get_redis().keys("viz:*"))
        for key in get_redis().keys("viz:*"):
            assert 0 < get_redis().ttl(key) <= reports.OPEN_TTL_S, key
    source.gone()
