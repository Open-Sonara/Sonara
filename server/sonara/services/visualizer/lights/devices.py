"""What an administrator does with lights: look at a device before it's saved, pair a Hue bridge, save, check, try out, delete.

**Nothing is searched for.** Only addresses an administrator typed are contacted, and only when they ask for it.

**Keys** are written, never read: encrypted here, never in an answer, an entry or a message. A key is only ever sent to the address
it was entered for: who changes the address of a Home Assistant enters its token again.

**Pairing a Hue bridge** takes two calls, before and after its button was pressed. The key the bridge hands out waits encrypted in
Redis for a quarter of an hour under a name only this administrator can use (``pairing``), and goes from there into the light.

What waits for a device never holds a database connection: everything is read first, then the transaction ends, then the
device is asked."""

from __future__ import annotations

import asyncio
import base64
import contextlib
import json
import logging
import math
import secrets
import time
import uuid
from collections.abc import Coroutine
from typing import Any

import redis
from cryptography import x509
from cryptography.hazmat.primitives.serialization import Encoding
from pydantic import ValidationError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core import crypto
from sonara.core.errors import Conflict, NotFound, ServiceUnavailable, ValidationFailed
from sonara.core.redis import get_redis
from sonara.models import User, VisualizerLight
from sonara.services import audit
from sonara.services.vault import recovery_mode
from sonara.services.visualizer import events, preferences
from sonara.services.visualizer.lights import adapters, color, network, runtime, store
from sonara.services.visualizer.lights.adapters import hue
from sonara.services.visualizer.lights.adapters.base import NOTES, Found, Frame, Link, Shade, Target
from sonara.services.visualizer.lights.errors import CODES, LightError
from sonara.services.visualizer.lights.options import LightConfig
from sonara.worker import dispatch

logger = logging.getLogger("sonara.visualizer.lights")

__all__ = ["change", "check", "create", "delete", "get", "listing", "look", "pair", "sweep", "view"]

MAX_LIGHTS = 50
LOOK_S, SWEEP_S = 20.0, 3.0
PAIRING_S = 15 * 60
_PAIRING = "visualizer:lights:pairing:"
_CONFIG = ("zones", "max_brightness", "pulse", "mode", "gamma", "certificate")
SECRET_NAMES = {"home_assistant": "a long-lived access token"}


# --- reading --------------------------------------------------------------------------------------------------------------


def listing(db: Session) -> list[dict[str, Any]]:
    rows = list(db.scalars(select(VisualizerLight).order_by(VisualizerLight.name, VisualizerLight.id)))
    used = runtime.held([row.id for row in rows])
    return [view(row, used) for row in rows]


def get(db: Session, light_id: uuid.UUID) -> VisualizerLight:
    row = db.get(VisualizerLight, light_id)
    if row is None:
        raise NotFound("There is no such light.")
    return row


def view(row: VisualizerLight, used: set[uuid.UUID] | None = None) -> dict[str, Any]:
    """A light as administrators see it: everything but its key."""
    settings = store.config_of(row)
    return {
        "id": row.id, "name": row.name, "kind": row.kind, "address": row.address,
        "has_credentials": row.credentials_encrypted is not None, "bridge_id": settings.bridge_id or None,
        "certificate": _certificate_view(settings.certificate),
        "zones": [z.model_dump(mode="json") for z in settings.zones], "max_brightness": settings.max_brightness,
        "pulse": settings.pulse, "mode": settings.mode, "gamma": settings.gamma,
        "allowed": row.allowed, "allowed_users": [str(u) for u in row.allowed_users or []], "enabled": row.enabled,
        "status": row.status, "last_error": row.last_error, "message": CODES[row.last_error][1] if row.last_error in CODES else None,
        "failures": row.failures, "checked_at": row.checked_at,
        "in_use": row.id in (used if used is not None else runtime.held([row.id])),
        "to_be_put_back": row.snapshot is not None, "created_at": row.created_at, "updated_at": row.updated_at,
    }  # fmt: skip


def _certificate_view(pem: str) -> dict[str, Any] | None:
    if not pem:
        return None
    first = x509.load_pem_x509_certificates(pem.encode())[0]
    return {"fingerprint": network.fingerprint(first.public_bytes(Encoding.DER)),
            "expires_at": first.not_valid_after_utc.isoformat()}  # fmt: skip


# --- asking a device ------------------------------------------------------------------------------------------------------


