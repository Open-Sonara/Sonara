"""WE: the monitoring pass's scheduling and budgets (§53.30-53.32, 53.45). One batched pass per kind of work; no
scheduler per artist or target. ``collections.catalog_refresh`` (``collections/refresh.run_due``, WE) refreshes artist
and release references; ``watch.targets`` (:func:`run_targets`) checks monitoring targets through WS's
``targets.run_due(db, budget)``; both spend one :class:`~sonara.services.watch.types.RequestBudget`.

Adaptive ``next_refresh_at`` (:func:`next_refresh_at`): around a release date (``watch.interval_due_hours`` within
``due_window_days``), something announced within ``near_days`` (``interval_near_hours``), active artists
(``interval_far_hours``), inactive ones (``interval_inactive_hours``), never shorter than a monitor's own interval
allows; ±``jitter_pct``; failures back off from ``backoff_min_minutes`` to ``backoff_max_hours`` keeping the last
verified state; ``priority`` orders due references (explicit targets before speculative ones). All through the clock
seam.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Any

from sqlalchemy.orm import Session

from sonara.models import CollectionJob, ExternalCatalogReference, User
from sonara.services.watch.base import not_built
from sonara.services.watch.types import InboxItem, RequestBudget


def budget(db: Session) -> RequestBudget:
    """This pass's request budget: the global catalog budget (``collections.catalog_requests_per_run`` / ``_per_day``)
    and per-provider daily caps (``watch.provider_requests_per_day``), Redis hot counters, the
    ``monitoring_provider_usage`` rollup and per-provider 429 blocks."""
    not_built("Per-provider monitoring budgets")


def next_refresh_at(db: Session, ref: ExternalCatalogReference, *, upcoming: date | None,
                    last_release: date | None, failed: bool = False,
                    now: datetime | None = None) -> datetime:  # fmt: skip
    """When a reference is due again (adaptive interval with jitter; backoff after a failure)."""
    not_built("Adaptive monitoring schedules")


def run_targets(db: Session) -> dict[str, Any]:
    """``watch.targets``: build the budget and run WS's ``targets.run_due(db, budget)`` (NotSupported until WS),
    deferring with one notice and ``watch.quota_reached`` when the budget runs out. Returns counts."""
    not_built("The monitoring target pass")


def inbox_items(db: Session, user: User, *, since: datetime | None, limit: int) -> list[InboxItem]:
    """Discovery Inbox source ``engine``: the person's monitoring issues (a failing reference they rely on, refreshes
    deferred by a budget, a cap reached; kind ``monitoring_issue``) and enrollment proposals (kind
    ``artist_proposal``, item key ``artist:<mbid>``)."""
    not_built("Monitoring issues in the Discovery Inbox")


def run_preview_job(db: Session, job: CollectionJob) -> dict[str, Any]:
    """The ``watch_preview`` job: an enrollment preview (``params.user_id``, ``params.rules``) as its result."""
    not_built("Enrollment previews")


__all__ = ["budget", "inbox_items", "next_refresh_at", "run_preview_job", "run_targets"]
