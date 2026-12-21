"""Lights for the people who use them: what is open to them, how it follows their music, on and off. Also what Sonara Flow calls
(:func:`for_flow`), and what the rest of the Visualizer is told about lights. For administrators: ``devices``."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, ValidationFailed
from sonara.models import User, VisualizerLight
from sonara.services import devices as player_devices
from sonara.services.vault import recovery_mode
from sonara.services.visualizer import capabilities, config, preferences, tick
from sonara.services.visualizer.lights import runtime, store
from sonara.services.visualizer.lights.errors import CODES
from sonara.services.visualizer.lights.options import LightChoices
from sonara.services.visualizer.lights.store import Request, open_to
from sonara.worker import dispatch

__all__ = ["change_choices", "for_flow", "open_to", "overview", "session", "switch_off", "switch_on"]


# --- looking --------------------------------------------------------------------------------------------------------------


def overview(db: Session, user: User) -> dict[str, Any]:
    """Everything the page about somebody's lights needs."""
    own = preferences.get(db, user)
    reason = None
    if not config.settings(db).lights_enabled:
        reason = "lights_off"
    elif recovery_mode.is_active(db):
        reason = "recovery"
    rows = open_to(db, user) if reason is None else []
    now = session(user)
    mine = (
        {light["id"] for light in now["session"]["lights"] if light["status"] != "in_use"}
        if now["session"]
        else set()
    )
    used = runtime.held([row.id for row in rows])
    return {
        "enabled": reason is None, "reason": reason,
        "lights": [_view(row, in_use=row.id in used and str(row.id) not in mine) for row in rows],
        "settings": own.lights.model_dump(mode="json"),
        "gentle": own.lights.gentle if own.lights.gentle is not None else own.safety.flashing == "reduced", **now,
    }  # fmt: skip


def _view(row: VisualizerLight, *, in_use: bool) -> dict[str, Any]:
    """A light as the people see it who may use it: no address, nothing about its key."""
    settings = store.config_of(row)
    strip = row.kind == "openrgb" or (row.kind == "wled" and settings.mode == "live")
    return {
        "id": row.id, "name": row.name, "kind": row.kind,
        "zones": [{"id": z.id, "name": z.name, "side": z.side, "band": z.band} for z in settings.zones],
        "max_brightness": settings.max_brightness, "follows_beats": strip and settings.pulse, "status": row.status,
        "message": CODES[row.last_error][1] if row.last_error in CODES else None, "in_use": in_use,
    }  # fmt: skip


def session(user: User) -> dict[str, Any]:
    """``session``: the lights that are on now, or null; ``ended``: why the last ones went off, within the last hour."""
    now = runtime.current(user.id)
    if now is not None:
        now.pop("process", None)
    return {"session": now, "ended": runtime.ended(user.id) if now is None else None}


# --- choosing -------------------------------------------------------------------------------------------------------------


def change_choices(db: Session, user: User, changes: dict[str, Any]) -> LightChoices:
    """Change some of how the lights follow this person's music; null puts one back to its default. Lights that are on follow at
    once."""
    before = preferences.get(db, user).lights
    if wanted := changes.get("use"):
        known = {str(row.id) for row in open_to(db, user)} | {str(i) for i in before.use}
        if isinstance(wanted, list) and (missing := [i for i in wanted if str(i).lower() not in known]):
            raise ValidationFailed({"use": [f"{str(missing[0])[:60]} isn't a light you may use."]})
    # (the section as a whole: a null in it means its default, and lists are replaced)
    own = preferences.merged(LightChoices, before, changes)
    after = preferences.update(
        db, user, {"lights": None if own == LightChoices() else own.model_dump(mode="json")}
    ).lights
    user_id = user.id
    dispatch.after_commit(db, lambda: runtime.recheck(user_id))
    return after


# --- on and off -----------------------------------------------------------------------------------------------------------


