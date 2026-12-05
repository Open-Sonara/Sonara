"""WX: the Watch overview (§53.33): the metrics from their owners' ``metrics(db, user)`` (:data:`OWNERS`); a metric
whose owner isn't built (NotSupported) is left out and named in ``unavailable``, never faked. WX computes
``pending_approvals``, ``acquisition_opportunities`` and ``temporary_quality_fallbacks`` from existing services
(Collections review, Quality).

* ``pending_approvals``: missing recordings the person can see (their collections, shared and system ones they may
  see, their wishlist) whose download waits for approval (``awaiting_approval``; Collections' review queue counts the
  same rows).
* ``acquisition_opportunities``: the same missing recordings for which an authorized source was found
  (``candidate_found``): they can be acquired or approved now.
* ``temporary_quality_fallbacks``: recordings in the person's collections that Sonara Quality keeps as a temporary
  fallback below the quality wanted (``recording_quality_status.temporary``); left out while Quality's assessment
  isn't built.

The view also carries the ``watch_dashboard`` panel (the widgets the person shows, in their order), whether Watch is
pinned to the sidebar (``page:watch``), the pages that work on this server (from the code, never from data) and the
catalog's state, so a server without catalog checks (a local-only install, §53.50 #24) says so instead of showing
zeros as if something were checked.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import distinct, func, select
from sqlalchemy.orm import Session

from sonara.models import (
    Collection,
    CollectionRequirement,
    RecordingQualityStatus,
    Track,
    User,
    UserPinnedCollection,
)
from sonara.services.collections.base import NotSupported as CollectionsNotSupported
from sonara.services.watch.base import NotSupported
from sonara.services.watch.types import METRICS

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

# The Watch center's pages (web nav keys) and the service function each needs: a page is listed in ``pages`` when its
# function is built (the same test as Quality's overview: a stub's body only calls ``not_built``). None: always there.
PAGE_PARTS: dict[str, tuple[str, str] | None] = {
    "overview": None,
    "radar": ("radar", "get"),
    "upcoming": ("calendar", "upcoming"),
    "calendar": ("calendar", "releases"),
    "inbox": ("inbox", "items"),
    "artists": None,
    "releases": None,
    "compositions": ("targets", "list_targets"),
    "playlists": ("playlists", "list_watched"),
    "searches": ("targets", "list_targets"),
    "targets": ("targets", "list_targets"),
    "videos": ("videos", "list_videos"),
    "activity": None,
    "notifications": ("reminders", "list_reminders"),
    "profiles": ("profiles", "explain"),
    "providers": ("providers", "status"),
    "settings": None,
}
PIN_KEY = "page:watch"


@dataclass(slots=True)
class OverviewView:
    """``GET /watch/overview``."""

    metrics: dict[str, Any] = field(default_factory=dict)  # METRICS keys that are available
    unavailable: list[str] = field(default_factory=list)  # METRICS keys whose owner isn't built
    pages: list[str] = field(default_factory=list)  # built Watch pages (web nav keys) for quick links
    # WX additions (Phase 37): the person's dashboard panel, the sidebar pin and the catalog's state
    widgets: dict[str, Any] = field(default_factory=dict)  # the watch_dashboard panel: {widgets, hidden}
    pinned: bool = False  # page:watch is pinned to the person's sidebar
    catalog: dict[str, Any] = field(
        default_factory=dict
    )  # {monitoring_enabled, requests_per_day, providers, local_only}


def _function(module: str, name: str) -> Callable[..., Any]:
    """A Watch service function looked up on its module at call time (so tests' stand-ins reach it)."""
    found: Callable[..., Any] = getattr(importlib.import_module(f"sonara.services.watch.{module}"), name)
    return found


def _missing_counts(db: Session, user: User) -> dict[str, int] | None:
    from sonara.services.collections import missing

    try:
        return missing.counts(db, user)
    except CollectionsNotSupported:
        return None


def _quality_fallbacks(db: Session, user: User) -> int | None:
    """Recordings in collections the person can see that Quality keeps as a temporary fallback (None while Quality's
    assessment isn't built). Reads ``tracks``, so the person's content restrictions apply."""
    from sonara.services.collections import access
    from sonara.services.quality import status
    from sonara.services.quality.overview import built

    if not built(status.refresh):
        return None
    query = (
        select(func.count(distinct(Track.id)))
        .select_from(CollectionRequirement)
        .join(Collection, Collection.id == CollectionRequirement.collection_id)
        .join(Track, Track.id == CollectionRequirement.satisfied_track_id)
        .join(RecordingQualityStatus, RecordingQualityStatus.track_id == Track.id)
        .where(
            access.visible(user), Collection.state != "archived", RecordingQualityStatus.temporary.is_(True)
        )
    )
    return int(db.scalar(query) or 0)


def _local_metrics(db: Session, user: User) -> dict[str, Any]:
    out: dict[str, Any] = {}
    counts = _missing_counts(db, user)
    if counts is not None:
        out["pending_approvals"] = int(counts.get("awaiting_approval", 0))
        out["acquisition_opportunities"] = int(counts.get("candidate_found", 0))
    fallbacks = _quality_fallbacks(db, user)
    if fallbacks is not None:
        out["temporary_quality_fallbacks"] = fallbacks
    return out


def built_pages() -> list[str]:
    """The Watch pages whose service is built on this server, in the nav's order (from the code, never from data)."""
    from sonara.services.quality.overview import built

    pages = []
    for page, part in PAGE_PARTS.items():
        if part is None or built(_function(*part)):
            pages.append(page)
    return pages


def catalog_state(db: Session) -> dict[str, Any]:
    """Whether this server checks catalogs at all: Collections' monitoring switch, its daily request budget and the
    catalog providers that can list an artist's releases here. ``local_only``: nothing is checked, so Watch works
    from the library and stored catalog data only (§53.50 #24)."""
    from sonara.providers.catalog import registry
    from sonara.providers.catalog.base import Capability
    from sonara.services.settings import CollectionSettings, get_group

    cfg = get_group(db, "collections", CollectionSettings)
    providers = [p.name for p in registry.all_providers()
                 if p.supports(Capability.ARTIST_DISCOGRAPHY) and p.available()]  # fmt: skip
    checking = cfg.enabled and cfg.monitoring_enabled and cfg.catalog_requests_per_day > 0 and bool(providers)
    return {"monitoring_enabled": bool(cfg.enabled and cfg.monitoring_enabled),
            "requests_per_day": cfg.catalog_requests_per_day, "providers": providers,
            "local_only": not checking}  # fmt: skip


def summary(db: Session, user: User) -> OverviewView:
    """The person's overview."""
    from sonara.services import workspace

    found: dict[str, Any] = {}
    unavailable: list[str] = []
    calls: dict[tuple[str, str], list[str]] = {}
    for key in METRICS:
        owner = OWNERS.get(key)
        if owner is not None:
            calls.setdefault(owner, []).append(key)
    for owner, keys in calls.items():
        try:
            values = _function(*owner)(db, user)
        except NotSupported:
            continue
        found.update({k: values[k] for k in keys if k in values})
    found.update(_local_metrics(db, user))
    metrics = {key: found[key] for key in METRICS if key in found}
    unavailable = [key for key in METRICS if key not in metrics]
    pinned = db.get(UserPinnedCollection, (user.id, PIN_KEY)) is not None
    return OverviewView(metrics=metrics, unavailable=unavailable, pages=built_pages(),
                        widgets=workspace.panels(db, user)["watch_dashboard"], pinned=pinned,
                        catalog=catalog_state(db))  # fmt: skip


__all__ = ["OWNERS", "PAGE_PARTS", "OverviewView", "built_pages", "catalog_state", "summary"]
