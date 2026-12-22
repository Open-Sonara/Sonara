"""What Sonara says to WLED, Home Assistant, Philips Hue and OpenRGB, and what it makes of their answers (Phase 44, lights).
The other side is always a stand-in on this machine (``tests/lights_fakes.py``)."""

from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Coroutine
from pathlib import Path
from typing import Any

import numpy as np
import pytest

from sonara.services.visualizer.lights import color, network
from sonara.services.visualizer.lights.adapters import Link, adapter, hue, wled
from sonara.services.visualizer.lights.adapters.base import NOTES, Adapter, Frame, Shade, Zone, spread
from sonara.services.visualizer.lights.errors import LightError
from tests import lights_fakes as fakes
from tests.lights_fakes import Net, seen

RED, GREEN, BLUE = (1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)


def run[T](what: Coroutine[Any, Any, T]) -> T:
    return asyncio.run(asyncio.wait_for(what, 20))


def link(kind: str, ip: str, *zones: tuple[str, ...], secret: str = "", **options: Any) -> Link:
    return Link(address=network.parse(kind, ip), address_kind=kind, secret=secret, options=options, key="k1",
                zones=tuple(Zone(f"z{n}", targets) for n, targets in enumerate(zones, 1)))  # fmt: skip


def frame(*shades: Shade, **more: Any) -> Frame:
    return Frame({f"z{n}": shade for n, shade in enumerate(shades, 1)}, **more)


def full(one: color.RGB, level: float = 1.0) -> Shade:
    return Shade((one,), level)


async def failure(what: Coroutine[Any, Any, Any]) -> str:
    with pytest.raises(LightError) as caught:
        await what
    return caught.value.code


async def play(lamp: Adapter, seconds: float, shades: Any, clock: fakes.Clock | None = None) -> None:
    """Calls ``apply`` as a session does; ``shades(t)`` makes the frame. With a ``clock`` (the lamp's), the time between two
    calls is exactly what the lamp asked for, however slow the machine is."""
    if clock is not None:
        begin = clock.now
        while (passed := clock.now - begin) < seconds:
            clock.advance(await lamp.apply(shades(passed)))
            await asyncio.sleep(0)
        return
    begin = time.monotonic()
    while (passed := time.monotonic() - begin) < seconds:
        await asyncio.sleep(await lamp.apply(shades(passed)))


# --- colors as bytes ------------------------------------------------------------------------------------------------------


def test_a_zone_is_spread_over_its_leds() -> None:
    assert spread(full(RED), 3, gamma=True).tolist() == [[255, 0, 0]] * 3
    assert spread(full(RED, 0.5), 1, gamma=True).tolist() == [
        [64, 0, 0]
    ]  # half as bright to the eye: a quarter of the light
    assert spread(full(RED, 0.5), 1, gamma=False).tolist() == [[127, 0, 0]]  # the device corrects it
    ends = spread(Shade((RED, BLUE), 1.0), 5, gamma=True)
    assert ends[0].tolist() == [255, 0, 0]
    assert ends[-1].tolist() == [0, 0, 255]
    assert ends[2].tolist() == [128, 0, 128]


def test_live_colors_for_wled_as_bytes() -> None:
    leds = np.array([[1, 2, 3], [4, 5, 6]], dtype=np.uint8)
    assert wled.dnrgb(leds, start=300) == bytes([4, 2, 1, 44, 1, 2, 3, 4, 5, 6])
    assert wled.dnrgb(leds[:0], timeout=0) == bytes([4, 0, 0, 0])
    many = np.zeros((1000, 3), dtype=np.uint8)
    packets = wled.ddp(many, 7)
    assert [len(p) for p in packets] == [1450, 1450, 130]
    assert packets[0][:10] == bytes([0x40, 7, 0x0B, 1, 0, 0, 0, 0, 0x05, 0xA0])
    assert packets[2][:10] == bytes(
        [0x41, 7, 0x0B, 1, 0, 0, 0x0B, 0x40, 0, 120]
    )  # "show it" only with the last one


# --- WLED -----------------------------------------------------------------------------------------------------------------


