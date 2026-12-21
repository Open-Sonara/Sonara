"""What becomes of the picture on people's devices, as codes: a page says it over the socket or, without one, to
``POST /visualizer/sessions/report``. From it come the numbers of the server (metric ``visualizer``) and the events
``visualizer.started``, ``stopped``, ``preset.changed``, ``error``, ``companion.connected`` and ``companion.disconnected``: in
real time to the person's own pages, and for their workflows, webhooks and modules.

They say which device and which preset, never what plays, so they are sent during a private session too. A change that a
workflow, a rule or a rotation made isn't told to workflows, or they would start themselves.

What is open where stays in Redis for a while, so a page that goes away without a word is noticed (:func:`left`) and a
screen that reconnects isn't told twice.
"""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

import redis
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.db.session import session_scope
from sonara.services import connect, metrics
from sonara.services.visualizer import events
from sonara.services.visualizer.live import messages as m
from sonara.services.visualizer.live.hub import Hub

logger = logging.getLogger(__name__)

OPEN_TTL_S = 6 * 3600
LEFT_S = 20.0  # a page that comes back within this time never left
SHOWN_S = 90  # refreshed with every beat of the hub
BACK_S = 15  # a screen that comes back within this time wasn't away
TWICE_MS = 3000

__all__ = ["arrived", "count", "departed", "is_open", "left", "still", "take"]


def _open_key(user_id: uuid.UUID) -> str:
    return f"viz:open:{user_id}"


def _shown_key(user_id: uuid.UUID, role: str, ident: str) -> str:
    return f"viz:shown:{user_id}:{role}:{ident}"


# --- the picture ----------------------------------------------------------------------------------------------------------


def take(user_id: uuid.UUID, device_id: uuid.UUID, client: str, report: dict[str, Any]) -> bool:
    """A report of a player (``messages.report``). False when the device isn't this person's. Blocking."""
    from sonara.services.visualizer.live.access import device_of

    kind = report["event"]
    with session_scope() as db:
        device = device_of(db, user_id, device_id)
        if device is None:
            return False
        count(client, report)
        where = {"device_id": device.id, "device_type": device.device_type}
        if kind == "started":
            _started(db, user_id, where, report)
        elif kind == "ended":
            _ended(db, user_id, where, report["seconds"])
        elif kind == "preset":
            _preset(db, user_id, where, report)
        elif kind in ("error", "slow"):
            payload = {**where, "preset_ref": report["preset_ref"], "backend": report["backend"],
                       "code": "too_slow" if kind == "slow" else report["code"] or "unknown"}  # fmt: skip
            _both(db, user_id, "visualizer.error", payload)
    return True


def count(client: str, report: dict[str, Any]) -> None:
    """Add it to the server's numbers (never raises). All there is for another screen: events are about players."""
    kind = report["event"]
    counted = {"slow": "stopped", "ended": None, "preset": None}.get(kind, kind)
    if counted is not None:
        metrics.count("visualizer", counted, report["backend"] or metrics.UNKNOWN, client)


def _both(db: Session, user_id: uuid.UUID, event_type: str, payload: dict[str, Any]) -> None:
    events.publish(db, user_id, event_type, payload)
    events.emit(db, user_id, event_type, payload)


def _read(user_id: uuid.UUID, device_id: uuid.UUID) -> dict[str, Any] | None:
    try:
        text = get_redis().hget(_open_key(user_id), str(device_id))
        value = json.loads(str(text)) if text else None
    except (redis.RedisError, ValueError):
        return None
    return value if isinstance(value, dict) else None


def _write(user_id: uuid.UUID, device_id: uuid.UUID, value: dict[str, Any]) -> None:
    pipe = get_redis().pipeline()
    pipe.hset(_open_key(user_id), str(device_id), json.dumps(value))
    pipe.expire(_open_key(user_id), OPEN_TTL_S)
    pipe.execute()


def is_open(user_id: uuid.UUID, device_id: uuid.UUID) -> bool:
    return _read(user_id, device_id) is not None


