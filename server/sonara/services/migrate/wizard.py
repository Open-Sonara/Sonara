"""The migration wizard (builder MX; spec §54.5): server-side drafts in ``migration_plans`` (``wizard_step``),
resumable, simple and advanced modes, server-side validation per step; credentials go straight to the credential
store and never into client state (MX42).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import MigrationPlan, User
from sonara.services.migrate.base import not_built


def advance(db: Session, user: User, plan: MigrationPlan, step: str, data: dict[str, Any]) -> MigrationPlan:
    """Validate and save one wizard step (``plans.WIZARD_STEPS``) of a draft."""
    not_built("The migration wizard")


__all__ = ["advance"]
