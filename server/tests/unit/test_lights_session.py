"""Somebody's lights from "on" to "off" (Phase 44, lights): where the sound comes from, what a pause does, who fails how often,
and that the lamps are always put back. The device is a stand-in (``tests/lights_fakes.py``), the player too (``tests/lights_music.py``);
the database is a dictionary here."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import Callable, Coroutine
from dataclasses import replace
from typing import Any

import pytest

from sonara.core.errors import Conflict
from sonara.services.visualizer.lights import network, session
from sonara.services.visualizer.lights.adapters.base import Link, Snapshot, Zone
from sonara.services.visualizer.lights.feed import Feed
from sonara.services.visualizer.lights.options import LightChoices, LightConfig, LightZone
from sonara.services.visualizer.lights.session import Session
from sonara.services.visualizer.lights.store import LampPlan, Plan, Request
from tests import lights_fakes as fakes
from tests.lights_fakes import Net, seen
from tests.lights_music import Analyses, Player


class Desk:
    """``session.Desk`` in memory."""

    def __init__(self) -> None:
        self.kept: dict[uuid.UUID, Snapshot] = {}
        self.outcomes: list[tuple[str | None, int, bool]] = []
        self.taken: set[uuid.UUID] = set()  # by somebody else
        self.holding: set[uuid.UUID] = set()
        self.not_back: list[uuid.UUID] = []
        self.said: list[dict[str, Any]] = []
        self.next_plan: Callable[[], Plan] | None = None

    async def keep(self, light_id: uuid.UUID, snapshot: Snapshot) -> None:
        self.kept[light_id] = json.loads(json.dumps(snapshot))

    async def put_back(self, light_id: uuid.UUID) -> None:
        self.kept.pop(light_id, None)

    async def outcome(self, light_id: uuid.UUID, code: str | None, failures: int, *, paused: bool) -> None:
        self.outcomes.append((code, failures, paused))

    async def plan(self, request: Request) -> Plan:
        assert self.next_plan is not None
        return self.next_plan()

    async def hold(self, light_ids: list[uuid.UUID]) -> dict[uuid.UUID, Snapshot | None]:
        free = [i for i in light_ids if i not in self.taken]
        self.holding |= set(free)
        return {i: self.kept.get(i) for i in free}

    async def let_go(self, light_ids: list[uuid.UUID]) -> None:
        self.holding -= set(light_ids)

    def left(self, light_id: uuid.UUID) -> None:
        self.not_back.append(light_id)

    def changed(self, session: Session) -> None:
        self.said.append(session.doc())


def lamp(ip: str, *targets: str, kind: str = "wled", secret: str = "", **config: Any) -> LampPlan:
    zones = [
        LightZone(id=f"z{n}", name=f"Zone {n}", targets=[t]) for n, t in enumerate(targets or ("seg:0",), 1)
    ]
    settings = LightConfig(zones=zones, **config)
    link = Link(address=network.parse(kind, ip), address_kind=kind, secret=secret, options=settings.link_options(),
                zones=tuple(Zone(z.id, tuple(z.targets)) for z in zones), key="k1")  # fmt: skip
    return LampPlan(uuid.uuid4(), link, settings)


class Evening:
    """A running session and everything around it."""

    def __init__(self, *lamps: LampPlan, player: Player | None = None, analyses: Analyses | None = None, desk: Desk | None = None,
                 gentle: bool = False, **choices: Any) -> None:  # fmt: skip
        self.player, self.desk = player or Player(), desk or Desk()
        self.plan = Plan(LightChoices(**choices), gentle, lamps)
        self.desk.next_plan = lambda: self.plan
        self.user_id = uuid.uuid4()
        self.analyses = analyses or Analyses()

    async def __aenter__(self) -> Evening:
        feed = Feed(self.user_id, self.player, self.analyses)
        self.session = Session(Request(self.user_id), self.plan, feed, self.desk)
        self.task = asyncio.create_task(self.session.run())
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.off()

    async def off(self, reason: str = "stopped") -> str:
        self.session.end(reason)
        return await asyncio.wait_for(self.task, 20)

    def light(self, number: int = 0) -> dict[str, Any]:
        lights = self.session.doc()["lights"]
        return dict(lights[number]) if len(lights) > number else {"status": ""}  # it doesn't know them yet

    async def until(self, status: str, seconds: float = 6.0) -> dict[str, Any]:
        await seen(lambda: self.light()["status"] == status, seconds)
        return self.light()


def run(what: Coroutine[Any, Any, None]) -> None:
    asyncio.run(asyncio.wait_for(what, 40))


@pytest.fixture
def brisk(monkeypatch: pytest.MonkeyPatch) -> None:
    """Everything a session waits for, but sooner."""
    for name, seconds in {"STEADY_S": 0.3, "PAUSED_S": 0.6, "GONE_S": 0.5, "IDLE_S": 0.8, "REST_S": 0.2, "WATCH_S": 0.05,
                          "CHECK_S": 0.1, "ELSEWHERE_S": 0.4}.items():  # fmt: skip
        monkeypatch.setattr(session, name, seconds)


# --- on, following, off ---------------------------------------------------------------------------------------------------


def test_lights_follow_the_player_and_go_back(lights_net: Net, brisk: None) -> None:
    strip = fakes.Wled((20,))
    ip = lights_net.add(strip)
    before = json.loads(json.dumps(strip.state))

    async def go() -> None:
        async with Evening(lamp(ip), react="beat") as evening:
            await seen(lambda: len(strip.shown) > 40)
            now = evening.session.doc()
            assert (now["state"], now["basis"], now["follows"]) == ("playing", "live", "any")
            assert now["device_id"] == str(evening.player.session)
            assert now["lights"] == [
                {"id": str(evening.plan.lamps[0].id), "status": "on", "code": None, "message": None}
            ]
            await seen(lambda: evening.desk.outcomes)
            assert evening.desk.outcomes == [(None, 0, False)]  # noted once, not at every color
            assert await evening.off() == "stopped"
            assert evening.session.put_back
            assert evening.player.closed == 1
            assert evening.desk.holding == set()
            assert not evening.desk.kept
        await seen(lambda: not strip.live)
        assert strip.state == before  # live colors never touch what it is set to
        brightest = [max(colors) for _, colors in strip.shown]
        assert max(brightest) > min(brightest) + 40  # it did something
        assert max(brightest) <= round(255 * 0.8**2)  # never brighter than the administrator said

    run(go())


def test_calm_segments_are_written_back(lights_net: Net, brisk: None) -> None:
    strip = fakes.Wled((20, 20))
    ip = lights_net.add(strip)
    before = json.loads(json.dumps(strip.state))

    async def go() -> None:
        async with Evening(lamp(ip, "seg:0", "seg:1", mode="calm")) as evening:
            await evening.until("on")
            assert list(evening.desk.kept) == [evening.plan.lamps[0].id]  # kept before the first change
            await seen(lambda: strip.state["seg"][0]["col"][0] != before["seg"][0]["col"][0])
            await evening.off()
            assert evening.desk.kept == {}
        assert strip.state == before

    run(go())


@pytest.mark.parametrize("late", [0, 3])
def test_without_frames_the_stored_analysis_is_followed(lights_net: Net, brisk: None, late: int) -> None:
    strip = fakes.Wled((20,))
    ip = lights_net.add(strip)
    player = Player(live=False)
    assert player.track is not None
    analyses = Analyses({player.track}, late=late, covers={player.track: ["#0000ff"]})

    async def go() -> None:
        async with Evening(lamp(ip), player=player, analyses=analyses) as evening:
            await seen(lambda: evening.session.doc()["basis"] == "stored")
            shown = len(strip.shown)
            await seen(lambda: len(strip.shown) > shown + 20)
            red, green, blue = strip.shown[-1][1][:3]
            assert blue > red and blue > green  # the cover's color
            player.live = True  # frames come: they win at once
            await seen(lambda: evening.session.doc()["basis"] == "live")

    run(go())


def test_without_anything_only_calm_colors(lights_net: Net, brisk: None) -> None:
    """Nothing is made up about a sound nobody knows: no change of brightness, and the status says so."""
    strip = fakes.Wled((10,))
    ip = lights_net.add(strip)
    player = Player(live=False)

    async def go() -> None:
        async with Evening(lamp(ip), player=player, react="beat") as evening:
            await seen(lambda: len(strip.shown) > 20)
            assert evening.session.doc()["basis"] == "calm"
            await asyncio.sleep(1)
            begin = len(strip.shown)
            await asyncio.sleep(1)
            peaks = [max(colors) for _, colors in strip.shown[begin:]]
            assert max(peaks) - min(peaks) < 12
            assert evening.analyses.asked == [player.track]  # once: there will be none

    run(go())


def test_made_up_motion_of_a_preset_is_not_the_sound(lights_net: Net, brisk: None) -> None:
    ip = lights_net.add(fakes.Wled((10,)))
    player = Player(basis="motion")

    async def go() -> None:
        async with Evening(lamp(ip), player=player) as evening:
            await evening.until("on")
            assert evening.session.doc()["basis"] == "calm"

    run(go())


# --- pauses and ends ------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("on_pause", ["dim", "hold"])
def test_a_pause_dims_or_holds(
    lights_net: Net, brisk: None, monkeypatch: pytest.MonkeyPatch, on_pause: str
) -> None:
    monkeypatch.setattr(session, "IDLE_S", 60)
    strip = fakes.Wled((10,))
    ip = lights_net.add(strip)

    async def go() -> None:
        async with Evening(lamp(ip), player=Player(quiet=True), on_pause=on_pause, react="calm") as evening:
            await evening.until("on")
            await asyncio.sleep(1.5)
            playing = max(strip.shown[-1][1])
            evening.player.pause()
            await seen(lambda: evening.session.doc()["state"] == "paused")
            await asyncio.sleep(2.5)
            assert strip.live  # it's still Sonara's
            paused = max(strip.shown[-1][1])
            assert paused < playing * 0.5 if on_pause == "dim" else abs(paused - playing) < 20

    run(go())


def test_a_pause_can_put_everything_back_until_it_goes_on(
    lights_net: Net, brisk: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session, "IDLE_S", 60)
    strip = fakes.Wled((20,))
    ip = lights_net.add(strip)
    before = json.loads(json.dumps(strip.state))

    async def go() -> None:
        async with Evening(lamp(ip, mode="calm"), on_pause="restore") as evening:
            await evening.until("on")
            evening.player.pause()
            await evening.until("resting")
            assert evening.session.doc()["state"] == "resting"
            assert strip.state == before
            assert evening.desk.kept == {}
            asked = len(strip.requests)
            await asyncio.sleep(0.4)
            assert len(strip.requests) == asked  # and leaves it alone
            strip.state["bri"] = 99  # somebody changes it by hand meanwhile
            evening.player.go()
            await evening.until("on")
            await evening.off()
        assert strip.state["bri"] == 99  # as it was when the music went on, not when the evening began

    run(go())


def test_it_ends_without_its_player(lights_net: Net, brisk: None) -> None:
    strip = fakes.Wled((20,))
    ip = lights_net.add(strip)

    async def go() -> None:
        async with Evening(lamp(ip)) as evening:
            await evening.until("on")
            evening.player.leave()
            assert await asyncio.wait_for(evening.task, 5) == "player_gone"
            await seen(lambda: not strip.live)

    run(go())


def test_a_player_that_comes_back_in_time_goes_on(
    lights_net: Net, brisk: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session, "GONE_S", 3.0)
    ip = lights_net.add(fakes.Wled((20,)))

    async def go() -> None:
        async with Evening(lamp(ip)) as evening:
            await evening.until("on")
            evening.player.leave()
            await asyncio.sleep(0.5)
            evening.player.come_back()
            await asyncio.sleep(0.3)
            assert not evening.task.done()
            assert evening.session.doc()["state"] == "playing"

    run(go())


def test_it_ends_when_nothing_plays_for_long(lights_net: Net, brisk: None) -> None:
    ip = lights_net.add(fakes.Wled((20,)))

    async def go() -> None:
        async with Evening(lamp(ip)) as evening:
            await evening.until("on")
            evening.player.pause()
            assert await asyncio.wait_for(evening.task, 5) == "idle"

    run(go())


def test_it_ends_when_it_is_not_allowed_any_more(lights_net: Net, brisk: None) -> None:
    strip = fakes.Wled((20,))
    ip = lights_net.add(strip)

    def off() -> Plan:
        raise Conflict("Lights are turned off on this server.", details={"reason": "lights_off"})

    async def go() -> None:
        async with Evening(lamp(ip)) as evening:
            await evening.until("on")
            evening.desk.next_plan = off
            assert await asyncio.wait_for(evening.task, 5) == "lights_off"
            await seen(lambda: not strip.live)

    run(go())


def test_a_mistake_in_a_session_puts_the_lamps_back(
    lights_net: Net, brisk: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    strip = fakes.Wled((20,))
    ip = lights_net.add(strip)

    async def go() -> None:
        async with Evening(lamp(ip)) as evening:
            await evening.until("on")
            monkeypatch.setattr(evening.session, "_show", lambda *_: 1 / 0)
            assert await asyncio.wait_for(evening.task, 5) == "failed"
            await seen(lambda: not strip.live)

    run(go())


# --- devices that fail ----------------------------------------------------------------------------------------------------


def test_a_device_that_fails_is_left_alone_longer_and_longer(
    lights_net: Net, brisk: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    waits: list[float] = []
    sleep = session.Driver._sleep

    async def note(self: session.Driver, seconds: float | None) -> None:
        if seconds is not None:
            waits.append(seconds)
            seconds = 0.02
        await sleep(self, seconds)

    monkeypatch.setattr(session.Driver, "_sleep", note)
    strip, other = fakes.Wled((20,)), fakes.Wled((20,), udpport=21325)
    strip.fail = (500, None)
    ip, fine = lights_net.add(strip), lights_net.add(other)

    async def go() -> None:
        async with Evening(lamp(ip), lamp(fine)) as evening:
            await seen(lambda: evening.light(0)["status"] == "paused")
            assert evening.light(1)["status"] == "on"  # the other one doesn't mind
            await seen(lambda: len(waits) > 7)
            assert waits[:7] == [1, 2, 4, 8, 0.6, 0.6, 0.6]
            codes = [o for o in evening.desk.outcomes if o[0]]
            assert [paused for _, _, paused in codes] == [
                False,
                True,
            ]  # written down when it changes, not every time
            strip.fail = None
            await seen(lambda: evening.light(0) == {**evening.light(0), "status": "on", "code": None})
            await seen(lambda: evening.desk.outcomes[-1] == (None, 0, False))

    run(go())


def test_a_refused_key_is_not_tried_again(lights_net: Net, brisk: None) -> None:
    hass = fakes.HomeAssistant()
    ip = lights_net.add(hass)

    async def go() -> None:
        async with Evening(lamp(ip, "light.sofa", kind="home_assistant", secret="old")) as evening:
            light = await evening.until("paused")
            assert light["code"] == "unauthorized"
            assert light["message"] == "It refused the key or token."
            asked = len(hass.requests)
            await asyncio.sleep(1.0)
            assert len(hass.requests) == asked  # Home Assistant can ban addresses that keep trying

    run(go())


def test_another_program_goes_first(lights_net: Net, brisk: None) -> None:
    strip = fakes.Wled((20,))
    strip.live_until, strip.sender = time.monotonic() + 1.0, "192.168.7.99"
    ip = lights_net.add(strip)

    async def go() -> None:
        async with Evening(lamp(ip)) as evening:
            light = await evening.until("retrying")
            assert light["code"] == "in_use_elsewhere"
            assert strip.datagrams == []
            await evening.until("on")

    run(go())


def test_lamps_out_of_reach_at_the_end_are_remembered(
    lights_net: Net, brisk: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(session, "RESTORE_S", 0.5)
    strip = fakes.Wled((20,))
    ip = lights_net.add(strip)

    async def go() -> None:
        async with Evening(lamp(ip, mode="calm")) as evening:
            await evening.until("on")
            strip.fail = (500, None)
            await evening.off()
            assert not evening.session.put_back
            light_id = evening.plan.lamps[0].id
            assert evening.desk.not_back == [light_id]
            assert light_id in evening.desk.kept  # for whoever tries again
            assert evening.desk.holding == set()

    run(go())


def test_what_an_earlier_session_left_is_what_comes_back(lights_net: Net, brisk: None) -> None:
    """A server that stopped in the middle: the lamps show Sonara's colors, and what is remembered is how they were before."""
    strip = fakes.Wled((20,))
    ip = lights_net.add(strip)
    before = json.loads(json.dumps(strip.state))
    desk, one = Desk(), lamp(ip, mode="calm")

    async def go() -> None:
        async with Evening(one, desk=desk) as evening:
            await evening.until("on")
            left = dict(desk.kept)
            await evening.off()
        desk.kept = dict(left)
        strip.state["seg"][0]["col"][0] = [0, 0, 255]  # Sonara's last color
        async with Evening(one, desk=desk) as evening:
            await evening.until("on")
            assert desk.kept == left
        assert strip.state == before

    run(go())


