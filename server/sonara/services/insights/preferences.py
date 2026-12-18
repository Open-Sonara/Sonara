"""A person's Insights preferences (``user_preferences.preferences["insights"]``, a server-managed key: only
``PUT /insights/preferences`` writes it, ``PUT /me/preferences`` keeps it).

``enabled`` (off: Insights is hidden for this person; plays are still recorded), ``default_period`` (what pages open
with), ``diversity_score`` (opt-in), ``achievements`` and ``achievement_notifications`` (opt-in), ``record_outcomes``
(remember which recommendations were offered, shown and chosen), ``learn_from_outcomes`` (opt-in: let that steer later
recommendations), ``diagnostics`` (this person's players may report start-up time, stalls and errors, stored without
the person), ``device_names`` (keep the name of the device with each play), ``share_plays_with_services`` (modules and
scrobbling get plays even while Sonara's own history is off), ``quiet_hours`` (in the person's time zone),
``taste_since`` (the taste profile starts on this day; ``POST /insights/taste/reset``) and ``extensions`` (what modules may
be asked about this person, :class:`ExtensionChoice` by ``module:<id>:<key>``; changed only by
``services/insights/extensions.py``).

The gap that ends a listening session and the first day of the week are the Time Machine preferences
``session_gap_min`` and ``week_starts``, the time zone is ``user_preferences.timezone``: one value each for every page.
Stored values are validated again when read; what no longer validates falls back to its default.
"""

from __future__ import annotations

import uuid
from datetime import date, datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import User, UserPreferences
from sonara.services.timemachine.preferences import QuietHours

KEY = "insights"

__all__ = ["KEY", "ExtensionChoice", "InsightsPreferences", "get", "update"]

DefaultPeriod = Literal["last_7", "last_30", "last_90", "last_365", "week", "month", "year", "lifetime"]


class ExtensionChoice(BaseModel):
    """An extension of a module the person turned on: the totals about them it may have, and its settings. ``since``: what
    the module says is about this choice and the history from then on (``extensions.forget`` sets it anew)."""

    model_config = ConfigDict(extra="forbid")

    inputs: list[str] = Field(default_factory=list, max_length=8)
    settings: dict[str, Any] = Field(default_factory=dict)
    since: datetime


class InsightsPreferences(BaseModel):
    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    default_period: DefaultPeriod = "last_30"
    diversity_score: bool = False
    achievements: bool = True
    achievement_notifications: bool = False
    record_outcomes: bool = True
    learn_from_outcomes: bool = False
    diagnostics: bool = True
    device_names: bool = True
    share_plays_with_services: bool = False
    quiet_hours: QuietHours = Field(default_factory=QuietHours)
    taste_since: date | None = (
        None  # written by ``taste.profile.reset`` only: not in ``PUT /insights/preferences``
    )
    extensions: dict[str, ExtensionChoice] = Field(default_factory=dict)


def _load(raw: Any) -> InsightsPreferences:
    if not isinstance(raw, dict):
        return InsightsPreferences()
    known = {k: v for k, v in raw.items() if k in InsightsPreferences.model_fields}
    try:
        return InsightsPreferences.model_validate(known)
    except ValidationError:
        kept: dict[str, Any] = {}
        for name, value in known.items():
            try:
                InsightsPreferences.model_validate({name: value})
            except ValidationError:
                continue
            kept[name] = value
        return InsightsPreferences.model_validate(kept)


def get(db: Session, user: User | uuid.UUID) -> InsightsPreferences:
    """A person's Insights preferences (defaults when nothing is stored)."""
    row = db.get(UserPreferences, user.id if isinstance(user, User) else user)
    return _load((row.preferences or {}).get(KEY) if row is not None else None)


def update(db: Session, user: User, changes: dict[str, Any]) -> InsightsPreferences:
    """Change some preferences and store them. Raises ValidationFailed with messages per field."""
    current = get(db, user).model_dump(mode="json")
    try:
        result = InsightsPreferences.model_validate({**current, **changes})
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
    return result
