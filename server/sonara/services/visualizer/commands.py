"""What the server tells one of a person's players to do with its Visualizer (Sonara Flow's actions use it).

A command goes to the device over Sonara Connect (``connect.hub``, the channel of that person, to that device alone)::

    {"type": "visualizer", "id": "<32 hex>", "by": "flow", "action": "start", "mode": "ambient", "preset": "builtin:aurora"}

:func:`clean` is the only way one is made: an action of :data:`ACTIONS` with the fields it takes, checked again by the
page that receives it. The player answers on the same socket (:func:`answered`) with a code of :data:`RESULTS`::

    {"type": "visualizer", "id": "<the same>", "result": "done"}

so whoever sent it can say what happened instead of hoping. An answer counts only for a command this person's device was
sent a moment ago. Players that don't know the message stay silent, which is :data:`NO_ANSWER`, never a success.

**What a command causes isn't somebody's own doing.** :func:`send` keeps the origin of the running workflow for a moment,
and ``events.emit`` gives it back to the event the command leads to (:func:`cause`). Flow's own rules do the rest: by
default an event a workflow caused starts no workflow, and one that allows it is never started by itself.

The commands and what they carry are in Redis for seconds; nothing is stored. No names and no titles.
"""

from __future__ import annotations

import json
import logging
import re
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Annotated, Any, Literal

import redis
from pydantic import BaseModel, ConfigDict, Field, TypeAdapter, ValidationError, model_validator

from sonara.core.redis import get_redis
from sonara.services.visualizer import refs
from sonara.services.visualizer.preferences import Hex

if TYPE_CHECKING:
    from sonara.services.flow.context import Origin

logger = logging.getLogger(__name__)

MODES = ("view", "immersive", "ambient")  # the full-screen player, the whole window, the slow display
Mode = Literal["view", "immersive", "ambient"]
PROFILES = ("battery", "minimal", "low", "balanced", "high", "ultra")
PALETTES = ("preset", "artwork", "theme", "custom", "genre", "time", "procedural")

# What a player can answer. done: it does it · needs_click: it does it as far as the browser lets it, and shows "Tap for
# full screen" for the rest · off: the Visualizer is switched off on that device · not_open: there is no picture to change ·
# unavailable: that page has no Visualizer · not_found: it can't get the preset or collection · failed: it tried
RESULTS = ("done", "needs_click", "off", "not_open", "unavailable", "not_found", "failed")
SUCCESS = frozenset({"done", "needs_click"})
NO_ANSWER = "no_answer"

PENDING_S = 20  # how long an answer is waited for at most, and how late one may still come
CAUSE_S = 30  # how long what happens on the device may be this command's doing
ANSWER_WAIT_S = 3.0  # how long a workflow's step waits (a page answers in milliseconds; a phone that wakes up in a second)
_POLL_S = 0.05
_ID = re.compile(r"^[0-9a-f]{32}$")

__all__ = ["ACTIONS", "ANSWER_WAIT_S", "MODES", "NO_ANSWER", "PALETTES", "PROFILES", "RESULTS", "SUCCESS", "Mode", "answered",
           "cause", "clean", "send"]  # fmt: skip


# --- the message ------------------------------------------------------------------------------------------------------


