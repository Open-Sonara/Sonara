"""Helpers for what follows a player live (Phase 44): a player without a page, and what goes over ``/ws/visualizer``.

* ``FakeSource(user.id, device.id)``: a player that is connected to the running hub, without a socket. ``.state(track_id,
  position=…)``, ``.palette(["#1f7a6d"])``, ``.preset("builtin:aurora")``, ``.frame(bass=0.8, beats=3)``, ``.gone()``;
  ``.wanted`` is what was asked of it last. Usable with ``with``.
* ``encoded(bass=0.8, bands=[…], beats=…)``: the parts of a frame as a page sends them.
* ``Studio(app, client, db)``: a server with Ana, who has two devices and two songs, and Ben. ``.plays(track)``,
  ``.display()``, ``.overlay(options)``, ``.shows(overlay)``, ``.reads(key)``.
* ``Wire``: a socket of the test client: ``.say(…)``, ``.next("state")`` (skips others), ``.quiet()``, ``.closed()``.
"""

from __future__ import annotations

import base64
import itertools
import threading
import time
import uuid
from collections.abc import Iterable, Sequence
from contextlib import AbstractContextManager
from queue import Empty, Queue
from typing import Any

from sqlalchemy.orm import Session
from starlette.testclient import TestClient, WebSocketTestSession
from starlette.websockets import WebSocketDisconnect

from sonara.models import Device, Track
from sonara.services import connect
from sonara.services.visualizer import live
from sonara.services.visualizer.live import messages as m
from sonara.services.visualizer.live.hub import Hub, Page
from tests import visualizer_helpers as v
from tests.helpers import ApiClient, complete_setup

__all__ = ["FakeSource", "Studio", "Wire", "encoded", "eventually", "token_of"]


def _byte(value: float) -> int:
    return max(0, min(255, round(value * 255)))


def encoded(*, bands: Sequence[float] | None = None, waveform: bool = False, beats: int = 0, onsets: int = 0,
            bpm: float = 0, confidence: float = 0.8, phase: float = 0, loudness: float | None = None,
            **levels: float) -> dict[str, Any]:  # fmt: skip
    """``lv``, ``bd``, ``bt`` (and ``wf``) like ``web/src/lib/visualizer/analysis/codec.ts`` makes them."""
    raw = []
    for key in m.LEVEL_KEYS:
        if key in ("balance", "lift"):
            raw.append(round(128 + 127 * levels.get(key, 0)))
        elif key == "loudness":
            raw.append(0 if loudness is None else max(1, round((loudness + 70) / 70 * 255)))
        else:
            raw.append(_byte(levels.get(key, 0)))
    out: dict[str, Any] = {"lv": base64.b64encode(bytes(raw)).decode()}
    out["bd"] = base64.b64encode(bytes(_byte(v) for v in (bands or [0.0] * 32))).decode()
    out["bt"] = [beats, onsets, round(bpm * 10), _byte(confidence), _byte(phase)]
    if waveform:
        out["wf"] = base64.b64encode(bytes([128] * 256)).decode()
    return out


def eventually(check: Any, seconds: float = 3.0) -> Any:
    """What ``check()`` answers once that is something (it's asked again for a while)."""
    deadline = time.monotonic() + seconds
    while True:
        found = check()
        if found or time.monotonic() > deadline:
            return found
        time.sleep(0.01)


