"""What Sonara Flow needs from parts of the Visualizer that live elsewhere: what is open now, displays, lights.

A part connects itself, in its own module::

    @flow_links.provides("lights")
    def _for_flow(db: Session, user: User, *, on: bool, light_id: uuid.UUID | None, device_id: uuid.UUID | None) -> dict:
        ...

``flow_live`` does it for all three. Until a part is connected, the actions and condition fields that need it say that they aren't available, and a workflow that has
one anyway fails at that step with ``not_available``: nothing here pretends to work.

The parts and how they are called:

* ``sessions(user_id, device_id=None) -> list[dict]``: the players of a person whose Visualizer is open, the one used last
  first: ``{"device_id", "preset_ref", "mode", "backend"}`` (``None`` where it isn't known).
* ``displays(db, user, command, *, device_id=None) -> int``: hand a command (``commands.clean``: ``preset``, ``look`` with
  ``brightness``, or ``stop``; ``preset`` None: what the player shows) to the displays that follow the person's players, or only the player ``device_id``; how many were told.
* ``lights(db, user, *, on, light_id=None, device_id=None) -> dict``: start or end the lights with what the person plays (on
  that player), all they may use or one; ids, codes and counts for the step's output. Raises Sonara's own errors
  (``sonara.core.errors``) for what they may not do.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from typing import Any

from sonara.services.visualizer import registry

__all__ = ["PARTS", "connected", "current", "part", "provides"]

PARTS = ("sessions", "displays", "lights")
_parts: dict[str, Callable[..., Any]] = {}


def provides(name: str) -> Callable[[Callable[..., Any]], Callable[..., Any]]:
    if name not in PARTS:
        raise ValueError(f"unknown part {name!r}")

    def register(fn: Callable[..., Any]) -> Callable[..., Any]:
        if name in _parts:
            raise RuntimeError(f"{name} is provided twice")
        _parts[name] = fn
        return fn

    return register


def connected(name: str) -> bool:
    registry.load()
    return name in _parts


def part(name: str) -> Callable[..., Any] | None:
    registry.load()
    return _parts.get(name)


def current(user_id: uuid.UUID, device_id: uuid.UUID | None = None) -> dict[str, Any] | None:
    """What the person's Visualizer shows now (on that device, or the one used last). None: nothing is open, or nobody
    can say."""
    sessions = part("sessions")
    found = sessions(user_id, device_id) if sessions is not None else []
    return found[0] if found else None
