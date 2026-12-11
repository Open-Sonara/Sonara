"""Recovery objectives (owner: recovery builder, decisions §9): a policy's recovery point objective (how old the
newest usable point may be) and recovery readiness, evaluated for the dashboard and alerts.

Stub until the recovery builder implements it.
"""

from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy.orm import Session

__all__ = ["evaluate"]


def evaluate(db: Session, policy_id: uuid.UUID) -> dict[str, Any]:
    """The policy's objective state: ``{"status": "met"|"at_risk"|"missed"|"unknown", "newest_point_at",
    "rpo_minutes", "independent_copy", "verified", "restore_tested", "reasons": [...]}``."""
    raise NotImplementedError("recovery builder: objectives.evaluate")
