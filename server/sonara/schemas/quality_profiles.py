"""Sonara Quality (Phase 36), QP: quality profiles, assignments, effective profiles and a recording's quality status.

The profile ``settings`` document is validated by ``services.quality.profiles.validate_settings`` (its shape is in
that module and in docs/DATABASE.md); here it travels as an object.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema, UTCDateTime

TargetKind = Literal["server", "library_root", "genre", "artist", "album", "track", "collection"]
ProfileScope = Literal["personal", "system"]


class ProfileIn(Schema):
    name: str = Field(min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=1000)
    scope: ProfileScope = "personal"
    settings: dict[str, Any]


class ProfilePatch(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=1000)
    settings: dict[str, Any] | None = None


class CopyIn(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    scope: ProfileScope = "personal"


class ImportIn(Schema):
    content: dict[str, Any]
    name: str | None = Field(default=None, min_length=1, max_length=100)


class PreviewIn(Schema):
    settings: dict[str, Any]
    sample: int = Field(default=2000, ge=1, le=5000)


class AssignmentIn(Schema):
    target_kind: TargetKind
    target_id: uuid.UUID | None = None
    profile_id: uuid.UUID | None  # null removes the target's assignment
    priority: int = Field(default=0, ge=-100, le=100)


class TrackProfileIn(Schema):
    profile_id: uuid.UUID | None  # null removes the track's own assignment


class AcceptIn(Schema):
    permanent: bool = True  # false undoes a permanent acceptance


class PersonalProfileIn(Schema):
    profile_id: uuid.UUID | None  # null: use the shared profile for your own view too


class RelianceOut(Schema):
    """A Sonara Storage or playback setting an official profile relies on, and whether it's on."""

    key: str
    label: str
    on: bool


class ProfileOut(Schema):
    id: uuid.UUID
    name: str
    description: str | None
    scope: ProfileScope
    origin: str
    official_key: str | None
    official: bool
    needs_review: bool
    reviewed_at: UTCDateTime | None
    editable: bool
    version: int
    owner_id: uuid.UUID | None
    settings: dict[str, Any]
    used_by: int  # assignments using it
    relies_on: list[RelianceOut]
    created_at: UTCDateTime
    updated_at: UTCDateTime


class CodecOption(Schema):
    key: str
    label: str
    lossless: bool
    guideline_kbps: (
        int | None
    )  # a common guideline for transparent encodes (lossy formats), not a measurement


class ProfileOptions(Schema):
    codecs: list[CodecOption]
    tier_kinds: list[str]
    fallback_modes: list[str]
    monitoring_policies: list[str]
    integrity_minimums: list[str]
    authenticity_minimums: list[str]
    mastering_preferences: list[str]
    replacements: list[str]
    retentions: list[str]
    can_manage: bool
    replace_without_backup_allowed: bool
    max_tiers: int
    max_rules: int


class ProfileListOut(Schema):
    items: list[ProfileOut]
    personal_profile_id: uuid.UUID | None
    default_settings: dict[str, Any]  # a new profile's settings (codec order from audio.preferred_formats)
    options: ProfileOptions


class ReviewItem(Schema):
    field: str
    message: str


class ImportReviewOut(Schema):
    needs_review: bool
    turned_off: list[ReviewItem]
    stripped: list[ReviewItem]
    limited: list[ReviewItem]
    ignored: list[ReviewItem]


class ImportOut(Schema):
    profile: ProfileOut
    review: ImportReviewOut


class PortableOut(Schema):
    format: str
    version: int
    name: str
    description: str | None
    settings: dict[str, Any]


class PreviewTierOut(Schema):
    key: str
    label: str
    kind: str
    count: int


class PreviewReasonOut(Schema):
    code: str
    count: int
    example: str


class PreviewOut(Schema):
    counts: dict[str, int]  # preferred, acceptable, temporary, below_minimum, not_assessable, unavailable
    tiers: list[PreviewTierOut]
    not_assessable: int
    not_assessable_reasons: list[PreviewReasonOut]
    sampled: int
    total: int


class AssignmentOut(Schema):
    id: uuid.UUID
    profile_id: uuid.UUID
    profile_name: str | None
    target_kind: TargetKind
    target_id: uuid.UUID | None
    target_name: str | None  # None for the server default, or when the target is gone
    priority: int
    assigned_by_id: uuid.UUID | None
    created_at: UTCDateTime


class EffectiveOut(Schema):
    profile_id: uuid.UUID | None
    name: str | None
    version: int | None
    source: (
        str | None
    )  # track, album, artist, genre, library_root, server, collection, personal; None: no profile
    shared: bool
    limited: list[str]


class PersonalProfileOut(Schema):
    profile: ProfileOut | None


class TierOut(Schema):
    key: str
    label: str
    kind: str
    rank: int


class DimensionOut(Schema):
    key: str
    state: str
    provenance: str
    reasons: list[str]
    codes: list[str]


class TrackProfileOut(Schema):
    id: uuid.UUID
    name: str | None
    version: int | None
    source: str | None
    shared: bool
    limited: list[str]
    official_key: str | None
    scope: str | None


class TrackStatusOut(Schema):
    assessed_audio_file_id: uuid.UUID | None
    assessed_file: dict[str, Any] | None
    compliance: str
    temporary: bool
    accepted_permanently: bool
    accepted_at: UTCDateTime | None
    accepted_by_id: uuid.UUID | None
    monitoring: str
    upgrade_available: bool
    pinned_mastering: str | None
    assessed_at: UTCDateTime | None
    dirty: bool


class ApprovalOut(Schema):
    at: UTCDateTime
    by_id: uuid.UUID | None


class PersonalViewOut(Schema):
    profile: TrackProfileOut | None
    audio_file_id: uuid.UUID | None
    tier: TierOut | None
    desired: TierOut | None
    compliance: str
    assessable: bool
    reasons: list[str]
    dimensions: list[DimensionOut]


class TrackActionsOut(Schema):
    accept: bool
    undo_accept: bool
    approve: bool
    assign: bool


class TrackQualityOut(Schema):
    track_id: uuid.UUID
    profile: TrackProfileOut | None
    status: TrackStatusOut
    tier: TierOut | None
    desired: TierOut | None
    compliance: str
    assessable: bool
    reasons: list[str]
    dimensions: list[DimensionOut]
    fallback_mode: str | None
    needs_approval: bool
    approval: ApprovalOut | None
    personal: PersonalViewOut | None
    actions: TrackActionsOut