class _Command(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Start(_Command):
    """Open it (or change how it is open). Without a preset the player chooses as it always does."""

    action: Literal["start"]
    mode: Mode = "view"
    preset: refs.PresetRef | None = None


class Stop(_Command):
    action: Literal["stop"]


class Preset(_Command):
    action: Literal["preset"]
    preset: refs.PresetRef


class Collection(_Command):
    """Presets take turns from this collection until something else is chosen."""

    action: Literal["collection"]
    collection: uuid.UUID


class Step(_Command):
    action: Literal["next", "previous"]


class Palette(_Command):
    action: Literal["palette"]
    source: Literal["preset", "artwork", "theme", "custom", "genre", "time", "procedural"]
    colors: list[Hex] = Field(default_factory=list, max_length=6)
    behavior: Literal["fixed", "rotate", "beat"] = "fixed"

    @model_validator(mode="after")
    def _colors(self) -> Palette:
        if (self.source == "custom") != bool(self.colors):
            raise ValueError("colors go with the source custom, and custom needs at least one")
        return self


class Look(_Command):
    """How strong and how bright, for as long as it is open. The device's own limits still hold."""

    action: Literal["look"]
    intensity: float | None = Field(default=None, ge=0, le=1)
    brightness: float | None = Field(default=None, ge=0.1, le=1)
    speed: float | None = Field(default=None, ge=0.1, le=2)

    @model_validator(mode="after")
    def _something(self) -> Look:
        if self.intensity is None and self.brightness is None and self.speed is None:
            raise ValueError("say at least one of intensity, brightness and speed")
        return self


class Quality(_Command):
    """How much work the picture may be, for as long as it is open; the device's own setting stays."""

    action: Literal["quality"]
    profile: Literal["battery", "minimal", "low", "balanced", "high", "ultra"]


Command = Start | Stop | Preset | Collection | Step | Palette | Look | Quality
_COMMAND: TypeAdapter[Command] = TypeAdapter(Annotated[Command, Field(discriminator="action")])
ACTIONS = ("start", "stop", "preset", "collection", "next", "previous", "palette", "look", "quality")
# which events a command can lead to on the device
_LEADS_TO: dict[str, tuple[str, ...]] = {
    "start": ("visualizer.started", "visualizer.preset.changed", "visualizer.error"),
    "stop": ("visualizer.stopped",),
    "preset": ("visualizer.preset.changed", "visualizer.error"),
    "collection": ("visualizer.preset.changed", "visualizer.error"),
    "next": ("visualizer.preset.changed", "visualizer.error"),
    "previous": ("visualizer.preset.changed", "visualizer.error"),
}


def clean(action: str, **values: Any) -> dict[str, Any]:
    """The body of a command (what isn't given is left out). ValueError with a sentence when it isn't one."""
    try:
        command = _COMMAND.validate_python(
            {"action": action, **{k: v for k, v in values.items() if v is not None}}
        )
    except ValidationError as exc:
        first = exc.errors(include_input=False, include_url=False)[0]
        where = ".".join(str(p) for p in first["loc"][1:])
        text = str(first["msg"]).removeprefix("Value error, ")
        raise ValueError(f"{where}: {text}" if where else text) from exc
    body = command.model_dump(mode="json", exclude_none=True)
    if action == "palette" and not body["colors"]:
        del body["colors"]
    return body


# --- sending and answers ----------------------------------------------------------------------------------------------


def _pending(command_id: str) -> str:
    return f"visualizer:command:{command_id}"


def _cause(user_id: uuid.UUID, device_id: uuid.UUID, event_type: str) -> str:
    return f"visualizer:cause:{user_id}:{device_id}:{event_type}"


def send(
    user_id: uuid.UUID,
    device_id: uuid.UUID,
    body: dict[str, Any],
    *,
    origin: Origin | None = None,
    wait_s: float | None = None,
) -> str:
    """Send a command (:func:`clean`) to one of the person's devices and wait a moment for its answer: a code of
    :data:`RESULTS`, or :data:`NO_ANSWER`. The caller has looked whether the device is theirs and connected."""
    from sonara.services import connect

    command_id = uuid.uuid4().hex
    client = get_redis()
    try:
        client.set(_pending(command_id), json.dumps({"to": f"{user_id}:{device_id}"}), ex=PENDING_S)
        for event_type in _LEADS_TO.get(body["action"], ()):
            if origin is not None:
                client.set(
                    _cause(user_id, device_id, event_type), json.dumps(_origin_out(origin)), ex=CAUSE_S
                )
    except redis.RedisError:
        return NO_ANSWER  # without Redis no other process hears of it either
    connect.hub.publish(user_id, {"type": "visualizer", "id": command_id, "by": "flow", **body}, to=device_id)
    until = time.monotonic() + (ANSWER_WAIT_S if wait_s is None else wait_s)
    while True:
        result = _result(client, command_id)
        if result is not None:
            return result
        if time.monotonic() >= until:
            return NO_ANSWER
        time.sleep(_POLL_S)


def _result(client: Any, command_id: str) -> str | None:
    try:
        raw = client.get(_pending(command_id))
        result = json.loads(raw).get("result") if raw else None
    except (redis.RedisError, ValueError):
        return None
    return result if result in RESULTS else None


def answered(user_id: uuid.UUID, device_id: uuid.UUID, message: dict[str, Any]) -> bool:
    """A device's answer (``api/connect_ws.py``). Whether it was one: the command is known, was meant for this very device,
    has no answer yet, and the code is one of :data:`RESULTS`."""
    command_id, result = message.get("id"), message.get("result")
    if not isinstance(command_id, str) or not _ID.fullmatch(command_id) or result not in RESULTS:
        return False
    client, key = get_redis(), _pending(command_id)
    try:
        raw = client.get(key)
        stored = json.loads(raw) if raw else {}
        if stored.get("to") != f"{user_id}:{device_id}" or "result" in stored:
            return False
        client.set(key, json.dumps({**stored, "result": result}), ex=PENDING_S)
    except (redis.RedisError, ValueError):
        return False
    return True


# --- whose doing it was -----------------------------------------------------------------------------------------------


def _origin_out(origin: Origin) -> dict[str, Any]:
    return {
        "execution_id": str(origin.execution_id), "workflow_id": str(origin.workflow_id),
        "correlation_id": str(origin.correlation_id), "depth": origin.depth,
        "ancestry": [str(w) for w in origin.ancestry], "test": origin.test,
    }  # fmt: skip


def _origin_in(raw: str) -> Origin:
    from sonara.services.flow.context import Origin

    data = json.loads(raw)
    return Origin(uuid.UUID(data["execution_id"]), uuid.UUID(data["workflow_id"]), uuid.UUID(data["correlation_id"]),
                  int(data["depth"]), tuple(uuid.UUID(w) for w in data["ancestry"]), bool(data["test"]))  # fmt: skip


@contextmanager
def cause(user_id: uuid.UUID, event_type: str, payload: dict[str, Any]) -> Iterator[None]:
    """While an event is emitted: as the doing of the workflow whose command led to it, if there was one just now. A command
    explains one event of a kind; the next one is somebody's own (errors: all of them for a moment, a preset can fail more
    than once)."""
    from sonara.services.flow.context import current_origin

    device_id = payload.get("device_id")
    if current_origin.get() is not None or device_id is None:
        yield
        return
    origin = None
    try:
        key = _cause(user_id, uuid.UUID(str(device_id)), event_type)
        client = get_redis()
        raw = client.get(key) if event_type == "visualizer.error" else client.getdel(key)
        origin = _origin_in(str(raw)) if raw else None
    except (redis.RedisError, ValueError, KeyError, TypeError):
        logger.debug("could not look up what caused a Visualizer event", exc_info=True)
    if origin is None:
        yield
        return
    token = current_origin.set(origin)
    try:
        yield
    finally:
        current_origin.reset(token)
