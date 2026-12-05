"""WS: community module target types (manifest ``watch_targets``; permission ``watch:targets``, capability
``watch_targets``; see ``docs/module-protocol-v1.json``). A module declares target types (key, label, fields,
minimum interval); a person creates a target of kind ``module`` with ``module_type`` ``<module id>:<key>``; the
module provider's ``watch_check`` operation receives ``{type, filters, since, cursor}`` and returns ``{items,
cursor}`` with at most ``MAX_WATCH_ITEMS`` items of the declared kinds. Items are validated, passed through
``core/text.plain_text`` and recorded as change events (``source_kind`` module); requests count against the
module provider's budget. A module never receives who the person is.
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import ExternalCatalogReference, MonitoringTarget, User
from sonara.services.watch.base import not_built
from sonara.services.watch.targets import TargetDraft
from sonara.services.watch.types import RequestBudget


def types(db: Session) -> list[dict[str, Any]]:
    """Installed and enabled modules' target types: ``[{module_type, module_id, key, label, description, fields,
    min_interval_minutes}]``."""
    not_built("Module target types")


def validate_filters(db: Session, module_type: str, filters: dict[str, Any]) -> dict[str, Any]:
    """Filters checked against the type's declared fields (ValidationFailed per field)."""
    not_built("Module target types")


def prepare(db: Session, user: User, subject: dict[str, Any], filters: dict[str, Any]) -> TargetDraft:
    """``subject``: ``{"module_type"}``; ``filters``: the type's fields."""
    not_built("Module target types")


def check(
    db: Session, ref: ExternalCatalogReference, targets: list[MonitoringTarget], budget: RequestBudget
) -> int:
    """Call the module's ``watch_check`` once for the reference; record validated items; returns new matches."""
    not_built("Module target types")


__all__ = ["check", "prepare", "types", "validate_filters"]
