"""Sonara Quality (Phase 36), QA: what the analysis, integrity, spectrogram and authenticity routes return.

``measured``, ``spectral`` and ``claims`` are the ``audio_analysis_results`` JSON columns as stored (their keys are
listed in ``docs/DATABASE.md``); ``facts`` is :meth:`FileFacts.to_json` (each value with its provenance: measured,
claimed or estimated).
"""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import Field

from sonara.schemas.common import Schema, UTCDateTime
from sonara.schemas.quality import QualityJobOut


class AuthenticityOverrideOut(Schema):
    verdict: str
    by_id: uuid.UUID | None = None
    by_name: str | None = None
    at: UTCDateTime | None = None
    note: str | None = None


class AuthenticityOut(Schema):
    """The verdict that counts (a manager's override, else the analysis's), the analysis's own verdict with its
    confidence (0-1) and signals (``[{code, value, weight, message}]``), and the override as evidence."""

    verdict: str | None = None
    analysis_verdict: str | None = None
    confidence: float | None = None
    signals: list[dict[str, Any]] = Field(default_factory=list)
    override: AuthenticityOverrideOut | None = None


class AnalysisOut(Schema):
    """``GET /audio-files/{id}/analysis``. ``status`` "missing" when the file was never analysed; ``current`` is false
    when the stored result is of another algorithm version or an older version of the file."""

    audio_file_id: uuid.UUID
    track_id: uuid.UUID | None = None
    current_algorithm_version: int
    status: str  # missing | ok | failed | deferred
    current: bool
    error: str | None = None
    algorithm_version: int | None = None
    analyzed_at: UTCDateTime | None = None
    elapsed_ms: int | None = None
    measured: dict[str, Any] = Field(default_factory=dict)
    spectral: dict[str, Any] = Field(default_factory=dict)
    claims: dict[str, Any] = Field(default_factory=dict)
    diagnostics: list[dict[str, Any]] = Field(default_factory=list)
    authenticity: AuthenticityOut | None = None


class IntegrityCheckOut(Schema):
    id: uuid.UUID
    level: str
    result: str
    failure: str | None = None
    trigger: str
    detail: str | None = None
    decoder_messages: int | None = None
    measured_duration_ms: int | None = None
    header_duration_ms: int | None = None
    content_version: str | None = None
    storage_check_id: uuid.UUID | None = None
    job_id: uuid.UUID | None = None
    checked_at: UTCDateTime


class IntegrityOut(Schema):
    """``GET /audio-files/{id}/integrity``: the file's status and its latest checks."""

    audio_file_id: uuid.UUID
    track_id: uuid.UUID | None = None
    status: str
    level: str | None = None
    checked_at: UTCDateTime | None = None
    checks: list[IntegrityCheckOut]


class IntegritySummaryOut(Schema):
    status: str
    level: str | None = None
    checked_at: UTCDateTime | None = None
    latest: IntegrityCheckOut | None = None


class TechnicalFileOut(Schema):
    audio_file_id: uuid.UUID
    primary: bool
    status: str
    codec: str
    container: str
    facts: dict[str, Any]
    analysis: AnalysisOut
    integrity: IntegritySummaryOut


class TechnicalOut(Schema):
    """``GET /tracks/{id}/quality/technical``: the track page's technical part (every file that isn't retired, the
    primary first)."""

    track_id: uuid.UUID
    title: str
    ffmpeg: bool
    can_manage: bool
    files: list[TechnicalFileOut]


class QualityFileOut(Schema):
    """A file in a Quality list, with its recording."""

    audio_file_id: uuid.UUID
    track_id: uuid.UUID | None = None
    title: str | None = None
    artist: str | None = None
    codec: str
    container: str
    sample_rate_hz: int | None = None
    bit_depth: int | None = None
    bitrate_kbps: int | None = None
    primary: bool
    file_status: str


class QueueItemOut(QualityFileOut):
    reason: str  # never | deferred | failed | changed | stale
    integrity_status: str
    error: str | None = None
    created_at: UTCDateTime


class QueueCounts(Schema):
    awaiting_analysis: int
    awaiting_verification: int


class QueuePage(Schema):
    """``GET /quality/analysis/queue``."""

    items: list[QueueItemOut]
    next_cursor: str | None = None
    counts: QueueCounts
    active_jobs: list[QualityJobOut]


class SuspectedItemOut(QualityFileOut):
    authenticity: AuthenticityOut | None = None
    analyzed_at: UTCDateTime | None = None
    effective_bit_depth: int | None = None
    cutoff_hz: int | None = None
    current: bool


class SuspectedPage(Schema):
    """``GET /quality/suspected-transcodes``."""

    items: list[SuspectedItemOut]
    next_cursor: str | None = None


class FailureItemOut(QualityFileOut):
    integrity_status: str
    integrity_level: str | None = None
    checked_at: UTCDateTime | None = None
    check: IntegrityCheckOut | None = None


class FailurePage(Schema):
    """``GET /quality/integrity-failures``."""

    items: list[FailureItemOut]
    next_cursor: str | None = None


class RecentCheckOut(QualityFileOut):
    """A recent failed or unavailable check in Audio Health (the check's fields and its file's)."""

    id: uuid.UUID
    level: str
    result: str
    failure: str | None = None
    trigger: str
    detail: str | None = None
    decoder_messages: int | None = None
    measured_duration_ms: int | None = None
    header_duration_ms: int | None = None
    content_version: str | None = None
    storage_check_id: uuid.UUID | None = None
    job_id: uuid.UUID | None = None
    checked_at: UTCDateTime


class SkippedFormatOut(Schema):
    library_root_id: uuid.UUID
    library_name: str
    extension: str
    count: int


class HealthScansOut(Schema):
    analysis_enabled: bool
    verification_enabled: bool
    window_start: str | None = None
    window_end: str | None = None
    timezone: str
    library_scan_level: str
    acquisition_level: str


class HealthOut(Schema):
    """``GET /quality/health`` (Audio Health). ``integrity`` counts present files by ``integrity_status``;
    ``analysis`` counts them as current, stale, failed, deferred (couldn't be read: never a failure) or never
    analysed; ``authenticity`` counts effective verdicts (``inflated_resolution``: upsampled or padded files)."""

    files: int
    present: int
    missing: int
    unreadable: int
    integrity: dict[str, int]
    analysis: dict[str, int]
    authenticity: dict[str, int]
    diagnostic_errors: int
    recent_failures: list[RecentCheckOut]
    recent_unavailable: list[RecentCheckOut]
    skipped_formats: list[SkippedFormatOut]
    scans: HealthScansOut
    ffmpeg: bool
    active_jobs: int
    algorithm_version: int


__all__ = [
    "AnalysisOut",
    "AuthenticityOut",
    "AuthenticityOverrideOut",
    "FailureItemOut",
    "FailurePage",
    "HealthOut",
    "HealthScansOut",
    "IntegrityCheckOut",
    "IntegrityOut",
    "IntegritySummaryOut",
    "QualityFileOut",
    "QueueCounts",
    "QueueItemOut",
    "QueuePage",
    "RecentCheckOut",
    "SkippedFormatOut",
    "SuspectedItemOut",
    "SuspectedPage",
    "TechnicalFileOut",
    "TechnicalOut",
]
