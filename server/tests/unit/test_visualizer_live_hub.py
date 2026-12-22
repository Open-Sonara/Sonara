"""The live hub alone (``services/visualizer/live/hub.py``): who follows whom, the newest frame wins, a slow one delays nobody,
several API processes, limits. No database, no Redis: ``MemoryTransport`` and a small world."""

from __future__ import annotations

import asyncio
import json
import time
import uuid
from dataclasses import dataclass, field
from typing import Any

import pytest

from sonara.services.visualizer.live import messages as m
from sonara.services.visualizer.live.hub import (
    ASK_AGAIN_S,
    Close,
    DeviceInfo,
    Hub,
    Outbox,
    Page,
    Receiver,
    Signal,
    View,
    World,
)
from sonara.services.visualizer.live.transport import MemoryTransport
from tests.visualizer_live_helpers import FakeSource, encoded, eventually

ME, ANA = uuid.uuid4(), uuid.uuid4()
PC, PHONE = uuid.uuid4(), uuid.uuid4()
TRACK = str(uuid.uuid4())


@dataclass
class Fake:
    """What Sonara Connect would know, and what the hub told."""

    online: set[uuid.UUID] = field(default_factory=lambda: {PC, PHONE})
    active: uuid.UUID | None = PC
    state: dict[str, Any] | None = None
    playing: uuid.UUID | None = None
    asked: list[tuple[uuid.UUID, int]] = field(default_factory=list)
    told: list[tuple[str, str]] = field(default_factory=list)
    changes: int = 0

    def world(self, user_id: uuid.UUID) -> World:
        if user_id != ME:
            return World()
        devices = {
            d: DeviceInfo(d, name, "browser") for d, name in ((PC, "Living room PC"), (PHONE, "Phone"))
        }
        return World(devices, frozenset(self.online), self.active, self.playing, self.state)

    def ask(self, user_id: uuid.UUID, device_id: uuid.UUID, receivers: int) -> None:
        self.asked.append((device_id, receivers))

    def changed(self, user_id: uuid.UUID) -> None:
        self.changes += 1

    def arrived(self, user_id: uuid.UUID, role: str, ident: str, device_id: uuid.UUID | None) -> None:
        self.told.append(("arrived", ident))

    def departed(self, user_id: uuid.UUID, role: str, ident: str, device_id: uuid.UUID | None) -> None:
        self.told.append(("departed", ident))

    def still(self, user_id: uuid.UUID, shown: list[tuple[str, str]]) -> None: ...
    def switched(self) -> None: ...


@pytest.fixture
def world() -> Fake:
    return Fake()


@pytest.fixture
def hub(world: Fake) -> Hub:
    return Hub(MemoryTransport(), world)


def beside(hub: Hub, world: Fake) -> Hub:
    """Another API process with the same Redis."""
    assert isinstance(hub._transport, MemoryTransport)
    return Hub(MemoryTransport(beside=hub._transport), world)


def display(hub: Hub, *, role: str = m.DISPLAY, ident: uuid.UUID | None = None, **more: Any) -> Receiver:
    """A screen without a socket; what it's sent is in :func:`sent`."""
    receiver = Receiver(ME, role, ident or uuid.uuid4(), None, name="TV", **more)
    assert hub.join(receiver)
    hub.settle()
    return receiver


def sent(connection: Receiver | Page) -> list[dict[str, Any]]:
    """Everything that waits to be sent, as the socket would get it."""
    out: list[dict[str, Any]] = []

    async def take() -> None:
        connection.out._signal = Signal(None)  # each call has an event loop of its own
        while True:
            try:
                item = await asyncio.wait_for(connection.out.next(), 0.05)
            except TimeoutError:
                return
            if isinstance(item, Close):
                out.append({"type": "close", "code": item.code})
                return
            out.append(json.loads(item))

    asyncio.run(take())
    return out


def kinds(messages: list[dict[str, Any]]) -> list[str]:
    return [message["type"] for message in messages]


def look(receiver: Receiver, *, allowed: bool = True) -> None:
    """What the socket does when the track changed (``access.look``)."""
    state = receiver.player.now() if receiver.player is not None else None
    track_id = state["track_id"] if state else None
    receiver.show(View(track_id, allowed, {"title": "Night Drive"} if track_id else None))


