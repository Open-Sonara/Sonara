"""Shared Sonara Vault API shapes (Phase 40): jobs. Each builder adds its own schemas in its own module
(``schemas/vault_<area>.py``) so nobody edits the same file."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from sonara.schemas.common import Schema, UTCDateTime

VaultJobStatus = Literal["queued", "running", "waiting", "paused", "completed", "failed", "cancelled"]


class VaultJobOut(Schema):
    """A durable Vault job (``vault_jobs``) as people see it: never its worker or dedupe key. ``params`` and
    ``result`` are shown to whoever may see the job, so handlers never put secrets in them."""

    id: uuid.UUID
    kind: str
    status: VaultJobStatus
    step: str | None
    waiting_for: str | None
    origin: str
    priority: int
    policy_id: uuid.UUID | None
    point_id: uuid.UUID | None
    destination_id: uuid.UUID | None
    restore_id: uuid.UUID | None
    test_id: uuid.UUID | None
    operation_id: uuid.UUID | None
    progress: dict[str, Any]
    params: dict[str, Any]
    result: dict[str, Any]
    error: str | None
    attempts: int
    next_attempt_at: UTCDateTime | None
    cancel_requested: bool
    pause_requested: bool
    created_by_id: uuid.UUID | None
    created_at: UTCDateTime
    started_at: UTCDateTime | None
    finished_at: UTCDateTime | None


class VaultJobPage(Schema):
    items: list[VaultJobOut]
    next_cursor: str | None


class VaultJobAccepted(Schema):
    """The answer of a route that started (or found) a job: 202 with the job to follow (``GET /vault/jobs/{id}``,
    real-time ``vault.job``)."""

    job: VaultJobOut
