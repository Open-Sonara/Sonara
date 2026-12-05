"""A person's Sonara Watch preferences (``user_preferences.preferences["watch"]``, a server-managed key: only
``PUT /watch/preferences`` writes it, ``PUT /me/preferences`` keeps it).

Regions (ISO 3166-1 alpha-2) come first in a release's availability by region (after a profile's regions,
``availability.preferred_regions``); ``languages`` (ISO 639) is kept and validated so older saves stay readable, but
nothing uses it and no screen offers it; reminders and
their offsets (None: the server's ``watch.reminder_offsets_days``); quiet hours in the person's own time zone (they
defer webhooks and module delivery only; in-app notifications are still written); personalization (off: no
listening-based relevance inputs or reasons); the Discovery Inbox's default sort; the default monitoring profile
(the precedence's "person default", decisions); Release Radar's settings (None: the server's ``watch.radar_*``);
which generated playlists to keep; calendar view defaults; relevance weights; which Watch notifications to get.

Stored values are re-validated on read; a value that no longer validates falls back to its default instead of
failing the page.
"""

from __future__ import annotations

import re
import uuid
from datetime import datetime, time
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from sonara.core.errors import ValidationFailed
from sonara.models import CollectionProfile, User, UserPreferences
from sonara.services.watch import clock

KEY = "watch"
REGION = re.compile(r"^[A-Z]{2}$")  # ISO 3166-1 alpha-2 (MusicBrainz's XW worldwide and XE Europe fit too)
LANGUAGE = re.compile(r"^[a-z]{2,3}$")  # ISO 639-1 or 639-3
CLOCK_TIME = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
MAX_REGIONS, MAX_LANGUAGES = 30, 20
# Generated playlists Watch can keep for a person (smart_playlists.generator; WD builds them)
GENERATED_PLAYLISTS = ("release_radar", "new_releases", "followed_artists", "monitored_artists", "this_week",
                       "this_month", "recently_added_releases", "new_covers", "new_remixes", "new_nightcore",
                       "newly_available_originals", "newly_completed_albums", "older_discoveries",
                       "unplayed_new_music")  # fmt: skip
# Relevance inputs a person may weigh (0 ignores one; WD's scorer, §53.27). Listening-based ones are ignored while
# personalization is off.
RELEVANCE_FACTORS = ("artist_affinity", "listening_frequency", "favourites", "genres", "version_preferences",
                     "recency", "monitoring_priority", "match_confidence", "collection_requirements",
                     "source_reliability", "audio_quality", "storage_availability")  # fmt: skip
LISTENING_FACTORS = ("artist_affinity", "listening_frequency", "favourites", "genres", "version_preferences")
# Watch notifications a person may turn off one by one (WN; all on by default)
NOTIFY_EVENTS = ("release_announced", "release_date_changed", "release_delayed", "release_cancelled",
                 "release_day", "release_available", "reminder", "discovery", "collaboration", "music_video",
                 "playlist_changed", "monitoring_problem")  # fmt: skip


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QuietHours(_Strict):
    """Webhooks and module deliveries of Watch notifications wait until ``end`` (the person's time zone);
    ``start`` after ``end`` spans midnight."""

    enabled: bool = False
    start: str = "22:00"
    end: str = "07:00"

    @field_validator("start", "end")
    @classmethod
    def _time(cls, value: str) -> str:
        if not CLOCK_TIME.fullmatch(value):
            raise ValueError("a time like 22:00")
        return value


class RadarPreferences(_Strict):
    """Release Radar (a generated smart playlist, off until the person turns it on). None: the server's default."""

    enabled: bool = False
    size: int | None = Field(default=None, ge=10, le=500)
    age_days: int | None = Field(default=None, ge=1, le=90)
    refresh_hours: int | None = Field(default=None, ge=1, le=168)
    max_per_artist: int = Field(default=3, ge=1, le=50)
    explicit: bool = True
    owned_only: bool = True
    include_suggestions: bool = True  # shown beside the playlist, never as entries
    exclude_played: bool = False
    snapshots: bool = False  # weekly archive playlists
    snapshot_weeks: int | None = Field(default=None, ge=1, le=104)


