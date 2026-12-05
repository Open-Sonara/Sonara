"""Sonara Quality (Phase 36), QC: request bodies of the Collections, notification and report routes
(``api/v1/quality_automation.py``). Answers are plain dicts documented in docs/API.md."""

from __future__ import annotations

import uuid
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

UpgradeState = Literal["below_quality", "temporary", "acceptable"]
DEFAULT_STATES: tuple[UpgradeState, ...] = ("below_quality", "temporary")


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


class QualityNotificationsIn(_In):
    """``PUT /quality/notifications``: only the keys given change; null goes back to the server's default."""

    frequency: Literal["instant", "daily", "weekly"] | None = None
    min_severity: Literal["info", "warning", "error"] | None = None


class QualityReportIn(_In):
    period: Literal["day", "week", "month"] = "week"
    send: bool = False


class CollectionUpgradeRequestsIn(_In):
    """``POST /collections/{id}/quality/upgrade-requests``: the collection's owned recordings to ask a better asset
    of (``track_ids``), or every owned recording in one of ``states`` (default: below the quality wanted and
    temporary fallbacks), at most ``limit``."""

    track_ids: list[uuid.UUID] = Field(default_factory=list, max_length=500)
    states: list[UpgradeState] = Field(default_factory=lambda: list(DEFAULT_STATES), max_length=3)
    limit: int = Field(default=100, ge=1, le=500)
