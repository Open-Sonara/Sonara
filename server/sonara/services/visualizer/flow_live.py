"""Gives Sonara Flow (``flow_links``) what other parts of the Visualizer know: which players show it now and the displays that
follow them (``live``), and the lights (``lights.service``).

Each of these connects when its part is in this version of Sonara; without it the actions that need it say that they aren't
available. Works in the worker: what is live is in Redis, and lights are asked for from the process that runs them."""

from __future__ import annotations

import uuid
from importlib import import_module
from importlib.util import find_spec
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.visualizer import flow_links

LIVE, LIGHTS = "sonara.services.visualizer.live", "sonara.services.visualizer.lights"
LEAST_LIGHT = 0.05  # what a display takes; darker is off


def _there(name: str) -> bool:
    """A module of this version (a folder that holds only what Python left behind of an older one isn't)."""
    spec = find_spec(name)
    return spec is not None and spec.origin is not None


def _live() -> Any:
    return import_module(LIVE)


def sessions(user_id: uuid.UUID, device_id: uuid.UUID | None = None) -> list[dict[str, Any]]:
    """Players whose Visualizer is open, the one that plays first."""
    live = _live()
    active, found = live.hub.outside.world(user_id).active, []
    for ident, said in live.hub.players(user_id).items():
        state = said.get("state") or {}
        if device_id not in (None, ident) or state.get("mode") not in live.messages.OPEN_MODES:
            continue
        shown = {"device_id": str(ident), "preset_ref": (said.get("preset") or {}).get("ref"), "mode": state["mode"],
                 "backend": None}  # fmt: skip
        found.append((ident != active, not state.get("playing"), -int(state.get("at") or 0), shown))
    return [shown for *_, shown in sorted(found, key=lambda f: f[:3])]


def displays(db: Session, user: User, command: dict[str, Any], *, device_id: uuid.UUID | None = None) -> int:
    """How many displays were told: ``preset`` (None: the player's own again), ``look`` (its brightness) or ``stop``."""
    live = _live()
    message: dict[str, Any] | None = None
    if command["action"] == "preset":
        message = {"action": "preset", "ref": command.get("preset")}
    elif command["action"] == "look":
        message = {"action": "brightness", "value": max(LEAST_LIGHT, float(command["brightness"]))}
    elif command["action"] != "stop":
        raise ValueError(f"displays don't know {command['action']!r}")
    told = 0
    for display in live.hub.displays(user.id):
        if display.role != live.messages.DISPLAY or device_id not in (None, display.session):
            continue
        told += (
            live.hub.command(user.id, display.id, message)
            if message is not None
            else live.hub.cut(user.id, display.id)
        )
    return told


def lights(
    db: Session,
    user: User,
    *,
    on: bool,
    light_id: uuid.UUID | None = None,
    device_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    service = import_module(f"{LIGHTS}.service")
    done: dict[str, Any] = service.for_flow(db, user, on=on, light_id=light_id, device_id=device_id)
    return done


if _there(LIVE):
    flow_links.provides("sessions")(sessions)
    flow_links.provides("displays")(displays)
if _there(LIGHTS) and _there(f"{LIGHTS}.service"):
    flow_links.provides("lights")(lights)