class FakeSource:
    def __init__(self, user_id: uuid.UUID, device_id: uuid.UUID, hub: Hub | None = None) -> None:
        self.hub = hub or live.hub
        self.page = Page(user_id, device_id)
        self._count = itertools.count(1)
        self._position, self._playing, self._basis = 0.0, True, "measured"
        self.hub.connect(self.page)

    @property
    def wanted(self) -> tuple[float, frozenset[str], int] | None:
        """(frames a second, streams, how many follow)"""
        return self.page.player.wanted if self.page.player is not None else None

    def state(self, track_id: uuid.UUID | None, *, position: float = 0, duration: float = 200, playing: bool = True,
              rate: float = 1, basis: str = "measured", mode: str = "view", at: int | None = None) -> None:  # fmt: skip
        self._position, self._playing, self._basis = position, playing, basis
        self.hub.say(self.page, "state", m.state({
            "track_id": str(track_id) if track_id else None, "position": position, "duration": duration,
            "playing": playing, "rate": rate, "basis": basis, "mode": mode, "at": at}))  # fmt: skip

    def palette(self, colors: Iterable[str], source: str = "artwork") -> None:
        self.hub.say(self.page, "palette", m.palette({"colors": list(colors), "source": source}))

    def preset(
        self, ref: str | None, *, controls: dict[str, Any] | None = None, document: Any = None
    ) -> None:
        self.hub.say(self.page, "preset", {"ref": ref, "controls": controls or {}, "document": document})

    def performance(self, **values: Any) -> None:
        self.hub.say(self.page, "performance", m.performance(values))

    def companions(self, *items: tuple[uuid.UUID, str]) -> None:
        self.hub.say(self.page, "companions", m.companions([{"id": str(i), "name": n} for i, n in items]))

    def frame(self, *, position: float | None = None, **sound: Any) -> None:
        """One moment (``encoded``). Only what somebody wants arrives, as with a real page."""
        self.hub.frame(self.page, {"type": "frame", "n": next(self._count), "at": m.now_ms(),
                                   "p": self._position if position is None else position, "playing": self._playing,
                                   "basis": self._basis, **encoded(**sound)})  # fmt: skip

    def gone(self) -> None:
        self.hub.disconnect(self.page)

    def __enter__(self) -> FakeSource:
        return self

    def __exit__(self, *_: object) -> None:
        self.gone()


class Wire:
    """One connection to ``/ws/visualizer``, read by a thread of its own so that waiting for a message can end."""

    def __init__(self, client: TestClient, headers: dict[str, str] | None = None, **hello: Any) -> None:
        self._context: AbstractContextManager[WebSocketTestSession] = client.websocket_connect(
            m.PATH, headers=headers or {}
        )
        self.socket = self._context.__enter__()
        self._inbox: Queue[dict[str, Any]] = Queue()
        self.skipped: list[dict[str, Any]] = []
        threading.Thread(target=self._read, daemon=True).start()
        if hello:
            self.say({"type": "hello", "version": 1, **hello})

    def _read(self) -> None:
        while True:
            try:
                self._inbox.put(self.socket.receive_json())
            except WebSocketDisconnect as ended:
                self._inbox.put({"type": "closed", "code": ended.code})
                return
            except Exception:
                self._inbox.put({"type": "closed", "code": None})
                return

    def say(self, message: dict[str, Any]) -> None:
        self.socket.send_json(message)

    def next(self, *kinds: str, seconds: float = 5.0) -> dict[str, Any]:
        """The next message of one of these types (without any: whatever comes)."""
        deadline = time.monotonic() + seconds
        while True:
            try:
                message = self._inbox.get(timeout=max(0.01, deadline - time.monotonic()))
            except Empty:
                raise AssertionError(
                    f"no {' or '.join(kinds) or 'message'}; got {self.skipped[-8:]}"
                ) from None
            if not kinds or message["type"] in kinds:
                return message
            self.skipped.append(message)
            if message["type"] == "closed":
                raise AssertionError(f"closed with {message['code']}; got {self.skipped[-8:]}")

    def until(self, kind: str, check: Any, seconds: float = 5.0) -> dict[str, Any]:
        """The next message of a type that fits."""
        deadline = time.monotonic() + seconds
        while True:
            message = self.next(kind, seconds=max(0.01, deadline - time.monotonic()))
            if check(message):
                return message
            self.skipped.append(message)

    def quiet(self, *kinds: str, seconds: float = 0.3) -> None:
        """Nothing of these types comes for a moment."""
        deadline = time.monotonic() + seconds
        while (left := deadline - time.monotonic()) > 0:
            try:
                message = self._inbox.get(timeout=left)
            except Empty:
                return
            assert message["type"] not in kinds, message
            self.skipped.append(message)

    def closed(self, seconds: float = 5.0) -> int | None:
        """The code it was closed with."""
        code = self.next("closed", seconds=seconds)["code"]
        return int(code) if code is not None else None

    def close(self) -> None:
        try:
            self._context.__exit__(None, None, None)
        except Exception:  # the server closed it first
            return

    def __enter__(self) -> Wire:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()