def switch_on(
    db: Session, user: User, *, device_id: uuid.UUID | None = None, lights: list[uuid.UUID] | None = None
) -> dict[str, Any]:
    """Lights on (in this API process), or on with other devices or another player. Waits until the devices answered, three seconds
    at most: those that didn't yet are ``starting``."""
    request = Request(user.id, device_id, tuple(lights) if lights is not None else None)
    _checked(db, user, request)
    db.commit()  # no connection is kept while lamps take their time
    found = runtime.start(request, here=True)
    return {"session": found, "ended": None}


def _checked(db: Session, user: User, request: Request) -> None:
    """The errors somebody would get, before anything starts."""
    store.plan(db, user, request)
    if request.device_id is not None:
        player_devices.get_own(db, user, request.device_id)


def switch_off(db: Session, user: User) -> dict[str, Any]:
    """Lights off and as they were. Nothing on: no error."""
    db.commit()
    done = runtime.stop(user.id)
    return {"lights": len(done["lights"]), "put_back": bool(done["put_back"])}


def for_flow(
    db: Session,
    user: User,
    *,
    on: bool,
    light_id: uuid.UUID | None = None,
    device_id: uuid.UUID | None = None,
) -> dict[str, Any]:
    """Sonara Flow's "Lights on" and "Lights off", from the worker: the lights run in an API process, which is asked and answers.
    ``light_id``: only that one, whatever else is on stays on. Returns ids, a count and a code: ``on``, ``off``, ``nothing_on``."""
    now = runtime.current(user.id)
    running = (
        [uuid.UUID(light["id"]) for light in now["lights"] if light["status"] != "in_use"] if now else []
    )
    if not on:
        if not running or (light_id is not None and light_id not in running):
            return {"lights": 0, "light_ids": [], "code": "nothing_on"}
        left = [i for i in running if i != light_id] if light_id is not None else []
        if left and now is not None:
            runtime.start(Request(user.id, _followed(now), tuple(left), "flow"), here=False)
            off = [str(light_id)]
        else:
            off = list(runtime.stop(user.id)["lights"])
        return {"lights": len(off), "light_ids": off, "code": "off"}
    lights = None if light_id is None else (*[i for i in running if i != light_id], light_id)
    follow = device_id if device_id is not None else _followed(now) if now else None
    request = Request(user.id, follow, lights, "flow")
    _checked(db, user, request)
    found = runtime.start(request, here=False)
    ids = [str(light["id"]) for light in found["lights"] if light["status"] != "in_use"]
    if light_id is not None and str(light_id) not in ids:
        raise Conflict(runtime.IN_USE, details={"reason": "in_use"})
    return {"lights": len(ids), "light_ids": ids, "code": "on"}


def _followed(now: dict[str, Any]) -> uuid.UUID | None:
    """The player a session was started for; None when it follows whatever plays."""
    return uuid.UUID(now["device_id"]) if now.get("follows") == "device" and now.get("device_id") else None


# --- what the rest of the Visualizer is told ------------------------------------------------------------------------------


@capabilities.provides("lights")
def _offered(db: Session, user: User) -> bool:
    if not config.settings(db).lights_enabled:
        return False
    runtime.listen()  # another process turned them on
    return bool(open_to(db, user))


@config.on_saved
def _settings_changed(
    db: Session, before: config.VisualizerSettings, after: config.VisualizerSettings
) -> None:
    """Turned off: every session ends and its lamps go back. Turned on: this process hears about lights from now on."""
    was, now = before.enabled and before.lights_enabled, after.enabled and after.lights_enabled
    if was and not now:
        dispatch.after_commit(db, runtime.recheck)
    elif now and not was:
        dispatch.after_commit(db, runtime.listen)


@tick.step("lights.forget")
def _forget(db: Session, now: datetime) -> int:
    """What lamps looked like before, when nobody could put them back for an hour: by now somebody has. (Only tidiness: nothing
    older than that is put back anyway, so it can wait while the Visualizer is off.)"""
    return store.forget_stale(db, now)
