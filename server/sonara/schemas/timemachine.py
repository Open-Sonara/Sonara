"""Shared Sonara Time Machine API shapes (Phase 41): jobs and preferences. Each builder adds its own schemas in its
own module (``schemas/timemachine_<area>.py``) so nobody edits the same file. Read-only answers built from service
dicts are returned as JSON objects (see ``docs/API.md``, "Time Machine")."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field, field_validator

from sonara.schemas.common import Schema, UTCDateTime

TimeMachineJobStatus = Literal["queued", "running", "waiting", "completed", "failed", "cancelled"]


class TimeMachineJobOut(Schema):
    """A Time Machine job (``timemachine_jobs``) as its owner sees it: never its worker or dedupe key."""

    id: uuid.UUID
    kind: str
    status: TimeMachineJobStatus
    origin: str
    step: str | None
    waiting_for: str | None
    progress: dict[str, Any]
    params: dict[str, Any]
    result: dict[str, Any]
    error: str | None
    attempts: int
    next_attempt_at: UTCDateTime | None
    cancel_requested: bool
    created_at: UTCDateTime
    started_at: UTCDateTime | None
    finished_at: UTCDateTime | None

    @field_validator("params")
    @classmethod
    def _public_params(cls, value: dict[str, Any]) -> dict[str, Any]:
        """Internal keys (``_flow_origin``: the Flow step a job was started from) stay on the server."""
        return {k: v for k, v in value.items() if not str(k).startswith("_")}


class TimeMachineJobAccepted(Schema):
    """The 202 answer of a route that started (or found) a job: follow it with ``GET /timemachine/jobs/{id}`` or the
    real-time ``timemachine.job.updated`` / ``timemachine.job.progress``."""

    job: TimeMachineJobOut


class TimeMachineJobPage(Schema):
    items: list[TimeMachineJobOut]
    next_cursor: str | None = None


class TimeMachinePreferencesIn(Schema):
    """``PUT /timemachine/preferences``: any subset; a field given replaces the stored one (nested objects as a
    whole). Validated by the service (422 ``validation_error`` with per-field messages)."""

    enabled: bool | None = None
    automated: bool | None = None
    notifications: bool | None = None
    notify_hour: int | None = None
    quiet_hours: dict[str, Any] | None = None
    on_this_day_window: int | None = None
    session_gap_min: int | None = None
    hemisphere: str | None = Field(default=None, max_length=8)
    week_starts: str | None = Field(default=None, max_length=8)
    era_window: str | None = Field(default=None, max_length=8)
    substitution: dict[str, Any] | None = None
    forgotten: dict[str, Any] | None = None