class CalendarPreferences(_Strict):
    view: Literal["month", "week", "agenda", "timeline"] = "month"
    week_starts: Literal["monday", "sunday"] = "monday"
    show_provisional: bool = True  # month and year dates in "Sometime in …" bands
    include_videos: bool = False  # music videos by discovery date
    followed_only: bool = False


class WatchPreferences(_Strict):
    regions: list[str] = Field(default_factory=list, max_length=MAX_REGIONS)
    languages: list[str] = Field(default_factory=list, max_length=MAX_LANGUAGES)  # stored, not used
    reminders: bool = True
    reminder_offsets: list[int] | None = Field(default=None, max_length=5)
    quiet_hours: QuietHours = Field(default_factory=QuietHours)
    personalization: bool = True
    default_sort: Literal["chronological", "relevance"] = "chronological"
    default_profile_id: uuid.UUID | None = None
    radar: RadarPreferences = Field(default_factory=RadarPreferences)
    generated_playlists: dict[str, bool] = Field(default_factory=dict)
    calendar: CalendarPreferences = Field(default_factory=CalendarPreferences)
    relevance_weights: dict[str, float] = Field(default_factory=dict)
    events: dict[str, bool] = Field(default_factory=dict)

    @field_validator("regions")
    @classmethod
    def _regions(cls, value: list[str]) -> list[str]:
        out = [v.strip().upper() for v in value]
        bad = [v for v in out if not REGION.fullmatch(v)]
        if bad:
            raise ValueError(f"two-letter country codes (ISO 3166-1), not {', '.join(bad[:3])}")
        return list(dict.fromkeys(out))

    @field_validator("languages")
    @classmethod
    def _languages(cls, value: list[str]) -> list[str]:
        out = [v.strip().lower() for v in value]
        bad = [v for v in out if not LANGUAGE.fullmatch(v)]
        if bad:
            raise ValueError(f"language codes (ISO 639), not {', '.join(bad[:3])}")
        return list(dict.fromkeys(out))

    @field_validator("reminder_offsets")
    @classmethod
    def _offsets(cls, value: list[int] | None) -> list[int] | None:
        if value is None:
            return None
        if any(not 0 <= d <= 365 for d in value):
            raise ValueError("each reminder between 0 and 365 days before")
        return sorted(set(value), reverse=True)

    @field_validator("generated_playlists")
    @classmethod
    def _generated(cls, value: dict[str, bool]) -> dict[str, bool]:
        unknown = [k for k in value if k not in GENERATED_PLAYLISTS]
        if unknown:
            raise ValueError(f"unknown generated playlists: {', '.join(unknown[:5])}")
        return value

    @field_validator("relevance_weights")
    @classmethod
    def _weights(cls, value: dict[str, float]) -> dict[str, float]:
        unknown = [k for k in value if k not in RELEVANCE_FACTORS]
        if unknown:
            raise ValueError(f"unknown relevance factors: {', '.join(unknown[:5])}")
        if any(not 0 <= w <= 5 for w in value.values()):
            raise ValueError("weights between 0 and 5")
        return value

    @field_validator("events")
    @classmethod
    def _events(cls, value: dict[str, bool]) -> dict[str, bool]:
        unknown = [k for k in value if k not in NOTIFY_EVENTS]
        if unknown:
            raise ValueError(f"unknown notifications: {', '.join(unknown[:5])}")
        return value


def _load(raw: Any) -> WatchPreferences:
    """Stored preferences, field by field: what no longer validates falls back to its default."""
    if not isinstance(raw, dict):
        return WatchPreferences()
    known = {k: v for k, v in raw.items() if k in WatchPreferences.model_fields}
    try:
        return WatchPreferences.model_validate(known)
    except ValidationError:
        kept: dict[str, Any] = {}
        for name, value in known.items():
            try:
                WatchPreferences.model_validate({name: value})
            except ValidationError:
                continue
            kept[name] = value
        return WatchPreferences.model_validate(kept)


def get(db: Session, user: User | uuid.UUID) -> WatchPreferences:
    """A person's Watch preferences (defaults when nothing is stored)."""
    user_id = user.id if isinstance(user, User) else user
    row = db.get(UserPreferences, user_id)
    return _load((row.preferences or {}).get(KEY) if row is not None else None)