def _started(db: Session, user_id: uuid.UUID, where: dict[str, Any], report: dict[str, Any]) -> None:
    before = _read(user_id, where["device_id"])
    if before is not None:
        if m.now_ms() - before["at"] < TWICE_MS:
            return
        _ended(db, user_id, where, None)  # the page was loaded again without saying that it closed
    now = {"at": m.now_ms(), "preset_ref": report["preset_ref"], "mode": report["mode"]}
    _write(user_id, where["device_id"], now)
    _both(db, user_id, "visualizer.started", {**where, "preset_ref": now["preset_ref"], "mode": now["mode"]})


def _ended(db: Session, user_id: uuid.UUID, where: dict[str, Any], seconds: int | None) -> None:
    before = _read(user_id, where["device_id"])
    if before is None or not get_redis().hdel(_open_key(user_id), str(where["device_id"])):
        return  # said already
    lasted = max(0, (m.now_ms() - before["at"]) // 1000) if seconds is None else seconds
    _both(db, user_id, "visualizer.stopped",
          {**where, "preset_ref": before.get("preset_ref"), "mode": before.get("mode"), "seconds": lasted})  # fmt: skip


def _preset(db: Session, user_id: uuid.UUID, where: dict[str, Any], report: dict[str, Any]) -> None:
    before = _read(user_id, where["device_id"])
    earlier = report["previous_preset_ref"] or (before or {}).get("preset_ref")
    if before is not None:
        _write(user_id, where["device_id"], {**before, "preset_ref": report["preset_ref"]})
    payload = {**where, "preset_ref": report["preset_ref"], "previous_preset_ref": earlier}
    events.publish(db, user_id, "visualizer.preset.changed", {**payload, "cause": report["cause"]})
    if report["cause"] == "person":
        events.emit(db, user_id, "visualizer.preset.changed", payload)


def left(hub: Hub, user_id: uuid.UUID, device_id: uuid.UUID) -> None:
    """A player's page lost its connection: when it isn't back soon, its picture is gone too."""
    if not is_open(user_id, device_id):
        return

    def gone() -> None:
        if connect.online_ids(user_id, [device_id]) or device_id in hub.players(user_id):
            return
        from sonara.services.visualizer.live.access import device_of

        with session_scope() as db:
            device = device_of(db, user_id, device_id)
            _ended(
                db,
                user_id,
                {"device_id": device_id, "device_type": device.device_type if device else None},
                None,
            )

    hub.after(LEFT_S, gone)


# --- displays and overlays ------------------------------------------------------------------------------------------------


def arrived(user_id: uuid.UUID, role: str, ident: str, device_id: uuid.UUID | None) -> None:
    """A display or an overlay shows what this person plays."""
    if role not in (m.DISPLAY, m.OVERLAY):
        return
    if get_redis().set(_shown_key(user_id, role, ident), "1", ex=SHOWN_S, get=True) is None:
        _companion(user_id, "visualizer.companion.connected", role, ident, device_id)


def departed(hub: Hub, user_id: uuid.UUID, role: str, ident: str, device_id: uuid.UUID | None) -> None:
    """It lost its connection."""
    if role not in (m.DISPLAY, m.OVERLAY):
        return
    key = _shown_key(user_id, role, ident)
    get_redis().expire(key, BACK_S)

    def gone() -> None:
        if not get_redis().exists(key):
            _companion(user_id, "visualizer.companion.disconnected", role, ident, device_id)

    hub.after(BACK_S + 1, gone)


def still(user_id: uuid.UUID, shown: list[tuple[str, str]]) -> None:
    """These are still connected."""
    for role, ident in shown:
        if role in (m.DISPLAY, m.OVERLAY):
            get_redis().set(_shown_key(user_id, role, ident), "1", ex=SHOWN_S)


def _companion(
    user_id: uuid.UUID, event_type: str, role: str, ident: str, device_id: uuid.UUID | None
) -> None:
    with session_scope() as db:
        _both(db, user_id, event_type, {"session_id": ident, "device_id": device_id, "role": role})
