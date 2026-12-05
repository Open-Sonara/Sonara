"""WS: discovery searches (§53.23). Structured filters only (:data:`FILTERS`: genre/tag, type, label, date window,
country, composer, version type), MusicBrainz search by default, Deezer optional; at least
``watch.search_min_interval_hours`` between runs, at most ``watch.search_results_per_run`` new results per run, the
person's cap; no unrestricted crawling. Matches → ``watch.discovery_matched`` (user scope) and the Discovery Inbox
(kind ``search_match``).
"""

from __future__ import annotations

from typing import Any

from sqlalchemy.orm import Session

from sonara.models import ExternalCatalogReference, MonitoringTarget, User
from sonara.services.watch.base import not_built
from sonara.services.watch.targets import TargetDraft
from sonara.services.watch.types import RequestBudget

FILTERS = ("genre", "tag", "primary_type", "secondary_type", "label", "date_from", "date_to", "country", "composer",
           "version_type", "provider")  # fmt: skip


def validate_filters(filters: dict[str, Any]) -> dict[str, Any]:
    """Normalized filters (ValidationFailed per field); at least one narrowing filter is required."""
    not_built("Discovery searches")


def prepare(db: Session, user: User, subject: dict[str, Any], filters: dict[str, Any]) -> TargetDraft:
    """``subject`` is empty (``{}``); the reference id is the SHA-256 of the canonical filters, so the same search
    by two people is one reference."""
    not_built("Discovery searches")


def check(
    db: Session, ref: ExternalCatalogReference, targets: list[MonitoringTarget], budget: RequestBudget
) -> int:
    """Run the search once (within the interval and budget); record new results; returns new matches."""
    not_built("Discovery searches")


__all__ = ["FILTERS", "check", "prepare", "validate_filters"]