class Studio:
    """A set-up server with Ana and Ben, Ana's laptop and phone, and two songs with covers."""

    def __init__(self, app: Any, client: TestClient, db: Session) -> None:
        self.app, self.db = app, db
        self.admin = complete_setup(client)
        self.ana, self.ben = v.make_user(db, "ana"), v.make_user(db, "ben")
        self.api, self.ben_api = v.as_user(app, "ana"), v.as_user(app, "ben")
        self.laptop, self.phone = (v.make_device(db, self.ana, n) for n in ("Laptop", "Phone"))
        self.tune, self.other = v.covered_song(db, "Night Drive"), v.covered_song(db, "Morning")

    def plays(self, track: Track | None = None, device: Device | None = None, **state: Any) -> FakeSource:
        """A device of Ana plays, with its page connected."""
        device = device or self.laptop
        connect.mark_online(self.ana.id, device.id, "c")
        connect.set_active(self.ana.id, device.id)
        source = FakeSource(self.ana.id, device.id)
        source.state((track or self.tune).id, **state)
        return source

    def reports(self, track: Track, device: Device | None = None, **more: Any) -> None:
        """A device tells Sonara Connect what it plays, as every player does."""
        device = device or self.laptop
        connect.mark_online(self.ana.id, device.id, "c")
        connect.set_active(self.ana.id, device.id)
        state = {"track_id": str(track.id), "position_ms": 5000, "duration_ms": 200_000, "playing": True}
        connect.save_state(self.ana.id, device.id, {**state, **more})
        live.hub.reported(self.ana.id)

    def display(self, name: str = "TV", ident: uuid.UUID | None = None, api: ApiClient | None = None,
                **hello: Any) -> Wire:  # fmt: skip
        """Another screen of Ana's (or of whoever ``api`` is)."""
        return Wire(
            (api or self.api).client, role="display", id=str(ident or uuid.uuid4()), name=name, **hello
        )

    def overlay(self, options: dict[str, Any] | None = None, name: str = "Stream") -> dict[str, Any]:
        made = self.api.post(f"{v.API}/overlays", json={"name": name, "options": options or {}})
        assert made.status_code == 201, made.text
        found: dict[str, Any] = made.json()
        return found

    def _anybody(self) -> TestClient:
        return TestClient(self.app, base_url="http://testserver")

    def shows(self, overlay: dict[str, Any], ident: uuid.UUID | None = None) -> Wire:
        """The overlay's page, in a browser nobody is signed in to."""
        return Wire(self._anybody(), role="overlay", id=str(ident or uuid.uuid4()), token=token_of(overlay))

    def opens(self, overlay: dict[str, Any] | str, path: str = "", **params: Any) -> Any:
        """GET of ``/public/visualizer/overlay…`` with its token."""
        token = overlay if isinstance(overlay, str) else token_of(overlay)
        with self._anybody() as browser:
            return browser.get(f"/api/v1/public/visualizer/overlay{path}", params=params,
                               headers={"X-Visualizer-Overlay": token})  # fmt: skip

    def key(self, *scopes: str) -> str:
        made = v.api_key(self.api, *(scopes or ("visualizer:read", "playback:read")))
        return made["Authorization"].removeprefix("Bearer ")

    def reads(self, key: str, **hello: Any) -> Wire:
        """A program with a key."""
        return Wire(self._anybody(), role="reader", key=key, **hello)


def token_of(overlay: dict[str, Any]) -> str:
    """The secret in an overlay's address."""
    return str(overlay["path"]).split("#")[1]
