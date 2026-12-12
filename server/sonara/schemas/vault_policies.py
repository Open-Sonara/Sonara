"""Sonara Vault (Phase 40) inputs of the policies, destinations, profiles, assignments and retention routes
(owner: the policies builder). The JSON fields of a policy are taken as given and checked by
``services/vault/policies.validate`` so every source (API, profile, template) gets the same field-level errors."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema


class VaultDestinationIn(Schema):
    name: str = Field(min_length=1, max_length=100)
    storage_location_id: uuid.UUID
    prefix: str = Field(default="sonara-vault", max_length=420)
    encryption: Literal["none", "age"] = "none"
    key_id: str | None = Field(
        default=None, max_length=16
    )  # a Vault key's public id (``vk_…``, ``GET /vault/keys``)
    role_declared: Literal["auto", "local_rollback", "independent"] = "auto"
    failure_domain: dict[str, Any] | None = None
    immutable_days: int | None = None
    quota_bytes: int | None = None
    enabled: bool = True


class VaultDestinationPatch(Schema):
    name: str | None = Field(default=None, max_length=100)
    prefix: str | None = Field(default=None, max_length=420)
    enabled: bool | None = None
    encryption: Literal["none", "age"] | None = None
    key_id: str | None = Field(default=None, max_length=16)
    role_declared: Literal["auto", "local_rollback", "independent"] | None = None
    failure_domain: dict[str, Any] | None = None
    immutable_days: int | None = None
    quota_bytes: int | None = None


class VaultPolicyIn(Schema):
    """Every field of a policy (``PATCH`` takes any of them). JSON fields are checked by the service."""

    name: str | None = None
    description: str | None = None
    enabled: bool | None = None
    needs_review: bool | None = None
    backup_type: str | None = None
    categories: list[str] | None = None
    library_root_ids: list[uuid.UUID] | None = None
    destination_ids: list[uuid.UUID] | None = None
    schedule: dict[str, Any] | None = None
    full_every: dict[str, Any] | None = None
    encryption_required: bool | None = None
    compression: str | None = None
    retention: dict[str, Any] | None = None
    verification: dict[str, Any] | None = None
    restore_test: dict[str, Any] | None = None
    limits: dict[str, Any] | None = None
    priority: str | None = None
    failure: dict[str, Any] | None = None
    notify: dict[str, Any] | None = None
    rpo_minutes: int | None = None
    rto_minutes: int | None = None
    protection_target: str | None = None


class VaultAssessIn(Schema):
    destination_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)
    protection_target: Literal["none", "3-2-1", "3-2-1-1-0"] = "3-2-1"


class VaultPolicyImportIn(Schema):
    content: dict[str, Any]
    name: str | None = Field(default=None, max_length=100)


class VaultProfileUseIn(Schema):
    destination_ids: list[uuid.UUID] = Field(default_factory=list, max_length=100)
    name: str | None = Field(default=None, max_length=100)
    library_root_ids: list[uuid.UUID] | None = None
    enabled: bool = True


class VaultAssignmentIn(Schema):
    policy_id: uuid.UUID
    target_kind: Literal["global", "library", "collection", "operation"]
    target_id: str | None = Field(default=None, max_length=200)
    required: bool = False


class VaultAssignmentPatch(Schema):
    required: bool


class VaultRetentionIn(Schema):
    policy_id: uuid.UUID | None = None
