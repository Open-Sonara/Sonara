"""A person's Blend preferences (``user_preferences.preferences["blend"]``, a server-managed key: only
``PUT /blends/preferences`` writes it, ``PUT /me/preferences`` keeps it), decisions §17.

``allow_invites`` (off: nobody can invite this person; whoever tries gets the same neutral answer as for an unknown
name), ``sharing`` (what the consent dialog starts with; joining always sends its own choices, so changing this changes
no Blend), ``notify`` (the notification kinds new Blends start with), ``quiet_hours`` (notifications outside Sonara wait
until they end, in the person's time zone) and ``modules`` (ids of modules whose taste-profile extension the person turned
on for themselves).

Stored values are validated again when read; what no longer validates falls back to its default.
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import User, UserPreferences
from sonara.services.blend import registry
from sonara.services.blend.config import Sharing
from sonara.services.timemachine.preferences import QuietHours

KEY = "blend"

__all__ = ["KEY", "BlendPreferences", "NotifyChoices", "get", "in_quiet_hours", "update"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class NotifyChoices(_Strict):
    """Which Blend notifications a person gets; also each Blend's own choices (``blend_members.notify``), where a kind
    left out (None there) follows the person's defaults."""

    invitation: bool = True
    member_joined: bool = False
    refreshed: bool = False
    discoveries: bool = True
    suggestion: bool = True
    shared_favorite: bool = True
    vote_result: bool = True
    compatibility: bool = True
    recap: bool = True
    available: bool = True
    expiring: bool = True
    problem: bool = True
    ownership: bool = True
    message: bool = True


assert tuple(NotifyChoices.model_fields) == tuple(registry.NOTIFICATION_KINDS)
assert all(
    getattr(NotifyChoices(), kind) is (kind not in registry.NOTIFICATIONS_OFF)
    for kind in registry.NOTIFICATION_KINDS
)


class BlendPreferences(_Strict):
    allow_invites: bool = True
    sharing: Sharing = Field(default_factory=Sharing)
    notify: NotifyChoices = Field(default_factory=NotifyChoices)
    quiet_hours: QuietHours = Field(default_factory=QuietHours)
    modules: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("modules")
    @classmethod
    def _modules(cls, value: list[str]) -> list[str]:
        if any(not v or len(v) > 64 for v in value):
            raise ValueError("module ids are 1 to 64 characters")
        return list(dict.fromkeys(value))


def _load(raw: Any) -> BlendPreferences:
    if not isinstance(raw, dict):
        return BlendPreferences()
    known = {k: v for k, v in raw.items() if k in BlendPreferences.model_fields}
    try:
        return BlendPreferences.model_validate(known)
    except ValidationError:
        kept: dict[str, Any] = {}
        for name, value in known.items():
            try:
                BlendPreferences.model_validate({name: value})
            except ValidationError:
                continue
            kept[name] = value
        return BlendPreferences.model_validate(kept)


def get(db: Session, user: User | uuid.UUID) -> BlendPreferences:
    """A person's Blend preferences (defaults when nothing is stored)."""
    row = db.get(UserPreferences, user.id if isinstance(user, User) else user)
    return _load((row.preferences or {}).get(KEY) if row is not None else None)


def update(db: Session, user: User, changes: dict[str, Any]) -> BlendPreferences:
    """Change some preferences (``sharing`` and ``notify`` switch by switch, anything else as a whole) and store them.
    Raises ValidationFailed with messages per field. No Blend changes: each one has the choices made when joining."""
    current = get(db, user).model_dump(mode="json")
    merged = {**current, **changes}
    for name in ("sharing", "notify"):
        if isinstance(changes.get(name), dict):
            merged[name] = {**current[name], **changes[name]}
    try:
        result = BlendPreferences.model_validate(merged)
    except ValidationError as exc:
        fields: dict[str, list[str]] = {}
        for err in exc.errors():
            name = ".".join(str(p) for p in err["loc"]) or "preferences"
            fields.setdefault(name, []).append(str(err["msg"]).removeprefix("Value error, "))
        raise ValidationFailed(fields) from exc
    row = db.get(UserPreferences, user.id)
    if row is None:
        row = UserPreferences(user_id=user.id)
        db.add(row)
        db.flush()
    row.preferences = {**(row.preferences or {}), KEY: result.model_dump(mode="json")}
    db.flush()
    if sorted(result.modules) != sorted(
        current["modules"]
    ):  # what a module said about them comes or goes with it
        from sonara.services.blend import taste

        taste.mark_stale(db, user.id)
        taste.ensure(db, [user.id])
    return result


def in_quiet_hours(db: Session, user: User | uuid.UUID, at: datetime | None = None) -> bool:
    """Whether ``at`` (now) falls in the person's Blend quiet hours, in their time zone."""
    from sonara.services.timemachine.notify import quiet_at
    from sonara.services.timemachine.preferences import zone

    quiet = get(db, user).quiet_hours
    return quiet.enabled and quiet_at(quiet, (at or utcnow()).astimezone(zone(db, user)).time())
