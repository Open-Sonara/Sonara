"""What the hub has to know of the rest of Sonara, and tells it: a person's devices and what Sonara Connect knows of them, the
realtime events that make their pages look again, and the events about displays (``reports``)."""

from __future__ import annotations

import threading
import time
import uuid
from datetime import datetime
from typing import TYPE_CHECKING, Any

from sqlalchemy import select

from sonara.db.session import get_sessionmaker
from sonara.models import Device
from sonara.services import connect
from sonara.services import events as realtime
from sonara.services.visualizer import config, events
from sonara.services.visualizer.live import messages as m
from sonara.services.visualizer.live import reports
from sonara.services.visualizer.live.hub import DeviceInfo, World

if TYPE_CHECKING:
    from sonara.services.visualizer.live.hub import Hub

CALM_S = 1.0  # a person's pages are told about their screens at most this often

__all__ = ["Sonara", "tell"]


def tell(user_id: uuid.UUID, event_type: str, payload: dict[str, Any]) -> None:
    """A realtime event about something that isn't in the database (``visualizer.events.publish`` waits for a commit)."""
    realtime.publish(user_id, event_type, events.clean(payload))


def _state(raw: dict[str, Any]) -> dict[str, Any] | None:
    try:
        at = datetime.fromisoformat(str(raw.get("updated_at")))
    except ValueError:
        return None
    return m.from_connect(raw, int(at.timestamp() * 1000), (raw.get("duration_ms") or 0) / 1000)


class Sonara:
    """The hub's ``Outside`` in a running server."""

    def __init__(self) -> None:
        self.hub: Hub | None = None
        self._lock = threading.Lock()
        self._told: dict[uuid.UUID, float] = {}

    def world(self, user_id: uuid.UUID) -> World:
        with get_sessionmaker()() as db:
            rows = db.execute(
                select(Device.id, Device.name, Device.device_type).where(Device.user_id == user_id)
            ).all()
        devices = {row.id: DeviceInfo(row.id, row.name, row.device_type) for row in rows}
        raw = connect.get_state(user_id) or {}
        playing = m.ident(raw.get("device_id"))
        return World(devices, frozenset(connect.online_ids(user_id, list(devices))), connect.active_device(user_id),
                     playing if playing in devices else None, _state(raw) if raw else None)  # fmt: skip

    def ask(self, user_id: uuid.UUID, device_id: uuid.UUID, receivers: int) -> None:
        tell(user_id, "visualizer.session.updated",
             {"what": "wanted", "device_id": device_id, "receivers": receivers})  # fmt: skip

    def changed(self, user_id: uuid.UUID) -> None:
        """At once, or when somebody was told a moment ago, once that moment is over."""
        now = time.monotonic()
        with self._lock:
            due = self._told.get(user_id, 0.0) + CALM_S
            if due > now + CALM_S:
                return  # somebody will be told anyway
            self._told[user_id] = max(now, due)
            if len(self._told) > 1000:
                self._told = {u: t for u, t in self._told.items() if t > now - CALM_S}
        if due <= now or self.hub is None:
            self._tell(user_id)
        else:
            self.hub.after(due - now, lambda: self._tell(user_id))

    @staticmethod
    def _tell(user_id: uuid.UUID) -> None:
        tell(user_id, "visualizer.session.updated", {"what": "sessions"})

    def arrived(self, user_id: uuid.UUID, role: str, ident: str, device_id: uuid.UUID | None) -> None:
        reports.arrived(user_id, role, ident, device_id)

    def departed(self, user_id: uuid.UUID, role: str, ident: str, device_id: uuid.UUID | None) -> None:
        if self.hub is not None:
            reports.departed(self.hub, user_id, role, ident, device_id)

    def still(self, user_id: uuid.UUID, shown: list[tuple[str, str]]) -> None:
        reports.still(user_id, shown)

    def switched(self) -> None:
        config.invalidate()