# --- following ------------------------------------------------------------------------------------------------------------


def test_a_player_is_asked_only_when_somebody_follows(hub: Hub, world: Fake) -> None:
    assert hub.counts() == {"players": 0, "followers": 0} and not world.asked
    screen = display(hub)
    assert world.asked == [(PC, 1)]  # its page isn't connected: asked over the realtime events
    assert screen.player is not None and not screen.player.live
    source = FakeSource(ME, PC, hub)
    hub.settle()
    assert source.wanted == (30, frozenset({"levels", "bands", "beats"}), 1)
    hub.leave(screen)
    hub.settle()
    assert source.wanted == (0, frozenset(), 0)
    assert [w["receivers"] for w in sent(source.page) if w["type"] == "wanted"] == [
        0
    ]  # only the newest counts
    source.gone()
    hub.settle()
    assert hub.counts() == {"players": 0, "followers": 0}


def test_a_player_isnt_asked_again_at_once(hub: Hub, world: Fake) -> None:
    display(hub)
    for _ in range(5):
        hub.reported(ME)
        hub.settle()
    assert world.asked == [(PC, 1)]
    next(iter(hub._players.values())).asked -= ASK_AGAIN_S
    hub.reported(ME)
    hub.settle()
    assert world.asked == [(PC, 1), (PC, 1)]


def test_a_screen_gets_everything_once(hub: Hub) -> None:
    source = FakeSource(ME, PC, hub)
    source.state(uuid.UUID(TRACK), position=12.5)
    source.preset("builtin:aurora", controls={"amount": 0.4})
    source.palette(["#1F7A6D", "#59c9a5"])
    screen = display(hub)
    look(screen)
    messages = sent(screen)
    assert sorted(kinds(messages)) == ["palette", "preset", "session", "sessions", "state"]
    by = {message["type"]: message for message in messages}
    assert by["session"] == {"type": "session", "session": str(PC), "name": "Living room PC", "device_type": "browser",
                             "live": True}  # fmt: skip
    assert by["state"]["state"]["track_id"] == TRACK and by["state"]["track"] == {"title": "Night Drive"}
    assert by["preset"] == {
        "type": "preset",
        "ref": "builtin:aurora",
        "controls": {"amount": 0.4},
        "document": None,
    }
    assert by["palette"]["colors"] == ["#1f7a6d", "#59c9a5"]
    assert [s["session"] for s in by["sessions"]["items"]] == [str(PC), str(PHONE)]


def test_how_the_picture_runs_reaches_who_asks_for_it(hub: Hub) -> None:
    source = FakeSource(ME, PC, hub)
    source.state(uuid.UUID(TRACK))
    source.performance(fps=31, frame_ms=12, backend="canvas2d", profile="low", scale=0.5, reduced=True)
    screen = display(hub)
    look(screen)
    by = {message["type"]: message for message in sent(screen)}
    assert by["performance"] == {"type": "performance", "fps": 31, "frame_ms": 12, "backend": "canvas2d",
                                 "profile": "low", "scale": 0.5, "reduced": True}  # fmt: skip
    source.performance(fps=60, backend="webgl2", profile="high")
    assert [s["fps"] for s in sent(screen) if s["type"] == "performance"] == [60]
    # Somebody who didn't ask for it doesn't get it.
    program = display(hub, role=m.READER, streams=frozenset({"state", "beats"}))
    look(program)
    source.performance(fps=45)
    assert "performance" not in kinds(sent(program))


def test_it_follows_whatever_plays_and_changes_over(hub: Hub, world: Fake) -> None:
    pc, phone = FakeSource(ME, PC, hub), FakeSource(ME, PHONE, hub)
    screen = display(hub)
    assert screen.player is not None and screen.player.device_id == PC
    world.active = PHONE
    hub.reported(ME)
    hub.settle()
    assert screen.player.device_id == PHONE and pc.wanted == (0, frozenset(), 0)
    assert phone.wanted is not None and phone.wanted[2] == 1
    assert hub.choose(screen, PC)  # chosen by hand: stays, whatever plays
    hub.reported(ME)
    hub.settle()
    assert screen.player.device_id == PC
    assert not hub.choose(screen, uuid.uuid4())  # not one of theirs
    assert hub.choose(screen, None) and screen.player.device_id == PHONE


