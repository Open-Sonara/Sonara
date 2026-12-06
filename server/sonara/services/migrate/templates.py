"""Migration plan templates (builder MC; decisions §16, spec §54.48): the ``migration_plan`` template kind's validator
and applying a registry template to a plan (``template_ref``).

Contract: :func:`validate_plan_template` checks format, version, categories, modes and policies and **refuses**
credentials, URLs with userinfo, absolute paths, user ids and tokens (MX59); ``services/templates.py`` calls it for
the ``migration_plan`` kind.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import MigrationPlan, User
from sonara.services.migrate.base import not_built


def validate_plan_template(data: dict[str, Any]) -> dict[str, Any]:
    """A plan preset, normalized (no credentials, URLs, paths or user ids)."""
    not_built("Migration plan templates")


def create_draft(db: Session, user: User, data: dict[str, Any], *, name: str, ref: str | None = None
                 ) -> MigrationPlan:  # fmt: skip
    """Applying a ``migration_plan`` template (``services/templates.apply``): a draft plan with no source yet, the
    preset's settings validated, ``template_ref`` = ``ref``. Needs ``migration.use`` (checked by the caller)."""
    not_built("Migration plan templates")


def apply_template(db: Session, user: User, plan: MigrationPlan, data: dict[str, Any], *,
                   ref: str | None = None) -> MigrationPlan:  # fmt: skip
    """Apply a validated preset to a draft plan (``template_ref`` = ``ref``)."""
    not_built("Migration plan templates")


__all__ = ["apply_template", "create_draft", "validate_plan_template"]
