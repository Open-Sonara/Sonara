"""Sonara Quality (Phase 36), QS: Storage Optimization (estimates, labelled so) and a recording's storage and playback
view (the track Quality section's "Storage and playback" part)."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema

OptimizationKind = Literal["obsolete_variants", "oversized_variants", "duplicate_encodings",
                           "suspected_lossy_sources", "redundant_copies", "archival", "temporary_files"]  # fmt: skip
OptimizationAction = Literal["remove_obsolete_variants", "remove_oversized_variants"]


class OptimizationFilters(Schema):
    kinds: list[OptimizationKind] | None = Field(default=None, max_length=7)


class OptimizationActionOut(Schema):
    """``preview``: ``POST /quality/optimization/preview`` with ``action``; ``link``: a page of Sonara where it's
    handled (Duplicates, Storage rules, Suspected transcodes)."""

    type: Literal["preview", "link"]
    action: OptimizationAction | None = None
    href: str | None = None


class CostLocationOut(Schema):
    location_id: uuid.UUID
    name: str
    currency: str | None
    storage_per_month: float


class CostTotalOut(Schema):
    currency: str | None
    storage_per_month: float


class OptimizationCostsOut(Schema):
    estimated: Literal[True] = True
    notice: str
    locations: list[CostLocationOut]
    totals: list[CostTotalOut]
    not_priced: list[str]


class OptimizationItemOut(Schema):
    kind: OptimizationKind
    label: str
    count: int
    bytes: int
    # None: removing these isn't a saving (moves, quality decisions, a self-trimming cache)
    savings_bytes: int | None
    available: bool
    unavailable_reason: str | None
    action: OptimizationActionOut | None
    groups: int | None = Field(default=None, exclude_if=lambda v: v is None)
    costs: OptimizationCostsOut | None = Field(
        default=None, exclude_if=lambda v: v is None
    )  # storage.manage only


class OptimizationReportOut(Schema):
    estimated: Literal[True] = True
    notice: str
    savings_bytes: int
    items: list[OptimizationItemOut]
    computed_at: str


class OptimizationPreviewIn(Schema):
    action: OptimizationAction
    filters: dict[str, Any] = Field(default_factory=dict)


# --- a recording's storage and playback -------------------------------------------------------------------------


class AssetCopyOut(Schema):
    """One place an asset's bytes are: its library folder (``primary``) or a copy on a storage location. ``location``
    names it only for ``storage.manage``; ``kind`` says what it is for everyone."""

    role: str
    state: str
    kind: Literal["library", "local", "remote"]
    location: str | None = None
    tier: str | None = None
    playback_allowed: bool
    protected: bool


class AssetVariantOut(Schema):
    profile_key: str
    label: str | None
    codec: str
    bitrate_kbps: int
    state: str
    current: bool
    origin: str
    size_bytes: int | None
    stored: Literal["server", "location", "none"]
    remote_copies: int


class StorageAssetOut(Schema):
    audio_file_id: uuid.UUID
    status: str
    preferred: bool
    codec: str
    lossless: bool
    bitrate_kbps: int | None
    sample_rate_hz: int | None
    bit_depth: int | None
    size_bytes: int | None
    copies: list[AssetCopyOut]
    variants: list[AssetVariantOut]


class PlaysOut(Schema):
    """What a stream of the recording would play right now (the same selection as ``/stream``), from inside and
    from outside the local network; None: nothing readable."""

    local: uuid.UUID | None
    remote: uuid.UUID | None
    local_fallback: bool
    remote_fallback: bool


class TrackQualityStorageOut(Schema):
    track_id: uuid.UUID
    mode: Literal["original", "highest_compatible", "balanced", "data_saver", "automatic", "custom"]
    alternate_assets: bool
    variants_enabled: bool
    assets: list[StorageAssetOut]
    plays: PlaysOut


__all__ = [
    "AssetCopyOut",
    "AssetVariantOut",
    "OptimizationActionOut",
    "OptimizationFilters",
    "OptimizationItemOut",
    "OptimizationPreviewIn",
    "OptimizationReportOut",
    "PlaysOut",
    "StorageAssetOut",
    "TrackQualityStorageOut",
]