def test_wled_probe(lights_net: Net) -> None:
    ip = lights_net.add(fakes.Wled((30, 60)))

    async def go() -> None:
        lamp = adapter(link("wled", ip))
        await lamp.open()
        found = await lamp.probe()
        assert (found.name, found.model, found.identity) == ("Shelf", "WLED 0.15.0", "aabbccddeeff")
        assert [(t.id, t.name, t.kind, t.leds) for t in found.targets] == [
            ("seg:0", "Segment 1", "segment", 30), ("seg:1", "Part 1", "segment", 60)]  # fmt: skip
        assert found.updates_per_s == 25
        assert found.notes == ("wled_master_brightness", "wled_live")
        await lamp.close()

    run(go())


def test_wled_live_colors_and_the_way_back(lights_net: Net) -> None:
    strip = fakes.Wled((4, 6))
    ip = lights_net.add(strip)
    before = json.loads(json.dumps(strip.state))

    async def go() -> None:
        lamp = adapter(link("wled", ip, ("seg:1",)))
        await lamp.open()
        assert await lamp.snapshot() is None  # WLED keeps its own state meanwhile
        assert await lamp.apply(frame(full(GREEN, 0.5))) == pytest.approx(0.04)
        await seen(lambda: strip.shown)
        assert strip.datagrams[0][:4] == bytes([4, 2, 0, 0])  # back after two seconds without us
        assert strip.shown[-1][1] == bytes(4 * 3) + bytes([0, 64, 0]) * 6
        assert strip.live
        await lamp.restore(None)
        await seen(lambda: not strip.live)
        await lamp.close()

    run(go())
    assert strip.state == before
    assert strip.said("POST", "/json/state") == []


def test_wled_gets_the_same_colors_only_to_stay_live(lights_net: Net) -> None:
    strip = fakes.Wled((5,))
    ip = lights_net.add(strip)

    clock = fakes.Clock()

    async def go() -> None:
        lamp = adapter(link("wled", ip, ("seg:0",)))
        lamp.clock = clock
        await lamp.open()
        await play(lamp, 1.8, lambda t: frame(full(RED, 0.4)), clock)
        await lamp.close()
        await seen(lambda: any(d[1] == 0 for d in strip.datagrams))  # closing says goodbye

    run(go())
    live = [d for d in strip.datagrams if d[1]]
    assert len(live) == 3  # the first, and one every 0.8 seconds: at 0, 0.8 and 1.6
    assert not strip.live


def test_wled_with_more_leds_than_one_packet_holds(lights_net: Net) -> None:
    strip = fakes.Wled((1200,))
    ip = lights_net.add(strip)

    async def go() -> None:
        lamp = adapter(link("wled", ip, ("seg:0",)))
        await lamp.open()
        await lamp.apply(frame(Shade((RED, BLUE), 1.0)))
        await seen(lambda: strip.shown)
        await lamp.close()

    run(go())
    shown = strip.shown[0][1]
    assert shown[:3] == bytes([255, 0, 0])
    assert shown[-3:] == bytes([0, 0, 255])


def test_wled_says_when_live_colors_dont_arrive(lights_net: Net) -> None:
    strip = fakes.Wled((5,))
    strip.receives_live = False
    ip = lights_net.add(strip)

    async def go() -> None:
        lamp = adapter(link("wled", ip, ("seg:0",)))
        await lamp.open()
        assert await failure(play(lamp, 5, lambda t: frame(full(RED)))) == "not_listening"
        await lamp.close()

    run(go())


@pytest.mark.parametrize(("change", "code"), [
    ({"live": True, "lip": "192.168.7.200"}, "in_use_elsewhere"),
    ({"lor": 1}, "overridden"),
])  # fmt: skip
def test_wled_isnt_fought_over(lights_net: Net, change: dict[str, Any], code: str) -> None:
    strip = fakes.Wled((5,))
    strip.state.update({k: v for k, v in change.items() if k == "lor"})
    strip.info.update({k: v for k, v in change.items() if k != "lor"})
    ip = lights_net.add(strip)

    async def go() -> None:
        lamp = adapter(link("wled", ip, ("seg:0",)))
        assert await failure(lamp.open()) == code
        await lamp.close()
        looking = adapter(link("wled", ip))  # looking at it still works, and says so
        await looking.open()
        assert {"wled_live_now", "wled_overridden"} & set((await looking.probe()).notes)
        await looking.close()

    run(go())
    assert strip.datagrams == []


