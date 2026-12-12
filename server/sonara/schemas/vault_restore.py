"""Sonara Vault restore and Explorer request shapes (Phase 40, restore builder). Answers are documented in
``docs/API.md`` (Vault, Restores and the Explorer); they are plain objects built by the services."""

from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field

from sonara.schemas.common import Schema

ConflictPolicy = Literal["missing_only", "merge", "keep_current", "use_backup", "copy", "ask"]
Decision = Literal["missing_only", "keep_current", "merge", "use_backup", "copy", "skip"]


class RestoreItemIn(Schema):
    type: str = Field(max_length=32)
    id: str = Field(min_length=1, max_length=200)


class RestoreSelectionIn(Schema):
    items: list[RestoreItemIn] = Field(min_length=1, max_length=500)
    options: dict[str, Any] = Field(default_factory=dict)


class RestoreTargetIn(Schema):
    library_root_id: uuid.UUID


class RestorePreviewIn(Schema):
    point_id: uuid.UUID
    source: Literal["point", "revision", "recycle_bin"] = "point"
    selection: RestoreSelectionIn
    conflict_policy: ConflictPolicy = "missing_only"
    target: RestoreTargetIn | None = None


class RestoreStartIn(Schema):
    restore_id: uuid.UUID
    decisions: dict[str, Decision] = Field(default_factory=dict, max_length=500)


class PointCompareIn(Schema):
    from_point_id: uuid.UUID
    to_point_id: uuid.UUID
    kind: str | None = Field(default=None, max_length=16)
    change: Literal["added", "removed", "modified"] | None = None
    cursor: str | None = Field(default=None, max_length=500)
    limit: int = Field(default=50, ge=1, le=200)
