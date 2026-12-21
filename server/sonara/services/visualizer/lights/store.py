"""What lighting sessions read and keep in the database: which lamps somebody may use now, how those looked before, and how each
device is doing. Every function a session calls (:func:`plan_now` and below) opens a short transaction of its own and is called from a
thread, never in the event loop.

Texts and entries hold ids, counts and codes only: nobody reads here who listened to what."""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core import crypto
from sonara.core.errors import Conflict, Forbidden, NotFound, VisualizerDisabled
from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import User, VisualizerLight
from sonara.services import demo, notifications
from sonara.services.vault import recovery_mode
from sonara.services.visualizer import config, preferences, registry
from sonara.services.visualizer.lights import network
from sonara.services.visualizer.lights.adapters.base import Link, Snapshot, Zone
from sonara.services.visualizer.lights.errors import CODES, status_of
from sonara.services.visualizer.lights.options import LightChoices, LightConfig

logger = logging.getLogger("sonara.visualizer.lights")

__all__ = [
    "LampPlan",
    "Plan",
    "Request",
    "beat",
    "check_available",
    "config_of",
    "link_of",
    "open_to",
    "outcome",
    "plan",
]

# How long after a server stopped in the middle its lamps are still put back: later, somebody has changed them by hand
STALE = timedelta(hours=1)

SERVER_OFF = "Lights are turned off on this server."
RECOVERY = "The server is in recovery mode: it doesn't switch lights until an administrator approves it."
NONE = "There are no lights you may use."


@dataclass(frozen=True, slots=True)
class Request:
    """What somebody asked for. ``device_id`` None: whatever plays. ``lights`` None: those chosen in their settings."""

    user_id: uuid.UUID
    device_id: uuid.UUID | None = None
    lights: tuple[uuid.UUID, ...] | None = None
    origin: str = "person"  # or flow

    def to_json(self) -> dict[str, Any]:
        return {"user_id": str(self.user_id), "device_id": str(self.device_id) if self.device_id else None,
                "lights": [str(i) for i in self.lights] if self.lights is not None else None, "origin": self.origin}  # fmt: skip

    @classmethod
    def from_json(cls, raw: dict[str, Any]) -> Request:
        lights = raw.get("lights")
        return cls(uuid.UUID(raw["user_id"]), uuid.UUID(raw["device_id"]) if raw.get("device_id") else None,
                   tuple(uuid.UUID(i) for i in lights) if lights is not None else None, str(raw.get("origin") or "person"))  # fmt: skip


@dataclass(frozen=True, slots=True)
class LampPlan:
    """A device in a session."""

    id: uuid.UUID
    link: Link
    config: LightConfig


@dataclass(frozen=True, slots=True)
class Plan:
    choices: LightChoices
    gentle: bool
    lamps: tuple[LampPlan, ...]


# --- who may use what -----------------------------------------------------------------------------------------------------


def config_of(row: VisualizerLight) -> LightConfig:
    """What the administrator said about it; the parts that are still valid when the rest isn't any more."""
    try:
        return LightConfig.model_validate(row.config or {})
    except ValidationError:
        return preferences.tolerant(LightConfig, row.config)


def link_of(row: VisualizerLight, *, zones: bool = True) -> Link:
    """How to reach it (``zones`` False: only to look at it)."""
    settings = config_of(row)
    secret = ""
    if row.credentials_encrypted:
        try:
            secret = crypto.decrypt_secret(row.credentials_encrypted)
        except crypto.CredentialDecryptionError:
            logger.warning("the key of a light can't be read any more", extra={"light_id": str(row.id)})
    return Link(
        address=network.parse(row.kind, row.address), address_kind=row.kind, secret=secret, options=settings.link_options(),
        zones=tuple(Zone(z.id, tuple(z.targets)) for z in settings.zones) if zones else (), key=row.id.hex[-12:],
    )  # fmt: skip


def _may_use(row: VisualizerLight, user: User) -> bool:
    if row.allowed == "everyone" or user.has_permission(registry.MANAGE):
        return True
    return row.allowed == "chosen" and str(user.id) in (row.allowed_users or [])


def open_to(db: Session, user: User) -> list[VisualizerLight]:
    """The lights this person may use, by name: switched on, set up, and open to them. Administrators may use all."""
    if demo.is_guest(user) or not user.has_permission(registry.USE):
        return []
    rows = db.scalars(select(VisualizerLight).where(VisualizerLight.enabled.is_(True))
                      .order_by(VisualizerLight.name, VisualizerLight.id))  # fmt: skip
    return [row for row in rows if _may_use(row, user) and config_of(row).zones]


def check_available(db: Session) -> None:
    """Conflict (``details.reason`` ``lights_off``, ``recovery``) while this server switches no lights."""
    if not config.enabled(db):
        raise VisualizerDisabled("The Visualizer is turned off on this server.", details={"reason": "server"})
    if not config.settings(db).lights_enabled:
        raise Conflict(SERVER_OFF, details={"reason": "lights_off"})
    if recovery_mode.is_active(db):
        raise Conflict(RECOVERY, details={"reason": "recovery"})