def test_wled_notices_another_sender(lights_net: Net) -> None:
    strip = fakes.Wled((5,))
    ip = lights_net.add(strip)

    async def go() -> None:
        lamp = adapter(link("wled", ip, ("seg:0",)))
        await lamp.open()
        assert isinstance(lamp, wled.Wled)
        await play(lamp, 1.9, lambda t: frame(full(RED)))  # it looks after 1.5 seconds
        await seen(lambda: lamp._sender == "127.0.0.1")
        strip.info.update(live=True, lip="192.168.7.200")
        lamp._next_check = 0.0
        assert await failure(play(lamp, 5, lambda t: frame(full(RED)))) == "in_use_elsewhere"
        said = len(strip.datagrams)
        await lamp.close()
        await asyncio.sleep(0.1)
        assert len(strip.datagrams) == said  # what is shown now is somebody else's: no goodbye

    run(go())


def test_wled_the_calm_way(lights_net: Net) -> None:
    strip = fakes.Wled((4, 6))
    strip.state["ps"] = 3
    ip = lights_net.add(strip)
    before = json.loads(json.dumps(strip.state))

    async def go() -> None:
        lamp = adapter(link("wled", ip, ("seg:0", "seg:1"), mode="calm"))
        await lamp.open()
        kept = json.loads(json.dumps(await lamp.snapshot()))  # as it comes back from the database
        assert await lamp.apply(frame(full(BLUE, 0.5), transition_ms=400)) == pytest.approx(0.34)
        said = strip.said("POST", "/json/state")[0]
        assert said["on"] is True
        assert said["tt"] == 4
        assert said["udpn"] == {"nn": True}
        assert said["seg"][0] == {"id": 0, "bri": 64, "col": [[0, 0, 255]], "fx": 0, "on": True}
        await lamp.apply(frame(full(BLUE, 0.5)))
        assert len(strip.said("POST", "/json/state")) == 1  # nothing new, nothing sent
        await lamp.apply(frame(full(RED, 0.5)))
        assert strip.said("POST", "/json/state")[1]["seg"][1] == {"id": 1, "bri": 64, "col": [[255, 0, 0]]}
        await lamp.restore(kept)
        await lamp.close()

    run(go())
    assert strip.state == before
    assert strip.datagrams == []


def test_wled_calm_with_small_steps(lights_net: Net) -> None:
    strip = fakes.Wled((4,))
    strip.state["seg"][0]["bri"] = 16  # a quarter to the eye
    ip = lights_net.add(strip)

    async def go() -> None:
        lamp = adapter(link("wled", ip, ("seg:0",), mode="calm"))
        await lamp.open()
        for _ in range(5):
            await lamp.apply(frame(full(RED, 1.0), transition_ms=400, max_step=0.25))
        await lamp.close()

    run(go())
    levels = [(said["seg"][0]["bri"] / 255) ** 0.5 for said in strip.said("POST", "/json/state")]
    assert levels == pytest.approx([0.5, 0.75, 1.0], abs=0.01)


def test_wled_that_somebody_switched_off_stays_off(lights_net: Net) -> None:
    strip = fakes.Wled((4,))
    ip = lights_net.add(strip)

    async def go() -> None:
        lamp = adapter(link("wled", ip, ("seg:0",), mode="calm"))
        await lamp.open()
        kept = await lamp.snapshot()
        await lamp.apply(frame(full(RED, 0.5)))
        strip.state["on"] = False
        await lamp.apply(frame(full(BLUE, 0.5)))
        assert strip.state["on"] is False
        await lamp.restore(kept)
        await lamp.close()

    run(go())
    assert strip.state["on"] is False


# --- Home Assistant -------------------------------------------------------------------------------------------------------

TOKEN = fakes.HomeAssistant.TOKEN


def test_home_assistant_probe(lights_net: Net) -> None:
    ip = lights_net.add(fakes.HomeAssistant())

    async def go() -> None:
        lamp = adapter(link("home_assistant", ip, secret=TOKEN))
        await lamp.open()
        found = await lamp.probe()
        assert [(t.id, t.name, t.color) for t in found.targets] == [
            ("light.cellar", "Cellar", True), ("light.desk", "Desk", False), ("light.shelf", "Shelf", True),
            ("light.sofa", "Sofa lamp", True)]  # fmt: skip
        assert found.notes == ("home_assistant_slow", "home_assistant_on_off_left_out")
        await lamp.close()

    run(go())


