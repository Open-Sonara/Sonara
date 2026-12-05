"""WE: catalog providers as Watch sees them (§53.6, 53.45, the Provider Status page): what each can do (its catalog
capabilities, including the Phase 37 ones: ``catalog_changes``, ``release_availability``, ``regional_availability``,
``event_notifications``, ``label_releases``, ``catalog_search``), what it can't (plainly, from the audit's table),
health, budget use, blocks and the last success. Module catalog providers count too (their declared capabilities).
"""

from __future__ import annotations

from sqlalchemy.orm import Session

from sonara.services.watch.base import not_built
from sonara.services.watch.types import ProviderStatus

# What built-in providers can't do, per capability (WE fills it from audit-catalog's table): {provider: {capability:
# reason}}; the Provider Status page and the Watch settings show the reason instead of hiding the option.
UNAVAILABLE: dict[str, dict[str, str]] = {}


def capabilities(provider: str) -> list[str]:
    """A provider's catalog capabilities (``Capability`` values) as Watch uses them."""
    not_built("Provider status")


def status(db: Session) -> list[ProviderStatus]:
    """Every catalog provider's status for ``GET /watch/providers`` (configured or not, in a stable order)."""
    not_built("Provider status")


__all__ = ["UNAVAILABLE", "capabilities", "status"]
