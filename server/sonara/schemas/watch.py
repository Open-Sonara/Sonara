"""Request bodies of Sonara Watch's routes (Phase 37). Responses are the services' dataclasses encoded as JSON
(``api/watch_common.out``); their shapes are in ``services/watch/types.py`` and each module, and in ``docs/API.md``.
Names follow ``Watch<Thing>In`` (``WatchOut`` is Quality's)."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import Field, model_validator

from sonara.schemas.collections import AcquisitionMode, MonitorIn, Monitoring, MonitorPatch, ReleaseMonitorIn
from sonara.schemas.common import Schema, UTCDateTime

TargetKindIn = Literal["label", "composition", "credit_role", "channel", "feed", "search", "module"]


class WatchPreferencesIn(Schema):
    """``PUT /watch/preferences``: any subset; a field given replaces the stored one (nested objects as a whole)."""

    regions: list[str] | None = Field(default=None, max_length=30)
    languages: list[str] | None = Field(default=None, max_length=20)
    reminders: bool | None = None
    reminder_offsets: list[int] | None = Field(default=None, max_length=5)
    quiet_hours: dict[str, Any] | None = None
    personalization: bool | None = None
    default_sort: Literal["chronological", "relevance"] | None = None
    default_profile_id: uuid.UUID | None = None
    radar: dict[str, Any] | None = None
    generated_playlists: dict[str, bool] | None = None
    calendar: dict[str, Any] | None = None
    relevance_weights: dict[str, float] | None = None
    events: dict[str, bool] | None = None


class WatchFollowIn(Schema):
    """``POST /watch/artists``: follow (and optionally monitor) an artist by library id, MusicBrainz id or a
    provider's id; ``name`` is required without a library artist."""

    artist_id: uuid.UUID | None = None
    musicbrainz_artist_id: uuid.UUID | None = None
    provider: str | None = Field(default=None, max_length=24)
    external_id: str | None = Field(default=None, max_length=200)
    name: str | None = Field(default=None, min_length=1, max_length=300)
    follow: bool = True
    monitor: MonitorIn | None = None  # given: monitor too (collections.use)

    @model_validator(mode="after")
    def _identity(self) -> WatchFollowIn:
        if (
            self.artist_id is None
            and self.musicbrainz_artist_id is None
            and not (self.provider and self.external_id)
        ):
            raise ValueError("give artist_id, musicbrainz_artist_id, or provider with external_id")
        if self.artist_id is None and not self.name:
            raise ValueError("name is required for an artist outside the library")
        if not self.follow and self.monitor is None:
            raise ValueError("follow, monitor, or both")
        return self


class WatchFollowPatch(Schema):
    """``PATCH /watch/artists/{follow_id}``."""

    followed: bool | None = None
    notify: bool | None = None
    monitoring: MonitorPatch | None = None  # mode "disabled" stops monitoring


class WatchReleaseMonitorIn(ReleaseMonitorIn):
    """``POST /watch/releases/{id}/monitor`` (any release group, owned or not)."""


class WatchTargetIn(Schema):
    """``POST /watch/targets``. ``subject`` and ``filters`` are kind-specific (``docs/API.md``)."""

    kind: TargetKindIn
    subject: dict[str, Any] = Field(default_factory=dict)
    filters: dict[str, Any] = Field(default_factory=dict)
    name: str | None = Field(default=None, min_length=1, max_length=300)
    module_type: str | None = Field(default=None, max_length=120)
    profile_id: uuid.UUID | None = None
    overrides: dict[str, Any] = Field(default_factory=dict)
    monitoring: Monitoring = "future"
    acquisition_mode: AcquisitionMode = "disabled"
    priority: int = Field(default=0, ge=-100, le=100)

    @model_validator(mode="after")
    def _module(self) -> WatchTargetIn:
        if (self.kind == "module") != (self.module_type is not None):
            raise ValueError("module_type is given for kind module, and only then")
        return self


class WatchTargetPatch(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=300)
    filters: dict[str, Any] | None = None
    profile_id: uuid.UUID | None = None
    overrides: dict[str, Any] | None = None
    monitoring: Monitoring | None = None
    acquisition_mode: AcquisitionMode | None = None
    priority: int | None = Field(default=None, ge=-100, le=100)


class WatchReminderIn(Schema):
    release_group_id: uuid.UUID
    offsets: list[int] | None = Field(default=None, max_length=5)  # days before; None: your defaults

    @model_validator(mode="after")
    def _offsets(self) -> WatchReminderIn:
        if self.offsets is not None and any(not 0 <= d <= 365 for d in self.offsets):
            raise ValueError("each reminder between 0 and 365 days before")
        return self


class WatchCalendarFeedIn(Schema):
    name: str = Field(min_length=1, max_length=100)
    filters: dict[str, Any] = Field(default_factory=dict)


class WatchSnoozeIn(Schema):
    until: UTCDateTime


class WatchInboxActionIn(Schema):
    """``POST /watch/discoveries/{item_key}/approve`` (and other actions through ``/actions``)."""

    params: dict[str, Any] = Field(default_factory=dict)


class WatchInboxBulkIn(Schema):
    item_keys: list[str] = Field(min_length=1, max_length=100)
    action: str = Field(min_length=1, max_length=32)
    params: dict[str, Any] = Field(default_factory=dict)
    snooze_until: datetime | None = None


class WatchVideoActionIn(Schema):
    action: Literal["link", "unlink", "wishlist", "acquire", "dismiss"]
    params: dict[str, Any] = Field(default_factory=dict)


class WatchPlaylistPatch(Schema):
    notify_changes: bool | None = None
    acquisition_mode: Literal["none", "manual_approval", "wishlist", "automatic"] | None = None
    discovery_playlist: bool | None = None
    playlist_id: uuid.UUID | None = None


class WatchGeneratedPlaylistIn(Schema):
    enabled: bool
    keep: bool = True  # turning off: keep it as an ordinary smart playlist
    refresh_hours: int | None = Field(default=None, ge=1, le=720)
    distinct_recordings: bool | None = None  # WD: false lists every copy of a recording (None: unchanged)


class WatchProfileCopyIn(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=100)


__all__ = [
    "WatchCalendarFeedIn",
    "WatchFollowIn",
    "WatchFollowPatch",
    "WatchGeneratedPlaylistIn",
    "WatchInboxActionIn",
    "WatchInboxBulkIn",
    "WatchPlaylistPatch",
    "WatchPreferencesIn",
    "WatchProfileCopyIn",
    "WatchReleaseMonitorIn",
    "WatchReminderIn",
    "WatchSnoozeIn",
    "WatchTargetIn",
    "WatchTargetPatch",
    "WatchVideoActionIn",
]
