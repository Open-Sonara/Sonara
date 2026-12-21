"""``/ws/visualizer`` with the whole server around it (Phase 44): who gets in, what a display and a program hear, and what ends or
silences a connection the moment something changes."""

from __future__ import annotations

import threading
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import PublicProfile
from sonara.services import connect
from sonara.services.visualizer import live
from tests import visualizer_helpers as v
from tests.visualizer_live_helpers import FakeSource, Studio, Wire, encoded, eventually

pytestmark = pytest.mark.integration

ALL = ["state", "preset", "palette", "levels", "bands", "beats", "waveform"]


@pytest.fixture
def studio(app: Any, client: TestClient, db: Session) -> Iterator[Studio]:
    made = Studio(app, client, db)
    yield made
    live.hub.reset()


def _nobody(studio: Studio) -> TestClient:
    return TestClient(studio.app, base_url="http://testserver")


def _refused(wire: Wire, code: int, reason: str) -> None:
    with wire:
        assert wire.next("bye")["reason"] == reason
        assert wire.closed() == code


def _shown(wire: Wire, title: str) -> dict[str, Any]:
    return wire.until("state", lambda s: (s["track"] or {}).get("title") == title)


# --- a player and a display ----------------------------------------------------------------------------------------------


def test_a_display_shows_what_a_player_plays(studio: Studio) -> None:
    """From the page of the player to another screen, both over their sockets."""
    connect.mark_online(studio.ana.id, studio.laptop.id, "c")
    connect.set_active(studio.ana.id, studio.laptop.id)
    with studio.display(streams=ALL) as tv:
        hello = tv.next("hello")
        assert hello["role"] == "display" and hello["denied"] == [] and sorted(ALL) == hello["streams"]
        assert abs(hello["server_time"] - live.messages.now_ms()) < 5000
        assert tv.next("sessions")["items"][0]["name"] == "Laptop"
        assert tv.next("session") == {"type": "session", "session": str(studio.laptop.id), "name": "Laptop",
                                      "device_type": "browser", "live": False}  # fmt: skip
        with Wire(studio.api.client, role="source", device_id=str(studio.laptop.id)) as player:
            assert player.next("hello")["session"] == str(studio.laptop.id)
            wanted = player.until("wanted", lambda w: w["receivers"])
            assert wanted["hz"] == 30 and wanted["streams"] == ["bands", "beats", "levels", "waveform"]
            assert tv.until("session", lambda s: s["live"])["name"] == "Laptop"
            player.say({"type": "state", "state": {"track_id": str(studio.tune.id), "position": 12.5, "duration": 200,
                                                   "playing": True, "basis": "measured", "mode": "view"}})  # fmt: skip
            shown = _shown(tv, "Night Drive")
            assert shown["state"]["position"] == 12.5 and shown["state"]["basis"] == "measured"
            assert shown["track"]["artwork_id"] and shown["track"]["artists"] == ["Artist"]
            player.say({"type": "preset", "ref": "builtin:aurora", "controls": {"amount": 0.4}})
            assert tv.next("preset") == {"type": "preset", "ref": "builtin:aurora", "controls": {"amount": 0.4},
                                         "document": None}  # fmt: skip
            player.say({"type": "palette", "colors": ["#1F7A6D"], "source": "artwork"})
            assert tv.next("palette")["colors"] == ["#1f7a6d"]
            player.say({"type": "frame", "n": 1, "p": 12.6, "playing": True, "basis": "measured",
                        **encoded(bass=0.5, beats=4, waveform=True)})  # fmt: skip
            frame = tv.next("frame")
            assert frame["n"] == 1 and frame["bt"][0] == 4 and frame["wf"] and frame["lv"]
        # its page is gone: the display hears that, not nothing
        assert tv.until("session", lambda s: not s["live"])["session"] == str(studio.laptop.id)


