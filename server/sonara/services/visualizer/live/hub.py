"""Who plays, who follows, and what goes from one to the other (``/ws/visualizer``).

* A **player** (:class:`Player`) is a device of a person. Its page connects (:class:`Page`) only while somebody follows it,
  and sends frames only of what somebody wants (:meth:`Hub._want`).
* A **follower** is a screen, an overlay or a program with a socket (:class:`Receiver`), or a part of the server itself
  (:class:`Tap`: lights). It follows one player, or whatever plays (:meth:`Hub._pick`).
* Nobody waits for anybody: each follower has one place for the newest frame and one for the newest state, colors and preset.
  Who is slow misses frames; who is quick never notices.

The path of a frame (:meth:`Hub.frame`) takes no lock anybody works under, touches no database and, as long as nobody at
another API process follows, no Redis. Everything else happens in a thread of its own (:meth:`Hub._run`: writes to Redis in order, timers) or a
small pool (:meth:`Hub.refresh`: names of devices, what Sonara Connect knows).

What other processes have to know is in Redis with a TTL: players (``viz:live:<person>``), followers
(``viz:follow:<person>``) and what a process wants of a player (``viz:want:<person>:<device>``).
"""

from __future__ import annotations

import asyncio
import contextlib
import heapq
import itertools
import json
import logging
import threading
import time
import uuid
from collections import deque
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from types import TracebackType
from typing import Any, Protocol

from sonara.services.visualizer.live import messages as m
from sonara.services.visualizer.live.messages import Frame
from sonara.services.visualizer.live.transport import Transport

logger = logging.getLogger(__name__)

CONTROL = "viz:control"
ASK_AGAIN_S = 15.0
AWAY_S = 20.0  # a player that isn't heard of for this long doesn't play any more
# of these only the newest counts: a new one takes the place of one that is still waiting
_NEWEST = frozenset(
    {"state", "preset", "palette", "performance", "session", "sessions", "wanted", "overlay", "subscribed"}
)
_MAX_WAITING = 32

Key = tuple[uuid.UUID, uuid.UUID]  # (person, device)


def _mono() -> float:
    return time.monotonic()


# --- what the hub asks the rest of Sonara --------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DeviceInfo:
    id: uuid.UUID
    name: str
    type: str


@dataclass(frozen=True, slots=True)
class World:
    """What Sonara Connect knows of a person's devices."""

    devices: dict[uuid.UUID, DeviceInfo] = field(default_factory=dict)
    online: frozenset[uuid.UUID] = frozenset()
    active: uuid.UUID | None = None
    playing: uuid.UUID | None = None  # the device whose state this is
    state: dict[str, Any] | None = None  # in the socket's shape (``messages.from_connect``)


class Outside(Protocol):
    def world(self, user_id: uuid.UUID) -> World: ...
    def ask(self, user_id: uuid.UUID, device_id: uuid.UUID, receivers: int) -> None:
        """Ask the page of a player to connect."""

    def changed(self, user_id: uuid.UUID) -> None:
        """Players or followers of a person came, went or changed."""

    def arrived(self, user_id: uuid.UUID, role: str, ident: str, device_id: uuid.UUID | None) -> None: ...
    def departed(self, user_id: uuid.UUID, role: str, ident: str, device_id: uuid.UUID | None) -> None: ...
    def still(self, user_id: uuid.UUID, shown: list[tuple[str, str]]) -> None:
        """These followers are still connected."""

    def switched(self) -> None:
        """The server's switches were changed, perhaps by another process: don't answer from what was read before."""


class Nowhere:
    """No Sonara around it (tests of the hub alone)."""

    def world(self, user_id: uuid.UUID) -> World:
        return World()

    def ask(self, user_id: uuid.UUID, device_id: uuid.UUID, receivers: int) -> None: ...
    def changed(self, user_id: uuid.UUID) -> None: ...
    def arrived(self, user_id: uuid.UUID, role: str, ident: str, device_id: uuid.UUID | None) -> None: ...
    def departed(self, user_id: uuid.UUID, role: str, ident: str, device_id: uuid.UUID | None) -> None: ...
    def still(self, user_id: uuid.UUID, shown: list[tuple[str, str]]) -> None: ...
    def switched(self) -> None: ...


# --- one socket ----------------------------------------------------------------------------------------------------------


class Signal:
    """An ``asyncio.Event`` that any thread may set."""

    def __init__(self, loop: asyncio.AbstractEventLoop | None) -> None:
        self._loop = loop
        self._event = asyncio.Event()

    def set(self) -> None:
        try:
            here = asyncio.get_running_loop()
        except RuntimeError:
            here = None
        if self._loop is None or here is self._loop:
            self._event.set()
            return
        with contextlib.suppress(RuntimeError):  # that loop is gone, and the socket with it
            self._loop.call_soon_threadsafe(self._event.set)

    def clear(self) -> None:
        self._event.clear()

    async def wait(self, timeout: float | None = None) -> bool:
        """Whether it was set within ``timeout`` seconds."""
        try:
            await asyncio.wait_for(self._event.wait(), timeout)
        except TimeoutError:
            return False
        return True


@dataclass(frozen=True, slots=True)
class Close:
    code: int
    reason: str


class Outbox:
    """What waits to be sent over one socket: a few messages and at most one frame."""

    def __init__(self, loop: asyncio.AbstractEventLoop | None = None) -> None:
        self._lock = threading.Lock()
        self._waiting: deque[tuple[str, str]] = deque()  # (type, text)
        self._frame: Frame | None = None
        self._close: Close | None = None
        self._signal = Signal(loop)
        self.streams: frozenset[str] = frozenset()  # of analysis: what of a frame is sent
        self.hz: float = m.MAX_HZ
        self.budget: int = m.DEFAULT_BYTES_PER_S
        self._due = 0.0
        self._spare = 0.0  # bytes that may be sent now
        self._refilled = _mono()
        self.sent = self.skipped = 0  # frames

    def put(self, message: dict[str, Any]) -> None:
        kind, text = str(message.get("type")), m.dumps(message)
        with self._lock:
            if kind in _NEWEST:
                for index, (waiting, _) in enumerate(self._waiting):
                    if waiting == kind:
                        self._waiting[index] = (kind, text)
                        break
                else:
                    self._waiting.append((kind, text))
            else:
                self._waiting.append((kind, text))
                if len(self._waiting) > _MAX_WAITING:
                    self._waiting.popleft()
        self._signal.set()

    def offer(self, frame: Frame) -> None:
        """The newest frame takes the place of one that wasn't sent."""
        with self._lock:
            waiting, self._frame = self._frame, frame
        if waiting is None:
            self._signal.set()
        else:
            self.skipped += 1

    def forget_frame(self) -> None:
        with self._lock:
            self._frame = None

    def _take(self, frame: Frame) -> None:
        """This one is done with; a newer one that came meanwhile stays."""
        with self._lock:
            if self._frame is frame:
                self._frame = None

    def close(self, code: int, reason: str) -> None:
        if self._close is None:
            self._close = Close(code, reason)
        self._signal.set()

    @property
    def closing(self) -> Close | None:
        return self._close

    def _wait_for_frame(self, frame: Frame, now: float) -> float:
        """Seconds until this frame may go: the receiver's rate and its bytes per second."""
        spare = max(
            self._spare, -float(self.budget)
        )  # a large message costs the frames of a second, not of a minute
        self._spare = min(float(self.budget), spare + (now - self._refilled) * self.budget)
        self._refilled = now
        missing = len(frame.text(self.streams)) - self._spare
        return max(self._due - now, missing / self.budget)

    async def next(self) -> str | Close:
        """The next thing to send. Messages go before frames, and a close after the messages."""
        while True:
            self._signal.clear()
            with self._lock:
                if self._waiting:
                    _, text = self._waiting.popleft()
                    self._spare -= len(text)
                    return text
            if self._close is not None:
                return self._close
            frame, timeout = self._frame, None
            if frame is not None:
                now = _mono()
                if now - frame.heard > m.STALE_S or not self.streams & m.FRAME_STREAMS:
                    self._take(frame)
                    self.skipped += 1
                    continue
                timeout = self._wait_for_frame(frame, now)
                if timeout <= 0.002:
                    self._take(frame)
                    # from the time it was due, so 20 a second stay 20 when the sender's beat is another
                    self._due = max(self._due, now - 1 / self.hz) + 1 / self.hz
                    text = frame.text(self.streams)
                    self._spare -= len(text)
                    self.sent += 1
                    return text
            await self._signal.wait(timeout)


