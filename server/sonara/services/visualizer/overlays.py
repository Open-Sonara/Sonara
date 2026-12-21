"""Overlays: pages for streaming software (OBS and others) that draw what a person plays over their video, without an account
(``/overlay#viz_…``). What a page shows is here; what it hears comes over ``/ws/visualizer`` (``live``).

An overlay is a ``widget_tokens`` row of the kind ``visualizer_overlay``. Its token is kept encrypted for its owner, who copies
the address again, and never opens another kind of widget. It stands after the ``#``, so no browser sends it: the page puts it
in the header ``X-Visualizer-Overlay`` and in the first message of the socket.

**What it gives away** is what its owner ticked (``show``) of the track that plays, and nothing of a private session, a hidden
artist or playlist, a track the owner may not see or, with ``hide_explicit``, an explicit one (``live.access``). Nobody is told
which it was. An overlay whose owner may no longer have one, or that is switched off, answers like one that doesn't exist.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Literal

from pydantic import Field, ValidationError, field_validator
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.crypto import derive_key, encrypt_secret
from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import Device, User, WidgetToken
from sonara.services import audit, demo, widgets
from sonara.services.visualizer import (
    capabilities,
    catalog,
    config,
    controls,
    documents,
    preferences,
    presets,
    refs,
    registry,
    templates,
)
from sonara.services.visualizer.preferences import Hex, _Part, problems
from sonara.services.visualizer.templates import Package

KIND = "visualizer_overlay"
PREFIX = "viz_"
HEADER = "X-Visualizer-Overlay"
MAX_OVERLAYS = 20
MAX_ELEMENTS = 12
MAX_TOKEN = 100
GONE = "This overlay doesn't exist, or it's switched off."
NAME = "Overlay"

__all__ = ["HEADER", "KIND", "MAX_OVERLAYS", "Element", "Options", "Overlay", "Show", "check_template", "create", "find", "get",
           "install_template", "listing", "options_of", "out", "page", "resolve", "revoke", "rotate", "track_key", "update_overlay",
           "why_off"]  # fmt: skip


# --- what one shows ------------------------------------------------------------------------------------------------------


class Show(_Part):
    """What of the track may leave the server."""

    title: bool = True
    artist: bool = True
    album: bool = False
    artwork: bool = True
    progress: bool = True
    lyrics: bool = False


class Style(_Part):
    align: Literal["left", "center", "right"] = "left"
    size: float = Field(default=1.0, ge=0.25, le=6.0)  # of the text, times what fits the element
    color: Hex | None = None  # none: from the palette, readable on the background
    background: Hex | None = None
    background_opacity: float = Field(default=0.0, ge=0.0, le=1.0)
    radius: int = Field(default=0, ge=0, le=50)  # percent of the shorter side
    animation: Literal["none", "fade", "slide"] = "fade"  # when the track changes
    lyrics: Literal["line", "words", "scroll"] = "line"


class Element(_Part):
    """A part of the page: the picture itself, or something about the track. Places and sizes in percent of the page."""

    id: str = Field(pattern=r"^[a-z0-9_-]{1,40}$")
    kind: Literal["visual", "track", "artwork", "progress", "spectrum", "lyrics"]
    x: float = Field(default=0.0, ge=0.0, le=100.0)
    y: float = Field(default=0.0, ge=0.0, le=100.0)
    width: float = Field(default=100.0, ge=1.0, le=100.0)
    height: float = Field(default=100.0, ge=1.0, le=100.0)
    opacity: float = Field(default=1.0, ge=0.0, le=1.0)
    visible: bool = True
    style: Style = Field(default_factory=Style)


def _elements() -> list[Element]:
    return [Element(id="visual", kind="visual"),
            Element(id="artwork", kind="artwork", x=3, y=78, width=10.5, height=18.7),
            Element(id="track", kind="track", x=15, y=82, width=50, height=12)]  # fmt: skip


class Options(_Part):
    """An overlay as it's stored, and the content of a template of this kind. ``preset`` null: what the player shows.
    ``player`` null: whatever plays. ``colors``: with ``palette`` ``custom``. ``when_idle``: when nothing plays or it may not
    be shown, draw nothing, or go on without anything about the track."""

    version: Literal[1] = 1
    width: int = Field(default=1920, ge=160, le=3840)
    height: int = Field(default=1080, ge=90, le=2160)
    fps: int = Field(default=30, ge=10, le=60)
    quality: Literal["low", "balanced", "high"] = "balanced"
    transparent: bool = True
    background: Hex = "#000000"
    preset: refs.PresetRef | None = None
    controls: dict[str, bool | int | float | str] = Field(default_factory=dict, max_length=40)
    elements: list[Element] = Field(default_factory=_elements, max_length=MAX_ELEMENTS)
    show: Show = Field(default_factory=Show)
    palette: Literal["player", "preset", "custom"] = "player"
    colors: list[Hex] = Field(default_factory=list, max_length=6)
    font: Literal["system", "serif", "rounded", "mono"] = "system"
    player: uuid.UUID | None = None
    hide_explicit: bool = False
    when_idle: Literal["hide", "visual"] = "hide"

    @field_validator("elements")
    @classmethod
    def _once(cls, value: list[Element]) -> list[Element]:
        if len({e.id for e in value}) != len(value):
            raise ValueError("every element needs an id of its own")
        return value

    def dump(self) -> dict[str, Any]:
        return self.model_dump(mode="json")


def read_options(raw: Any) -> Options:
    """What somebody sends, checked by itself (:func:`_fits` asks whether it's theirs). ValidationFailed with a path per
    problem."""
    if not isinstance(raw, Mapping):
        raise ValidationFailed({"options": ["has to be an object"]})
    try:
        return Options.model_validate(raw)
    except ValidationError as exc:
        fields = (problems(exc).details or {})["fields"]
        raise ValidationFailed({f"options.{path}": said for path, said in fields.items()}) from exc


def options_of(row: WidgetToken) -> Options:
    """As stored; what no longer validates falls back to its default (:func:`preferences.tolerant`)."""
    return preferences.tolerant(Options, row.options)


def _fits(db: Session, user: User, options: Options) -> Options:
    """The preset has to be one they can see, the controls the preset's, the player their device."""
    if options.preset is not None:
        found = presets.readable(db, user, options.preset, field="options.preset")
        try:
            options.controls = controls.merged(found.document, {}, options.controls) or {}
        except ValidationFailed as exc:
            fields = (exc.details or {})["fields"]
            raise ValidationFailed({f"options.{path}": said for path, said in fields.items()}) from exc
    elif options.controls:
        raise ValidationFailed({"options.controls": ["choose a preset first"]})
    if options.player is not None:
        device = db.get(Device, options.player)
        if device is None or device.user_id != user.id:
            raise ValidationFailed({"options.player": ["isn't one of your devices"]})
    return options


# --- one's own ------------------------------------------------------------------------------------------------------------


def _refuse(user: User) -> None:
    demo.refuse(user, "public_sharing")


def _name(value: str | None, before: str = NAME) -> str:
    return " ".join((value or "").split())[:100] or before


def _new_token(row: WidgetToken) -> str:
    token = PREFIX + secrets.token_urlsafe(32)
    row.token_hash, row.token_encrypted, row.prefix = widgets.hashed(token), encrypt_secret(token), token[:10]
    return token


def _changed(db: Session, row: WidgetToken, what: str) -> None:
    """After the commit: the pages that show it, and the owner's other screens."""
    from sonara.services.visualizer import live
    from sonara.worker import dispatch

    user_id, ident = row.user_id, str(row.id)

    def act() -> None:
        if what == "update":
            live.hub.reload_overlay(user_id, ident)
            live.hub.recheck(user_id)
        elif what != "create":
            live.hub.cut(user_id, credential=ident, code=live.UNAUTHENTICATED, reason="revoked")

    dispatch.after_commit(db, act)
    presets.told(db, user_id, "overlays", overlay_id=row.id)


def create(
    db: Session, user: User, *, name: str = "", options: Any = None, ip: str | None = None
) -> WidgetToken:
    """An overlay of this person. The caller asked for the permission (``visualizer.use``)."""
    _refuse(user)
    checked = _fits(db, user, read_options(options or {}))
    presets.lock_person(db, user.id)
    count = db.scalar(select(func.count()).select_from(WidgetToken)
                      .where(WidgetToken.user_id == user.id, WidgetToken.kind == KIND))  # fmt: skip
    if (count or 0) >= MAX_OVERLAYS:
        raise Conflict(f"You can have up to {MAX_OVERLAYS} overlays. Delete one first.",
                       details={"limit": MAX_OVERLAYS})  # fmt: skip
    row = WidgetToken(
        user_id=user.id, kind=KIND, name=_name(name), options=checked.dump(), allowed_domains=[]
    )
    _new_token(row)
    db.add(row)
    db.flush()
    audit.record(
        db, "visualizer.overlay.create", actor=user, target_type="overlay", target_id=row.id, ip_address=ip
    )
    _changed(db, row, "create")
    return row


def get(db: Session, user: User, overlay_id: uuid.UUID) -> WidgetToken:
    row = db.get(WidgetToken, overlay_id)
    if row is None or row.user_id != user.id or row.kind != KIND:
        raise NotFound("Overlay not found.")
    return row


def listing(db: Session, user: User) -> list[WidgetToken]:
    """The newest first; there are never many."""
    return list(db.scalars(
        select(WidgetToken).where(WidgetToken.user_id == user.id, WidgetToken.kind == KIND)
        .order_by(WidgetToken.created_at.desc(), WidgetToken.id)
    ))  # fmt: skip


def update_overlay(
    db: Session, user: User, overlay_id: uuid.UUID, *, name: str | None = None, options: Any = None,
    ip: str | None = None,
) -> WidgetToken:  # fmt: skip
    """Change its name, or put other options in place of all it had. Pages that show it load it again."""
    _refuse(user)
    row = get(db, user, overlay_id)
    if name is not None:
        row.name = _name(name, row.name)
    if options is not None:
        row.options = _fits(db, user, read_options(options)).dump()
    db.flush()
    audit.record(db, "visualizer.overlay.update", actor=user, target_type="overlay", target_id=row.id, ip_address=ip,
                 details={"name": name is not None, "options": options is not None})  # fmt: skip
    _changed(db, row, "update")
    return row


def rotate(db: Session, user: User, overlay_id: uuid.UUID, *, ip: str | None = None) -> WidgetToken:
    """A new address: the old one stops at once, also where it's open. After a restore, when all addresses were revoked, this
    is how an overlay comes back."""
    _refuse(user)
    row = get(db, user, overlay_id)
    _new_token(row)
    row.revoked_at = None
    db.flush()
    audit.record(
        db, "visualizer.overlay.rotate", actor=user, target_type="overlay", target_id=row.id, ip_address=ip
    )
    _changed(db, row, "rotate")
    return row


def revoke(db: Session, user: User, overlay_id: uuid.UUID, *, ip: str | None = None) -> None:
    """Delete it. Pages that show it go blank at once."""
    row = get(db, user, overlay_id)
    audit.record(
        db, "visualizer.overlay.revoke", actor=user, target_type="overlay", target_id=row.id, ip_address=ip
    )
    _changed(db, row, "revoke")
    db.delete(row)
    db.flush()


def out(db: Session, user: User, row: WidgetToken) -> dict[str, Any]:
    """An overlay for its owner, with its address. ``state`` ``revoked``: it came back with a restored backup, whose addresses
    don't work any more (``vault/recovery_instance.py``)."""
    token = widgets.token_of(row)
    path = f"/overlay#{token}" if token is not None else None
    base = (get_settings().public_url or "").rstrip("/")
    reason = why_off(db, user)
    state = "revoked" if token is None else "off" if reason else "active"
    return {
        "id": row.id, "name": row.name, "state": state, "reason": reason,
        "options": options_of(row).dump(), "path": path, "url": f"{base}{path}" if base and path else None,
        "created_at": row.created_at, "last_used_on": row.last_used_at.date() if row.last_used_at is not None else None,
    }  # fmt: skip


# --- for who opens it -----------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Overlay:
    row: WidgetToken
    owner: User
    options: Options


def why_off(db: Session, owner: User) -> str | None:
    """Why this person's overlays show nothing now: ``server``, ``person``, ``permission``, ``recovery``; None when they
    work."""
    from sonara.services.vault import recovery_mode

    settings, own = config.settings(db), preferences.get(db, owner)
    if not (settings.enabled and settings.overlays):
        return "server"
    if not (own.enabled and own.privacy.overlays):
        return "person"
    if demo.is_guest(owner) or not owner.permission_codes.issuperset((registry.READ, registry.USE)):
        return "permission"
    return "recovery" if recovery_mode.is_active(db) else None


def find(db: Session, token: str | None) -> Overlay | None:
    """The overlay with this token, whether it's switched on or not (:func:`why_off`)."""
    if not token or not token.startswith(PREFIX) or len(token) > MAX_TOKEN:
        return None
    row = db.scalar(
        select(WidgetToken).where(WidgetToken.token_hash == widgets.hashed(token), WidgetToken.kind == KIND)
    )
    owner = db.get(User, row.user_id) if row is not None else None
    now = utcnow()
    if (
        row is None
        or owner is None
        or not owner.is_active
        or row.revoked_at is not None
        or (row.expires_at is not None and row.expires_at <= now)
    ):
        return None
    if row.last_used_at is None or now - row.last_used_at > timedelta(hours=1):
        db.execute(update(WidgetToken).where(WidgetToken.id == row.id).values(last_used_at=now)
                   .execution_options(synchronize_session=False))  # fmt: skip
    return Overlay(row, owner, options_of(row))


def resolve(db: Session, token: str | None) -> Overlay:
    """The same NotFound for everything that doesn't work, with the owner's restrictions on the session from here on."""
    from sonara.services import restrictions

    found = find(db, token)
    if found is None or why_off(db, found.owner) is not None:
        raise NotFound(GONE)
    restrictions.apply(db, found.owner)
    return found


def track_key(overlay_id: uuid.UUID, track_id: uuid.UUID) -> str:
    """Names a track towards one overlay without saying which it is, so the page knows when to load a cover or lyrics."""
    digest = hmac.new(derive_key("visualizer-overlay"), overlay_id.bytes + track_id.bytes, hashlib.sha256)
    return digest.hexdigest()[:24]


def _drawn(db: Session, overlay: Overlay, playing: str | None) -> presets.Found:
    """Its own preset, else the player's, else the one the owner starts with. One that is gone is passed over."""
    own = preferences.get(db, overlay.owner).start_preset
    for ref in (overlay.options.preset, playing if overlay.options.preset is None else None, own):
        if ref is None:
            continue
        try:
            return presets.get(db, overlay.owner, ref)
        except NotFound:
            continue
    return presets.get(db, overlay.owner, catalog.default_ref())


def page(db: Session, overlay: Overlay, playing: dict[str, Any] | None) -> dict[str, Any]:
    """What the page needs to draw: the options, the preset with its document, and the owner's safety settings, which hold
    here too. ``playing``: what the player said about its preset (``{ref, controls}``)."""
    options = overlay.options
    found = _drawn(db, overlay, (playing or {}).get("ref"))
    values = options.controls if options.preset is not None else (playing or {}).get("controls")
    if found.ref != (options.preset or (playing or {}).get("ref")):
        values = None  # another preset took its place
    return {
        "id": overlay.row.id, "name": overlay.row.name, "options": options.dump(),
        "preset": {"ref": found.ref, "name": found.name, "flashing": found.flashing, "motion": found.motion,
                   "document": found.document, "controls": controls.fitting(found.document, values)},
        "safety": preferences.get(db, overlay.owner).safety.model_dump(mode="json"),
    }  # fmt: skip


def images(db: Session, overlay: Overlay, playing: dict[str, Any] | None) -> set[uuid.UUID]:
    """The pictures the preset it draws may load."""
    return documents.asset_ids(_drawn(db, overlay, (playing or {}).get("ref")).document)


# --- templates (the registry's kind ``visualizer_overlay``; registered by who distributes them) ---------------------------


def check_template(content: dict[str, Any]) -> None:
    """ValidationFailed for a file that isn't an overlay for everybody: a preset of somebody or a device can't travel."""
    options = read_options(content.get("options"))
    unknown = [k for k in content if k != "options"]
    if unknown:
        raise ValidationFailed({str(unknown[0])[:60]: ["isn't part of an overlay"]})
    if options.preset is not None and not refs.parse(options.preset).is_builtin:
        raise ValidationFailed({"options.preset": ["has to be one that comes with Sonara, or none"]})
    if options.player is not None:
        raise ValidationFailed({"options.player": ["a template can't name a device"]})


def install_template(db: Session, user: User, content: dict[str, Any], package: Package) -> dict[str, Any]:
    """An overlay like the published one. Every installation makes a new one: people change theirs, and its address is in
    their streaming software."""
    check_template(content)
    row = create(db, user, name=package.name, options=content["options"])
    return {"overlay_id": str(row.id), "name": row.name}


# Every installation makes an overlay of its own (people change theirs, and its address is in their streaming software), so
# there is nothing to list or take away later: an overlay is deleted on its own page.
templates.register("visualizer_overlay", check=check_template, install=install_template)


@capabilities.provides("overlays")
def _offered(db: Session, user: User) -> bool:
    return config.settings(db).overlays and user.has_permission(registry.USE) and not demo.is_guest(user)
