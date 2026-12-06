"""User mapping (builder MX; decisions §17, spec §54.26): source accounts → existing Sonara accounts, new inactive
accounts with a claim invitation bound to them, historical profiles, or excluded. No automatic username matching
(suggestions only), never ``email_verified`` from source data, passwords never copied. MX registers ``users``.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import MigrationPlan, MigrationUserMapping, User
from sonara.services.migrate.base import not_built


def materialize(db: Session, plan: MigrationPlan, by: User) -> list[MigrationUserMapping]:
    """Create the accounts the plan's ``create``/``historical`` mappings need (inactive, no password; a claim
    invitation for ``create``) and set their ``user_id``; called at approval."""
    not_built("Creating accounts for migrated users")


def conflicts(db: Session, plan: MigrationPlan) -> list[dict[str, Any]]:
    """Mapping conflicts to show before migrating (two source accounts onto one, an account mapped elsewhere,
    excluded accounts with data)."""
    not_built("User mapping checks")


def suggestions(db: Session, plan: MigrationPlan, source_users: list[Any]) -> list[dict[str, Any]]:
    """Suggested Sonara accounts per source account (never applied automatically)."""
    not_built("User mapping suggestions")


__all__ = ["conflicts", "materialize", "suggestions"]