def test_home_assistant_refuses_the_token(lights_net: Net) -> None:
    ip = lights_net.add(fakes.HomeAssistant())
    assert run(failure(adapter(link("home_assistant", ip, secret="wrong")).open())) == "unauthorized"


def test_home_assistant_colors_and_the_way_back(lights_net: Net) -> None:
    house = fakes.HomeAssistant()
    ip = lights_net.add(house)
    before = json.loads(json.dumps(house.states))

    async def go() -> None:
        lamp = adapter(link("home_assistant", ip, ("light.sofa", "light.shelf", "light.desk"), secret=TOKEN))
        await lamp.open()
        kept = json.loads(json.dumps(await lamp.snapshot()))
        assert kept["scene"] == "scene.sonara_before_k1"
        assert kept["states"]["light.sofa"] == {
            "state": "on",
            "brightness": 200,
            "color_mode": "color_temp",
            "color_temp_kelvin": 2700,
        }
        await play(lamp, 2.6, lambda t: frame(full(GREEN if t < 1.2 else BLUE, 0.6), transition_ms=0))
        calls = house.said("POST", "/api/services/light/turn_on")
        colorful = [c for c in calls if "light.sofa" in c["entity_id"]]
        assert colorful[0] == {"entity_id": ["light.sofa", "light.shelf"], "brightness": 153, "transition": 1.0,
                               "rgb_color": [0, 255, 0]}  # fmt: skip
        assert colorful[-1]["rgb_color"] == [0, 0, 255]
        dim = [c for c in calls if c["entity_id"] == ["light.desk"]]
        assert dim[0] == {
            "entity_id": ["light.desk"],
            "brightness": 153,
            "transition": 1.0,
        }  # it has no color
        assert len(calls) <= 5  # two groups, each once a second
        await lamp.restore(kept)
        await lamp.close()

    run(go())
    assert house.states == before
    assert house.scenes == {}


def test_home_assistant_without_its_scene(lights_net: Net) -> None:
    """After a restart of Home Assistant the scene is gone: the attributes that were kept have to do."""
    house = fakes.HomeAssistant()
    ip = lights_net.add(house)

    async def go() -> None:
        lamp = adapter(link("home_assistant", ip, ("light.sofa", "light.shelf"), secret=TOKEN))
        await lamp.open()
        kept = await lamp.snapshot()
        await play(lamp, 0.6, lambda t: frame(full(RED, 0.9)))
        house.states.pop("scene.sonara_before_k1")
        house.scenes.clear()
        await lamp.close()
        again = adapter(
            link("home_assistant", ip, ("light.sofa", "light.shelf"), secret=TOKEN)
        )  # a crash between them
        await again.open()
        await again.restore(kept)
        await again.close()

    run(go())
    assert house.said("POST", "/api/services/light/turn_off") == [
        {"entity_id": ["light.shelf"], "transition": 1}
    ]
    assert house.said("POST", "/api/services/light/turn_on")[-1] == {
        "entity_id": "light.sofa", "transition": 1, "brightness": 200, "color_temp_kelvin": 2700}  # fmt: skip


