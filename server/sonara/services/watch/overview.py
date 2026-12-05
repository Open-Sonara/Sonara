"""WX: the Watch overview (§53.33): the metrics from their owners' ``metrics(db, user)`` (:data:`OWNERS`); a metric
whose owner isn't built (NotSupported) is left out and named in ``unavailable``, never faked. WX computes
``pending_approvals``, ``acquisition_opportunities`` and ``temporary_quality_fallbacks`` from existing services
(Collections review, Quality).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.watch.base import not_built

# metric -> (module under sonara.services.watch, function); None: WX computes it in this module
OWNERS: dict[str, tuple[str, str] | None] = {
    "monitored_artists": ("usage", "metrics"),
    "upcoming_releases": ("calendar", "metrics"),
    "releases_this_week": ("calendar", "metrics"),
    "newly_discovered_recordings": ("releases", "metrics"),
    "pending_approvals": None,
    "acquisition_opportunities": None,
    "recently_completed_releases": ("releases", "metrics"),
    "temporary_quality_fallbacks": None,
    "active_monitoring_jobs": ("usage", "metrics"),
    "provider_failures": ("usage", "metrics"),
    "deferred_jobs": ("usage", "metrics"),
    "monitoring_request_usage": ("usage", "metrics"),
}


@dataclass(slots=True)
class OverviewView:
    """``GET /watch/overview``."""

    metrics: dict[str, Any] = field(default_factory=dict)  # METRICS keys that are available
    unavailable: list[str] = field(default_factory=list)  # METRICS keys whose owner isn't built
    pages: list[str] = field(default_factory=list)  # built Watch pages (web nav keys) for quick links


def summary(db: Session, user: User) -> OverviewView:
    """The person's overview."""
    not_built("The Watch overview")


__all__ = ["OWNERS", "OverviewView", "summary"]