def test_nobody_follows_somebody_elses_player(hub: Hub) -> None:
    source = FakeSource(ANA, PC, hub)
    source.state(uuid.UUID(TRACK))
    screen = display(hub)
    assert screen.player is not None and screen.player.user_id == ME and screen.player.said is None
    assert source.wanted == (0, frozenset(), 0)
    assert hub.displays(ANA) == [] and len(hub.displays(ME)) == 1


def test_a_player_without_its_page_still_says_what_plays(hub: Hub, world: Fake) -> None:
    world.playing = PC
    world.state = m.from_connect({"track_id": TRACK, "position_ms": 5000, "playing": True}, m.now_ms(), 200)
    screen = display(hub)
    look(screen)
    messages = {message["type"]: message for message in sent(screen)}
    assert messages["session"]["live"] is False
    assert (messages["state"]["state"]["basis"], messages["state"]["state"]["reason"]) == (
        "none",
        "elsewhere",
    )
    source = FakeSource(ME, PC, hub)  # the page connects: it knows better
    source.state(uuid.UUID(TRACK), position=6)
    hub.settle()
    messages = {message["type"]: message for message in sent(screen)}
    assert messages["session"]["live"] is True and messages["state"]["state"]["basis"] == "measured"


def test_nothing_plays(hub: Hub, world: Fake) -> None:
    world.active, world.online = None, set()
    messages = sent(display(hub))
    assert {"type": "session", "session": None, "name": None, "device_type": None, "live": False} in messages
    assert {"type": "state", "state": None, "track": None} in messages


# --- frames ---------------------------------------------------------------------------------------------------------------


def test_the_newest_frame_wins(hub: Hub) -> None:
    source = FakeSource(ME, PC, hub)
    source.state(uuid.UUID(TRACK))
    screen = display(hub)
    look(screen)
    sent(screen)
    for _ in range(9):  # as many as may come at once
        source.frame(bass=0.5)
    frames = [message for message in sent(screen) if message["type"] == "frame"]
    assert [f["n"] for f in frames] == [9] and "wf" not in frames[0]
    assert screen.out.skipped == 8


def test_only_what_somebody_wants_goes_on(hub: Hub) -> None:
    source = FakeSource(ME, PC, hub)
    levels = display(hub, streams={"levels"}, hz=10)
    assert source.wanted == (10, frozenset({"levels"}), 1)
    waves = display(hub, streams={"waveform", "beats"}, hz=30)
    assert source.wanted == (30, frozenset({"levels", "waveform", "beats"}), 2)
    source.frame(bass=1, waveform=True, beats=1)
    (one,), (other,) = ([f for f in sent(r) if f["type"] == "frame"] for r in (levels, waves))
    assert "lv" in one and not {"bd", "bt", "wf"} & one.keys()
    assert {"wf", "bt"} <= other.keys() and not {"lv", "bd"} & other.keys()


def test_who_only_wants_beats_gets_beats(hub: Hub) -> None:
    source = FakeSource(ME, PC, hub)
    program = display(hub, role=m.READER, streams={"beats"}, hz=5)
    program.allowed = True
    hub.wants_changed(program)
    assert source.wanted == (m.BEATS_HZ, frozenset({"beats"}), 1)
    for beats in (7, 7, 8, 8, 9):
        source.frame(beats=beats, bpm=128)
    found = [message for message in sent(program) if message["type"] in ("beat", "frame")]
    assert kinds(found) == ["beat", "beat"]
    assert found[0]["bpm"] == 128 and found[0]["estimated"] is True and 0.7 < found[0]["confidence"] < 0.9


def test_a_player_that_sends_too_much_is_cut_down() -> None:
    page = Page(ME, PC)
    assert sum(page.may_send_frame() for _ in range(500)) <= 12
    time.sleep(0.2)
    assert 4 <= sum(page.may_send_frame() for _ in range(500)) <= 12


@pytest.mark.parametrize("bad", [{"lv": "AAAA"}, {"lv": "!" * 16}, {"bd": 5}, {"bt": [1, 2]}, {"bt": [1, 2, 3, 4, "x"]},
                                 {"n": -1}, {"n": "1"}, {"p": float("nan")}, {"lv": "A" * 15 + "="}])  # fmt: skip
