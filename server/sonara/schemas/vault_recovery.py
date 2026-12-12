"""Sonara Vault (Phase 40) recovery readiness API shapes: verification, restore tests, keys, recovery mode (owner:
the recovery builder). Overview, health and the recovery-mode checklist are documented dictionaries (docs/API.md)."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema, UTCDateTime


class VerifyIn(Schema):
    """``level``: manifest, existence, size, checksum, decrypt, database, chain or sample_restore (full restores are
    tested with restore tests). ``destination_id``: only that destination's copy (else every stored copy)."""

    level: str = Field(min_length=1, max_length=16)
    destination_id: uuid.UUID | None = None


class VerificationOut(Schema):
    id: uuid.UUID
    point_id: uuid.UUID
    destination_id: uuid.UUID | None
    level: str
    status: str
    checked: int
    failed: int
    details: dict[str, Any]
    job_id: uuid.UUID | None
    started_at: UTCDateTime
    finished_at: UTCDateTime | None


class VerificationPage(Schema):
    items: list[VerificationOut]
    next_cursor: str | None


class RestoreTestIn(Schema):
    point_id: uuid.UUID
    scope: Literal["metadata", "sample_media", "full"] = "metadata"
    destination_id: uuid.UUID | None = None


class RestoreTestOut(Schema):
    id: uuid.UUID
    point_id: uuid.UUID | None
    policy_id: uuid.UUID | None
    scope: str
    status: str
    checks: dict[str, Any]
    media_sampled: int
    media_ok: int
    duration_s: float | None
    report: dict[str, Any]
    job_id: uuid.UUID | None
    requested_by_id: uuid.UUID | None
    created_at: UTCDateTime
    finished_at: UTCDateTime | None


class RestoreTestPage(Schema):
    items: list[RestoreTestOut]
    next_cursor: str | None


class RestoreTestAccepted(Schema):
    test: RestoreTestOut
    job_id: uuid.UUID


class KeyCreateIn(Schema):
    label: str = Field(default="Vault key", max_length=100)


class KitIn(Schema):
    """Downloading the recovery kit shows the key itself: confirm, and re-enter your password."""

    confirm: bool
    current_password: str | None = Field(default=None, max_length=1024)


class PassphraseIn(Schema):
    passphrase: str = Field(max_length=1024)


class RecipientIn(Schema):
    """An offline key's public part (``age1…``, from ``age-keygen -pq=false``)."""

    recipient: str = Field(min_length=1, max_length=200)
    label: str = Field(default="Offline key", max_length=100)


class ApproveIn(Schema):
    confirm: bool
