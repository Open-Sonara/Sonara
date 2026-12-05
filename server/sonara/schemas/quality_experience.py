"""Sonara Quality (Phase 36), QX: the shapes of the Quality center's overview, the quality history and the comparison
(``GET /quality/overview``, ``/quality/history``, ``/tracks/{id}/quality/history``, ``/quality/compare``).
"""

from __future__ import annotations

from typing import Any, Literal

from sonara.schemas.common import Schema


class MetricOut(Schema):
    """One overview metric. ``available`` false: the part of Quality its data comes from (``feature``) isn't built
    on this server (``reason`` ``not_built``) or hasn't computed it (``not_computed``); ``value`` is then null, never
    a zero."""

    available: bool
    value: int | float | None = None
    reason: Literal["not_built", "not_computed"] | None = None
    feature: str | None = None
    estimated: bool | None = None
    unfiltered: bool | None = None
    total: int | None = None
    not_assessable: int | None = None
    failed: int | None = None
    likely: int | None = None
    possible: int | None = None
    waiting_for_approval: int | None = None
    scope: Literal["all", "yours"] | None = None
    count: int | None = None
    protected_bytes: int | None = None


class FormatOut(Schema):
    codec: str
    lossless: bool
    count: int


class NamedOption(Schema):
    id: str
    name: str
    provider: str | None = None


class OverviewOptions(Schema):
    library_roots: list[NamedOption]
    collections: list[NamedOption]
    locations: list[NamedOption]
    tier_kinds: list[str]


class OverviewOut(Schema):
    metrics: dict[str, MetricOut]
    filters: dict[str, str]
    parts: dict[str, bool]
    recordings: int
    compliance: dict[str, int] | None
    formats: list[FormatOut]
    options: OverviewOptions


class HistoryActor(Schema):
    """Who did it: ``sonara`` (automation), ``you``, or ``person`` (named, with ``id``, only for ``quality.manage``)."""

    kind: Literal["sonara", "you", "person"]
    id: str | None = None
    name: str | None = None


class HistoryEntryOut(Schema):
    id: str
    created_at: str
    action: str
    outcome: str
    verified: bool
    count: int
    track_id: str | None
    track_title: str | None
    artist_name: str | None
    audio_file_id: str | None
    actor: HistoryActor
    origin: dict[str, Any] | None
    before: dict[str, Any] | None
    after: dict[str, Any] | None
    details: dict[str, Any]


class HistoryPage(Schema):
    items: list[HistoryEntryOut]
    next_cursor: str | None = None


class ComparePlayback(Schema):
    available: bool
    reason: Literal["not_built", "no_permission"] | None = None


class ComparePreference(Schema):
    available: bool
    allowed: bool


class CompareOut(Schema):
    """Side by side: each asset with the fifteen dimensions (``compare.DIMENSIONS``), every value with its
    provenance. ``level_match_lufs`` is the integrated loudness every asset is turned down to for level-matched
    listening (the quietest one's), from ``level_match_source``."""

    assets: list[dict[str, Any]]
    reference_audio_file_id: str
    same_recording: bool
    track_ids: list[str]
    level_match_lufs: float | None
    level_match_source: Literal["quality_analysis", "feature_analysis"] | None
    playback: ComparePlayback
    preference: ComparePreference
    parts: dict[str, bool]