# --- changes meanwhile ----------------------------------------------------------------------------------------------------


def test_changed_settings_are_followed_without_a_blink(lights_net: Net, brisk: None) -> None:
    strip, second = fakes.Wled((20,)), fakes.Wled((20,), udpport=21325)
    one, two = lamp(lights_net.add(strip)), lamp(lights_net.add(second))

    async def go() -> None:
        async with Evening(one, react="calm") as evening:
            await evening.until("on")
            asked = len(strip.requests)
            evening.plan = Plan(
                LightChoices(colors="own", own_colors=["#0000ff"], react="calm", show="whole"),
                False,
                (one, two),
            )
            await seen(lambda: len(evening.session.doc()["lights"]) == 2)
            await seen(lambda: second.shown)
            await asyncio.sleep(2)
            red, green, blue = strip.shown[-1][1][:3]
            assert blue > 30 and red < 5 and green < 5
            assert len(strip.said("GET", "/json/info")) <= asked  # it wasn't opened again
            assert strip.live
            evening.plan = replace(evening.plan, lamps=(two,))  # the first one is taken away
            await seen(lambda: not strip.live)
            assert second.live
            await seen(lambda: evening.desk.holding == {two.id})

    run(go())


def test_a_light_in_other_hands_is_taken_when_it_is_free(lights_net: Net, brisk: None) -> None:
    strip = fakes.Wled((20,))
    one, desk = lamp(lights_net.add(strip)), Desk()
    desk.taken = {one.id}

    async def go() -> None:
        async with Evening(one, desk=desk) as evening:
            light = await evening.until("in_use")
            assert light["message"] == "Somebody else's music has it now."
            assert strip.requests == []
            desk.taken = set()
            await evening.until("on")

    run(go())