def _outgoing(db: Session) -> None:
    """Conflict in recovery mode: a restored copy of a server contacts nothing. Then lets go of the database connection."""
    if recovery_mode.is_active(db):
        raise Conflict(store.RECOVERY, details={"reason": "recovery"})
    db.commit()  # nothing stays open while a device takes its time


def _run[T](what: Coroutine[Any, Any, T], seconds: float = LOOK_S) -> T:
    """In this request's thread, with a loop of its own. LightError ``timeout`` when it takes too long."""

    async def limited() -> T:
        try:
            return await asyncio.wait_for(what, seconds)
        except TimeoutError:
            raise LightError("timeout") from None

    return asyncio.run(limited())


async def _look(link: Link) -> Found:
    lamp = adapters.adapter(link)
    try:
        await lamp.open()
        return await lamp.probe()
    finally:
        await lamp.close()


def _found(found: Found) -> dict[str, Any]:
    return {
        "name": found.name, "model": found.model, "identity": found.identity or None, "updates_per_s": found.updates_per_s,
        "targets": [{"id": t.id, "name": t.name, "kind": t.kind, "color": t.color, "leds": t.leds} for t in found.targets],
        "notes": [{"code": n, "message": NOTES[n]} for n in found.notes], "suggested_zones": _suggested(found.targets),
    }  # fmt: skip


def _suggested(targets: tuple[Target, ...]) -> list[dict[str, Any]]:
    """Zones to begin with: every segment or part of its own. Lamps of a home are chosen by hand: nobody wants all of them."""
    own = [t for t in targets if t.kind in ("segment", "part")][:16]
    sides = (
        ("left", "right")
        if len(own) == 2
        else ("left", "center", "right")
        if len(own) == 3
        else ("center",) * len(own)
    )
    return [{"id": f"zone-{n}", "name": t.name[:60], "targets": [t.id], "side": side, "band": "all"}
            for n, (t, side) in enumerate(zip(own, sides, strict=True), 1)]  # fmt: skip


def _failure(exc: LightError) -> dict[str, Any]:
    return {"code": exc.code, "message": exc.message}


def look(db: Session, admin: User, body: dict[str, Any]) -> dict[str, Any]:
    """What is at an address, before it's saved: ``ok`` with ``found``, or ``error`` and, when its certificate is unknown, the
    ``certificate`` to compare and accept. Changes nothing, there or here."""
    kind = str(body["kind"])
    address = _address(kind, body.get("address"))
    certificate = _certificate(kind, body.get("certificate"))
    secret, bridge = _secret(admin, kind, body.get("credentials"), body.get("pairing"), address)
    settings = _config(
        {
            **{k: body[k] for k in ("mode", "gamma") if body.get(k) is not None},
            "certificate": certificate,
            **bridge,
        }
    )
    _outgoing(db)
    link = Link(address=address, address_kind=kind, secret=secret, options=settings.link_options())
    try:
        return {"ok": True, "found": _found(_run(_look(link))), "error": None, "certificate": None}
    except LightError as exc:
        shown = (
            _shown_certificate(address)
            if exc.code in ("certificate_unknown", "certificate_changed") and kind != "hue"
            else None
        )
        return {"ok": False, "found": None, "error": _failure(exc), "certificate": shown}


def _shown_certificate(address: network.Address) -> dict[str, Any] | None:
    async def ask() -> bytes:
        return await network.certificate_of(
            address, await asyncio.to_thread(network.pin, address, public=True)
        )

    try:
        pem = network.to_pem(_run(ask()))
        return {**(_certificate_view(pem) or {}), "pem": pem}
    except (LightError, ValueError):
        return None


def pair(db: Session, admin: User, typed: str, certificate: str | None = None) -> dict[str, Any]:
    """One step of pairing a Hue bridge: ``press_button`` until its button was pressed (it counts for 30 seconds), then ``paired`` with the
    ``pairing`` to save it with. A bridge whose certificate Signify didn't sign is ``failed`` with ``certificate_unknown`` and
    the ``certificate`` to compare: sent back as ``certificate``, pairing goes on with that one."""
    address = _address("hue", typed)
    accepted = _accepted(certificate)
    _outgoing(db)
    try:
        bridge, key = _run(hue.pair(address, accepted))
    except LightError as exc:
        pem = exc.details.get("pem", "") if exc.code == "certificate_unknown" else ""
        return {
            "state": "failed",
            "error": _failure(exc),
            "bridge_id": exc.details.get("bridge_id") if pem else None,
            "verified": False if pem else None,
            "pairing": None,
            # Not signed by Signify: shown before the bridge is asked for a key, to be compared and sent back to go on.
            "certificate": {**(_certificate_view(pem) or {}), "pem": pem} if pem else None,
        }
    answer = {"error": None, "bridge_id": bridge.id, "verified": not bridge.certificate, "certificate": None}
    if key is None:
        return {**answer, "state": "press_button", "pairing": None}
    name = secrets.token_urlsafe(24)
    kept = {"admin": str(admin.id), "address": str(address), "bridge_id": bridge.id, "certificate": bridge.certificate,
            "key": base64.b64encode(crypto.encrypt_secret(key)).decode()}  # fmt: skip
    try:
        get_redis().set(_PAIRING + name, json.dumps(kept), ex=PAIRING_S)
    except redis.RedisError as exc:
        raise ServiceUnavailable(
            "The pairing can't be kept now. Press the button and try again shortly."
        ) from exc
    audit.record(db, "visualizer.light.paired", actor=admin, target_type="hue_bridge", target_id=bridge.id)
    return {**answer, "state": "paired", "pairing": name}