class Connection:
    """What a player's page and a follower with a socket have in common."""

    role: str

    def __init__(self, user_id: uuid.UUID, loop: asyncio.AbstractEventLoop | None) -> None:
        self.user_id = user_id
        self.conn = uuid.uuid4().hex
        self.since = m.now_ms()
        self.out = Outbox(loop)
        self.look = Signal(loop)  # look at the rights (and the track) again

    def recheck(self) -> None:
        self.look.set()


class Page(Connection):
    """A player's own page."""

    role = m.SOURCE

    def __init__(self, user_id: uuid.UUID, device_id: uuid.UUID, loop: asyncio.AbstractEventLoop | None = None,
                 *, client: str = "web") -> None:  # fmt: skip
        super().__init__(user_id, loop)
        self.device_id = device_id
        self.client = client
        self.player: Player | None = None
        self._frames = float(m.MAX_HZ) / 3
        self._counted = _mono()

    def may_send_frame(self) -> bool:
        """Thirty a second, with a little room for a page that catches up."""
        now = _mono()
        self._frames = min(m.MAX_HZ / 3, self._frames + (now - self._counted) * m.MAX_HZ * 1.1)
        self._counted = now
        if self._frames < 1:
            return False
        self._frames -= 1
        return True


# --- who follows -----------------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class View:
    """What a follower may see of a track (``access.look``)."""

    track_id: str | None
    allowed: bool = True
    track: dict[str, Any] | None = None
    fields: Callable[[dict[str, Any]], dict[str, Any]] | None = None  # takes out of a state what isn't theirs
    unsure: bool = False  # not allowed because it can't be said yet: look again soon


class Follower:
    """Somebody who follows a player."""

    role = m.TAP

    def __init__(
        self, user_id: uuid.UUID, *, session: uuid.UUID | None, streams: Iterable[str], hz: float
    ) -> None:
        self.user_id = user_id
        self.chosen = session  # None: whatever plays
        self.streams = frozenset(streams) & m.STREAMS
        self.hz = hz
        self.player: Player | None = None
        self.moved = False  # it follows another player and hasn't been told yet
        self.allowed = True

    @property
    def wants(self) -> frozenset[str]:
        """The analysis it needs from the player."""
        return self.streams & m.ANALYSIS_STREAMS if self.allowed else frozenset()

    @property
    def needs_hz(self) -> float:
        return self.hz if self.streams & m.FRAME_STREAMS else max(self.hz, m.BEATS_HZ)

    # What the hub calls, from any thread and possibly with its lock held: never wait here
    def on_frame(self, frame: Frame) -> None: ...
    def on_player(self) -> None: ...
    def on_state(self) -> None: ...
    def on_palette(self) -> None: ...
    def on_preset(self) -> None: ...
    def on_performance(self) -> None: ...


class Receiver(Follower, Connection):
    """A screen, an overlay or a program with a socket."""

    def __init__(self, user_id: uuid.UUID, role: str, ident: uuid.UUID, loop: asyncio.AbstractEventLoop | None = None, *,
                 name: str | None = None, session: uuid.UUID | None = None, streams: Iterable[str] = m.DEFAULT_STREAMS,
                 hz: float = m.MAX_HZ, max_bytes_per_s: int = m.DEFAULT_BYTES_PER_S,
                 credential: str | None = None, account: uuid.UUID | None = None) -> None:  # fmt: skip
        Connection.__init__(self, user_id, loop)
        Follower.__init__(self, user_id, session=session, streams=streams, hz=hz)
        self.role = role
        self.id = ident
        self.name = name
        self.credential = credential  # the id of its key or of its overlay, never a secret
        self.account = account  # a module's own, which isn't the person's whom it follows
        self.status: dict[str, Any] = {"preset_ref": None, "basis": None}
        self.view: View | None = None
        # The person's own screen shows what they play; the others only what was looked at first
        self.gated = role != m.DISPLAY
        self.allowed = not self.gated
        self._shown = True  # whether the last state said something
        self._beats: int | None = None
        self._sessions: list[dict[str, Any]] | None = None
        self.want(streams=None, hz=hz, max_bytes_per_s=max_bytes_per_s)

    def want(self, *, streams: frozenset[str] | None, hz: float, max_bytes_per_s: int) -> None:
        if streams is not None:
            self.streams = streams & m.STREAMS
        self.hz = self.out.hz = hz
        self.out.budget = max_bytes_per_s
        self.out.streams = self.streams & m.ANALYSIS_STREAMS
        self._beats = None
        if not self.streams & m.FRAME_STREAMS:
            self.out.forget_frame()

    def send(self, message: dict[str, Any]) -> None:
        self.out.put(message)

    def on_frame(self, frame: Frame) -> None:
        if not self.allowed:
            return
        if self.streams & m.FRAME_STREAMS:
            self.out.offer(frame)
        elif "beats" in self.streams and frame.bt is not None:
            before, self._beats = self._beats, frame.bt[0]
            if before is not None and frame.bt[0] > before:
                self.send(frame.beat())

    def on_player(self) -> None:
        """It follows another player now, or that one's page came or went."""
        player = self.player
        self._beats = None
        self.out.forget_frame()
        self.send({"type": "session", **player.brief()} if player is not None else
                  {"type": "session", "session": None, "name": None, "device_type": None, "live": False})  # fmt: skip
        self.on_state()
        self.on_preset()
        self.on_palette()
        self.on_performance()

    def on_sessions(self, items: list[dict[str, Any]]) -> None:
        if self.role != m.OVERLAY and items != self._sessions:
            self._sessions = items
            self.send({"type": "sessions", "items": items})

    def on_state(self) -> None:
        state = self.player.now() if self.player is not None else None
        track_id = state["track_id"] if state is not None else None
        view = self.view
        if state is not None and (view is None or view.track_id != track_id):
            if self.gated:  # nothing of another track before somebody looked at it
                self.allowed = False
                self.out.forget_frame()
            self.look.set()  # -> show()
            return
        self._tell_state(state)

    def show(self, view: View) -> bool:
        """What was found out about the track (``on_state`` asked). Whether it may see more or less than before."""
        state = self.player.now() if self.player is not None else None
        if state is not None and state["track_id"] != view.track_id:
            self.look.set()  # it went on meanwhile
            return False
        before, self.allowed, self.view = self.allowed, view.allowed, view
        if not self.allowed:
            self.out.forget_frame()
        self._tell_state(state)
        if self.allowed and not before:
            self.on_preset()
            self.on_palette()
            self.on_performance()
        return before != self.allowed

    def repeat_state(self) -> None:
        self._shown = True
        self.on_state()

    def _tell_state(self, state: dict[str, Any] | None) -> None:
        if "state" not in self.streams:
            return
        if state is None or not self.allowed or self.view is None:
            if self._shown:
                self.send({"type": "state", "state": None, "track": None})
            self._shown = False
            return
        self._shown = True
        fields = self.view.fields
        self.send({"type": "state", "state": fields(state) if fields else state, "track": self.view.track})

    def on_palette(self) -> None:
        palette = self.player.palette if self.player is not None else None
        if "palette" in self.streams and self.allowed and palette is not None:
            self.send({"type": "palette", **palette})

    def on_performance(self) -> None:
        performance = self.player.performance if self.player is not None else None
        if "performance" in self.streams and self.allowed and performance is not None:
            self.send({"type": "performance", **performance})

    def on_preset(self) -> None:
        preset = self.player.preset if self.player is not None else None
        if "preset" not in self.streams or not self.allowed or preset is None:
            return
        document = (
            preset.get("document") if self.role == m.DISPLAY else None
        )  # a shader is code: not for programs
        self.send({"type": "preset", **preset, "document": document})

    def entry(self) -> dict[str, Any]:
        """How the others know it (Redis, the list of screens)."""
        return {"id": str(self.id), "role": self.role, "name": self.name, "conn": self.conn, "since": self.since,
                "session": str(self.player.device_id) if self.player is not None else None,
                "chosen": str(self.chosen) if self.chosen is not None else None, "streams": sorted(self.streams),
                "hz": self.hz, "credential": self.credential, **self.status}  # fmt: skip