def test_home_assistant_light_switched_off_by_hand_is_left_alone(
    lights_net: Net, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.services.visualizer.lights.adapters import home_assistant

    monkeypatch.setattr(home_assistant, "LOOK_EVERY_S", 0.0)
    house = fakes.HomeAssistant()
    ip = lights_net.add(house)

    async def go() -> None:
        lamp = adapter(link("home_assistant", ip, ("light.sofa",), ("light.shelf",), secret=TOKEN))
        await lamp.open()
        kept = await lamp.snapshot()
        await play(lamp, 1.2, lambda t: frame(full(RED, 0.9), full(RED, 0.9)))
        assert isinstance(lamp, home_assistant.HomeAssistant)
        lamp._used = dict.fromkeys(lamp._used, -100.0)  # it has been on for a while
        house.states["light.sofa"]["state"] = "off"
        await play(lamp, 1.2, lambda t: frame(full(BLUE, 0.2), full(BLUE, 0.2)))
        assert house.states["light.sofa"]["state"] == "off"
        await lamp.restore(kept)
        await lamp.close()

    run(go())
    assert house.states["light.sofa"]["state"] == "off"  # and stays so
    assert house.states["light.shelf"]["state"] == "off"  # as before


def test_home_assistant_that_answers_slowly_gets_one_call_at_a_time(lights_net: Net) -> None:
    house = fakes.HomeAssistant()
    house.slow = 1.5
    ip = lights_net.add(house)

    async def go() -> None:
        lamp = adapter(link("home_assistant", ip, ("light.sofa",), secret=TOKEN))
        await lamp.open()
        await play(lamp, 2.6, lambda t: frame(full(RED if int(t * 5) % 2 else BLUE, 0.5)))
        await lamp.close()

    run(go())
    assert 1 <= len(house.said("POST", "/api/services/light/turn_on")) <= 2
    assert house.most_at_once == 1


# --- Hue ------------------------------------------------------------------------------------------------------------------

BRIDGE = "ecb5fafffe123456"


@pytest.fixture
def signify(monkeypatch: pytest.MonkeyPatch) -> fakes.Authority:
    made = fakes.authority()
    monkeypatch.setattr(hue, "ROOTS", made.pem)
    return made


def test_the_real_authorities_can_be_read() -> None:
    network.trust_only(hue.ROOTS, name=True)


def test_hue_pairing(lights_net: Net, signify: fakes.Authority) -> None:
    bridge = fakes.HueBridge(by=signify)
    address = network.parse("hue", lights_net.add(bridge))
    assert run(hue.pair(address)) == (hue.Bridge(BRIDGE), None)
    bridge.pressed = True
    assert run(hue.pair(address)) == (hue.Bridge(BRIDGE), bridge.KEY)
    assert bridge.said("POST", "/api")[0] == {"devicetype": "sonara#server"}


def test_hue_with_a_certificate_of_its_own(lights_net: Net, signify: fakes.Authority) -> None:
    """A very old bridge: asked for nothing until its certificate is accepted, which is remembered, and no other is accepted
    afterwards."""
    del signify
    bridge = fakes.HueBridge()
    ip = lights_net.add(bridge, "192.168.7.50")
    bridge.pressed = True
    with pytest.raises(LightError) as caught:
        run(hue.pair(network.parse("hue", ip)))
    assert caught.value.code == "certificate_unknown" and caught.value.details["bridge_id"] == BRIDGE
    assert bridge.said("POST", "/api") == []
    met, key = run(hue.pair(network.parse("hue", ip), caught.value.details["pem"]))
    assert met.id == BRIDGE
    assert "BEGIN CERTIFICATE" in met.certificate
    options = {"bridge_id": met.id, "certificate": met.certificate}

    async def look(address: str) -> None:
        lamp = adapter(link("hue", address, secret=key or "", **options))
        await lamp.open()
        assert "hue_old_certificate" in (await lamp.probe()).notes
        await lamp.close()

    run(look(ip))
    other = lights_net.add(fakes.HueBridge())  # says it's the same bridge, with another certificate
    assert run(failure(look(other))) == "certificate_changed"


def test_hue_key_goes_to_the_paired_bridge_only(lights_net: Net, signify: fakes.Authority) -> None:
    other = fakes.HueBridge("001788fffe654321", by=signify)
    ip = lights_net.add(other)
    assert run(failure(adapter(link("hue", ip, secret="k", bridge_id=BRIDGE)).open())) == "certificate_other"
    stranger = fakes.HueBridge(BRIDGE, by=fakes.authority("Somebody"))
    ip = lights_net.add(stranger)
    assert (
        run(failure(adapter(link("hue", ip, secret="k", bridge_id=BRIDGE)).open())) == "certificate_changed"
    )
    assert other.requests == stranger.requests == []  # the key was never said


def test_hue_bridge_that_says_it_is_another(lights_net: Net, signify: fakes.Authority) -> None:
    ip = lights_net.add(fakes.HueBridge(by=signify, speaks_as="001788fffe654321"))
    assert run(failure(hue.pair(network.parse("hue", ip)))) == "wrong_device"


def test_hue_probe(lights_net: Net, signify: fakes.Authority) -> None:
    bridge = fakes.HueBridge(by=signify)
    ip = lights_net.add(bridge)

    async def go() -> None:
        lamp = adapter(link("hue", ip, secret=bridge.KEY, bridge_id=BRIDGE))
        await lamp.open()
        found = await lamp.probe()
        assert [(t.name, t.kind, t.color) for t in found.targets] == [
            ("Living room", "room", True), ("Bedside", "light", False), ("Ceiling", "light", True), ("Corner", "light", True)]  # fmt: skip
        assert found.identity == BRIDGE
        await lamp.close()

    run(go())


def test_hue_lamps_and_the_way_back(lights_net: Net, signify: fakes.Authority) -> None:
    bridge = fakes.HueBridge(by=signify)
    ip = lights_net.add(bridge)
    before = json.loads(json.dumps(bridge.lights))
    clock = fakes.Clock()

    async def go() -> None:
        zones = [(bridge.target(name),) for name in ("Ceiling", "Corner", "Bedside")]
        lamp = adapter(link("hue", ip, *zones, secret=bridge.KEY, bridge_id=BRIDGE))
        lamp.clock = bridge.clock = clock
        await lamp.open()
        kept = json.loads(json.dumps(await lamp.snapshot()))
        await play(
            lamp,
            2.0,
            lambda t: frame(*[full(GREEN if int(t * 4) % 2 else BLUE, 0.3 + 0.2 * (int(t * 4) % 2))] * 3),
            clock,
        )
        first = {path.split("/")[1]: body for _, path, body in reversed(bridge.puts)}
        ceiling = first[bridge.target("Ceiling")[6:]]
        assert ceiling["on"] == {"on": True}
        assert ceiling["dynamics"]["duration"] >= 400
        assert ceiling["color"]["xy"] in (
            {"x": 0.1535, "y": 0.0599},
            {"x": 0.3, "y": 0.6},
        )  # as far as this lamp goes
        assert "color" not in first[bridge.target("Bedside")[6:]]
        later = [body for _, path, body in bridge.puts if path.endswith(bridge.target("Ceiling")[6:])][1:]
        assert later
        assert all("on" not in body for body in later)  # switched on once
        clock.advance(1.0)
        await lamp.restore(kept)
        await lamp.close()

    run(go())
    assert bridge.busy == 0
    after = bridge.lights
    for ident, lamp in before.items():
        assert after[ident]["on"] == lamp["on"]
        assert after[ident].get("dimming") == lamp.get("dimming")
    assert bridge.light("Ceiling")["color_temperature"] == {"mirek": 366, "mirek_valid": True}
    assert bridge.light("Corner")["color"]["xy"] == {"x": 0.2, "y": 0.1}  # the next time it's switched on


def test_hue_rooms_once_a_second(lights_net: Net, signify: fakes.Authority) -> None:
    bridge = fakes.HueBridge(by=signify)
    ip = lights_net.add(bridge)
    clock = fakes.Clock()

    async def go() -> None:
        lamp = adapter(link("hue", ip, (bridge.room,), secret=bridge.KEY, bridge_id=BRIDGE))
        lamp.clock = bridge.clock = clock
        await lamp.open()
        kept = await lamp.snapshot()
        assert kept is not None
        assert len(kept["lights"]) == 2  # the lamps of the room, not its plug
        await play(
            lamp,
            2.6,
            lambda t: frame(full(GREEN if int(t * 3) % 2 else BLUE, 0.3 + 0.4 * (int(t * 3) % 2))),
            clock,
        )
        await lamp.close()

    run(go())
    assert bridge.busy == 0
    assert [round(at - 1000, 6) for at, _, _ in bridge.puts] == [0.0, 1.0, 2.0]  # once a second, not more
    assert all(path.startswith("grouped_light/") for _, path, _ in bridge.puts)


def test_hue_key_that_was_taken_away(lights_net: Net, signify: fakes.Authority) -> None:
    bridge = fakes.HueBridge(by=signify)
    bridge.keys.clear()
    ip = lights_net.add(bridge)
    assert run(failure(adapter(link("hue", ip, secret="old", bridge_id=BRIDGE)).open())) == "unauthorized"


# --- OpenRGB --------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("version", [None, 1, 2, 3, 4, 5, 9])
def test_openrgb_colors_and_the_way_back(lights_net: Net, version: int | None) -> None:
    pc = fakes.OpenRgb(fakes.RgbDevice("Keyboard", (("Keys", 5), ("Logo", 2))), version=version)
    ip = lights_net.add(pc)

    async def go() -> None:
        looking = adapter(link("openrgb", ip))
        await looking.open()
        found = await looking.probe()
        await looking.close()
        assert [(t.name, t.leds) for t in found.targets] == [("Keyboard: Keys", 5), ("Keyboard: Logo", 2)]
        assert found.model == f"OpenRGB SDK {min(version or 0, 5)}"
        lamp = adapter(link("openrgb", ip, (found.targets[1].id,)))
        await lamp.open()
        kept = json.loads(json.dumps(await lamp.snapshot()))
        assert pc.sent(1100) == []  # looking and remembering change nothing
        assert await lamp.apply(frame(full(RED))) == pytest.approx(1 / 15)
        await play(lamp, 0.2, lambda t: frame(full(RED)))
        await seen(lambda: pc.sent(1051))
        assert pc.sent(1100) == [(0, b"")]
        assert pc.sent(1051) == [(0, bytes([18, 0, 0, 0, 1, 0, 0, 0, 2, 0, 255, 0, 0, 0, 255, 0, 0, 0]))]
        assert pc.devices[0].colors == [(9, 8, 7)] * 5 + [(255, 0, 0)] * 2
        await lamp.restore(kept)
        await lamp.close()

    run(go())
    run(seen(lambda: pc.devices[0].active == 1))
    assert pc.names == ["Sonara", "Sonara"]


def test_openrgb_puts_single_colors_back(lights_net: Net) -> None:
    keyboard = fakes.RgbDevice("Keyboard", (("Keys", 3),), active=0, colors=[(1, 2, 3), (4, 5, 6), (7, 8, 9)])
    pc = fakes.OpenRgb(keyboard)
    ip = lights_net.add(pc)

    async def go() -> None:
        looking = adapter(link("openrgb", ip))
        await looking.open()
        target = (await looking.probe()).targets[0].id
        await looking.close()
        lamp = adapter(link("openrgb", ip, (target,)))
        await lamp.open()
        kept = await lamp.snapshot()
        await play(lamp, 0.2, lambda t: frame(full(RED)))
        await seen(lambda: keyboard.colors[0] == (255, 0, 0))
        await lamp.close()
        again = adapter(link("openrgb", ip, (target,)))  # a crash between them
        await again.open()
        await again.restore(kept)
        await again.close()

    run(go())
    run(seen(lambda: keyboard.colors == [(1, 2, 3), (4, 5, 6), (7, 8, 9)]))


def test_openrgb_leaves_out_what_would_write_to_memory(lights_net: Net) -> None:
    saves = fakes.RgbDevice("Mouse", (("Wheel", 1),), modes=(("Direct", 1 << 5 | 1 << 9, 1),), active=0)
    plain = fakes.RgbDevice("Fan", (("Ring", 8),), modes=(("Rainbow", 1, 0),), active=0)
    ip = lights_net.add(fakes.OpenRgb(saves, plain))

    async def go() -> None:
        lamp = adapter(link("openrgb", ip))
        await lamp.open()
        found = await lamp.probe()
        assert found.targets == ()
        assert "openrgb_left_out" in found.notes
        await lamp.close()

    run(go())


def test_openrgb_two_of_the_same(lights_net: Net) -> None:
    bars = [fakes.RgbDevice("Memory", (("Bar", 8),), serial="") for _ in range(2)]
    ip = lights_net.add(fakes.OpenRgb(*bars))

    async def go() -> None:
        lamp = adapter(link("openrgb", ip))
        await lamp.open()
        ids = [t.id for t in (await lamp.probe()).targets]
        assert len(set(ids)) == 2
        await lamp.close()

    run(go())


def test_openrgb_devices_that_change_places(lights_net: Net) -> None:
    keyboard = fakes.RgbDevice("Keyboard", (("Keys", 3),))
    pc = fakes.OpenRgb(keyboard)
    ip = lights_net.add(pc)

    async def go() -> None:
        looking = adapter(link("openrgb", ip))
        await looking.open()
        target = (await looking.probe()).targets[0].id
        await looking.close()
        lamp = adapter(link("openrgb", ip, (target,)))
        await lamp.open()
        await play(lamp, 0.2, lambda t: frame(full(RED)))
        await seen(lambda: keyboard.colors[0] == (255, 0, 0))
        mouse = fakes.RgbDevice("Mouse", (("Wheel", 1),))
        pc.changed(mouse, keyboard)  # now the keyboard is number 1
        await asyncio.sleep(0.1)
        await play(lamp, 0.2, lambda t: frame(full(BLUE)))
        await seen(lambda: keyboard.colors[0] == (0, 0, 255))
        assert mouse.colors == [(9, 8, 7)]
        await lamp.close()

    run(go())


def test_openrgb_that_hangs_gets_nothing_more(lights_net: Net) -> None:
    """Nothing waits in line: while the last colors aren't out, newer ones aren't sent either."""
    pc = fakes.OpenRgb(fakes.RgbDevice("Wall", (("Panel", 4000),)))
    ip = lights_net.add(pc)

    async def go() -> None:
        looking = adapter(link("openrgb", ip))
        await looking.open()
        target = (await looking.probe()).targets[0].id
        await looking.close()
        lamp = adapter(link("openrgb", ip, (target,)))
        await lamp.open()
        pc.taking = False
        for step in range(2000):
            await lamp.apply(frame(full(RED, (step % 200) / 200)))
        waiting = lamp._writer.transport.get_write_buffer_size()  # type: ignore[attr-defined]
        assert waiting < 100_000
        await lamp.close()

    run(go())


# --- answers nobody should trust ------------------------------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["wled", "home_assistant"])
@pytest.mark.parametrize(("change", "code"), [
    ({"raw": b"<html>"}, "wrong_device"),
    ({"raw": b"[" * 100_000}, "wrong_device"),
    ({"raw": b"x" * 5_000_000}, "too_large"),
    ({"fail": (302, None), "location": "http://192.168.7.1/"}, "redirected"),
    ({"fail": (503, None)}, "overloaded"),
    ({"fail": (200, {"hello": "world"})}, "wrong_device"),
    ({"fail": (200, None)}, "wrong_device"),
    ({"gone": True}, "unreachable"),
])  # fmt: skip
def test_answers_that_arent_one(lights_net: Net, kind: str, change: dict[str, Any], code: str) -> None:
    device = fakes.Wled() if kind == "wled" else fakes.HomeAssistant()
    for name, value in change.items():
        setattr(device, name, value)
    if kind == "home_assistant" and code == "overloaded":
        code = "wrong_device"  # its first answer says who it is
    if kind == "wled" and change.get("raw", b"x")[:1] in (b"<", b"["):
        code = "bad_answer"
    if kind == "wled" and change == {"fail": (200, None)}:
        code = "bad_answer"
    assert run(failure(adapter(link(kind, lights_net.add(device), secret=TOKEN)).open())) == code


def test_a_device_that_never_answers(lights_net: Net, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        network.Http.__init__, "__kwdefaults__", {**network.Http.__init__.__kwdefaults__, "timeout": 0.3}
    )
    device = fakes.Wled()
    device.hang = True
    assert run(failure(adapter(link("wled", lights_net.add(device))).open())) == "timeout"


def test_openrgb_that_is_something_else(lights_net: Net) -> None:
    ip = lights_net.add(fakes.Babbler(b"SSH-2.0-OpenSSH_9.6\r\n"))
    assert run(failure(adapter(link("openrgb", ip)).open())) == "wrong_device"


@pytest.mark.parametrize("cut", [0, 3, 40, 200])
def test_openrgb_descriptions_that_end_too_early(cut: int) -> None:
    from sonara.services.visualizer.lights.adapters import openrgb

    whole = fakes.RgbDevice("Keyboard", (("Keys", 5),)).describe(4)
    assert openrgb.parse_controller(whole, 4, 0).name == "Keyboard"
    with pytest.raises(LightError, match="bad_answer"):
        openrgb.parse_controller(whole[:cut], 4, 0)


def test_zones_that_arent_there_any_more(lights_net: Net) -> None:
    ip = lights_net.add(fakes.Wled((5,)))
    assert run(failure(adapter(link("wled", ip, ("seg:7",))).open())) == "zones_gone"


def test_every_note_has_a_sentence() -> None:
    code = "".join(
        f.read_text("utf-8") for f in Path(wled.__file__).parent.glob("*.py") if f.name != "base.py"
    )
    for note in NOTES:
        assert f'"{note}"' in code, "nothing says this"
    for note in re.findall(r'"((?:wled|home_assistant|hue|openrgb)_[a-z_]+|too_many_targets)"', code):
        assert note in NOTES or note == "home_assistant"