def test_an_unsaved_preset_travels_checked(studio: Studio) -> None:
    connect.mark_online(studio.ana.id, studio.laptop.id, "c")
    with (
        studio.display() as tv,
        Wire(studio.api.client, role="source", device_id=str(studio.laptop.id)) as player,
    ):
        tv.until("session", lambda s: s["live"])
        player.say({"type": "state", "state": {"track_id": None}})
        player.say({"type": "preset", "ref": None, "document": v.foreign(v.document("Draft"))})
        document = tv.next("preset")["document"]
        assert document["meta"]["name"] == "Draft" and "exported_with" not in document
        for hostile in ("a layer nobody has", "a color that is markup"):
            player.say({"type": "preset", "ref": None, "document": v.HOSTILE[hostile]})
            assert player.next("error")["code"] == "bad_document"
        tv.quiet("preset")


def test_a_player_that_only_speaks_to_connect_is_followed_too(studio: Studio) -> None:
    """An older app, or a page that isn't open: what it plays, and that there is nothing live."""
    with studio.display() as tv:
        assert tv.next("session")["session"] is None
        studio.reports(studio.tune)
        state = _shown(tv, "Night Drive")["state"]
        assert state["basis"] == "none" and state["reason"] == "elsewhere" and state["position"] == 5
        studio.reports(studio.other, studio.phone)
        assert tv.until("session", lambda s: s["name"] == "Phone")["live"] is False
        _shown(tv, "Morning")


def test_a_display_follows_whom_it_is_told(studio: Studio) -> None:
    laptop, phone = studio.plays(), FakeSource(studio.ana.id, studio.phone.id)
    phone.state(studio.other.id)
    with studio.display(session=str(studio.phone.id)) as tv:
        _shown(tv, "Morning")
        tv.say({"type": "follow", "session": None})
        _shown(tv, "Night Drive")
        tv.say({"type": "follow", "session": str(uuid.uuid4())})
        assert tv.next("error")["code"] == "unknown_session"
        tv.say({"type": "follow", "session": "everything"})
        assert tv.next("error")["code"] == "bad_message"
    laptop.gone()
    phone.gone()