def test_a_broken_frame_goes_nowhere(hub: Hub, bad: dict[str, Any]) -> None:
    source = FakeSource(ME, PC, hub)
    screen = display(hub)
    sent(screen)
    assert hub.frame(source.page, {"n": 1, "p": 1, **encoded(), **bad}) is False
    assert "frame" not in kinds(sent(screen))


def test_a_slow_one_delays_nobody() -> None:
    """Two connections, one of which takes nothing for a while: the other gets its frames, and the slow one goes on with the
    newest."""

    async def scenario() -> tuple[list[int], list[int]]:
        loop = asyncio.get_running_loop()
        quick, slow = Outbox(loop), Outbox(loop)
        got: tuple[list[int], list[int]] = ([], [])

        async def take(out: Outbox, into: list[int], pause: float) -> None:
            while True:
                into.append(json.loads(str(await out.next()))["n"])
                await asyncio.sleep(pause)

        for out in (quick, slow):
            out.streams = m.ANALYSIS_STREAMS
        tasks = [asyncio.create_task(take(quick, got[0], 0)), asyncio.create_task(take(slow, got[1], 0.4))]
        for n in range(1, 31):
            frame = m.frame({"n": n, "p": n / 30, **encoded(bass=0.5)}, m.ANALYSIS_STREAMS)
            assert frame is not None
            quick.offer(frame)
            slow.offer(frame)
            await asyncio.sleep(1 / 30)
        for task in tasks:
            task.cancel()
        return got

    quick, slow = asyncio.run(scenario())
    assert len(quick) >= 15 and quick == sorted(set(quick))
    assert len(slow) <= 5 and slow == sorted(set(slow)) and slow[-1] >= 12


def test_the_rate_and_the_bytes_a_receiver_asked_for_hold() -> None:
    async def count(hz: float, budget: int) -> tuple[int, int]:
        out = Outbox(asyncio.get_running_loop())
        out.streams, out.hz, out.budget = m.ANALYSIS_STREAMS, hz, budget
        taken: list[str] = []

        async def take() -> None:
            while True:
                taken.append(str(await out.next()))

        task = asyncio.create_task(take())
        started = time.monotonic()
        n = 0
        while time.monotonic() - started < 1:
            frame = m.frame({"n": (n := n + 1), "p": n / 60, **encoded(waveform=True)}, m.ANALYSIS_STREAMS)
            assert frame is not None
            out.offer(frame)
            await asyncio.sleep(1 / 60)
        task.cancel()
        return len(taken), sum(map(len, taken))

    frames, _ = asyncio.run(count(10, m.MAX_BYTES_PER_S))
    assert 7 <= frames <= 12
    frames, size = asyncio.run(count(30, 1024))
    assert 1 <= frames <= 3 and size <= 2100


