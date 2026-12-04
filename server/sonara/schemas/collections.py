"""Request and response bodies of Sonara Collections (Phase 35). Builders add fields additively."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field, model_validator

from sonara.schemas.common import Schema, UTCDateTime

Monitoring = Literal[
    "disabled", "manual", "selected", "studio", "existing", "future", "full", "completionist", "custom"
]
AcquisitionMode = Literal["disabled", "suggest", "ask", "wishlist", "auto"]


class CollectionIn(Schema):
    kind: str = Field(min_length=1, max_length=64)
    name: str = Field(min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    scope: Literal["personal", "system"] = "personal"
    definition: dict[str, Any] = Field(default_factory=dict)
    profile_id: uuid.UUID | None = None
    monitoring: Monitoring = "disabled"
    acquisition_mode: AcquisitionMode = "disabled"
    artwork_url: str | None = Field(default=None, max_length=2000, pattern=r"^https://")


class CollectionPatch(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    description: str | None = Field(default=None, max_length=5000)
    definition: dict[str, Any] | None = None
    profile_id: uuid.UUID | None = None
    monitoring: Monitoring | None = None
    acquisition_mode: AcquisitionMode | None = None
    artwork_url: str | None = Field(default=None, max_length=2000, pattern=r"^https://")


class CollectionStats(Schema):
    eligible: int
    satisfied: int
    owned: int
    playable: int
    quality_ok: int
    replicated: int
    unverified: int
    missing: int
    excluded: int
    completion: float | None  # null: not applicable (nothing eligible)
    provisional: bool
    extra: dict[str, Any] = Field(default_factory=dict)
    computed_at: str | None = None


class CollectionOut(Schema):
    id: uuid.UUID
    kind: str
    name: str
    description: str | None
    scope: Literal["personal", "shared", "system"]
    owner_id: uuid.UUID | None
    owner_name: str | None = None
    access: Literal["owner", "manage", "edit", "view"]
    state: Literal["active", "paused", "archived"]
    state_changed_at: UTCDateTime | None
    definition: dict[str, Any]
    artist_id: uuid.UUID | None
    album_id: uuid.UUID | None
    release_group_id: uuid.UUID | None
    edition_id: uuid.UUID | None
    profile_id: uuid.UUID | None
    monitoring: Monitoring
    acquisition_mode: AcquisitionMode
    artwork_id: uuid.UUID | None
    artwork_url: str | None
    origin: str
    needs_review: bool
    stats: CollectionStats
    refreshed_at: UTCDateTime | None
    created_at: UTCDateTime
    updated_at: UTCDateTime


class CollectionPage(Schema):
    items: list[CollectionOut]
    next_cursor: str | None = None


class CollectionDeleted(Schema):
    id: uuid.UUID
    name: str
    requirements_removed: int
    media_removed: int  # always 0: deleting a definition never deletes media


class CollectionConfig(Schema):
    enabled: bool
    monitoring_enabled: bool
    auto_acquire_enabled: bool
    enrollment_enabled: bool
    max_collections_per_user: int


class JobOut(Schema):
    id: uuid.UUID
    kind: str
    collection_id: uuid.UUID | None
    state: Literal["queued", "running", "ready", "completed", "failed", "cancelled"]
    progress: float | None
    params: dict[str, Any]
    result: dict[str, Any]
    error: str | None
    expires_at: UTCDateTime | None
    created_at: UTCDateTime
    started_at: UTCDateTime | None
    finished_at: UTCDateTime | None


class RequirementItemIn(Schema):
    track_id: uuid.UUID | None = None
    external_recording_id: uuid.UUID | None = None
    musicbrainz_recording_id: uuid.UUID | None = None
    isrc: str | None = Field(default=None, max_length=15)
    edition_track_id: uuid.UUID | None = None
    composition_id: uuid.UUID | None = None
    versions: list[str] = Field(default_factory=list, max_length=8)
    title: str | None = Field(default=None, max_length=500)
    artist: str | None = Field(default=None, max_length=500)
    version_constraint: dict[str, Any] = Field(default_factory=dict)
    quality_constraint: dict[str, Any] = Field(default_factory=dict)


class RequirementsIn(Schema):
    items: list[RequirementItemIn] = Field(min_length=1, max_length=500)


class RequirementActionIn(Schema):
    requirement_ids: list[uuid.UUID] = Field(min_length=1, max_length=500)
    action: Literal["exclude", "ignore", "restore"]
    reason: str | None = Field(default=None, max_length=64)


class PreviewIn(Schema):
    requirement_ids: list[uuid.UUID] | None = Field(default=None, max_length=10_000)
    include_replication: bool = True


class CompleteIn(Schema):
    preview_job_id: uuid.UUID | None = None
    requirement_ids: list[uuid.UUID] | None = Field(default=None, max_length=10_000)


class ReplicateIn(Schema):
    location_id: uuid.UUID
    options: dict[str, Any] = Field(default_factory=dict)


class ShareIn(Schema):
    user_id: uuid.UUID | None = None
    role: str | None = Field(default=None, max_length=32)
    access: Literal["view", "edit"]


class SharesIn(Schema):
    shares: list[ShareIn] = Field(max_length=100)


class CleanupIn(Schema):
    preview_job_id: uuid.UUID
    track_ids: list[uuid.UUID] = Field(min_length=1, max_length=10_000)
    confirm: Literal[True]


class MonitorIn(Schema):
    mode: Monitoring | None = None  # left out: inherited (the profile, your library defaults, the server)
    profile_id: uuid.UUID | None = None
    release_types: list[str] | None = Field(default=None, max_length=20)
    existing: bool | None = None
    future: bool | None = None
    alternatives: bool | None = None
    videos: bool | None = None
    acquisition_mode: AcquisitionMode | None = None
    notify: bool | None = None


class MonitorPatch(Schema):
    mode: Monitoring | None = None
    profile_id: uuid.UUID | None = None
    release_types: list[str] | None = Field(default=None, max_length=20)
    existing: bool | None = None
    future: bool | None = None
    alternatives: bool | None = None
    videos: bool | None = None
    acquisition_mode: AcquisitionMode | None = None
    notify: bool | None = None


class ReleaseMonitorIn(Schema):
    preferred_edition_id: uuid.UUID | None = None
    mode: Monitoring = "selected"
    acquisition_mode: AcquisitionMode | None = None
    profile_id: uuid.UUID | None = None


class ProfileIn(Schema):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    scope: Literal["personal", "system"] = "personal"
    settings: dict[str, Any] = Field(default_factory=dict)


class ProfilePatch(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=2000)
    settings: dict[str, Any] | None = None
    reviewed: bool | None = None  # true: an imported profile was reviewed (clears needs_review)


class ProfileApplyIn(Schema):
    artist_ids: list[uuid.UUID] = Field(default_factory=list, max_length=500)
    album_ids: list[uuid.UUID] = Field(default_factory=list, max_length=500)
    collection_ids: list[uuid.UUID] = Field(default_factory=list, max_length=500)
    library: bool = False


class PortableIn(Schema):
    """A collection file (``content``, also template kind ``collection``), or (Phase 35 B5) a playlist file's text
    (``text`` with its ``filename``: CSV, M3U, plain text, Spotify or Sonara playlist JSON) or a link to a service's
    playlist or album (``url``). Exactly one of the three."""

    content: dict[str, Any] | None = None
    text: str | None = Field(default=None, max_length=10 * 1024 * 1024)
    filename: str | None = Field(default=None, max_length=255)
    url: str | None = Field(default=None, max_length=2000)
    name: str | None = Field(default=None, max_length=200)

    @model_validator(mode="after")
    def _one_source(self) -> PortableIn:
        given = [v for v in (self.content, self.text, self.url) if v is not None]
        if len(given) != 1:
            raise ValueError(
                "send one of content (a collection file), text (a playlist file) or url (a link)"
            )
        return self


class MatchIn(Schema):
    identity_key: str = Field(min_length=3, max_length=200)
    track_id: uuid.UUID
    requirement_id: uuid.UUID | None = None


class MissingActionIn(Schema):
    ids: list[uuid.UUID] = Field(min_length=1, max_length=100)
    action: Literal["search", "acquire", "approve", "reject", "ignore", "restore", "wishlist"]


class MissingPatch(Schema):
    priority_override: int | None = Field(default=None, ge=-100, le=100)