def test_the_page_of_a_player_is_asked_to_connect(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    """It only opens its socket when somebody looks: the realtime channel tells it."""
    from sonara.services.visualizer.live import world

    told: list[tuple[uuid.UUID, str, dict[str, Any]]] = []
    monkeypatch.setattr(world.realtime, "publish", lambda *said: told.append(said))
    connect.mark_online(studio.ana.id, studio.laptop.id, "c")
    connect.set_active(studio.ana.id, studio.laptop.id)
    with studio.display() as tv:
        tv.next("session")
        asked = (studio.ana.id, "visualizer.session.updated",
                 {"what": "wanted", "device_id": str(studio.laptop.id), "receivers": 1})  # fmt: skip
        assert eventually(lambda: asked in told), told
        assert eventually(lambda: any(p == {"what": "sessions"} for _, _, p in told))


# --- who gets in -------------------------------------------------------------------------------------------------------------


def test_who_may_connect(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    ana, mine = str(studio.laptop.id), str(uuid.uuid4())
    # nobody signed in
    _refused(Wire(_nobody(studio), role="display", id=mine), 4401, "unauthenticated")
    _refused(Wire(_nobody(studio), role="source", device_id=ana), 4401, "unauthenticated")
    # somebody else's device, a device that isn't there; an administrator is somebody else too
    for api in (studio.ben_api, studio.admin):
        _refused(Wire(api.client, role="source", device_id=ana), 4404, "unknown_device")
        with studio.display(api=api, session=ana) as tv:
            assert tv.next("session")["session"] is None
    _refused(Wire(studio.api.client, role="source", device_id=mine), 4404, "unknown_device")
    # a cookie counts only from Sonara's own pages
    elsewhere = {"origin": "https://elsewhere.example"}
    _refused(Wire(studio.api.client, elsewhere, role="display", id=mine), 4401, "unauthenticated")
    # a key isn't a person
    headers = {"authorization": f"Bearer {studio.key()}"}
    _refused(Wire(_nobody(studio), headers, role="display", id=mine), 4401, "unauthenticated")
    _refused(Wire(_nobody(studio), headers, role="source", device_id=ana), 4401, "unauthenticated")


def test_what_a_role_and_the_demo_allow(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    v.make_user(studio.db, "rob", role="restricted")
    _refused(studio.display(api=v.as_user(studio.app, "rob")), 4403, "permission")
    guest = v.demo_guest(studio.app, monkeypatch)
    with studio.display(api=guest) as tv:  # a guest of the demo may look at their own music on another screen
        assert tv.next("hello")["role"] == "display"


@pytest.mark.parametrize("first", [
    {"type": "ping"}, {"type": "hello", "version": 1, "role": "god"}, {"type": "hello", "version": 9, "role": "display"},
    {"type": "hello", "version": 1, "role": "source"}, {"type": "hello", "version": 1, "role": "display", "id": "../../x"},
    {"type": "hello", "version": 1, "role": "display", "streams": "all"},
])  # fmt: skip
def test_what_isnt_a_hello(studio: Studio, first: dict[str, Any]) -> None:
    with Wire(studio.api.client) as wire:
        wire.say(first)
        assert wire.next("error")["code"] == "bad_hello"
        assert wire.next("bye") and wire.closed() == 4400


def test_what_isnt_even_json(studio: Studio) -> None:
    for text in ("", "[]", "null", "{", "x" * 9000, "[" * 5000):
        with Wire(studio.api.client) as wire:
            wire.socket.send_text(text)
            assert wire.next("bye")["reason"] == "bad_hello" and wire.closed() == 4400
    with Wire(studio.api.client) as wire:
        wire.socket.send_bytes(b"\x00\x01")
        assert wire.next("bye")["reason"] == "bad_hello" and wire.closed() == 4400


def test_who_says_nothing_is_let_go(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.api import visualizer_ws

    monkeypatch.setattr(live.messages, "HELLO_S", 0.2)
    with Wire(studio.api.client) as silent:
        assert silent.next("bye")["reason"] == "no_hello" and silent.closed() == 4408
    monkeypatch.setattr(live.messages, "HELLO_S", 30.0)
    monkeypatch.setattr(visualizer_ws, "MAX_WAITING", 2)
    with Wire(studio.api.client), Wire(studio.api.client):
        assert eventually(lambda: sum(visualizer_ws._waiting.values()) == 2)
        _refused(Wire(studio.api.client), 4429, "too_many")
    assert eventually(lambda: not visualizer_ws._waiting)


def test_too_many_connections_from_one_address(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    from sonara.api import visualizer_ws

    monkeypatch.setattr(visualizer_ws, "PER_IP", 2)
    for _ in range(2):
        with studio.display() as tv:
            tv.next("hello")
    _refused(studio.display(), 4429, "too_many")


def test_messages_nobody_should_send(studio: Studio) -> None:
    source = studio.plays()
    with studio.display() as tv:
        _shown(tv, "Night Drive")
        for text, code in (("[1]", "bad_message"), ("nonsense", "bad_message"), ('{"type":"dance"}', "unknown_type"),
                           ('{"type":"state","state":{}}', "unknown_type"), ('{"a":"' + "x" * 9000 + '"}', "too_large"),
                           ('{"type":"subscribe","streams":7}', "bad_message"),
                           ('{"type":"report","event":"rm -rf"}', "bad_message")):  # fmt: skip
            tv.socket.send_text(text)
            assert tv.next("error")["code"] == code, text
        tv.say({"type": "frame", "n": 1, "p": 1, **encoded(bass=1)})  # only a player has those
        assert tv.next("error")["code"] == "unknown_type"
        tv.say({"type": "ping", "t": 7})
        assert tv.next("pong")["t"] == 7
        for _ in range(60):
            tv.say({"type": "ping", "t": 1})
        assert tv.until("error", lambda e: e["code"] == "too_many")
        for _ in range(300):
            tv.say({"type": "ping", "t": 1})
        assert tv.next("bye", seconds=10)["reason"] == "too_many" and tv.closed() == 1008
    source.gone()


def test_the_same_screen_again_and_too_many_of_them(studio: Studio) -> None:
    ident = uuid.uuid4()
    with studio.display(ident=ident) as first:
        first.next("session")
        with studio.display(ident=ident) as second:
            second.next("session")
            assert first.next("bye")["reason"] == "replaced" and first.closed() == 4409
            others = [studio.display(f"No. {n}") for n in range(4)]
            for wire in others:
                wire.next("session")
            _refused(studio.display("One more"), 4429, "too_many")
            others[0].close()
            assert eventually(lambda: len(live.hub.displays(studio.ana.id)) == 4)
            with studio.display("Now there is room") as wire:
                wire.next("session")
            for wire in others[1:]:
                wire.close()


# --- programs ----------------------------------------------------------------------------------------------------------------


def test_a_program_reads_with_a_key(studio: Studio) -> None:
    source = studio.plays()
    source.preset("builtin:aurora", document=v.document())
    with studio.reads(studio.key(), streams=ALL, hz=10, max_bytes_per_s=8192, name="Desk lamp") as program:
        hello = program.next("hello")
        assert hello["denied"] == ["waveform"] and hello["hz"] == 10 and hello["max_bytes_per_s"] == 8192
        assert _shown(program, "Night Drive")["track"]["artists"] == ["Artist"]
        preset = program.next("preset")
        assert (
            preset["ref"] == "builtin:aurora" and preset["document"] is None
        )  # somebody's code isn't for programs
        assert eventually(lambda: source.wanted and source.wanted[1])
        source.frame(bass=0.5, waveform=True)
        frame = program.next("frame")
        assert "wf" not in frame and frame["lv"]
        program.say({"type": "report", "event": "started"})
        assert program.next("error")["code"] == "not_allowed"
        # just the beats
        program.say({"type": "subscribe", "streams": ["beats"]})
        assert program.next("subscribed")["streams"] == ["beats"]
        assert eventually(lambda: source.wanted and source.wanted[1] == {"beats"})
        for beats in (4, 5):
            source.frame(beats=beats, bpm=128)
        beat = program.next("beat")
        assert beat["bpm"] == 128 and beat["estimated"] is True
        # the waveform is the recording in small pieces: the person has to say so
        v.set_preferences(studio.db, studio.ana, privacy={"waveform_to_apps": True})
        program.say({"type": "subscribe", "streams": ["waveform"]})
        assert program.until("subscribed", lambda s: s["streams"] == ["waveform"])
    source.gone()


def test_what_a_key_needs(studio: Studio) -> None:
    source = studio.plays()
    nothing = str(uuid.uuid4())
    _refused(studio.reads("snr_nonsense"), 4401, "unauthenticated")
    _refused(Wire(studio.api.client, role="reader"), 4401, "unauthenticated")  # a session isn't a key
    _refused(studio.reads(studio.key("library:read")), 4403, "scope")
    key = studio.key("visualizer:read")
    for person in (str(studio.ben.id), nothing):
        _refused(studio.reads(key, user_id=person), 4403, "user_id")
    with studio.reads(key, user_id=str(studio.ana.id)) as program:  # their own id is fine
        state = program.until("state", lambda s: s["state"])
        assert state["track"] == {"id": str(studio.tune.id)}  # the title needs ``playback:read``
    with studio.reads(key, session=str(studio.phone.id)) as program:
        assert program.next("session")["session"] == str(studio.phone.id)
    with Wire(
        _nobody(studio), {"authorization": f"Bearer {key}"}, role="reader"
    ) as program:  # like any other API
        assert program.next("hello")["role"] == "reader"
    source.gone()


def test_a_module_follows_who_shares_their_activity(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from sonara.services import api_keys, hooks
    from sonara.services.modules import service

    account = v.make_user(studio.db, "lamps")
    _, key = api_keys.create(
        studio.db, account, name="lamps", scopes=["visualizer:read"], expires_in_days=None
    )
    studio.db.commit()
    module = SimpleNamespace(status="enabled")
    monkeypatch.setattr(
        service, "module_for_service_user", lambda db, user_id: module if user_id == account.id else None
    )
    sharing = {studio.ana.id}
    monkeypatch.setattr(hooks, "shares_activity", lambda db, user_id: user_id in sharing)
    source = studio.plays()
    _refused(studio.reads(key), 4403, "user_id")  # it has no music of its own: it says whose
    _refused(studio.reads(key, user_id=str(studio.ben.id)), 4403, "not_shared")
    with studio.reads(key, user_id=str(studio.ana.id)) as program:
        assert program.until("state", lambda s: s["state"])["track"] == {"id": str(studio.tune.id)}
        sharing.clear()
        live.hub.recheck(account.id)  # the sockets of the module's own account are looked at too
        assert program.next("bye")["reason"] == "not_shared" and program.closed() == 4403
    sharing.add(studio.ana.id)
    with studio.reads(key, user_id=str(studio.ana.id)) as program:
        program.next("session")
        module.status = "disabled"
        live.hub.recheck(studio.ana.id)
        assert program.next("bye")["reason"] == "not_shared" and program.closed() == 4403
    source.gone()


# --- the moment something changes ---------------------------------------------------------------------------------------------


def test_a_private_session_silences_programs_not_ones_own_screens(studio: Studio) -> None:
    source = studio.plays()
    source.palette(["#112233"])
    with studio.display() as tv, studio.reads(studio.key()) as program:
        _shown(tv, "Night Drive")
        _shown(program, "Night Drive")
        answer = studio.api.put("/api/v1/me/public-profile", json={"private_minutes": 60})
        assert answer.status_code == 200, answer.text
        hidden = program.next("state")
        assert hidden["state"] is None and hidden["track"] is None
        source.state(studio.other.id)
        source.palette(["#445566"])
        source.frame(bass=1)
        _shown(tv, "Morning")
        program.quiet("state", "palette", "frame", "preset")
        assert studio.api.put("/api/v1/me/public-profile", json={"private_minutes": 0}).status_code == 200
        _shown(program, "Morning")  # it went on by itself
        assert program.next("palette")["colors"] == ["#445566"]
    source.gone()


def test_a_private_session_that_runs_out_ends_the_silence(studio: Studio) -> None:
    source = studio.plays()
    studio.db.add(
        # Long enough that the program is surely connected before it runs out, also on a busy machine.
        PublicProfile(user_id=studio.ana.id, handle="ana", private_until=utcnow() + timedelta(seconds=6))
    )
    studio.db.commit()
    with studio.reads(studio.key()) as program:
        assert program.next("state")["state"] is None
        program.until("state", lambda s: (s["track"] or {}).get("title") == "Night Drive", seconds=20)
    source.gone()


def test_a_track_this_account_may_not_hear_stays_out(studio: Studio) -> None:
    source = studio.plays()
    studio.tune.explicit = True
    studio.ana.restrictions = {"hide_explicit": True}
    studio.db.commit()
    with studio.reads(studio.key()) as program:
        assert program.next("state")["state"] is None
        source.state(studio.other.id)
        _shown(program, "Morning")
    source.gone()


def test_a_key_that_is_taken_back_ends_what_it_opened(studio: Studio) -> None:
    source = studio.plays()
    key = studio.key()
    ident = studio.api.get("/api/v1/me/api-keys").json()
    ident = (ident["items"] if isinstance(ident, dict) else ident)[0]["id"]
    with studio.reads(key) as program, studio.display() as tv:
        _shown(program, "Night Drive")
        assert studio.api.delete(f"/api/v1/me/api-keys/{ident}").status_code in (200, 204)
        assert program.next("bye")["reason"] == "revoked" and program.closed() == 4401
        tv.say({"type": "ping", "t": 1})
        assert tv.next("pong")
    _refused(studio.reads(key), 4401, "unauthenticated")
    source.gone()


def test_signing_out_ends_displays_and_players(studio: Studio) -> None:
    other = v.as_user(studio.app, "ana")  # another browser of hers
    with (
        studio.display() as tv,
        Wire(studio.api.client, role="source", device_id=str(studio.laptop.id)) as player,
        studio.display(api=other) as stays,
    ):
        for wire in (tv, stays):
            wire.until("session", lambda s: s["live"])
        assert studio.api.post("/api/v1/auth/logout").status_code in (200, 204)
        for wire in (tv, player):
            assert wire.next("bye")["reason"] == "signed_out" and wire.closed() == 4401
        assert not stays.until("session", lambda s: not s["live"])["live"]


@pytest.mark.parametrize(("where", "off", "on", "ends"), [
    ("server", {"enabled": False}, {"enabled": True}, {"display", "overlay", "reader"}),
    ("server", {"displays": False}, {"displays": True}, {"display"}),
    ("server", {"overlays": False}, {"overlays": True}, {"overlay"}),
    ("server", {"external_streams": False}, {"external_streams": True}, {"reader"}),
    ("person", {"enabled": False}, {"enabled": True}, {"display", "overlay", "reader"}),
    ("person", {"privacy": {"displays": False}}, {"privacy": {"displays": True}}, {"display"}),
    ("person", {"privacy": {"overlays": False}}, {"privacy": {"overlays": True}}, {"overlay"}),
])  # fmt: skip
def test_switches_end_what_they_are_for(studio: Studio, where: str, off: dict[str, Any], on: dict[str, Any],
                                        ends: set[str]) -> None:  # fmt: skip
    """The server's and the person's own, changed as people change them."""
    source, key, overlay = studio.plays(), studio.key(), studio.overlay()

    def save(values: dict[str, Any]) -> None:
        if where == "person":
            answer = studio.api.patch(f"{v.API}/settings", json=values)
        else:
            current = studio.admin.get("/api/v1/settings/visualizer").json()
            answer = studio.admin.put("/api/v1/settings/visualizer", json={**current, **values})
        assert answer.status_code == 200, answer.text

    def connected() -> dict[str, Wire]:
        return {
            "display": studio.display(),
            "overlay": studio.shows(overlay),
            "reader": studio.reads(key),
        }

    wires = connected()
    for wire in wires.values():
        wire.until("state", lambda s: s["state"])
    save(off)
    for role, wire in wires.items():
        if role in ends:
            assert wire.next("bye")["reason"] == "off" and wire.closed() == 4423, role
        else:
            wire.say({"type": "ping", "t": 1})
            assert wire.next("pong"), role
        wire.close()
    assert eventually(lambda: not live.hub.displays(studio.ana.id))
    for role, wire in connected().items():
        if role in ends:
            _refused(wire, 4423, "off")
        else:
            wire.close()
    save(on)
    for wire in connected().values():
        wire.until("state", lambda s: s["state"])
        wire.close()
    source.gone()


def test_a_role_that_is_taken_away(studio: Studio) -> None:
    source = studio.plays()
    with studio.display() as tv:
        _shown(tv, "Night Drive")
        answer = studio.admin.patch(f"/api/v1/users/{studio.ana.id}", json={"roles": ["restricted"]})
        assert answer.status_code == 200, answer.text
        assert tv.next("bye")["reason"] == "permission" and tv.closed() == 4403
    source.gone()


def test_nothing_leaves_a_backup_that_is_looked_at(studio: Studio, monkeypatch: pytest.MonkeyPatch) -> None:
    """Recovery mode: overlays and programs stay dark; one's own screens don't leave the house."""
    from sonara.services.vault import recovery_mode

    source, overlay, key = studio.plays(), studio.overlay(), studio.key()
    monkeypatch.setattr(recovery_mode, "is_active", lambda *a, **k: True)
    _refused(studio.shows(overlay), 4423, "off")
    _refused(studio.reads(key), 4423, "off")
    with studio.display() as tv:
        _shown(tv, "Night Drive")
    source.gone()


def test_the_hub_forgets_who_left(studio: Studio) -> None:
    before = threading.active_count()
    for _ in range(3):
        with (
            studio.display() as tv,
            Wire(studio.api.client, role="source", device_id=str(studio.laptop.id)),
        ):
            tv.until("session", lambda s: s["live"])
    assert eventually(lambda: not live.hub.displays(studio.ana.id) and not live.hub.players(studio.ana.id))
    assert eventually(lambda: not any(live.hub.counts().values())), live.hub.counts()
    assert threading.active_count() <= before + 12