@dataclass(frozen=True, slots=True)
class Palette:
    colors: tuple[str, ...]
    source: str


@dataclass(frozen=True, slots=True)
class Playback:
    """What plays, whoever said so: the player's own page (``source`` ``page``) or Sonara Connect (``connect``)."""

    track_id: uuid.UUID | None
    duration: float
    playing: bool
    rate: float
    basis: str
    reason: str | None
    mode: str
    source: str
    _state: dict[str, Any] = field(repr=False)

    @property
    def age_s(self) -> float:
        return max(0.0, (m.now_ms() - float(self._state["at"])) / 1000)

    def position(self) -> float:
        """Seconds into the track, now."""
        return m.position_at(self._state, m.now_ms())


@dataclass(frozen=True, slots=True)
class Moment:
    """A frame as numbers (see ``contracts-live.md`` for the ranges)."""

    n: int
    position: float
    playing: bool
    basis: str
    levels: dict[str, float | None] | None
    bands: tuple[float, ...] | None
    beats: int
    onsets: int
    bpm: float | None
    confidence: float
    phase: float
    _heard: float = field(repr=False, default=0.0)

    @property
    def age_s(self) -> float:
        return _mono() - self._heard


class Tap(Follower):
    """A follower inside the server (lights): look at the newest values whenever you want, there is no queue. Always
    :meth:`close` it, or use it with ``with``."""

    def __init__(self, hub: Hub, user_id: uuid.UUID, *, session: uuid.UUID | None, streams: Iterable[str], hz: float,
                 label: str) -> None:  # fmt: skip
        super().__init__(user_id, session=session, streams=streams, hz=hz)
        self._hub, self.label = hub, label
        self._created = _mono()
        self._lost: float | None = None
        self._changed: Signal | None = None
        self._decoded: tuple[Frame, Moment] | None = None
        self.closed = False

    def _tell(self) -> None:
        if self._changed is not None:
            self._changed.set()

    def on_frame(self, frame: Frame) -> None:
        self._tell()

    def on_player(self) -> None:
        self._lost = None if self.player is not None else _mono()
        self._tell()

    on_state = on_palette = on_preset = on_performance = _tell

    @property
    def session(self) -> uuid.UUID | None:
        player = self.player
        return player.device_id if player is not None else None

    @property
    def live(self) -> bool:
        player = self.player
        return player is not None and player.live

    @property
    def absent_s(self) -> float:
        """How long the player it follows hasn't been heard of."""
        player = self.player
        if player is None:
            return _mono() - (self._lost if self._lost is not None else self._created)
        return 0.0 if player.live else max(0.0, _mono() - player.seen)

    @property
    def playback(self) -> Playback | None:
        player = self.player
        state = player.now() if player is not None else None
        if player is None or state is None:
            return None
        return Playback(m.ident(state["track_id"]), state["duration"], state["playing"], state["rate"], state["basis"],
                        state["reason"], state["mode"], "page" if player.live else "connect", state)  # fmt: skip

    @property
    def frame(self) -> Moment | None:
        """The newest one, or None when there is none that says something about now."""
        player = self.player
        raw = player.frame if player is not None else None
        if raw is None or _mono() - raw.heard > m.STALE_S:
            return None
        if self._decoded is None or self._decoded[0] is not raw:
            beats, onsets, bpm, confidence, phase = raw.bt or [0, 0, 0, 0, 0]
            self._decoded = (raw, Moment(
                raw.n, raw.p, raw.playing, raw.basis, raw.levels, raw.bands, beats, onsets, bpm / 10 if bpm else None,
                confidence / 255, phase / 255, raw.heard,
            ))  # fmt: skip
        return self._decoded[1]

    @property
    def palette(self) -> Palette | None:
        found = self.player.palette if self.player is not None else None
        return Palette(tuple(found["colors"]), found["source"]) if found else None

    @property
    def preset_ref(self) -> str | None:
        found = self.player.preset if self.player is not None else None
        return found["ref"] if found else None

    async def changed(self, timeout: float | None = None) -> bool:
        """Whether something new came within ``timeout`` seconds. For one event loop."""
        if self._changed is None:
            self._changed = Signal(asyncio.get_running_loop())
        self._changed.clear()
        return await self._changed.wait(timeout)

    def follow(self, session: uuid.UUID | None) -> None:
        self.chosen = session
        self._hub.refresh_soon(self.user_id)

    def want(self, *, streams: Iterable[str] | None = None, hz: float | None = None) -> None:
        if streams is not None:
            self.streams = frozenset(streams) & m.STREAMS
        if hz is not None:
            self.hz = hz
        self._hub.wants_changed(self)

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            self._hub.unfollow(self)

    def __enter__(self) -> Tap:
        return self

    def __exit__(
        self, kind: type[BaseException] | None, exc: BaseException | None, tb: TracebackType | None
    ) -> None:
        self.close()


# --- a player ---------------------------------------------------------------------------------------------------------------


