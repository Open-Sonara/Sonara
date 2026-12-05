"""Sonara Quality (Phase 36), QU: API shapes of upgrade candidates, the watchlist, temporary fallbacks, the review
queue and the monitoring budget. Claimed qualities (``claimed``) are what a source says about the file it would
deliver, labelled claimed until the downloaded file is measured (``measured``); ``match`` is the identity and
mastering verification and ``improvement`` the comparison with the current asset under the effective profile
(``assessed`` false while profiles aren't available). Never file paths or signed URLs; ``url`` is a provider's public
page.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema, UTCDateTime
from sonara.schemas.quality import QualityJobOut

CandidateSource = Literal["provider", "inbox", "library", "duplicate", "module"]
CandidateState = Literal["found", "excluded", "requested", "staged", "verified", "review", "approved", "promoting",
                         "promoted", "rejected", "failed", "expired"]  # fmt: skip
WatchStatus = Literal["active", "paused", "satisfied", "stopped", "exhausted"]
Monitoring = Literal["off", "manual", "auto"]


class TrackRefOut(Schema):
    id: uuid.UUID
    title: str
    artist: str | None = None
    primary_audio_file_id: uuid.UUID | None = None  # the current asset (what a candidate is compared with)


class CandidateOut(Schema):
    """An upgrade candidate ("upgrade": ``/quality/upgrades/{id}`` is its id through its whole life)."""

    id: uuid.UUID
    track_id: uuid.UUID
    track: TrackRefOut | None = None
    watch_id: uuid.UUID | None
    source: CandidateSource
    provider: str | None
    source_key: str
    url: str | None
    title: str | None
    claimed: dict[str, Any] = Field(description="What the source claims (labelled claimed until measured).")
    match: dict[str, Any]
    measured: dict[str, Any]
    improvement: dict[str, Any]
    state: CandidateState
    reason: str | None
    review_reason: str | None = None
    # its upgrade waits for a person to approve the downloaded file (only ``quality.manage`` decides then)
    awaiting_approval: bool = False
    rejected_permanently: bool
    decided_by_id: uuid.UUID | None
    decided_at: UTCDateTime | None
    audio_file_id: uuid.UUID | None
    related_track_id: uuid.UUID | None
    download_job_id: uuid.UUID | None
    inbox_item_id: uuid.UUID | None
    expires_at: UTCDateTime | None
    created_at: UTCDateTime
    updated_at: UTCDateTime


class CandidatePage(Schema):
    items: list[CandidateOut]
    next_cursor: str | None = None


class WatchOut(Schema):
    """A watchlist entry: a recording Sonara looks for a better asset of (``request_only``: listed, never
    downloaded)."""

    id: uuid.UUID
    track_id: uuid.UUID
    track: TrackRefOut | None = None
    status: WatchStatus
    reason: str
    target_tier_rank: int | None
    requested_by_id: uuid.UUID | None
    requested_profile_id: uuid.UUID | None
    collection_id: uuid.UUID | None
    request_only: bool
    attempts: int
    empty_searches: int
    last_searched_at: UTCDateTime | None
    next_search_at: UTCDateTime | None
    failure: dict[str, Any] | None
    deferred_reason: str | None
    stopped_reason: str | None
    monitoring: Monitoring = "off"
    upgrade_available: bool = False
    created_at: UTCDateTime
    updated_at: UTCDateTime


class WatchPage(Schema):
    items: list[WatchOut]
    next_cursor: str | None = None


class FallbackOut(Schema):
    """A recording whose current asset is a temporary fallback (Temporary Fallbacks)."""

    track_id: uuid.UUID
    title: str
    tier_key: str | None
    tier_rank: int | None
    tier_kind: str | None
    desired_tier_rank: int | None
    compliance: str
    monitoring: Monitoring
    watch_status: WatchStatus | None
    upgrade_available: bool
    assessed_audio_file_id: uuid.UUID | None
    assessed_at: UTCDateTime | None
    created_at: UTCDateTime


class FallbackPage(Schema):
    items: list[FallbackOut]
    next_cursor: str | None = None


class TrackUpgradesOut(Schema):
    """A recording's upgrade state for its Quality section: monitoring, the pinned mastering and its entry."""

    track_id: uuid.UUID
    monitoring: Monitoring
    pinned_mastering: str | None
    upgrade_available: bool
    accepted_permanently: bool
    watch: WatchOut | None


class DecisionOut(Schema):
    """The decision's result: the candidate as it is now, and the upgrade job when one started."""

    candidate: CandidateOut
    job: QualityJobOut | None = None


class ProviderBudgetOut(Schema):
    searches_today: int
    searchable: bool
    blocked_until: UTCDateTime | None
    last_outcome: str | None


class BudgetOut(Schema):
    """Today's upgrade search budget (UTC day): units spent and left, each provider's searches and rate-limit pause."""

    searches_left: int
    searches_per_day: int
    used_today: int
    searches_per_run: int
    monitoring_enabled: bool
    auto_upgrade_enabled: bool
    per_provider: dict[str, ProviderBudgetOut]
    resets_at: UTCDateTime