def test_an_old_frame_isnt_sent(hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    source = FakeSource(ME, PC, hub)
    screen = display(hub)
    sent(screen)
    source.frame(bass=1)
    monkeypatch.setattr(m, "STALE_S", -1.0)
    assert "frame" not in kinds(sent(screen))


# --- what may be shown ----------------------------------------------------------------------------------------------------


def test_nothing_of_another_track_before_somebody_looked_at_it(hub: Hub) -> None:
    source = FakeSource(ME, PC, hub)
    source.state(uuid.UUID(TRACK))
    source.palette(["#1f7a6d"])
    overlay = display(hub, role=m.OVERLAY, streams=m.OVERLAY_STREAMS)
    source.frame(bass=1)
    assert not {"frame", "palette", "state"} & set(kinds(sent(overlay)))
    look(overlay)
    hub.wants_changed(overlay)
    assert set(kinds(sent(overlay))) == {"state", "palette"}
    source.frame(bass=1)
    assert kinds(sent(overlay)) == ["frame"]
    source.frame(bass=1)
    source.state(uuid.uuid4())  # another track: held at once, also what still waits
    source.frame(bass=1)
    assert sent(overlay) == []
    look(overlay, allowed=False)
    source.frame(bass=1)
    source.palette(["#ffffff"])
    assert [(s["type"], s["state"]) for s in sent(overlay)] == [
        ("state", None)
    ]  # nothing else, and only once
    look(overlay, allowed=False)
    assert sent(overlay) == []
    look(overlay)
    assert set(kinds(sent(overlay))) == {"state", "palette"}


def test_a_look_at_the_track_before_doesnt_count(hub: Hub) -> None:
    source = FakeSource(ME, PC, hub)
    source.state(uuid.UUID(TRACK))
    overlay = display(hub, role=m.OVERLAY, streams=m.OVERLAY_STREAMS)
    source.state(uuid.uuid4())  # while the database was asked about the first one
    assert overlay.show(View(TRACK, True, {"title": "Night Drive"})) is False
    assert not overlay.allowed and "state" not in kinds(sent(overlay))


def test_nobody_is_asked_to_send_what_isnt_shown(hub: Hub) -> None:
    source = FakeSource(ME, PC, hub)
    source.state(uuid.UUID(TRACK))
    overlay = display(hub, role=m.OVERLAY, streams=m.OVERLAY_STREAMS)
    look(overlay, allowed=False)
    hub.wants_changed(overlay)
    assert source.wanted == (0, frozenset(), 1)
    look(overlay)
    hub.wants_changed(overlay)
    assert source.wanted == (30, frozenset({"levels", "bands", "beats"}), 1)


def test_an_unsaved_preset_only_goes_to_the_persons_own_screens(hub: Hub) -> None:
    source = FakeSource(ME, PC, hub)
    source.state(uuid.UUID(TRACK))
    source.preset(None, document={"format": "sonara.visualizer.preset"})
    screen, program = display(hub), display(hub, role=m.READER)
    look(program)
    (at_home,), (elsewhere,) = ([p for p in sent(r) if p["type"] == "preset"] for r in (screen, program))
    assert at_home["document"] == {"format": "sonara.visualizer.preset"} and elsewhere["document"] is None


# --- limits, replacing, cutting off ---------------------------------------------------------------------------------------


def test_at_most_five_of_a_kind(hub: Hub, world: Fake) -> None:
    screens = [display(hub) for _ in range(m.MAX_PER_ROLE)]
    assert not hub.join(Receiver(ME, m.DISPLAY, uuid.uuid4(), None))
    assert not beside(hub, world).join(Receiver(ME, m.DISPLAY, uuid.uuid4(), None))  # nor at another process
    display(hub, role=m.READER)  # counted apart
    assert len(hub.displays(ME)) == m.MAX_PER_ROLE + 1
    hub.leave(screens[0])
    hub.settle()
    assert hub.join(Receiver(ME, m.DISPLAY, uuid.uuid4(), None))


def test_the_same_screen_again_takes_its_place(hub: Hub, world: Fake) -> None:
    ident = uuid.uuid4()
    for _ in range(m.MAX_PER_ROLE - 1):
        display(hub)
    old = display(hub, ident=ident)
    new = display(hub, ident=ident)
    assert old.out.closing == Close(m.REPLACED, "replaced") and new.out.closing is None
    hub.leave(old)  # its socket ends after the new one began
    hub.settle()
    assert ident in {i.id for i in hub.displays(ME)} and ("departed", str(ident)) not in world.told
    elsewhere = beside(hub, world)
    assert elsewhere.join(Receiver(ME, m.DISPLAY, ident, None))
    elsewhere.settle()
    assert new.out.closing == Close(m.REPLACED, "replaced")


def test_two_pages_of_one_player(hub: Hub, world: Fake) -> None:
    screen = display(hub)
    old, new = FakeSource(ME, PC, hub), FakeSource(ME, PC, hub)
    assert old.page.out.closing == Close(m.REPLACED, "replaced")
    old.state(uuid.UUID(TRACK))  # says nothing any more
    old.frame(bass=1)
    assert screen.player is not None and screen.player.said is None and screen.player.frame is None
    old.gone()
    hub.settle()
    assert screen.player.live and new.wanted is not None and new.wanted[2] == 1
    third = FakeSource(ME, PC, beside(hub, world))
    third.hub.settle()
    hub.settle()
    assert new.page.out.closing == Close(m.REPLACED, "replaced")


def test_cutting_off(hub: Hub, world: Fake) -> None:
    screens = [display(hub), display(hub)]
    key = display(hub, role=m.READER, credential="key-1")
    assert beside(hub, world).cut(ME, screens[0].id) == 1  # asked at another process
    assert screens[0].out.closing == Close(m.CUT_OFF, "cut_off") and screens[1].out.closing is None
    assert hub.cut(ANA, screens[1].id) == 0 and screens[1].out.closing is None
    assert hub.cut(ME, credential="key-1", code=m.UNAUTHENTICATED, reason="revoked") == 1
    assert key.out.closing == Close(m.UNAUTHENTICATED, "revoked")


def test_a_display_in_the_players_own_browser(hub: Hub, world: Fake) -> None:
    source, inside = FakeSource(ME, PC, hub), uuid.uuid4()
    source.companions((inside, "Second screen"))
    hub.settle()
    (found,) = hub.displays(ME)
    assert (found.id, found.name, found.browser, found.session) == (inside, "Second screen", True, PC)
    assert ("arrived", str(inside)) in world.told
    sent(source.page)
    assert hub.command(ME, inside, {"action": "reload"}) == 1
    assert hub.cut(ME, inside) == 1
    first, second = sent(source.page)
    assert first == {"type": "relay", "to": [str(inside)], "message": {"type": "command", "action": "reload"}}
    assert second["message"] == {"type": "bye", "reason": "cut_off"}
    source.gone()
    hub.settle()
    assert hub.displays(ME) == [] and ("departed", str(inside)) in world.told


def test_commands_only_reach_displays(hub: Hub, world: Fake) -> None:
    screen, program = display(hub), display(hub, role=m.READER)
    sent(screen), sent(program)
    assert beside(hub, world).command(ME, None, {"action": "preset", "ref": "builtin:pulse"}) == 1
    assert (
        sent(screen) == [{"type": "command", "action": "preset", "ref": "builtin:pulse"}]
        and sent(program) == []
    )
    assert hub.command(ME, program.id, {"action": "reload"}) == 0


# --- several API processes ------------------------------------------------------------------------------------------------


def test_the_player_is_connected_to_another_process(hub: Hub, world: Fake) -> None:
    there = beside(hub, world)
    source = FakeSource(ME, PC, there)
    source.state(uuid.UUID(TRACK), position=3)
    source.frame(bass=1)
    there.settle()
    transport = there._transport
    assert isinstance(transport, MemoryTransport)
    assert not [c for c, text in transport.published if '"frame"' in text]  # nobody there: no frames in Redis
    screen = display(hub, streams={"state", "levels", "bands"}, hz=20)
    there.settle()
    assert source.wanted == (20, frozenset({"levels", "bands"}), 1)
    look(screen)
    by = {message["type"]: message for message in sent(screen)}
    assert by["state"]["state"]["position"] == 3 and by["session"]["live"]  # from Redis, before it says more
    source.frame(bass=1)
    there.settle()
    assert kinds(sent(screen)) == ["frame"]
    source.state(uuid.UUID(TRACK), position=50)
    there.settle()
    assert [s["state"]["position"] for s in sent(screen)] == [50]
    hub.leave(screen)
    hub.settle()
    there.settle()
    assert source.wanted == (0, frozenset(), 0)
    before = len(transport.published)
    source.frame(bass=1)
    there.settle()
    assert len(transport.published) == before


def test_a_process_that_died_is_forgotten(hub: Hub, world: Fake, monkeypatch: pytest.MonkeyPatch) -> None:
    there = beside(hub, world)
    source = FakeSource(ME, PC, there)
    source.state(uuid.UUID(TRACK))
    assert there.join(Receiver(ME, m.DISPLAY, uuid.uuid4(), None))
    there.settle()
    assert len(hub.displays(ME)) == 1 and list(hub.players(ME)) == [PC]
    now = m.now_ms()
    monkeypatch.setattr(
        m, "now_ms", lambda: now + (m.TTL_S + 1) * 1000
    )  # nobody said that they are still there
    assert hub.displays(ME) == [] and hub.players(ME) == {}
    screen = display(hub)
    assert screen.player is not None and not screen.player.live


def test_the_heartbeat_keeps_everybody_there(hub: Hub, monkeypatch: pytest.MonkeyPatch) -> None:
    FakeSource(ME, PC, hub)
    display(hub)
    now = m.now_ms()
    monkeypatch.setattr(m, "now_ms", lambda: now + 40_000)
    hub.heartbeat()
    monkeypatch.setattr(m, "now_ms", lambda: now + 80_000)
    assert len(hub.displays(ME)) == 1 and list(hub.players(ME)) == [PC]


def test_everybody_looks_at_their_rights_again(hub: Hub, world: Fake) -> None:
    there = beside(hub, world)
    mine, source = display(hub), FakeSource(ME, PC, there)
    theirs = Receiver(ANA, m.DISPLAY, uuid.uuid4(), None)
    assert there.join(theirs)
    signals = [mine.look, source.page.look, theirs.look]
    for signal in signals:
        signal.clear()
    hub.recheck(ME)
    hub.settle()
    assert [s._event.is_set() for s in signals] == [True, True, False]
    hub.recheck(None)
    hub.settle()
    assert theirs.look._event.is_set()


def test_a_process_without_anybody_can_tell_the_others(hub: Hub, world: Fake) -> None:
    """A worker or a command starts no thread and still reaches the API processes."""
    screen = display(hub)
    heard: list[dict[str, Any]] = []
    hub.on("lights.stop")(heard.append)
    worker = beside(hub, world)
    screen.look.clear()
    worker.recheck(ME)
    worker.tell("lights.stop", {"id": "1"})
    assert worker._thread is None and screen.look._event.is_set()
    assert eventually(lambda: heard) == [{"id": "1"}]


# --- lights (a tap) -------------------------------------------------------------------------------------------------------


def test_a_tap(hub: Hub) -> None:
    source = FakeSource(ME, PC, hub)
    with hub.tap(ME, streams={"levels", "bands", "beats"}, hz=10, label="lights") as tap:
        hub.settle()
        assert (tap.session, tap.live, tap.absent_s) == (PC, True, 0.0)
        assert source.wanted == (10, frozenset({"levels", "bands", "beats"}), 1)
        assert tap.frame is None and tap.playback is None and tap.palette is None
        source.state(uuid.UUID(TRACK), position=10, rate=2, at=m.now_ms() - 1000)
        source.palette(["#1f7a6d"])
        source.preset("builtin:aurora")
        source.frame(
            bass=0.8, balance=-1, loudness=-14, bands=[1.0] + [0.0] * 31, beats=4, bpm=120, phase=0.5
        )
        playback, frame, palette = tap.playback, tap.frame, tap.palette
        assert playback is not None and playback.track_id == uuid.UUID(TRACK) and playback.source == "page"
        assert 11.9 < playback.position() < 12.5 and 0.9 < playback.age_s < 2
        assert frame is not None and frame.levels is not None and frame.bands is not None
        assert frame.levels["bass"] == pytest.approx(0.8, abs=0.01)
        assert frame.levels["balance"] == pytest.approx(-1, abs=0.01)
        assert (
            frame.levels["loudness"] == pytest.approx(-14, abs=0.3)
            and frame.bands[0] == 1
            and len(frame.bands) == 32
        )
        assert (frame.beats, frame.bpm) == (4, 120) and frame.age_s < 1
        assert palette is not None and palette.colors == ("#1f7a6d",) and tap.preset_ref == "builtin:aurora"
        assert hub.displays(ME) == []  # not in anybody's list, and no limit
        tap.want(hz=25, streams={"levels"})
        assert source.wanted == (25, frozenset({"levels"}), 1)
        source.gone()
        hub.settle()
        assert not tap.live and tap.frame is None
    hub.settle()
    assert hub.counts()["followers"] == 0


def test_a_tap_wakes_up_for_something_new(hub: Hub) -> None:
    source = FakeSource(ME, PC, hub)

    async def scenario() -> tuple[bool, bool]:
        with hub.tap(ME) as tap:
            hub.settle()
            await tap.changed(timeout=0.05)
            nothing = await tap.changed(timeout=0.05)
            waiting = asyncio.create_task(tap.changed(timeout=2))
            await asyncio.sleep(0.02)
            await asyncio.to_thread(source.frame, bass=1)
            return nothing, await waiting

    assert asyncio.run(scenario()) == (False, True)