def plan(db: Session, user: User | None, request: Request) -> Plan:
    """What a session of this person drives, as of now. The same errors at its start and when something changed meanwhile."""
    check_available(db)
    if user is None or not user.is_active:
        raise Forbidden("This account can't use lights.", details={"reason": "account"})
    demo.refuse(user, "lights")
    if not (user.has_permission(registry.READ) and user.has_permission(registry.USE)):
        raise Forbidden("You can't use lights on this server.", details={"reason": "account"})
    own = preferences.get(db, user)
    if not own.enabled:
        raise VisualizerDisabled("You turned the Visualizer off.", details={"reason": "person"})
    rows = {row.id: row for row in open_to(db, user)}
    if request.lights is not None:
        if missing := [i for i in request.lights if i not in rows]:
            raise NotFound(
                "There is no such light, or it isn't open to you.", details={"light_id": str(missing[0])}
            )
        wanted = list(request.lights)
    else:
        wanted = [i for i in rows if not own.lights.use or i in own.lights.use]
    if not wanted:
        raise Conflict(NONE, details={"reason": "none"})
    lamps = tuple(LampPlan(i, link_of(rows[i]), config_of(rows[i])) for i in wanted)
    gentle = own.lights.gentle if own.lights.gentle is not None else own.safety.flashing == "reduced"
    return Plan(own.lights, gentle, lamps)


# --- for sessions (each in a transaction of its own) ----------------------------------------------------------------------


def plan_now(request: Request) -> Plan:
    with session_scope() as db:
        return plan(db, db.get(User, request.user_id), request)


def keep(light_id: uuid.UUID, snapshot: Snapshot) -> None:
    """Remember how the lamps look, before the first change."""
    with session_scope() as db:
        db.execute(update(VisualizerLight).where(VisualizerLight.id == light_id)
                   .values(snapshot=snapshot, snapshot_at=utcnow()))  # fmt: skip


def put_back(light_id: uuid.UUID) -> None:
    """The lamps are as they were: nothing to remember any more."""
    with session_scope() as db:
        db.execute(update(VisualizerLight).where(VisualizerLight.id == light_id)
                   .values(snapshot=None, snapshot_at=None))  # fmt: skip


def snapshots(light_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, Snapshot | None]:
    """How these lamps looked before, where nobody could put them back yet. A light that was deleted meanwhile isn't there."""
    with session_scope() as db:
        rows = db.execute(select(VisualizerLight.id, VisualizerLight.snapshot, VisualizerLight.snapshot_at)
                          .where(VisualizerLight.id.in_(list(light_ids))))  # fmt: skip
        return {i: before if before and at and at > utcnow() - STALE else None for i, before, at in rows}


def beat(light_ids: Iterable[uuid.UUID]) -> None:
    """These are still in use: what is remembered about them is still true."""
    with session_scope() as db:
        db.execute(update(VisualizerLight).where(VisualizerLight.id.in_(list(light_ids)), VisualizerLight.snapshot.is_not(None))
                   .values(snapshot_at=utcnow()))  # fmt: skip


def wanted(db: Session) -> bool:
    """Whether a starting API process has anything to do here."""
    if config.settings(db).lights_enabled:
        return True
    waiting = select(VisualizerLight.id).where(
        VisualizerLight.snapshot.is_not(None), VisualizerLight.snapshot_at > utcnow() - STALE
    )
    return db.scalar(waiting.limit(1)) is not None


def left_behind(now: datetime | None = None) -> list[tuple[uuid.UUID, Link, Snapshot]]:
    """Lamps that still wait to be put back, from a server that stopped in the middle or a device that didn't answer."""
    with session_scope() as db:
        if recovery_mode.is_active(db):
            return []
        rows = db.scalars(select(VisualizerLight).where(
            VisualizerLight.snapshot.is_not(None), VisualizerLight.snapshot_at > (now or utcnow()) - STALE))  # fmt: skip
        return [(row.id, link_of(row), row.snapshot) for row in rows if row.snapshot]


def forget_stale(db: Session, now: datetime) -> int:
    """Drop what is too old to be put back."""
    gone = (update(VisualizerLight).where(VisualizerLight.snapshot.is_not(None), VisualizerLight.snapshot_at <= now - STALE)
            .values(snapshot=None, snapshot_at=None).returning(VisualizerLight.id))  # fmt: skip
    return len(db.execute(gone.execution_options(synchronize_session=False)).all())


def outcome(light_id: uuid.UUID, code: str | None, failures: int = 0, *, paused: bool = False) -> None:
    """How a device is doing (``code`` None: well). Administrators are told once when it's paused, not again until it has worked
    in between."""
    with session_scope() as db:
        row = db.get(VisualizerLight, light_id, with_for_update=True)
        if row is None:
            return
        note(db, row, code, failures, paused=paused)


def note(
    db: Session, row: VisualizerLight, code: str | None, failures: int = 0, *, paused: bool = False
) -> None:
    earlier = row.status
    row.status = "ok" if code is None else "paused" if paused else status_of(code)
    row.failures, row.last_error, row.checked_at = failures, code, utcnow()
    if row.status == "paused" and earlier != "paused" and code is not None:
        notifications.notify_permission(
            db, registry.MANAGE, "system", "A light was paused",
            f"One of the lights that follow the music stopped working. {CODES[code][1]}",
            data={"kind": "visualizer_light", "light_id": str(row.id), "code": code}, group_key=f"visualizer-light:{row.id}",
        )  # fmt: skip