def _check_profile(db: Session, user: User, profile_id: uuid.UUID) -> None:
    usable = db.scalar(select(CollectionProfile.id).where(
        CollectionProfile.id == profile_id,
        or_(CollectionProfile.owner_id == user.id, CollectionProfile.scope == "system"),
    ))  # fmt: skip
    if usable is None:
        raise ValidationFailed({"default_profile_id": ["choose one of your profiles or an official one"]})


def update(db: Session, user: User, changes: dict[str, Any]) -> WatchPreferences:
    """Change some preferences (a field given replaces the stored one; nested objects as a whole) and store them.
    Raises ValidationFailed with per-field messages. A new default monitoring profile re-resolves the person's
    monitored artists (``collections.monitoring.reresolve``), so what they monitor follows it at once."""
    before = get(db, user)
    current = before.model_dump(mode="json")
    try:
        merged = WatchPreferences.model_validate({**current, **changes})
    except ValidationError as exc:
        fields: dict[str, list[str]] = {}
        for err in exc.errors():
            name = ".".join(str(p) for p in err["loc"]) or "preferences"
            fields.setdefault(name, []).append(str(err["msg"]))
        raise ValidationFailed(fields) from exc
    profile_changed = merged.default_profile_id != before.default_profile_id
    if merged.default_profile_id is not None and profile_changed:
        _check_profile(db, user, merged.default_profile_id)
    row = db.get(UserPreferences, user.id)
    if row is None:
        row = UserPreferences(user_id=user.id)
        db.add(row)
        db.flush()
    row.preferences = {**(row.preferences or {}), KEY: merged.model_dump(mode="json")}
    db.flush()
    if profile_changed:
        from sonara.services.collections import monitoring

        monitoring.reresolve(db, user)
    return merged


def save(db: Session, user: User, changes: dict[str, Any]) -> WatchPreferences:
    """``PUT /watch/preferences``: :func:`update`, then bring what the changed preferences govern in line at once:
    Release Radar (``radar.ensure``: built or rebuilt while on; turned off, its playlist stays as an ordinary smart
    playlist) and the other generated playlists (``generated.reconcile``: the ones turned on are created, the ones
    turned off stay as ordinary smart playlists). Nothing is deleted here; the playlists' own switches
    (``PUT /watch/playlists/generated/{key}``) can delete one."""
    before = get(db, user)
    prefs = update(db, user, changes)
    if prefs.generated_playlists != before.generated_playlists:
        from sonara.services.watch import generated

        generated.reconcile(db, user)
    if prefs.radar != before.radar or prefs.personalization != before.personalization:
        from sonara.services.watch import radar

        radar.ensure(db, user, prefs)
    return prefs


def reminder_offsets(db: Session, user: User | uuid.UUID) -> list[int]:
    """The person's reminder offsets in days (largest first), or the server's when they didn't choose; empty when
    they turned reminders off."""
    prefs = get(db, user)
    if not prefs.reminders:
        return []
    if prefs.reminder_offsets is not None:
        return list(prefs.reminder_offsets)
    from sonara.services.watch.base import settings

    return list(settings(db).reminder_offsets_days)


def wants(prefs: WatchPreferences, event: str) -> bool:
    """Whether the person wants a Watch notification kind (:data:`NOTIFY_EVENTS`; unknown kinds: yes)."""
    return prefs.events.get(event, True)


def _parse(value: str) -> time:
    hours, minutes = value.split(":")
    return time(int(hours), int(minutes))


def in_quiet_hours(db: Session, user: User | uuid.UUID, at: datetime | None = None) -> bool:
    """Whether ``at`` (default: now) falls in the person's quiet hours, in their time zone. A window whose start
    equals its end is empty."""
    prefs = get(db, user).quiet_hours
    if not prefs.enabled:
        return False
    local = clock.in_zone(at or clock.now(), clock.zone_for(db, user)).time().replace(second=0, microsecond=0)
    start, end = _parse(prefs.start), _parse(prefs.end)
    if start == end:
        return False
    if start < end:
        return start <= local < end
    return local >= start or local < end


__all__ = [
    "GENERATED_PLAYLISTS",
    "KEY",
    "LISTENING_FACTORS",
    "NOTIFY_EVENTS",
    "RELEVANCE_FACTORS",
    "CalendarPreferences",
    "QuietHours",
    "RadarPreferences",
    "WatchPreferences",
    "get",
    "in_quiet_hours",
    "reminder_offsets",
    "save",
    "update",
    "wants",
]