def _again(db: Session, light_id: uuid.UUID) -> VisualizerLight:
    """The light as it is after the device answered. NotFound: somebody deleted it meanwhile."""
    row = db.get(VisualizerLight, light_id, populate_existing=True)
    if row is None:
        raise NotFound("There is no such light any more.")
    return row


def check(db: Session, admin: User, row: VisualizerLight) -> dict[str, Any]:
    """Ask a saved device how it is and what it has now; notes the outcome."""
    light_id, link = row.id, store.link_of(row, zones=False)
    chosen = {t for z in store.config_of(row).zones for t in z.targets}
    _outgoing(db)
    found: Found | None = None
    error: LightError | None = None
    try:
        found = _run(_look(link))
        if chosen and not chosen & {t.id for t in found.targets}:
            error = LightError("zones_gone")
    except LightError as exc:
        error = exc
    row = _again(db, light_id)
    store.note(db, row, error.code if error else None, 1 if error else 0)
    audit.record(db, "visualizer.light.checked", actor=admin, target_type="visualizer_light", target_id=row.id,
                 details={"kind": row.kind, "status": row.status})  # fmt: skip
    return {"ok": error is None, "found": _found(found) if found else None, "error": _failure(error) if error else None,
            "certificate": None, "light": view(row)}  # fmt: skip


# --- trying out -----------------------------------------------------------------------------------------------------------


def sweep(db: Session, admin: User, row: VisualizerLight) -> dict[str, Any]:
    """Three seconds of colors that come and go once, then as before. Conflict ``in_use`` while somebody's music has it."""
    if not store.config_of(row).zones:
        raise Conflict("Choose what of it to light first, and save it.", details={"reason": "no_zones"})
    light_id, link, most = row.id, store.link_of(row), store.config_of(row).max_brightness
    _outgoing(db)
    holding = runtime.Holding(f"test:{uuid.uuid4().hex}")
    try:
        if not holding.take([light_id]):
            raise Conflict(runtime.IN_USE, details={"reason": "in_use"})
    except redis.RedisError as exc:
        raise ServiceUnavailable(runtime.NOBODY) from exc
    error: LightError | None = None
    try:
        _run(_sweep(link, light_id, most), 25.0)
    except LightError as exc:
        error = exc
    finally:
        with contextlib.suppress(redis.RedisError):
            holding.let_go([light_id])
    if error is not None:
        runtime.settle()
    row = _again(db, light_id)
    store.note(db, row, error.code if error else None, 1 if error else 0)
    audit.record(db, "visualizer.light.tested", actor=admin, target_type="visualizer_light", target_id=row.id,
                 details={"kind": row.kind, "status": row.status})  # fmt: skip
    return {"ok": error is None, "error": _failure(error) if error else None, "light": view(row)}


async def _sweep(link: Link, light_id: uuid.UUID, most: float) -> None:
    lamp = adapters.adapter(link)
    ring = color.palette(("#ff9a3c", "#3c7bff", "#36c98f"))
    try:
        await lamp.open()
        before = (await asyncio.to_thread(store.snapshots, [light_id])).get(light_id)
        if before is None:  # else a server that stopped in the middle left it for us
            before = await lamp.snapshot()
            if before is not None:
                await asyncio.to_thread(store.keep, light_id, before)
        try:
            begin = time.monotonic()
            while (passed := time.monotonic() - begin) < SWEEP_S:
                level = most * (0.15 + 0.6 * math.sin(math.pi * passed / SWEEP_S))
                shade = Shade((color.sample(ring, len(ring) * passed / SWEEP_S),), level)
                delay = await lamp.apply(Frame({z.id: shade for z in link.zones}, 400, 0.25))
                await asyncio.sleep(delay)
        finally:
            await lamp.restore(before)
            if before is not None:
                await asyncio.to_thread(store.put_back, light_id)
    finally:
        await lamp.close()


