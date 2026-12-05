"""Shared Sonara Quality API shapes (Phase 36). Each area adds its own schemas in its own module
(``schemas/quality_<area>.py``: analysis, profiles, upgrades, lifecycle, streaming, automation, experience) so the
builders never edit the same file; this one holds what every area returns: jobs.
"""

from __future__ import annotations

import uuid
from typing import Any, Literal

from sonara.schemas.common import Schema, UTCDateTime

JobState = Literal[
    "queued", "running", "pausing", "paused", "waiting", "ready", "completed", "failed", "cancelled"
]


class QualityJobOut(Schema):
    """A durable quality job (``quality_jobs``) as people see it: never its ``intent`` or worker."""

    id: uuid.UUID
    kind: str
    state: JobState
    step: str | None
    waiting_for: str | None
    track_id: uuid.UUID | None
    audio_file_id: uuid.UUID | None
    candidate_id: uuid.UUID | None
    created_by_id: uuid.UUID | None
    progress: float | None
    params: dict[str, Any]
    result: dict[str, Any]
    error: str | None
    attempts: int
    next_attempt_at: UTCDateTime | None
    expires_at: UTCDateTime | None
    created_at: UTCDateTime
    started_at: UTCDateTime | None
    finished_at: UTCDateTime | None
    updated_at: UTCDateTime


class QualityJobPage(Schema):
    items: list[QualityJobOut]
    next_cursor: str | None = None


class QualityJobAccepted(Schema):
    """The answer of a route that started (or found) a job: 202 with the job to follow (``GET /quality/jobs/{id}``,
    real-time ``quality.job_updated``/``quality.progress``)."""

    job: QualityJobOut
