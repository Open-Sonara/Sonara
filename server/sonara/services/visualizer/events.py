"""The Visualizer's events: realtime ones to a person's open pages (channel ``visualizer``) and hook events for modules,
webhooks and Sonara Flow. Nothing else publishes them.

Payloads carry ids, preset references, codes and counts only (:func:`clean`): never a name, a title, a shader or an
address. What moves with the music isn't an event: frames go over ``/ws/visualizer`` (``services/events.py`` keeps the last
200 events of each person and wakes every API process).
"""

from __future__ import annotations

import re
import uuid
from typing import Any

from sqlalchemy.orm import Session

from sonara.services import events as realtime
from sonara.services import hooks
from sonara.services.visualizer import commands, registry

MAX_LIST = 50
_CODE = re.compile(r"^[A-Za-z0-9_:.-]{1,64}$")

__all__ = ["clean", "emit", "publish"]


def _value(key: str, value: Any, depth: int = 0) -> Any:
    if value is None or isinstance(value, bool | int | float):
        return value
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, str) and _CODE.fullmatch(value):
        return value
    if isinstance(value, list | tuple | set | frozenset) and not depth:
        return [_value(key, v, depth + 1) for v in list(value)[:MAX_LIST]]
    raise ValueError(f"Visualizer event payloads carry ids, references, codes and counts only ({key!r})")


def clean(payload: dict[str, Any]) -> dict[str, Any]:
    """The payload as it may leave the server. ValueError for names, titles, text and nested objects."""
    return {str(k): _value(str(k), v) for k, v in payload.items()}


def publish(db: Session, user_id: uuid.UUID, event_type: str, payload: dict[str, Any] | None = None) -> None:
    """A realtime event to one person, after the commit."""
    if event_type not in registry.REALTIME_TYPES:
        raise ValueError(f"unknown Visualizer realtime event {event_type}")
    realtime.after_commit(db, [user_id], event_type, clean(payload or {}))


def emit(db: Session, user_id: uuid.UUID, event_type: str, payload: dict[str, Any]) -> int:
    """A hook event about one person: their workflows and webhooks, and modules when they share their activity. Only the
    keys the event is described with. What a workflow's command caused on the device counts as that workflow's doing
    (``commands.cause``), so workflows don't start each other or themselves over it unless they allow it. Returns how many
    deliveries were queued."""
    event = registry.EVENTS.get(event_type)
    if event is None:
        raise ValueError(f"unknown Visualizer event {event_type}")
    unknown = set(payload) - set(event.payload)
    if unknown:
        raise ValueError(f"{event_type} has no {sorted(unknown)[0]!r}")
    with commands.cause(user_id, event_type, payload):
        return hooks.emit(db, event_type, clean(payload), user_id=user_id)
