"""A person's Time Machine preferences (``user_preferences.preferences["timemachine"]``, a server-managed key: only
``PUT /timemachine/preferences`` writes it, ``PUT /me/preferences`` keeps it), decisions §14.

``enabled`` (false: Time Machine answers 409 ``timemachine_disabled`` for this person except these preferences,
deleting their Time Machine data and their own shares; data is kept), ``automated`` (On This Day highlights, daily events, dynamic playlist refreshes), ``notifications``
(opt-in: the notification category ``timemachine`` sends nothing until this is on), ``notify_hour`` (local hour of
the daily run), ``quiet_hours`` (in the person's time zone), ``on_this_day_window`` (days around a date for "nearby"
memories), ``session_gap_min`` (minutes between plays that split reconstructed sessions), ``hemisphere`` (seasons),
``week_starts`` (display only: weeks are ISO weeks), ``era_window`` (listening-era analysis windows), ``substitution``
(how historical lists play recordings: the played track, any file of it, or an approved related version; and whether
unavailable ones stay as references) and ``forgotten`` (the forgotten-favorites thresholds).

The person's time zone is ``user_preferences.timezone`` (:func:`zone_name`), not part of these preferences. Stored
values are re-validated on read; a value that no longer validates falls back to its default.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, time
from typing import Any, Literal
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import TimeMachineState, User, UserPreferences

KEY = "timemachine"
CLOCK_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
MAX_FORGOTTEN_PERIODS = 5

__all__ = [
    "KEY",
    "ForgottenPreferences",
    "QuietHours",
    "SubstitutionPreferences",
    "TimeMachinePreferences",
    "enabled_for",
    "get",
    "in_quiet_hours",
    "update",
    "zone",
    "zone_name",
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QuietHours(_Strict):
    """Time Machine notifications due inside the window wait until ``end`` (the person's time zone); ``start`` after
    ``end`` spans midnight; equal times make an empty window."""

    enabled: bool = False
    start: str = "22:00"
    end: str = "08:00"

    @field_validator("start", "end")
    @classmethod
    def _time(cls, value: str) -> str:
        if not CLOCK_TIME.fullmatch(value):
            raise ValueError("a time like 22:00")
        return value


class SubstitutionPreferences(_Strict):
    mode: Literal["exact", "equivalent", "related_approved"] = "equivalent"
    unavailable: Literal["reference", "skip"] = "reference"


class ForgottenPreferences(_Strict):
    min_plays: int = Field(default=10, ge=1, le=1000)
    min_days_since: int = Field(default=365, ge=30, le=3650)
    max_recent_plays: int = Field(default=0, ge=0, le=20)
    recent_days: int = Field(default=180, ge=30, le=1825)
    min_affinity: float = Field(default=0, ge=0, le=1)
    periods: list[str] = Field(default_factory=list, max_length=MAX_FORGOTTEN_PERIODS)

    @field_validator("periods")
    @classmethod
    def _periods(cls, value: list[str]) -> list[str]:
        from sonara.services.timemachine import periods as period_specs

        out = [v.strip() for v in value]
        for spec in out:
            period_specs.check_syntax(spec)  # raises ValueError with a plain message
        return list(dict.fromkeys(out))


class TimeMachinePreferences(_Strict):
    enabled: bool = True
    automated: bool = True
    notifications: bool = False
    notify_hour: int = Field(default=9, ge=0, le=23)
    quiet_hours: QuietHours = Field(default_factory=QuietHours)
    on_this_day_window: int = Field(default=3, ge=0, le=7)
    session_gap_min: int = Field(default=30, ge=5, le=240)
    hemisphere: Literal["north", "south"] = "north"
    week_starts: Literal["monday", "sunday"] = "monday"
    era_window: Literal["quarter", "half", "year"] = "quarter"
    substitution: SubstitutionPreferences = Field(default_factory=SubstitutionPreferences)
    forgotten: ForgottenPreferences = Field(default_factory=ForgottenPreferences)


def _load(raw: Any) -> TimeMachinePreferences:
    """Stored preferences, field by field: what no longer validates falls back to its default."""
    if not isinstance(raw, dict):
        return TimeMachinePreferences()
    known = {k: v for k, v in raw.items() if k in TimeMachinePreferences.model_fields}
    try:
        return TimeMachinePreferences.model_validate(known)
    except ValidationError:
        kept: dict[str, Any] = {}
        for name, value in known.items():
            try:
                TimeMachinePreferences.model_validate({name: value})
            except ValidationError:
                continue
            kept[name] = value
        return TimeMachinePreferences.model_validate(kept)


def _row(db: Session, user: User | uuid.UUID) -> UserPreferences | None:
    return db.get(UserPreferences, user.id if isinstance(user, User) else user)


def get(db: Session, user: User | uuid.UUID) -> TimeMachinePreferences:
    """A person's Time Machine preferences (defaults when nothing is stored)."""
    row = _row(db, user)
    return _load((row.preferences or {}).get(KEY) if row is not None else None)


def update(db: Session, user: User, changes: dict[str, Any]) -> TimeMachinePreferences:
    """Change some preferences (a field given replaces the stored one; nested objects as a whole) and store them.
    Raises ValidationFailed with per-field messages. Preferences apply at read time; only ``session_gap_min`` has a job
    split the stored sessions again (reads with the new gap work from raw plays until it's done)."""
    current = get(db, user).model_dump(mode="json")
    try:
        merged = TimeMachinePreferences.model_validate({**current, **changes})
    except ValidationError as exc:
        fields: dict[str, list[str]] = {}
        for err in exc.errors():
            name = ".".join(str(p) for p in err["loc"]) or "preferences"
            fields.setdefault(name, []).append(str(err["msg"]).removeprefix("Value error, "))
        raise ValidationFailed(fields) from exc
    row = _row(db, user)
    if row is None:
        row = UserPreferences(user_id=user.id)
        db.add(row)
        db.flush()
    row.preferences = {**(row.preferences or {}), KEY: merged.model_dump(mode="json")}
    db.flush()
    if merged.session_gap_min != current["session_gap_min"]:
        from sonara.services.timemachine import aggregates

        if db.get(TimeMachineState, user.id) is not None:
            aggregates.queue(
                db, user.id, origin="user", actor_id=user.id
            )  # the stored sessions are split again
    if merged.enabled != current["enabled"]:
        from sonara.services.blend import taste

        taste.mark_stale(
            db, user.id
        )  # Phase 42: taste profiles for Blends read Time Machine only while it's on
    return merged


def enabled_for(db: Session, user: User | uuid.UUID) -> bool:
    """Whether the person has Time Machine on (their own switch; the server switch is ``config.enabled``)."""
    return get(db, user).enabled


def zone_name(db: Session, user: User | uuid.UUID) -> str:
    """The person's time zone as an IANA name (``user_preferences.timezone``; ``UTC`` when unset or unknown)."""
    row = _row(db, user)
    name = row.timezone if row is not None else None
    if not name:
        return "UTC"
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return "UTC"
    return name


def zone(db: Session, user: User | uuid.UUID) -> ZoneInfo:
    """The person's time zone (UTC when unset or unknown)."""
    return ZoneInfo(zone_name(db, user))


def _parse(value: str) -> time:
    hours, minutes = value.split(":")
    return time(int(hours), int(minutes))


def in_quiet_hours(db: Session, user: User | uuid.UUID, at: datetime | None = None) -> bool:
    """Whether ``at`` (default: now) falls in the person's Time Machine quiet hours, in their time zone."""
    prefs = get(db, user).quiet_hours
    if not prefs.enabled:
        return False
    local = (at or utcnow()).astimezone(zone(db, user)).time().replace(second=0, microsecond=0)
    start, end = _parse(prefs.start), _parse(prefs.end)
    if start == end:
        return False
    if start < end:
        return start <= local < end
    return local >= start or local < end
