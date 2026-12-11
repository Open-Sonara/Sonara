"""Sonara Vault (Phase 40) protected operations, protection rules, reports, notifications and Flow picker lists —
owner: the automation builder."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema, UTCDateTime
from sonara.schemas.vault import VaultJobOut

OperationStatus = Literal["protecting", "protected", "running", "completed", "failed", "blocked", "overridden",
                          "rolled_back"]  # fmt: skip
Requirement = Literal["required", "best_effort", "off"]


class VaultOperationOut(Schema):
    """A protected operation: what was about to change (``affected``: counts per entity type, a few sample ids, file
    counts per type and bytes; never local paths), the requirement in force, how it was protected and how it ended.
    ``pending``: protection is still being made by a job (``job_id``); send the request again once it finished."""

    id: uuid.UUID
    kind: str
    label: str
    status: OperationStatus
    requirement: Requirement
    origin: str
    actor_id: uuid.UUID | None
    summary: str
    affected: dict[str, Any]
    point_id: uuid.UUID | None
    snapshot_ids: list[uuid.UUID]
    protected_files: int
    override: dict[str, Any] | None
    error: str | None
    pending: bool
    job_id: uuid.UUID | None
    created_at: UTCDateTime
    finished_at: UTCDateTime | None


class VaultOperationPage(Schema):
    items: list[VaultOperationOut]
    next_cursor: str | None


class VaultOverrideIn(Schema):
    """Let a blocked operation proceed without its protection when it is sent again within 30 minutes."""

    reason: str = Field(min_length=1, max_length=500)


class VaultRollbackPreview(Schema):
    operation_id: uuid.UUID
    kind: str
    status: str
    rows: dict[str, int]
    row_conflicts: int
    files: dict[str, Any]
    possible: bool
    problems: list[str]
    notes: list[str]


class VaultRollbackIn(Schema):
    """``confirm`` must be true: the preview (``GET``) was shown first."""

    confirm: bool = False


class VaultRollbackOut(Schema):
    """Rows put back per table; files put back (None while a ``rollback`` job does it: ``job``)."""

    rows: dict[str, int]
    files: dict[str, Any] | None
    job: VaultJobOut | None
    operation: VaultOperationOut


class VaultRequirementPolicy(Schema):
    id: uuid.UUID
    name: str


class VaultRequirementOut(Schema):
    """An operation kind's requirement in force and where it comes from: a policy that requires it
    (``assignment``), the ``vault.protection`` setting, or the default."""

    kind: str
    label: str
    protects: str
    default: Requirement
    setting: Requirement | None
    policies: list[VaultRequirementPolicy]
    requirement: Requirement
    source: Literal["assignment", "setting", "default"]
    configurable: bool


class VaultProtectionOut(Schema):
    items: list[VaultRequirementOut]
    operation_destination_id: uuid.UUID | None
    operation_points_days: int
    operation_point_max_age_min: int


class VaultProtectionIn(Schema):
    """Requirement per operation kind (null: back to the default)."""

    requirements: dict[str, Requirement | None] = Field(max_length=200)


class VaultReportIn(Schema):
    kind: Literal["backup_summary", "protection", "restore_test", "usage"]
    period_start: UTCDateTime | None = None
    period_end: UTCDateTime | None = None


class VaultReportOut(Schema):
    id: uuid.UUID
    kind: str
    label: str
    period_start: UTCDateTime
    period_end: UTCDateTime
    data: dict[str, Any]
    created_by_id: uuid.UUID | None
    origin: str
    created_at: UTCDateTime


class VaultReportBrief(Schema):
    id: uuid.UUID
    kind: str
    label: str
    period_start: UTCDateTime
    period_end: UTCDateTime
    origin: str
    created_at: UTCDateTime


class VaultReportPage(Schema):
    items: list[VaultReportBrief]
    next_cursor: str | None


class VaultNotificationsOut(Schema):
    frequency: Literal["instant", "daily", "weekly"]
    chosen_frequency: Literal["instant", "daily", "weekly"] | None
    default_frequency: Literal["instant", "daily", "weekly"]
    digests_available: bool
    min_severity: Literal["info", "warning", "critical"]
    chosen_min_severity: Literal["info", "warning", "critical"] | None
    default_min_severity: Literal["info", "warning", "critical"]
    muted: bool
    always_sent: list[str]
    digest_lines: list[dict[str, Any]]
    last_digest_at: str | None


class VaultNotificationsIn(Schema):
    """Only the keys given change; null goes back to the server's default."""

    frequency: Literal["instant", "daily", "weekly"] | None = None
    min_severity: Literal["info", "warning", "critical"] | None = None


class VaultChoice(Schema):
    id: uuid.UUID
    name: str
    hint: str | None


class VaultChoices(Schema):
    items: list[VaultChoice]