# --- saving ---------------------------------------------------------------------------------------------------------------


def _address(kind: str, typed: Any) -> network.Address:
    try:
        return network.parse(kind, str(typed or ""))
    except ValueError as exc:
        raise ValidationFailed({"address": [str(exc)]}) from None


def _certificate(kind: str, pem: Any) -> str:
    """A certificate (or an authority of one's own) somebody accepted, as PEM."""
    if not pem:
        return ""
    if kind != "home_assistant":
        raise ValidationFailed(
            {
                "certificate": [
                    "Only Home Assistant takes one here; a Hue bridge brings its own when it's paired."
                ]
            }
        )
    try:
        found = x509.load_pem_x509_certificates(str(pem).encode())
    except ValueError:
        raise ValidationFailed({"certificate": ["This isn't a certificate (PEM)."]}) from None
    if len(found) > 3:
        raise ValidationFailed({"certificate": ["At most three certificates."]})
    return "".join(c.public_bytes(Encoding.PEM).decode() for c in found)


def _accepted(pem: str | None) -> str:
    """The one certificate of a Hue bridge somebody compared and accepted while pairing, as PEM."""
    if not pem:
        return ""
    try:
        found = x509.load_pem_x509_certificates(pem.encode())
    except ValueError:
        raise ValidationFailed({"certificate": ["This isn't a certificate (PEM)."]}) from None
    if len(found) != 1:
        raise ValidationFailed({"certificate": ["A bridge has one certificate."]})
    return found[0].public_bytes(Encoding.PEM).decode()


def _secret(
    admin: User, kind: str, typed: Any, pairing: Any, address: network.Address
) -> tuple[str, dict[str, Any]]:  # fmt: skip
    """(key, what of its settings comes with it)."""
    if kind == "hue":
        if not pairing:
            raise ValidationFailed({"pairing": ["Pair the bridge first: press its button."]})
        try:
            raw = get_redis().get(f"{_PAIRING}{pairing}")
        except redis.RedisError as exc:
            raise ServiceUnavailable("The pairing can't be read now. Try again shortly.") from exc
        kept = json.loads(raw) if raw else {}
        if kept.get("admin") != str(admin.id) or kept.get("address") != str(address):
            raise ValidationFailed(
                {"pairing": ["This pairing has run out or was for another address. Pair the bridge again."]}
            )
        key = crypto.decrypt_secret(base64.b64decode(kept["key"]))
        return key, {"bridge_id": kept["bridge_id"], "certificate": kept["certificate"]}
    if pairing:
        raise ValidationFailed({"pairing": ["Only a Hue bridge is paired."]})
    secret = str(typed or "").strip()
    if kind == "home_assistant":
        if not secret:
            raise ValidationFailed(
                {
                    "credentials": [
                        "Enter a long-lived access token (in Home Assistant: your profile, Security)."
                    ]
                }
            )
        if len(secret) > 4096 or not secret.isascii() or not secret.isprintable() or " " in secret:
            raise ValidationFailed({"credentials": ["This isn't an access token."]})
        return secret, {}
    if secret:
        raise ValidationFailed({"credentials": ["This kind of device has no key."]})
    return "", {}


def _config(values: dict[str, Any]) -> LightConfig:
    try:
        return LightConfig.model_validate(values)
    except ValidationError as exc:
        raise preferences.problems(exc) from None


def _users(db: Session, ids: list[uuid.UUID], before: list[str] | None = None) -> list[str]:
    """Accounts that exist. One that was on the list and is gone meanwhile is left out without a word."""
    wanted = list(dict.fromkeys(ids))
    known = set(db.scalars(select(User.id).where(User.id.in_(wanted), User.kind == "person")))
    if missing := [i for i in wanted if i not in known and str(i) not in (before or [])]:
        raise ValidationFailed({"allowed_users": [f"There is no account {missing[0]}."]})
    return [str(i) for i in wanted if i in known]


def _once(db: Session, kind: str, address: str, *, but: uuid.UUID | None = None) -> None:
    """Two lights for one device would fight over it."""
    same = select(VisualizerLight.id).where(VisualizerLight.kind == kind, VisualizerLight.address == address)
    if (other := db.scalar(same.where(VisualizerLight.id != but) if but else same)) is not None:
        raise Conflict("This device is there already.", details={"reason": "exists", "light_id": str(other)})


