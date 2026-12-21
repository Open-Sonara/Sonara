"""What is connected now, for the page that lists it: a person's players and what follows them, and telling a display something."""

from __future__ import annotations

import uuid
from collections import Counter
from datetime import UTC, datetime
from typing import Any

from sonara.core.errors import NotFound, ValidationFailed
from sonara.services.visualizer.live import messages as m
from sonara.services.visualizer.live.hub import Hub, ReceiverInfo

__all__ = ["companion", "find", "overview"]

UNKNOWN = "That display isn't connected any more."


def overview(hub: Hub, user_id: uuid.UUID) -> dict[str, Any]:
    """Players that are there, the active one first, and everything that follows one, the oldest first."""
    world, pages, following = hub.outside.world(user_id), hub.players(user_id), hub.displays(user_id)
    counts = Counter(i.session for i in following)
    players = []
    for device in world.devices.values():
        page = pages.get(device.id)
        if page is None and device.id not in world.online:
            continue
        state = (page or {}).get("state") or (world.state if device.id == world.playing else None) or {}
        players.append({
            "session": device.id, "name": device.name, "device_type": device.type, "online": device.id in world.online,
            "active": device.id == world.active, "live": page is not None, "playing": bool(state.get("playing")),
            "track_id": state.get("track_id"), "basis": state.get("basis", "none"), "mode": state.get("mode", "off"),
            "preset_ref": ((page or {}).get("preset") or {}).get("ref"), "followers": counts[device.id],
        })  # fmt: skip
    players.sort(key=lambda p: (not p["active"], not p["live"], str(p["name"]).lower(), str(p["session"])))
    return {"players": players, "companions": [companion(i) for i in following],
            "limits": dict.fromkeys(m.FOLLOWERS, m.MAX_PER_ROLE), "server_time": datetime.now(UTC)}  # fmt: skip


def companion(info: ReceiverInfo) -> dict[str, Any]:
    return {
        "id": info.id, "role": info.role, "name": info.name, "session": info.session, "automatic": info.chosen is None,
        "same_browser": info.browser, "since": datetime.fromtimestamp(info.since / 1000, UTC), "preset_ref": info.preset_ref,
        "basis": info.basis, "streams": list(info.streams), "hz": info.hz,
        "overlay_id": m.ident(info.credential) if info.role == m.OVERLAY else None,
        "api_key_id": m.ident(info.credential) if info.role == m.READER else None,
    }  # fmt: skip


def find(hub: Hub, user_id: uuid.UUID, ident: uuid.UUID, *, role: str | None = None) -> ReceiverInfo:
    for info in hub.displays(user_id):
        if info.id == ident and role in (None, info.role):
            return info
    raise NotFound(UNKNOWN)


def tell(hub: Hub, user_id: uuid.UUID, display: ReceiverInfo, changes: dict[str, Any]) -> None:
    """Change a display from afar: ``name``, ``session`` (None: whatever plays), ``preset_ref`` (None: the player's),
    ``brightness``, ``reload``; those that are there. It keeps them until somebody changes them there."""
    known: dict[str, Any] = {}
    if "session" in changes:
        chosen = changes["session"]
        if chosen is not None and chosen not in hub.outside.world(user_id).devices:
            raise ValidationFailed({"session": ["isn't one of your devices"]})
        if display.browser:
            raise ValidationFailed({"session": ["a display in the player's own browser follows that player"]})
        known["session"] = chosen
        hub.command(user_id, display.id, {"action": "follow", "session": str(chosen) if chosen else None})
    if changes.get("name") is not None:
        name = m.label(changes["name"])
        if name is None:
            raise ValidationFailed({"name": ["needs a letter or a digit"]})
        known["name"] = name
        hub.command(user_id, display.id, {"action": "name", "name": name})
    if known:
        hub.steer(user_id, display.id, known)
    if "preset_ref" in changes:
        hub.command(user_id, display.id, {"action": "preset", "ref": changes["preset_ref"]})
    if changes.get("brightness") is not None:
        hub.command(user_id, display.id, {"action": "brightness", "value": changes["brightness"]})
    if changes.get("reload"):
        hub.command(user_id, display.id, {"action": "reload"})
