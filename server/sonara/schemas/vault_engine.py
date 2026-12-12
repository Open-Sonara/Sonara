"""Sonara Vault (Phase 40) backups and recovery points: request and response shapes (``api/v1/vault_engine.py``)."""

from __future__ import annotations

import uuid
from typing import Any

from pydantic import Field

from sonara.schemas.common import Schema, UTCDateTime
from sonara.schemas.vault import VaultJobOut


class VaultBackupCreate(Schema):
    """Run a policy now (``policy_id``: its type, categories and destinations unless given), or a one-off point
    (``kind``, default ``metadata``; ``categories``, default every category the kind can hold; ``destination_ids``,
    default this server's folder)."""

    policy_id: uuid.UUID | None = None
    kind: str | None = Field(default=None, max_length=16)
    categories: list[str] | None = Field(default=None, max_length=32)
    destination_ids: list[uuid.UUID] | None = Field(default=None, max_length=32)
    note: str | None = Field(default=None, max_length=2000)


class VaultBackupPreviewIn(Schema):
    policy_id: uuid.UUID | None = None
    kind: str | None = Field(default=None, max_length=16)
    categories: list[str] | None = Field(default=None, max_length=32)
    destination_ids: list[uuid.UUID] | None = Field(default=None, max_length=32)


class VaultPointCopyOut(Schema):
    destination_id: uuid.UUID
    destination_name: str
    destination_kind: str
    encrypted: bool
    state: str
    verify_level: str | None
    verified_at: UTCDateTime | None
    bytes_new: int
    objects_new: int
    retain_until: UTCDateTime | None
    error: str | None
    created_at: UTCDateTime


class VaultPointOut(Schema):
    """A recovery point. ``copies`` (and ``coverage.destinations``, ``error``) only for ``vault.manage``."""

    id: uuid.UUID
    kind: str
    status: str
    policy_id: uuid.UUID | None
    policy_name: str | None
    parent_id: uuid.UUID | None
    base_id: uuid.UUID | None
    categories: list[str]
    coverage: dict[str, Any]
    instance_complete: bool
    boundary: dict[str, Any]
    counts: dict[str, Any]
    pinned: bool
    protected_until: UTCDateTime | None
    operation_id: uuid.UUID | None
    verification: str
    verified_at: UTCDateTime | None
    restore_tested_at: UTCDateTime | None
    legacy: bool
    note: str | None
    error: str | None
    created_by_id: uuid.UUID | None
    created_at: UTCDateTime
    completed_at: UTCDateTime | None
    expires_at: UTCDateTime | None
    copies: list[VaultPointCopyOut] | None


class VaultPointPage(Schema):
    items: list[VaultPointOut]
    next_cursor: str | None


class VaultPointNote(Schema):
    note: str | None = Field(default=None, max_length=2000)


class VaultBackupOut(Schema):
    """A backup job and its recovery point (``null`` until the job starts)."""

    job: VaultJobOut
    point: VaultPointOut | None