class Player:
    """What this process knows of one device that plays."""

    def __init__(self, user_id: uuid.UUID, device_id: uuid.UUID) -> None:
        self.user_id, self.device_id = user_id, device_id
        self.name: str | None = None
        self.type: str | None = None
        self.page: Page | None = None  # its page is connected here
        self.elsewhere = False  # … at another process
        self.said: dict[str, Any] | None = None  # the state its page sent
        self.connect: dict[str, Any] | None = None  # what it told Sonara Connect
        self.palette: dict[str, Any] | None = None
        self.preset: dict[str, Any] | None = None
        self.performance: dict[str, Any] | None = None  # how the picture runs there
        self.companions: list[dict[str, Any]] = []
        self.frame: Frame | None = None
        self.seen = _mono()
        self.followers: tuple[Follower, ...] = ()
        self.wants: dict[str, dict[str, Any]] = {}  # what other processes want of it
        self.wanted: tuple[float, frozenset[str], int] | None = None  # what its page was told
        self.asked = -ASK_AGAIN_S
        self.told: tuple[bool, str | None] = (
            False,
            None,
        )  # whether it's live and its name, as its followers know them

    @property
    def live(self) -> bool:
        return self.page is not None or self.elsewhere

    @property
    def channel(self) -> str:
        return f"viz:s:{self.user_id}:{self.device_id}"

    @property
    def want_key(self) -> str:
        return f"viz:want:{self.user_id}:{self.device_id}"

    def now(self) -> dict[str, Any] | None:
        """What plays: its page knows best."""
        if self.live and self.said is not None:
            return self.said
        return self.connect

    def brief(self) -> dict[str, Any]:
        return {
            "session": str(self.device_id),
            "name": self.name,
            "device_type": self.type,
            "live": self.live,
        }


@dataclass(frozen=True, slots=True)
class ReceiverInfo:
    """A follower with a socket, wherever it's connected."""

    id: uuid.UUID
    role: str
    name: str | None
    session: uuid.UUID | None  # whom it follows now
    chosen: uuid.UUID | None  # … and whom it was told to; None: whatever plays
    streams: tuple[str, ...]
    hz: float
    since: int  # ms
    preset_ref: str | None
    basis: str | None
    credential: str | None
    browser: bool = False  # in the player's own browser, without a socket


@dataclass(frozen=True, slots=True)
class Playing:
    device_id: uuid.UUID | None
    state: dict[str, Any] | None = None
    palette: dict[str, Any] | None = None
    preset: dict[str, Any] | None = None


# --- the hub ----------------------------------------------------------------------------------------------------------------