def _saved(db: Session, admin: User, row: VisualizerLight, action: str, details: dict[str, Any]) -> None:
    audit.record(db, f"visualizer.light.{action}", actor=admin, target_type="visualizer_light", target_id=row.id,
                 details={"kind": row.kind, **details})  # fmt: skip
    events.publish(db, admin.id, "visualizer.settings.updated", {"what": "lights"})
    dispatch.after_commit(db, runtime.recheck)


def create(db: Session, admin: User, body: dict[str, Any]) -> VisualizerLight:
    """Save a device. It isn't contacted: that is what looking (before) and checking (after) are for."""
    kind = str(body["kind"])
    address = _address(kind, body.get("address"))
    certificate = _certificate(kind, body.get("certificate"))
    secret, bridge = _secret(admin, kind, body.get("credentials"), body.get("pairing"), address)
    settings = _config(
        {**{k: body[k] for k in _CONFIG if body.get(k) is not None}, "certificate": certificate, **bridge}
    )
    db.execute(select(func.pg_advisory_xact_lock(47, 119)))  # two at once see each other
    _once(db, kind, str(address))
    if (db.scalar(select(func.count()).select_from(VisualizerLight)) or 0) >= MAX_LIGHTS:
        raise Conflict(
            f"There are {MAX_LIGHTS} lights already.", details={"reason": "too_many", "max": MAX_LIGHTS}
        )
    row = VisualizerLight(
        name=body["name"], kind=kind, address=str(address), config=settings.model_dump(mode="json"), created_by_id=admin.id,
        credentials_encrypted=crypto.encrypt_secret(secret) if secret else None, allowed=body.get("allowed") or "admins",
        allowed_users=_users(db, body.get("allowed_users") or []), enabled=body.get("enabled") is not False, status="unchecked",
    )  # fmt: skip
    db.add(row)
    db.flush()
    if body.get("pairing"):
        dispatch.after_commit(db, lambda: _forget_pairing(str(body["pairing"])))
    _saved(db, admin, row, "created", {"zones": len(settings.zones), "allowed": row.allowed})
    return row


def change(db: Session, admin: User, row: VisualizerLight, changes: dict[str, Any]) -> VisualizerLight:
    """Change what is named. Lights that are on with it go on with the new settings, or end and go back."""
    db.refresh(row, with_for_update=True)
    before = store.config_of(row)
    values = before.model_dump(mode="json") | {k: changes[k] for k in _CONFIG if changes.get(k) is not None}
    address = (
        _address(row.kind, changes["address"])
        if changes.get("address")
        else network.parse(row.kind, row.address)
    )
    moved = str(address) != row.address
    if "certificate" in changes:
        values["certificate"] = _certificate(row.kind, changes["certificate"])
    new_key = bool(changes.get("credentials") or changes.get("pairing"))
    if new_key:
        secret, bridge = _secret(admin, row.kind, changes.get("credentials"), changes.get("pairing"), address)
        row.credentials_encrypted = crypto.encrypt_secret(secret)
        values |= bridge
    elif moved and row.kind in SECRET_NAMES:
        raise ValidationFailed(
            {"credentials": [f"The address changed: enter {SECRET_NAMES[row.kind]} again."]}
        )
    settings = _config(values)
    if moved:
        _once(db, row.kind, str(address), but=row.id)
        row.address = str(address)
        row.snapshot = row.snapshot_at = None  # how another device looked
    row.config = settings.model_dump(mode="json")
    for name in ("name", "allowed", "enabled"):
        if changes.get(name) is not None:
            setattr(row, name, changes[name])
    if changes.get("allowed_users") is not None:
        row.allowed_users = _users(db, changes["allowed_users"], row.allowed_users)
    if moved or new_key or settings.link_options() != before.link_options() or changes.get("enabled"):
        row.status, row.failures, row.last_error, row.checked_at = "unchecked", 0, None, None
    db.flush()
    if changes.get("pairing"):
        dispatch.after_commit(db, lambda: _forget_pairing(str(changes["pairing"])))
    _saved(db, admin, row, "updated", {"fields": sorted(k for k in changes if changes[k] is not None)})
    return row


def _forget_pairing(name: str) -> None:
    with contextlib.suppress(redis.RedisError):
        get_redis().delete(_PAIRING + name)


def delete(db: Session, admin: User, row: VisualizerLight) -> None:
    """Forget a device and its key. Whoever uses it now: its lamps go back to how they were."""
    _saved(db, admin, row, "deleted", {})
    db.delete(row)
    db.flush()
