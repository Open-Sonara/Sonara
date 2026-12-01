"""Request and response shapes of transfer allowances and usage protection (Phase 34; ``/api/v1/storage/allowances``
and ``/api/v1/storage/protection``, docs/API.md "Storage" → "Allowances and usage protection")."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from sonara.schemas.common import UTCDateTime

Scope = Literal["installation", "role", "user", "device", "provider", "location", "library", "media_type"]
TrafficClass = Literal["interactive", "offline", "all"]
Period = Literal["day", "week", "month", "billing"]
ExhaustionAction = Literal[
    "prefer_local",
    "other_location",
    "reduce_quality",
    "force_proxy",
    "emergency",
    "require_approval",
    "block_cloud",
    "disable_prefetch",
    "block_offline",
    "restrict_video",
    "pause_background",
]
ProtectiveAction = Literal[
    "notify",
    "reduce_concurrency",
    "disable_prefetch",
    "suspend_cloud",
    "require_reauth",
    "force_proxy",
    "restrict_account",
]
MAX_BYTES = 10**17  # 100 PB


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class _AllowanceFields(_In):
    name: str = Field(min_length=1, max_length=100)
    enabled: bool = True
    scope: Scope
    scope_id: uuid.UUID | None = None
    media_type: Literal["audio", "video"] | None = None
    per_user: bool = False
    traffic_class: TrafficClass = "interactive"
    deliveries: Literal["cloud", "all"] = "cloud"
    period: Period = "month"
    transfer_bytes: int | None = Field(default=None, gt=0, le=MAX_BYTES)
    emergency_bytes: int | None = Field(default=None, gt=0, le=MAX_BYTES)
    requests_per_minute: int | None = Field(default=None, gt=0, le=1_000_000)
    requests_per_period: int | None = Field(default=None, gt=0, le=10**12)
    max_streams: int | None = Field(default=None, gt=0, le=1000)
    max_rate_kbps: int | None = Field(default=None, ge=64, le=10_000_000)
    low_percent: int = Field(default=20, ge=0, le=99)
    reduced_quality: Literal["high", "standard", "data_saver"] = "data_saver"
    actions: list[ExhaustionAction] = Field(
        default_factory=lambda: list[ExhaustionAction](["prefer_local", "disable_prefetch"]), max_length=11
    )
    notes: str | None = Field(default=None, max_length=1000)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = value.strip()
        if not value:
            raise ValueError("name is required")
        return value

    @field_validator("actions")
    @classmethod
    def _unique(cls, value: list[ExhaustionAction]) -> list[ExhaustionAction]:
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def _limits(self) -> _AllowanceFields:
        if not any((self.transfer_bytes, self.requests_per_minute, self.requests_per_period, self.max_streams,
                    self.max_rate_kbps)):  # fmt: skip
            raise ValueError("set at least one limit")
        if "emergency" in self.actions and not (self.emergency_bytes and self.transfer_bytes):
            raise ValueError("the emergency action needs a transfer limit and an emergency allowance")
        if self.emergency_bytes and not self.transfer_bytes:
            raise ValueError("an emergency allowance needs a transfer limit")
        if self.scope in ("user", "device") and self.per_user:
            self.per_user = False
        return self


class AllowanceIn(_AllowanceFields):
    """A new allowance. ``scope_id`` names the role, user, device, provider, location or library root; the media
    type scope takes ``media_type``; the installation scope neither."""


class AllowancePatch(_In):
    """Changes; fields left out stay as they are (the result is checked like a new allowance)."""

    name: str | None = Field(default=None, min_length=1, max_length=100)
    enabled: bool | None = None
    scope: Scope | None = None
    scope_id: uuid.UUID | None = None
    media_type: Literal["audio", "video"] | None = None
    per_user: bool | None = None
    traffic_class: TrafficClass | None = None
    deliveries: Literal["cloud", "all"] | None = None
    period: Period | None = None
    transfer_bytes: int | None = Field(default=None, gt=0, le=MAX_BYTES)
    emergency_bytes: int | None = Field(default=None, gt=0, le=MAX_BYTES)
    requests_per_minute: int | None = Field(default=None, gt=0, le=1_000_000)
    requests_per_period: int | None = Field(default=None, gt=0, le=10**12)
    max_streams: int | None = Field(default=None, gt=0, le=1000)
    max_rate_kbps: int | None = Field(default=None, ge=64, le=10_000_000)
    low_percent: int | None = Field(default=None, ge=0, le=99)
    reduced_quality: Literal["high", "standard", "data_saver"] | None = None
    actions: list[ExhaustionAction] | None = Field(default=None, max_length=11)
    notes: str | None = Field(default=None, max_length=1000)


class CounterUser(BaseModel):
    id: uuid.UUID
    username: str
    display_name: str


class CounterOut(BaseModel):
    """One counter of this period: live from Redis (``live``) or its last copy in Postgres."""

    allowance_id: uuid.UUID
    name: str
    scope: str
    scope_id: uuid.UUID | None
    subject: str
    user: CounterUser | None = None
    period: str
    period_start: date
    resets_at: date
    limit_bytes: int | None
    granted_bytes: int
    used_bytes: int
    remaining_bytes: int | None
    requests: int
    request_limit: int | None
    emergency_bytes: int | None
    exhausted: bool
    live: bool
    approval_requested_at: UTCDateTime | None = None


class AllowanceOut(BaseModel):
    id: uuid.UUID
    name: str
    enabled: bool
    scope: str
    scope_id: uuid.UUID | None
    scope_label: str
    media_type: str | None
    per_user: bool
    traffic_class: str
    deliveries: str
    period: str
    transfer_bytes: int | None
    emergency_bytes: int | None
    requests_per_minute: int | None
    requests_per_period: int | None
    max_streams: int | None
    max_rate_kbps: int | None
    low_percent: int
    reduced_quality: str
    actions: list[str]
    notes: str | None
    created_at: UTCDateTime
    updated_at: UTCDateTime
    usage: list[CounterOut] = Field(default_factory=list)
    approvals_waiting: int = 0


class GrantIn(_In):
    """Add bytes to one counter for the rest of this period (``subject``: ``*`` for a shared pool, ``user:<id>``)."""

    subject: str = Field(min_length=1, max_length=64, pattern=r"^(\*|user:[0-9a-fA-F-]{36})$")
    bytes: int = Field(gt=0, le=MAX_BYTES)


class RemainingOut(BaseModel):
    items: list[CounterOut]
    estimated_note: str


class ActionUser(BaseModel):
    id: uuid.UUID
    username: str
    display_name: str


class ProtectiveActionOut(BaseModel):
    id: uuid.UUID
    user: ActionUser | None
    action: str
    label: str
    value: int | None
    until: UTCDateTime
    reason: str
    source: str
    details: dict[str, Any]
    created_at: UTCDateTime
    lifted_at: UTCDateTime | None
    active: bool


class ProtectiveActionIn(_In):
    """Take an action on an account (``user_id``), or suspend cloud playback for everyone (``user_id`` left out)."""

    user_id: uuid.UUID | None = None
    action: ProtectiveAction
    minutes: int = Field(default=60, ge=1, le=43_200)
    reason: str = Field(default="", max_length=1000)
    value: int | None = Field(default=None, ge=1, le=100)


class ExtendIn(_In):
    minutes: int = Field(ge=1, le=43_200)


class StreamOut(BaseModel):
    id: str
    user_id: str | None = None
    device_id: str | None = None
    track_id: str | None = None
    network: str | None = None
    delivery: str | None = None
    location_id: str | None = None
    started_at: int | None = None
    expires_at: float


class StreamsOut(BaseModel):
    active: int
    remote: int
    items: list[StreamOut]


class LocationModeOut(BaseModel):
    id: uuid.UUID
    name: str
    local: bool
    streaming_mode: str
    paid_fallback: bool
    enforcement: Literal["strict", "estimated", "mixed"]


class ProtectionStatusOut(BaseModel):
    """What usage protection does now: whether stream authorization is active, each location's enforcement, active
    streams, accounts flagged in the current run of windows, cloud playback suspension."""

    active: bool
    detection_enabled: bool
    cloud_suspended: bool
    budget_suspended: bool
    locations: list[LocationModeOut]
    active_streams: int
    remote_streams: int
    flagged: list[dict[str, Any]]
    allowances: int
    actions_in_force: int
