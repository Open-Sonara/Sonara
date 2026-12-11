"""Vault retention (owner: policies builder, decisions §5): which points a policy keeps (counts per period, minimum
age, pinned and held points, the last verified point), expiry after each backup, and the preview.

Stub until the policies builder implements it.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

__all__ = ["apply_after_backup", "point_keep_reasons", "preview"]


def apply_after_backup(db: Session, policy_id: uuid.UUID) -> None:
    """Expire the policy's points its retention no longer keeps (``status="expired"``, ``expires_at`` set); their
    objects become garbage once no other point uses them. Called by the engine after a point completes."""
    raise NotImplementedError("policies builder: apply_after_backup")


def point_keep_reasons(db: Session, point_id: uuid.UUID) -> list[str]:
    """Why a point is kept (``pinned``, ``legal_hold``, ``latest``, ``latest_verified``, ``daily``, ``weekly``,
    ``monthly``, ``yearly``, ``min_age``, ``base_of_incremental``…); empty when it would be expired."""
    raise NotImplementedError("policies builder: point_keep_reasons")


def preview(db: Session, *, policy_id: uuid.UUID | None = None) -> list[dict[str, Any]]:
    """What retention would keep and expire now, per point: ``{"point_id", "keep", "reasons"}``; all policies when
    ``policy_id`` is ``None``."""
    raise NotImplementedError("policies builder: preview")
