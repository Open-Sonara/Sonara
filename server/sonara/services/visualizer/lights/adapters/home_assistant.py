"""Home Assistant (REST API, https://developers.home-assistant.io/docs/api/rest): whatever lights it knows.

Signs in with a long-lived access token (made in the profile, "Security"), kept encrypted. Behind it are Zigbee, Hue, Wi-Fi and other
networks, so it gets a new color per group of lights at most once a second and two calls a second altogether, always with a
transition: mood and sections of a song, not beats. An answer to ``light.turn_on`` comes only when the slowest lamp is done, so
each group has at most one call on its way; when the next color is due before that, the group is skipped and gets the newest one
later.

Only lights whose brightness can be set are offered: one that is only on or off could do nothing but blink. ``flash`` is never used.

**Before and after**: Home Assistant makes a scene of the lights as they are (``scene.create``), which knows more about a lamp than
its attributes say; the attributes are kept too, because such a scene is gone when Home Assistant restarts. A light that
somebody switched off while the music played stays off.
"""

from __future__ import annotations

import asyncio
import contextlib
import re
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from sonara.services.visualizer.lights import color, network
from sonara.services.visualizer.lights.adapters.base import (
    MAX_TARGETS,
    Adapter,
    Found,
    Frame,
    Link,
    Snapshot,
    Target,
    clean_name,
    integer,
)
from sonara.services.visualizer.lights.errors import LightError

ENTITY = re.compile(r"^light\.[a-z0-9_]{1,250}$")
COLOR_MODES = frozenset({"hs", "xy", "rgb", "rgbw", "rgbww"})
DIM_MODES = COLOR_MODES | {"brightness", "color_temp", "white"}
CALLS_PER_S = 2.0
PER_GROUP_S = 1.0
SERVICE_TIMEOUT_S = 8.0  # a slow bulb isn't a broken one
LOOK_EVERY_S = 2.5  # one light at a time: whether somebody switched it off
REFRESH_S = 30.0
MAX_STATES = 16 * 1024 * 1024  # every entity of a large house
# color_mode -> (attribute it's read from, field of light.turn_on)
_BACK = {"hs": "hs_color", "xy": "xy_color", "rgb": "rgb_color", "rgbw": "rgbw_color", "rgbww": "rgbww_color",
         "color_temp": "color_temp_kelvin"}  # fmt: skip


@dataclass(slots=True)
class _Call:
    """Lights of a zone that take the same command."""

    zone: str
    entities: tuple[str, ...]
    color: bool
    last: tuple[int, tuple[int, int, int]] | None = None
    sent_at: float = -1e9
    failed: LightError | None = None
    running: asyncio.Task[None] | None = None


def _modes(attributes: dict[str, Any]) -> frozenset[str]:
    raw = attributes.get("supported_color_modes")
    return frozenset(m for m in raw if isinstance(m, str)) if isinstance(raw, list) else frozenset()


