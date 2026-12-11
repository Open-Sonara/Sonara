"""Request and response shapes of the storage jobs API: routing rules, migrations, replication, copies, restores and
integrity checks (contract §13 "Jobs"; docs/API.md, "Storage")."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from sonara.schemas.common import UTCDateTime

Action = Literal["place", "replicate", "migrate"]
RoutableType = Literal["audio", "lossless", "archived", "video", "album_artwork", "artist_artwork", "backups",
                       "acquisition_temp", "transcode_cache", "audio_backups"]  # fmt: skip
Role = Literal["secondary", "backup", "replica"]
Schedule = Literal["on_import", "hourly", "daily", "weekly"]
VerifyMode = Literal["checksum", "size"]
JobState = Literal["estimating", "ready", "scheduled", "running", "pausing", "paused", "completed",
                   "completed_with_errors", "failed", "cancelled", "rolling_back", "rolled_back"]  # fmt: skip
ItemState = Literal[
    "pending", "copying", "verifying", "switching", "done", "skipped", "failed", "rolled_back"
]
IntegrityResult = Literal["ok", "mismatch", "missing", "error", "skipped"]


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _Out(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- briefs -------------------------------------------------------------------------------------------------------


class Named(_Out):
    id: uuid.UUID
    name: str


class TieredLocation(_Out):
    id: uuid.UUID
    name: str
    tier: str


class TrackBrief(_Out):
    id: uuid.UUID
    title: str
    artists: list[str]


class Person(_Out):
    id: uuid.UUID
    display_name: str


# --- rules --------------------------------------------------------------------------------------------------------


class RuleOptions(_In):
    delete_source: bool | None = None
    verify: VerifyMode | None = None


class RuleIn(_In):
    name: str = Field(min_length=1, max_length=200)
    enabled: bool = True
    priority: int = Field(default=100, ge=-100_000, le=100_000)
    action: Action
    content_type: RoutableType
    conditions: dict[str, Any] | None = None
    location_id: uuid.UUID
    role: Role | None = None
    schedule: Schedule | None = None
    options: RuleOptions = Field(default_factory=RuleOptions)


class RulePatch(_In):
    name: str | None = Field(default=None, min_length=1, max_length=200)
    enabled: bool | None = None
    priority: int | None = Field(default=None, ge=-100_000, le=100_000)
    action: Action | None = None
    content_type: RoutableType | None = None
    conditions: dict[str, Any] | None = None
    location_id: uuid.UUID | None = None
    role: Role | None = None
    schedule: Schedule | None = None
    options: RuleOptions | None = None


class RuleOut(_Out):
    id: uuid.UUID
    name: str
    enabled: bool
    priority: int
    action: Action
    content_type: str
    conditions: dict[str, Any] | None
    location: TieredLocation | None
    role: str | None
    schedule: str | None
    options: dict[str, Any]
    last_run_at: UTCDateTime | None
    created_at: UTCDateTime


class RulePreviewIn(_In):
    rule: RuleIn | None = None
    rule_id: uuid.UUID | None = None


class Place(_Out):
    """A location, or the videos folder (``id`` null)."""

    id: uuid.UUID | None
    name: str


class PreviewSample(_Out):
    track: TrackBrief | None
    from_: Place | None = Field(alias="from", serialization_alias="from")

    model_config = ConfigDict(extra="forbid", populate_by_name=True)


class RulePreviewOut(_Out):
    matches: int
    bytes: int
    sample: list[PreviewSample]


class RuleRunOut(_Out):
    job_id: uuid.UUID
    kind: Literal["migration", "replication"]


class FieldOut(BaseModel):
    id: str
    label: str
    type: str
    ops: list[str]
    help: str | None = None
    options: list[dict[str, str]] | None = None


# --- jobs ---------------------------------------------------------------------------------------------------------


class MigrationIn(_In):
    name: str | None = Field(default=None, max_length=200)
    selection: dict[str, Any]
    destination_location_id: uuid.UUID
    delete_source: bool = False
    verify: VerifyMode = "checksum"
    schedule_at: datetime | None = None
    # Phase 34: start when the next billing period begins (instead of schedule_at)
    defer_to_next_billing_period: bool = False


class ReplicationIn(_In):
    name: str | None = Field(default=None, max_length=200)
    selection: dict[str, Any]
    destination_location_id: uuid.UUID
    role: Role = "replica"
    verify: VerifyMode = "checksum"
    schedule_at: datetime | None = None
    defer_to_next_billing_period: bool = False


class _JobOut(_Out):
    id: uuid.UUID
    name: str | None
    state: JobState
    selection: dict[str, Any]
    destination: TieredLocation | None
    verify: VerifyMode
    schedule_at: UTCDateTime | None
    trigger: str
    rule: Named | None
    items_total: int
    items_done: int
    items_failed: int
    items_skipped: int
    bytes_total: int
    bytes_done: int
    estimate: dict[str, Any] | None
    error: str | None
    created_by: Person | None
    started_at: UTCDateTime | None
    finished_at: UTCDateTime | None
    created_at: UTCDateTime


class MigrationJobOut(_JobOut):
    delete_source: bool
    rollbackable: int = 0


class ReplicationJobOut(_JobOut):
    role: Role


class VideoBrief(_Out):
    id: uuid.UUID
    title: str


class JobItemOut(_Out):
    id: uuid.UUID
    asset_type: str
    track: TrackBrief | None
    video: VideoBrief | None = None
    source: Named | None
    source_key: str
    dest: Named | None
    dest_key: str | None
    size_bytes: int | None
    state: ItemState
    attempts: int
    error: str | None
    started_at: UTCDateTime | None
    finished_at: UTCDateTime | None


# --- copies, restores, integrity ----------------------------------------------------------------------------------


class CopyPatch(_In):
    preferred_for_streaming: bool


class RestoreIn(_In):
    days: int = Field(default=7, ge=1, le=365)


class VerifyIn(_In):
    selection: dict[str, Any] | None = None
    location_id: uuid.UUID | None = None
    sample: int | None = Field(default=None, ge=1, le=100_000)


class QueuedOut(_Out):
    queued: int


class IntegrityCheckOut(_Out):
    id: uuid.UUID
    asset_type: str
    track: TrackBrief | None
    location: Named | None
    object_key: str
    method: str
    result: IntegrityResult
    detail: str | None
    checked_at: UTCDateTime


class IntegritySummaryOut(_Out):
    checked_7d: int
    failed_7d: int
    last_checked_at: UTCDateTime | None


# --- background transfers (Phase 34) ------------------------------------------------------------------------------

TransferKind = Literal["replication", "migration", "scanning", "metadata", "fingerprinting", "analysis", "backups",
                       "restores", "cache_warming"]  # fmt: skip


class BackgroundPauseIn(_In):
    kinds: list[TransferKind] | None = Field(default=None, max_length=9)
    until: UTCDateTime | None = None
    until_next_billing_period: bool = False
    reason: str = Field(default="", max_length=300)


class BackgroundResumeIn(_In):
    kinds: list[TransferKind] | None = Field(default=None, max_length=9)


class BackgroundKindOut(_Out):
    kind: TransferKind
    label: str
    options: list[str]
    limits: dict[str, Any]
    blocked: str | None
    in_window: bool


class BackgroundPauseOut(_Out):
    kind: str
    until: str | None
    reason: str
    at: str | None


class BackgroundStatusOut(_Out):
    enabled: bool
    timezone: str
    total_mbps: float | None
    kinds: list[BackgroundKindOut]
    pauses: list[BackgroundPauseOut]
    remote_streams: int | None
    waiting_jobs: int
    next_billing_period: str


class ResumedOut(_Out):
    resumed: int