class Hub:
    def __init__(
        self, transport: Transport, outside: Outside | None = None, *, process: str | None = None
    ) -> None:
        self._transport = transport
        self.outside: Outside = outside or Nowhere()
        self.process = process or uuid.uuid4().hex
        self._lock = threading.RLock()
        self._players: dict[Key, Player] = {}
        self._followers: dict[uuid.UUID, set[Follower]] = {}
        self._topics: dict[str, list[Callable[[dict[str, Any]], None]]] = {}
        self._pool: ThreadPoolExecutor | None = None
        self._refreshing: dict[uuid.UUID, bool] = {}  # person → asked for again meanwhile
        # the thread for Redis and timers
        self._thread: threading.Thread | None = None
        self._wake = threading.Condition()
        self._todo: deque[Callable[[], None]] = deque()
        self._frames: dict[str, str] = {}  # channel → the newest frame that has to go there
        self._timers: list[tuple[float, int, Callable[[], None]]] = []
        self._order = itertools.count()
        self._beat = 0.0
        self._stopped = False

    # --- players ----------------------------------------------------------------------------------------------------------

    def connect(self, page: Page) -> None:
        """A player's page is there. One that was before it goes (blocking: call it from a worker thread)."""
        self._start()
        key = (page.user_id, page.device_id)
        with self._lock:
            player = self._player(key)
            old, player.page, page.player = player.page, page, player
            player.elsewhere = False
            player.said, player.companions, player.frame, player.wanted = None, [], None, None
            player.seen = _mono()
            self._transport.unsubscribe(player.channel)
        if old is not None:
            old.out.close(m.REPLACED, "replaced")
        self._save(player)
        self._control("page", page.user_id, device=str(page.device_id), conn=page.conn)
        self._read_wants(player)
        self.refresh(page.user_id)
        self._want(player)

    def disconnect(self, page: Page) -> bool:
        """Its page is gone. False when another one had taken its place."""
        player = page.player
        with self._lock:
            if player is None or player.page is not page:
                return False
            player.page = None
            inside, player.companions = player.companions, []
            player.said, player.frame = None, None
            player.seen = _mono()
            if player.followers:
                self._transport.subscribe(player.channel)
            self._tidy(player)

        def gone() -> None:  # after what was on its way to Redis
            self._drop(self._live_key(page.user_id), str(page.device_id), page.conn)
            self._control("players", page.user_id)
            self.refresh_soon(page.user_id)
            self.run(lambda: self._told_apart(page, inside, []))

        self._later(gone)
        return True

    def frame(self, page: Page, raw: dict[str, Any]) -> bool:
        """A frame of a player. No lock, no database, no Redis in its way. False when it wasn't one."""
        player = page.player
        if player is None or player.page is not page or player.wanted is None:
            return True
        wanted = player.wanted[1]
        if not wanted:
            return True  # it hasn't heard yet that nobody looks any more
        frame = m.frame(raw, wanted)
        if frame is None:
            return False
        self._spread(player, frame)
        if player.wants:
            self._send_frame(player.channel, frame.text(wanted))
        return True

    @staticmethod
    def _spread(player: Player, frame: Frame) -> None:
        player.frame = frame
        player.seen = frame.heard
        for follower in player.followers:
            follower.on_frame(frame)

    def say(self, page: Page, kind: str, value: Any) -> None:
        """``state``, ``palette``, ``preset``, ``performance`` or ``companions`` of a player, already read (``messages``)."""
        player = page.player
        if player is None or player.page is not page:
            return
        earlier = player.companions
        self._hear(player, kind, value)
        text = m.dumps({"type": kind, "value": value})
        self._later(lambda: self._transport.publish(player.channel, text))
        self._later(lambda: self._save(player))
        if kind == "companions":
            self.run(lambda: self._told_apart(page, earlier, value))

    def _told_apart(self, page: Page, before: list[dict[str, Any]], after: list[dict[str, Any]]) -> None:
        """Displays in the player's own browser came or went."""
        old, new = {c["id"] for c in before}, {c["id"] for c in after}
        for ident in sorted(new - old):
            self.outside.arrived(page.user_id, m.DISPLAY, ident, page.device_id)
        for ident in sorted(old - new):
            self.outside.departed(page.user_id, m.DISPLAY, ident, page.device_id)
        self.outside.changed(page.user_id)

    def _hear(self, player: Player, kind: str, value: Any) -> None:
        player.seen = _mono()
        if kind == "state":
            player.said = value
        elif kind in ("palette", "preset", "performance", "companions"):
            setattr(player, kind, value)
        for follower in player.followers:
            if kind == "state":
                follower.on_state()
            elif kind == "palette":
                follower.on_palette()
            elif kind == "preset":
                follower.on_preset()
            elif kind == "performance":
                follower.on_performance()

    # --- followers --------------------------------------------------------------------------------------------------------

    def tap(self, user_id: uuid.UUID, session: uuid.UUID | None = None, *, streams: Iterable[str] = ("levels", "bands", "beats"),
            hz: float = 10, label: str = "") -> Tap:  # fmt: skip
        """Follow a player from inside the server."""
        self._start()
        tap = Tap(self, user_id, session=session, streams=streams, hz=hz, label=label)
        with self._lock:
            self._followers.setdefault(user_id, set()).add(tap)
        self.refresh_soon(user_id)
        return tap

    def join(self, receiver: Receiver) -> bool:
        """Somebody follows with a socket (blocking: from a worker thread). False when there are too many already."""
        self._start()
        key, name = self._follow_key(receiver.user_id), self._field(receiver)
        # Noted first and counted then, so two that come together can't both be the last one that fits
        self._transport.put(key, name, self._entry(receiver), m.TTL_S * 2)
        others = [f for f, e in self._fresh(key).items() if f != name and e.get("role") == receiver.role]
        if len(others) >= m.MAX_PER_ROLE:
            self._drop(key, name, receiver.conn)
            return False
        self._replace(receiver.user_id, receiver.role, str(receiver.id), receiver.conn)
        self._control(
            "replace", receiver.user_id, role=receiver.role, id=str(receiver.id), conn=receiver.conn
        )
        with self._lock:
            self._followers.setdefault(receiver.user_id, set()).add(receiver)
        self.refresh(receiver.user_id)
        if receiver.player is None:
            receiver.on_player()
        player = receiver.player
        self.outside.arrived(
            receiver.user_id, receiver.role, str(receiver.id), player.device_id if player else None
        )
        self.outside.changed(receiver.user_id)
        return True

    def leave(self, receiver: Receiver) -> None:
        """A socket ended."""
        device_id = receiver.player.device_id if receiver.player is not None else None
        self.unfollow(receiver)

        def tell(away: bool) -> None:
            if away:
                self.outside.departed(receiver.user_id, receiver.role, str(receiver.id), device_id)
            self.outside.changed(receiver.user_id)

        def gone() -> None:
            # False: a newer connection of the same screen has taken its place
            away = self._drop(self._follow_key(receiver.user_id), self._field(receiver), receiver.conn)
            self.run(lambda: tell(away))

        self._later(gone)

    def unfollow(self, follower: Follower) -> None:
        with self._lock:
            people = self._followers.get(follower.user_id)
            if people is not None:
                people.discard(follower)
                if not people:
                    del self._followers[follower.user_id]
            player, follower.player = follower.player, None
            if player is not None:
                player.followers = tuple(f for f in player.followers if f is not follower)
                self._want(player)
                self._tidy(player)

    def choose(self, receiver: Receiver, session: uuid.UUID | None) -> bool:
        """Follow another player, or whatever plays (blocking). False for a device this person doesn't have."""
        if session is not None and session not in self.outside.world(receiver.user_id).devices:
            return False
        receiver.chosen = session
        self.refresh(receiver.user_id)
        self._later(lambda: self._note(receiver))
        self.outside.changed(receiver.user_id)
        return True

    def note(self, receiver: Receiver) -> None:
        """Its name, status or streams changed."""
        self._later(lambda: self._note(receiver))

    def wants_changed(self, follower: Follower) -> None:
        """It may or wants to see something else."""
        if follower.player is not None:
            self._want(follower.player)

    # --- who follows whom -------------------------------------------------------------------------------------------------

    def reported(self, user_id: uuid.UUID) -> None:
        """A player told Sonara Connect something new. Costs one question to Redis while nobody follows."""
        with self._lock:
            here = user_id in self._followers
        if here:
            self.refresh_soon(user_id)
        elif not self._transport.count(self._follow_key(user_id)):
            return
        self._control("players", user_id)

    def refresh_soon(self, user_id: uuid.UUID) -> None:
        """:meth:`refresh` from the pool; asked for ten times it runs once or twice."""
        with self._lock:
            if user_id in self._refreshing:
                self._refreshing[user_id] = True
                return
            self._refreshing[user_id] = False
        self.run(lambda: self._refresh_until_done(user_id))

    def _refresh_until_done(self, user_id: uuid.UUID) -> None:
        while True:
            try:
                self.refresh(user_id)
            except Exception:
                logger.warning("could not look for a person's players", exc_info=True)
            with self._lock:
                if not self._refreshing.get(user_id):
                    self._refreshing.pop(user_id, None)
                    return
                self._refreshing[user_id] = False

    def refresh(self, user_id: uuid.UUID) -> None:
        """Look at a person's players again (names, who plays, who is connected where) and let everybody here follow the
        right one. Reads the database and Redis."""
        with self._lock:
            if user_id not in self._followers and not any(
                k[0] == user_id and p.page is not None for k, p in self._players.items()
            ):
                return
        world = self.outside.world(user_id)
        records = self._fresh(self._live_key(user_id))
        asks: list[tuple[Player, int]] = []
        with self._lock:
            live = {d for d in map(m.ident, records) if d is not None}
            live |= {k[1] for k, p in self._players.items() if k[0] == user_id and p.page is not None}
            followers = list(self._followers.get(user_id, ()))
            pick, items = self._pick(user_id, world, records, live, followers), self._sessions(world, live)
            for follower in followers:
                if isinstance(follower, Receiver):
                    follower.on_sessions(items)
                # one that is gone, or was never theirs, isn't replaced by another: they didn't choose that one
                chosen = follower.chosen if follower.chosen in world.devices else None
                wanted = pick if follower.chosen is None else chosen
                self._attach(follower, wanted, user_id)
            for key, player in list(self._players.items()):
                if key[0] == user_id:
                    self._update(player, world, records.get(str(key[1])))
            for key, player in list(self._players.items()):
                if key[0] == user_id:
                    self._want(player)
                    waiting = player.followers and not player.live and player.device_id in world.online
                    if waiting and _mono() - player.asked >= ASK_AGAIN_S:
                        player.asked = _mono()
                        asks.append((player, len(player.followers)))
        for player, count in asks:
            self.outside.ask(user_id, player.device_id, count)

    def _pick(self, user_id: uuid.UUID, world: World, records: dict[str, dict[str, Any]], live: set[uuid.UUID],
              followers: list[Follower]) -> uuid.UUID | None:  # fmt: skip
        """Whatever plays: the device Connect calls active, else the player heard last."""
        there = live | world.online
        for device in (world.active, world.playing):
            if device is not None and device in there:
                return device
        if live:
            return max(live, key=lambda d: (records.get(str(d), {}).get("since", 0), str(d)))
        for follower in followers:  # a short break in the network isn't the end of the music
            player = follower.player
            if follower.chosen is None and player is not None and _mono() - player.seen < AWAY_S:
                return player.device_id
        return None

    def _attach(self, follower: Follower, device_id: uuid.UUID | None, user_id: uuid.UUID) -> None:
        current = follower.player
        if (current.device_id if current is not None else None) == device_id:
            return
        if current is not None:
            current.followers = tuple(f for f in current.followers if f is not follower)
        player = self._player((user_id, device_id)) if device_id is not None else None
        follower.player = player
        if player is not None:
            if not player.followers and player.page is None:
                self._transport.subscribe(player.channel)
            player.followers = (*player.followers, follower)
        if current is not None:
            self._want(current)
            self._tidy(current)
        if isinstance(follower, Receiver):
            self._later(lambda: self._note(follower))
        if player is None:
            follower.on_player()
        follower.moved = player is not None  # told in _update, once the player's name and state are known

    def _update(self, player: Player, world: World, record: dict[str, Any] | None) -> None:
        """Take over what was found out about a player, and tell who follows it."""
        device = world.devices.get(player.device_id)
        old_state = player.now()
        if device is not None:
            player.name, player.type = device.name, device.type
        if player.page is None:
            was, player.elsewhere = player.elsewhere, record is not None
            said = record.get("state") if record is not None else None
            if record is not None and (
                not was or player.said is None or (said and said["at"] > player.said["at"])
            ):
                player.said, player.palette = said, record.get("palette")
                player.preset, player.companions = record.get("preset"), record.get("companions") or []
                player.performance = record.get("performance")
            elif record is None:
                player.said, player.companions = None, []
        if player.live or player.device_id in world.online:
            player.seen = _mono()
        if world.playing == player.device_id and _mono() - player.seen < AWAY_S:
            player.connect = world.state
        else:
            player.connect = None
        told, player.told = player.told, (player.live, player.name)
        for follower in player.followers:
            if follower.moved or told != player.told:
                follower.moved = False
                follower.on_player()
            elif player.now() != old_state:
                follower.on_state()

    def _sessions(self, world: World, live: set[uuid.UUID]) -> list[dict[str, Any]]:
        """The players somebody could follow: those that are there."""
        return [{"session": str(d.id), "name": d.name, "device_type": d.type, "online": d.id in world.online,
                 "active": d.id == world.active, "live": d.id in live}
                for d in world.devices.values() if d.id in world.online or d.id in live]  # fmt: skip

    # --- what is wanted --------------------------------------------------------------------------------------------------

    def _want(self, player: Player) -> None:
        """Work out what is wanted of a player, and tell its page, or the process that has it."""
        with self._lock:
            here = [f for f in player.followers if f.wants]
            streams: frozenset[str] = frozenset().union(*(f.wants for f in here))
            hz = max((f.needs_hz for f in here), default=0.0)
            count = len(player.followers)
            if player.page is None:
                mine = {"hz": hz, "streams": sorted(streams), "n": count}
                if count and player.wants.get(self.process) != mine:
                    player.wants = {self.process: mine}
                    self._later(lambda: self._tell_want(player, mine))
                elif not count and self.process in player.wants:
                    player.wants = {}
                    self._later(lambda: self._tell_want(player, None))
                return
            for theirs in player.wants.values():
                streams |= frozenset(theirs.get("streams") or ()) & m.ANALYSIS_STREAMS
                hz = max(hz, m.number(theirs.get("hz"), 0, m.MAX_HZ) or 0)
                count += int(m.number(theirs.get("n"), 0, 1000) or 0)
            wanted = (min(hz, float(m.MAX_HZ)), streams, count)
            if wanted == player.wanted:
                return
            player.wanted = wanted
            player.page.out.put(
                {"type": "wanted", "hz": wanted[0], "streams": sorted(streams), "receivers": count}
            )

    def _tell_want(self, player: Player, want: dict[str, Any] | None) -> None:
        if want is None:
            self._transport.drop(player.want_key, self.process)
        else:
            text = m.dumps({**want, "at": m.now_ms()})
            self._transport.put(player.want_key, self.process, text, m.TTL_S * 2)
        self._control("want", player.user_id, device=str(player.device_id))

    def _read_wants(self, player: Player) -> None:
        found = {p: w for p, w in self._fresh(player.want_key).items() if p != self.process}
        with self._lock:
            player.wants = found

    # --- to one, to many ------------------------------------------------------------------------------------------------

    def recheck(self, user_id: uuid.UUID | None) -> None:
        """Rights or switches changed: every socket of this account (None: of everybody) looks again, in every process."""
        self._recheck(user_id)
        self._control("recheck", user_id)

    def _recheck(self, user_id: uuid.UUID | None) -> None:
        if user_id is None:
            self.outside.switched()
        for connection in self._connections(user_id):
            connection.recheck()

    def _connections(self, user_id: uuid.UUID | None) -> list[Connection]:
        with self._lock:
            pages: list[Connection] = [
                p.page for k, p in self._players.items() if p.page is not None and user_id in (None, k[0])
            ]
            return pages + [f for followers in self._followers.values() for f in followers
                            if isinstance(f, Receiver) and user_id in (None, f.user_id, f.account)]  # fmt: skip

    def displays(self, user_id: uuid.UUID) -> list[ReceiverInfo]:
        """Everybody who follows a player of this person with a socket or in the player's browser, oldest first."""
        found = [_info(e) for e in self._fresh(self._follow_key(user_id)).values()]
        for device, record in self._fresh(self._live_key(user_id)).items():
            found += [
                _info({**c, "role": m.DISPLAY, "session": device, "chosen": device, "since": record.get("since", 0),
                       "hz": m.MAX_HZ, "browser": True})
                for c in record.get("companions") or []
            ]  # fmt: skip
        return sorted((i for i in found if i is not None), key=lambda i: (i.since, str(i.id)))

    def players(self, user_id: uuid.UUID) -> dict[uuid.UUID, dict[str, Any]]:
        """What the connected pages of this person's players said last, by device."""
        found = {m.ident(d): r for d, r in self._fresh(self._live_key(user_id)).items()}
        return {d: r for d, r in found.items() if d is not None}

    def playing(self, user_id: uuid.UUID, chosen: uuid.UUID | None = None) -> Playing:
        """What somebody would see who began to follow now (reads the database and Redis)."""
        world, records = self.outside.world(user_id), self._fresh(self._live_key(user_id))
        live = {d for d in map(m.ident, records) if d is not None}
        device_id = self._pick(user_id, world, records, live, []) if chosen is None else chosen
        if chosen is not None and chosen not in world.devices:
            return Playing(None)
        record = records.get(str(device_id)) if device_id is not None else None
        if record is not None:
            return Playing(device_id, record.get("state"), record.get("palette"), record.get("preset"))
        there = device_id is not None and device_id == world.playing and device_id in world.online
        return Playing(device_id, world.state if there else None)

    def command(self, user_id: uuid.UUID, ident: uuid.UUID | None, message: dict[str, Any]) -> int:
        """Tell a display (None: all of this person's) to do something. How many it reached."""
        targets = [i for i in self.displays(user_id) if i.role == m.DISPLAY and ident in (None, i.id)]
        self._pass(user_id, targets, {"type": "command", **message})
        return len(targets)

    def steer(self, user_id: uuid.UUID, ident: uuid.UUID, changes: dict[str, Any]) -> None:
        """Let a display follow another player (``session``: a device or None) or call it something else (``name``), wherever
        it's connected. It's told as well, so it still knows when it connects again."""
        value = {k: str(v) if isinstance(v, uuid.UUID) else v for k, v in changes.items()}
        self._steer(user_id, str(ident), value)
        self._control("steer", user_id, id=str(ident), changes=value)

    def _steer(self, user_id: uuid.UUID, ident: str, changes: dict[str, Any]) -> None:
        with self._lock:
            hit = [f for f in self._followers.get(user_id, ())
                   if isinstance(f, Receiver) and f.role == m.DISPLAY and str(f.id) == ident]  # fmt: skip
        for receiver in hit:
            if changes.get("name"):
                receiver.name = str(changes["name"])
            if "session" in changes:
                receiver.chosen = m.ident(changes["session"])
                self.refresh_soon(user_id)
            self._later(lambda receiver=receiver: self._note(receiver))  # type: ignore[misc]
            self.outside.changed(user_id)

    def cut(self, user_id: uuid.UUID, ident: uuid.UUID | None = None, *, credential: str | None = None,
            code: int = m.CUT_OFF, reason: str = "cut_off") -> int:  # fmt: skip
        """End the connection of one follower, of all with a credential (an overlay, a key), or of all. How many."""
        targets = [i for i in self.displays(user_id)
                   if ident in (None, i.id) and credential in (None, i.credential)]  # fmt: skip
        inside = [i for i in targets if i.browser]
        self._pass(user_id, inside, {"type": "bye", "reason": reason})
        ids = [f"{i.role}:{i.id}" for i in targets if not i.browser]
        if ids:
            self._cut(user_id, ids, code, reason)
            self._control("cut", user_id, ids=ids, code=code, reason=reason)
        return len(targets)

    def _cut(self, user_id: uuid.UUID, ids: list[str], code: int, reason: str) -> None:
        with self._lock:
            hit = [
                f
                for f in self._followers.get(user_id, ())
                if isinstance(f, Receiver) and self._field(f) in ids
            ]
        for receiver in hit:
            receiver.out.close(code, reason)

    def _pass(self, user_id: uuid.UUID, targets: list[ReceiverInfo], message: dict[str, Any]) -> None:
        if not targets:
            return
        ids = [str(i.id) for i in targets]
        self._deliver(user_id, ids, message)
        self._control("deliver", user_id, ids=ids, message=message)

    def _deliver(self, user_id: uuid.UUID, ids: list[str], message: dict[str, Any]) -> None:
        with self._lock:
            receivers = [
                f for f in self._followers.get(user_id, ()) if isinstance(f, Receiver) and str(f.id) in ids
            ]
            pages = [(p.page, inside) for k, p in self._players.items() if k[0] == user_id and p.page is not None
                     and (inside := [c["id"] for c in p.companions if c["id"] in ids])]  # fmt: skip
        for receiver in receivers:
            receiver.send(message)
        for page, inside in pages:  # a display in the player's own browser: the page passes it on
            page.out.put({"type": "relay", "to": inside, "message": message})

    def reload_overlay(self, user_id: uuid.UUID, credential: str) -> None:
        """An overlay was changed: whoever shows it loads it again."""
        shown = [i for i in self.displays(user_id) if i.credential == credential and i.role == m.OVERLAY]
        self._pass(user_id, shown, {"type": "overlay", "action": "reload"})

    def on(
        self, topic: str
    ) -> Callable[[Callable[[dict[str, Any]], None]], Callable[[dict[str, Any]], None]]:
        """Decorator: run ``fn(payload)`` in every API process that has players or followers when somebody calls
        :meth:`tell` with this topic. For small things ("stop the lights of this person")."""

        def register(fn: Callable[[dict[str, Any]], None]) -> Callable[[dict[str, Any]], None]:
            self._topics.setdefault(topic, []).append(fn)
            return fn

        return register

    def tell(self, topic: str, payload: dict[str, Any]) -> None:
        self._told(topic, payload)
        self._control("tell", None, topic=topic, payload=payload)

    def _told(self, topic: str, payload: dict[str, Any]) -> None:
        for fn in self._topics.get(topic, ()):
            self.run(lambda fn=fn: fn(payload))  # type: ignore[misc]

    # --- between processes ------------------------------------------------------------------------------------------------

    def _control(self, what: str, user_id: uuid.UUID | None, **more: Any) -> None:
        text = m.dumps(
            {"from": self.process, "what": what, "user": str(user_id) if user_id else None, **more}
        )
        self._later(lambda: self._transport.publish(CONTROL, text))

    def _received(self, channel: str, text: str) -> None:
        """A message of another process (called from the transport's thread)."""
        try:
            message = json.loads(text)
            if not isinstance(message, dict):
                return
            if channel == CONTROL:
                if message.get("from") != self.process:
                    self._controlled(message)
                return
            _, _, user, device = channel.split(":")
            player = self._players.get((uuid.UUID(user), uuid.UUID(device)))
            if player is None or player.page is not None:
                return
            if message.get("type") == "frame":
                wanted: frozenset[str] = frozenset().union(*(f.wants for f in player.followers))
                frame = m.frame(message, wanted)
                if frame is not None:
                    self._spread(player, frame)
            else:
                self._hear(player, str(message.get("type")), message.get("value"))
        except Exception:
            logger.warning("a message between API processes wasn't understood", exc_info=True)

    def _controlled(self, message: dict[str, Any]) -> None:
        what, user_id = message.get("what"), m.ident(message.get("user"))
        if what == "recheck":
            self._recheck(user_id)
        elif what == "tell":
            self._told(str(message.get("topic")), message.get("payload") or {})
        elif user_id is None:
            return
        elif what == "players":
            self.refresh_soon(user_id)
        elif what == "cut":
            self._cut(user_id, list(message["ids"]), int(message["code"]), str(message["reason"]))
        elif what == "deliver":
            self._deliver(user_id, list(message["ids"]), dict(message["message"]))
        elif what == "steer":
            self._steer(user_id, str(message["id"]), dict(message["changes"]))
        elif what == "replace":
            self._replace(user_id, str(message["role"]), str(message["id"]), str(message["conn"]))
        elif what in ("page", "want"):
            device = m.ident(message.get("device"))
            player = self._players.get((user_id, device)) if device is not None else None
            if what == "page" and player is not None and player.page is not None:
                player.page.out.close(m.REPLACED, "replaced")
            if what == "page":
                self.refresh_soon(user_id)
            elif player is not None and player.page is not None:
                self._read_wants(player)
                self._want(player)

    def _replace(self, user_id: uuid.UUID, role: str, ident: str, conn: str) -> None:
        with self._lock:
            older = [f for f in self._followers.get(user_id, ()) if isinstance(f, Receiver)
                     and f.role == role and str(f.id) == ident and f.conn != conn]  # fmt: skip
        for receiver in older:
            receiver.out.close(m.REPLACED, "replaced")

    @staticmethod
    def _live_key(user_id: uuid.UUID) -> str:
        return f"viz:live:{user_id}"

    @staticmethod
    def _follow_key(user_id: uuid.UUID) -> str:
        return f"viz:follow:{user_id}"

    @staticmethod
    def _field(receiver: Receiver) -> str:
        return f"{receiver.role}:{receiver.id}"

    @staticmethod
    def _entry(receiver: Receiver) -> str:
        return m.dumps({**receiver.entry(), "at": m.now_ms()})

    def _note(self, receiver: Receiver) -> None:
        with self._lock:
            if receiver not in self._followers.get(receiver.user_id, ()):
                return
        self._transport.put(self._follow_key(receiver.user_id), self._field(receiver), self._entry(receiver), m.TTL_S * 2)  # fmt: skip

    def _save(self, player: Player) -> None:
        page = player.page
        if page is None:
            return
        value = {"conn": page.conn, "at": m.now_ms(), "since": page.since, "client": page.client, "state": player.said,
                 "palette": player.palette, "preset": player.preset, "performance": player.performance,
                 "companions": player.companions}  # fmt: skip
        self._transport.put(
            self._live_key(player.user_id), str(player.device_id), m.dumps(value), m.TTL_S * 2
        )

    def _fresh(self, key: str) -> dict[str, dict[str, Any]]:
        """The entries of a hash that somebody still refreshes."""
        now, out = m.now_ms(), {}
        for name, text in self._transport.entries(key).items():
            try:
                value = json.loads(text)
            except ValueError:
                continue
            if isinstance(value, dict) and now - (m.number(value.get("at"), 0, 1e15) or 0) < m.TTL_S * 1000:
                out[name] = value
            else:
                self._transport.drop(key, name, text)
        return out

    def _drop(self, key: str, name: str, conn: str) -> bool:
        """Take the entry of a connection out. False when a newer one has taken its place."""
        text = self._transport.entries(key).get(name)
        if text is None or f'"conn":"{conn}"' in text:
            self._transport.drop(key, name, text)
            return True
        return False

    def _player(self, key: Key) -> Player:
        found = self._players.get(key)
        if found is None:
            found = self._players[key] = Player(*key)
        return found

    def _tidy(self, player: Player) -> None:
        """Forget a player nobody needs here (with the lock)."""
        if player.page is None and not player.followers:
            self._players.pop((player.user_id, player.device_id), None)
            self._transport.unsubscribe(player.channel)

    # --- the thread for Redis and timers, and the pool ----------------------------------------------------------------------

    def _start(self) -> None:
        self._transport.start(self._received)
        with self._lock:
            if self._thread is None or not self._thread.is_alive():
                self._stopped = False
                self._transport.subscribe(CONTROL)
                self._thread = threading.Thread(target=self._run, name="visualizer-live", daemon=True)
                self._thread.start()

    def run(self, fn: Callable[[], None]) -> None:
        """Do something that may take a moment, away from every event loop."""
        with self._lock:
            if self._pool is None:
                self._pool = ThreadPoolExecutor(max_workers=3, thread_name_prefix="visualizer")
            pool = self._pool
        with contextlib.suppress(RuntimeError):  # the process ends
            pool.submit(_guarded, fn)

    def after(self, seconds: float, fn: Callable[[], None]) -> None:
        """Run ``fn`` in the pool once this much time has passed."""
        self._start()
        with self._wake:
            heapq.heappush(self._timers, (_mono() + seconds, next(self._order), fn))
            self._wake.notify()

    def _later(self, fn: Callable[[], None]) -> None:
        """In order, in the thread for Redis. Where nobody plays or follows (a worker, a command) there is none: at once."""
        if self._thread is None:
            _guarded(fn)
            return
        with self._wake:
            self._todo.append(fn)
            self._wake.notify()

    def _send_frame(self, channel: str, text: str) -> None:
        with self._wake:
            self._frames[channel] = text
            self._wake.notify()

    def _run(self) -> None:
        self._beat = _mono() + m.BEAT_S
        while not self._stopped:
            with self._wake:
                now = _mono()
                if not (self._todo or self._frames):
                    until = min([self._beat, *(t[0] for t in self._timers[:1])])
                    self._wake.wait(max(0.0, until - now))
                todo, self._todo = self._todo, deque()
                frames, self._frames = self._frames, {}
                due = []
                while self._timers and self._timers[0][0] <= _mono():
                    due.append(heapq.heappop(self._timers)[2])
            for channel, text in frames.items():
                self._transport.publish(channel, text)
            for fn in todo:
                _guarded(fn)
            for fn in due:
                self.run(fn)
            if _mono() >= self._beat:
                self._beat = _mono() + m.BEAT_S
                _guarded(self.heartbeat)

    def heartbeat(self) -> None:
        """Every 20 s: say that everybody here is still there, and look at the players again."""
        with self._lock:
            players = list(self._players.values())
            followers = [f for people in self._followers.values() for f in people]
        for player in players:
            self._save(player)
            if player.page is not None:
                self._read_wants(player)
                self._want(player)
            elif (mine := player.wants.get(self.process)) is not None:
                self._tell_want(player, mine)
        for follower in followers:
            if isinstance(follower, Receiver):
                self._note(follower)
        for user_id in {f.user_id for f in followers} | {p.user_id for p in players}:
            shown = [
                (f.role, str(f.id)) for f in followers if isinstance(f, Receiver) and f.user_id == user_id
            ]
            shown += [(m.DISPLAY, c["id"]) for p in players if p.user_id == user_id and p.page is not None
                      for c in p.companions]  # fmt: skip
            self.outside.still(user_id, shown)
            self.refresh_soon(user_id)

    def settle(self, timeout: float = 5.0) -> None:
        """Wait until everything handed to the thread and the pool so far is done (tests)."""
        deadline = _mono() + timeout
        while _mono() < deadline:
            done = threading.Event()
            self._later(done.set)
            if self._thread is None or not self._thread.is_alive():
                with self._wake:
                    todo, self._todo = self._todo, deque()
                for fn in todo:
                    _guarded(fn)
            done.wait(max(0.0, deadline - _mono()))
            pooled = threading.Event()
            self.run(pooled.set)
            pooled.wait(max(0.0, deadline - _mono()))
            with self._lock, self._wake:
                if not self._todo and not self._refreshing:
                    return

    def reset(self) -> None:
        """Forget everybody (tests)."""
        with self._lock:
            self._players.clear()
            self._followers.clear()
            self._refreshing.clear()
        with self._wake:
            self._todo.clear()
            self._frames.clear()
            self._timers.clear()

    def counts(self) -> dict[str, int]:
        """How many are connected to this process."""
        with self._lock:
            return {"players": sum(p.page is not None for p in self._players.values()),
                    "followers": sum(len(f) for f in self._followers.values())}  # fmt: skip


def _guarded(fn: Callable[[], None]) -> None:
    try:
        fn()
    except Exception:
        logger.warning("something of the visualizer's live wire failed", exc_info=True)


def _info(entry: dict[str, Any]) -> ReceiverInfo | None:
    ident = m.ident(entry.get("id"))
    if ident is None:
        return None
    return ReceiverInfo(
        id=ident, role=str(entry.get("role")), name=entry.get("name"), session=m.ident(entry.get("session")),
        chosen=m.ident(entry.get("chosen")), streams=tuple(entry.get("streams") or ()), hz=float(entry.get("hz") or 0),
        since=int(entry.get("since") or 0), preset_ref=entry.get("preset_ref"), basis=entry.get("basis"),
        credential=entry.get("credential"), browser=bool(entry.get("browser")),
    )  # fmt: skip