class HomeAssistant(Adapter):
    def __init__(self, link: Link) -> None:
        super().__init__(link)
        self.interval_s = 1 / CALLS_PER_S
        self._http: network.Http | None = None
        self._states: dict[str, dict[str, Any]] = {}
        self._calls: list[_Call] = []
        self._turn = 0
        self._looked = 0.0
        self._look_turn = 0
        self._used: dict[str, float] = {}  # light -> when it was first switched on by us
        self._off_by_hand: set[str] = set()
        self._scene = f"sonara_before_{link.key}"

    async def open(self) -> None:
        pinned = await self.pinned()
        pem = str(self.link.options.get("certificate") or "")
        self._http = network.Http(
            self.link.address, pinned, headers={"Authorization": f"Bearer {self.link.secret}"},
            context=network.trust_only(pem) if pem and self.link.address.scheme == "https" else None,
        )  # fmt: skip
        status, data = await self._http.ask("GET", "/api/")
        if status == 401 or status == 403:
            raise LightError("unauthorized")
        if status != 200 or not isinstance(data, dict) or "message" not in data:
            raise LightError("wrong_device")
        if self.link.zones:
            await self._read_zones()

    async def _read_zones(self) -> None:
        wanted = dict.fromkeys(t for z in self.link.zones for t in z.targets if ENTITY.fullmatch(t))
        self._states = {}
        everything = await self._all_states() if len(wanted) > 8 else None
        for entity in wanted:
            state = everything.get(entity) if everything is not None else await self._state_of(entity)
            if (
                state is not None
                and state.get("state") in ("on", "off")
                and _modes(state["attributes"]) & DIM_MODES
            ):
                self._states[entity] = state
        earlier = {(c.zone, c.entities): c for c in self._calls}
        self._calls = []
        for zone, entities in self.zones_with(set(self._states)):
            colorful = tuple(e for e in entities if _modes(self._states[e]["attributes"]) & COLOR_MODES)
            plain = tuple(e for e in entities if e not in colorful)
            for group, has_color in ((colorful, True), (plain, False)):
                if group:
                    now = [
                        integer(self._states[e]["attributes"].get("brightness"), 0, 255, 0) / 255
                        for e in group
                    ]
                    self._levels.setdefault(_name(zone.id, group), sum(now) / len(now))
                    before = earlier.get((zone.id, group))
                    self._calls.append(
                        _Call(zone.id, group, has_color, sent_at=before.sent_at if before else -1e9)
                    )

    async def _all_states(self) -> dict[str, dict[str, Any]]:
        """Every light Home Assistant knows."""
        assert self._http is not None
        states = await self._http.get("/api/states", max_bytes=MAX_STATES)
        if not isinstance(states, list):
            raise LightError("bad_answer")
        found = {}
        for state in states:
            entity = state.get("entity_id") if isinstance(state, dict) else None
            if isinstance(entity, str) and ENTITY.fullmatch(entity):
                attributes = state.get("attributes")
                attributes = attributes if isinstance(attributes, dict) else {}
                found[entity] = {"state": state.get("state"), "attributes": attributes}
        return found

    async def _state_of(self, entity: str) -> dict[str, Any] | None:
        assert self._http is not None
        status, data = await self._http.ask("GET", f"/api/states/{entity}")
        if status == 404:
            return None
        self._http.good(status)
        if not isinstance(data, dict):
            raise LightError("bad_answer")
        attributes = data.get("attributes")
        return {"state": data.get("state"), "attributes": attributes if isinstance(attributes, dict) else {}}

    async def probe(self) -> Found:
        targets, only_on_off = [], 0
        for entity, state in (await self._all_states()).items():
            attributes = state["attributes"]
            modes = _modes(attributes)
            if not modes & DIM_MODES:
                only_on_off += 1
                continue
            group = isinstance(attributes.get("entity_id"), list)
            targets.append(Target(entity, clean_name(attributes.get("friendly_name"), entity), "group" if group else "light",
                                  bool(modes & COLOR_MODES)))  # fmt: skip
        targets.sort(key=lambda t: (t.name.casefold(), t.id))
        notes = ["home_assistant_slow"]
        if only_on_off:
            notes.append("home_assistant_on_off_left_out")
        if len(targets) > MAX_TARGETS:
            notes.append("too_many_targets")
        return Found(
            "Home Assistant", "Home Assistant", "", tuple(targets[:MAX_TARGETS]), CALLS_PER_S, tuple(notes)
        )

    # --- the state before -------------------------------------------------------------------------------------------------

    async def snapshot(self) -> Snapshot | None:
        keep = {}
        for entity, state in self._states.items():
            attributes = state["attributes"]
            keep[entity] = {"state": state["state"], **{k: attributes[k] for k in ("brightness", "color_mode", "effect", *_BACK.values())
                                                        if attributes.get(k) is not None}}  # fmt: skip
        scene = None
        with contextlib.suppress(LightError):  # it only makes going back better
            await self._service(
                "scene", "create", {"scene_id": self._scene, "snapshot_entities": list(self._states)}
            )
            scene = f"scene.{self._scene}"
        return {"states": keep, "scene": scene}

    async def restore(self, before: Snapshot | None) -> None:
        await self._settle()
        if not before or self._http is None:
            return
        states = {
            e: s
            for e, s in (before.get("states") or {}).items()
            if ENTITY.fullmatch(e) and isinstance(s, dict)
        }
        off = set(self._off_by_hand)
        for entity in self._used:
            now = await self._state_of(entity)
            if now is not None and now["state"] == "off":
                off.add(entity)
        scene = before.get("scene")
        known = False
        if isinstance(scene, str) and scene.startswith("scene.sonara_before_"):
            status, _ = await self._http.ask("GET", f"/api/states/{scene}")
            known = status == 200
        if known and not off:
            await self._service("scene", "turn_on", {"entity_id": scene, "transition": 1})
        else:
            await self._put_back({e: s for e, s in states.items() if e not in off})
        if known:
            with contextlib.suppress(LightError):
                await self._service("scene", "delete", {"entity_id": scene})

    async def _put_back(self, states: dict[str, dict[str, Any]]) -> None:
        """Light by light from what we read ourselves."""
        dark = [e for e, s in states.items() if s.get("state") != "on"]
        worst: LightError | None = None
        if dark:
            try:
                await self._service("light", "turn_off", {"entity_id": dark, "transition": 1})
            except LightError as exc:
                worst = exc
        for entity, state in states.items():
            if state.get("state") != "on":
                continue
            body: dict[str, Any] = {"entity_id": entity, "transition": 1}
            if state.get("brightness") is not None:
                body["brightness"] = integer(state["brightness"], 1, 255, 255)
            field = _BACK.get(str(state.get("color_mode")))
            if field and state.get(field) is not None:
                body[field] = state[field]
            if str(state.get("effect") or "off").lower() not in ("off", "none"):
                body["effect"] = state["effect"]
            try:
                await self._service("light", "turn_on", body)
            except LightError as exc:
                worst = exc  # the others still go back
        if worst is not None:
            raise worst

    async def _service(self, domain: str, service: str, body: dict[str, Any]) -> None:
        assert self._http is not None
        status, _ = await self._http.ask("POST", f"/api/services/{domain}/{service}", body, timeout=SERVICE_TIMEOUT_S,
                                         max_bytes=4 * 1024 * 1024)  # fmt: skip
        self._http.good(status)

    # --- colors -----------------------------------------------------------------------------------------------------------

    async def apply(self, frame: Frame) -> float:
        now = time.monotonic()
        failures = [c.failed for c in self._calls]
        if failures and all(f is not None for f in failures):
            raise next(f for f in failures if f is not None)
        if now - self._looked >= LOOK_EVERY_S:
            self._looked = now
            await self._look_after_one(now)
        interval = max(PER_GROUP_S, len(self._calls) / CALLS_PER_S)
        for _ in range(len(self._calls)):
            call = self._calls[self._turn % len(self._calls)]
            self._turn += 1
            shade = frame.zones.get(call.zone)
            if shade is None or call.running is not None or now - call.sent_at < interval * 0.95:
                continue
            entities = [e for e in call.entities if e not in self._off_by_hand]
            if not entities:
                continue
            one, level = shade.one()
            rgb = color.srgb_bytes(one)
            if (
                call.last is not None
                and _alike(call.last, (round(255 * level), rgb))
                and now - call.sent_at < REFRESH_S
            ):
                continue
            value = (max(1, round(255 * self.step(_name(call.zone, call.entities), level, frame))), rgb)
            body: dict[str, Any] = {"entity_id": entities, "brightness": value[0],
                                    "transition": round(max(interval, frame.transition_ms / 1000), 1)}  # fmt: skip
            if call.color:
                body["rgb_color"] = list(value[1])
            call.last, call.sent_at = value, now
            call.running = asyncio.create_task(self._send(call, body))
            break
        return self.interval_s

    async def _send(self, call: _Call, body: dict[str, Any]) -> None:
        try:
            await self._service("light", "turn_on", body)
            call.failed = None
            for entity in body["entity_id"]:
                self._used.setdefault(entity, time.monotonic())
        except LightError as exc:
            call.failed, call.last = exc, None
        finally:
            call.running = None

    async def _look_after_one(self, now: float) -> None:
        """Whether somebody switched a light off: it's left alone from then on (``light.turn_on`` would switch it on again)."""
        lit = [e for e, since in self._used.items() if now - since > 5 and e not in self._off_by_hand]
        if not lit:
            return
        entity = lit[self._look_turn % len(lit)]
        self._look_turn += 1
        state = await self._state_of(entity)
        if state is not None and state["state"] == "off":
            self._off_by_hand.add(entity)

    async def _settle(self) -> None:
        """Wait for calls on their way (or give them up), so none arrives after the lights went back."""
        tasks = [c.running for c in self._calls if c.running is not None]
        if tasks:
            await asyncio.wait(tasks, timeout=2.0)
            for task in tasks:
                task.cancel()

    async def close(self) -> None:
        for call in self._calls:
            if call.running is not None:
                call.running.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await call.running
                call.running = None
            call.failed = None
        if self._http is not None:
            await self._http.close()
        self._http = None


def _name(zone: str, entities: tuple[str, ...]) -> str:
    return f"{zone}/{entities[0]}"


def _alike(a: tuple[int, Iterable[int]], b: tuple[int, Iterable[int]]) -> bool:
    return abs(a[0] - b[0]) < 4 and all(abs(x - y) < 6 for x, y in zip(a[1], b[1], strict=True))
