"""Storage and cost estimates for previews (builder MA; spec §54.12): local and cloud storage growth, transfer volume,
request counts and estimated cloud cost with ``COST_NOTICE`` (``storage/costs.py``), quotas and allowances, proposed
destructive operations (move deletions). Also MA's approval check (space and quotas at approval time).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import MigrationJob, User
from sonara.services.migrate.base import not_built
from sonara.services.migrate.engine import PreviewContext


@dataclass(slots=True)
class StorageEstimate:
    local_bytes: int | None = None
    cloud_bytes: int | None = None
    transfer_bytes: int | None = None
    requests: int | None = None
    cost: dict[str, Any] | None = None  # storage/costs.py estimate shape, with its notice
    cost_notice: str | None = None
    quotas: list[dict[str, Any]] = field(default_factory=list)
    destructive: list[dict[str, Any]] = field(default_factory=list)


def estimate_media(pctx: PreviewContext) -> StorageEstimate:
    """What the media category would add, transfer and cost (nothing written)."""
    not_built("Storage estimates")


def check_space(db: Session, job: MigrationJob, user: User) -> list[str]:
    """Approval check (``engine.approval_check``): problems with space, quotas or allowances right now."""
    not_built("Storage checks at approval")


__all__ = ["StorageEstimate", "check_space", "estimate_media"]
