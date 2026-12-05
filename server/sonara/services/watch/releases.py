"""WR: release queries (§53.36-53.38; WX22) behind ``GET /watch/releases`` and ``GET /watch/releases/{id}``, used by
WX's release page and Monitored Releases, WN's calendar and WD's Radar. Every query applies the person's library
restrictions explicitly (the catalog tables have no RLS), and per-person fields (followed, monitored, owned,
acquired/missing, completeness) are computed for the asker only.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import date
from typing import Any, Literal

from sqlalchemy.orm import Session

from sonara.models import User
from sonara.services.watch.base import Page, not_built
from sonara.services.watch.types import ChangeEventView, DateChange, ReleaseSummary


@dataclass(slots=True)
class ReleaseFilters:
    """``GET /watch/releases`` query (all optional, combined with AND)."""

    lifecycle: list[str] = field(default_factory=list)  # LIFECYCLES
    upcoming: bool | None = None  # lifecycle in LIFECYCLES_UPCOMING
    confirmed: bool | None = None  # True: day precision with official/catalog confidence; False: provisional
    primary_type: list[str] = field(default_factory=list)
    secondary_types: list[str] = field(default_factory=list)
    followed: bool | None = None  # by an artist the person follows
    monitored: bool | None = None  # by an artist or release the person monitors
    owned: bool | None = None  # an edition is in the library
    missing: bool | None = None  # the person has missing recordings for it
    artist_id: uuid.UUID | None = None
    musicbrainz_artist_id: uuid.UUID | None = None
    album_id: uuid.UUID | None = (
        None  # groups with an edition linked to this local album (the album page's panel)
    )
    label: str | None = None
    genre: str | None = None
    date_from: date | None = None  # by the start of the date's period
    date_to: date | None = None
    q: str | None = None
    sort: Literal["date", "-date", "title", "changed"] = "-date"


@dataclass(slots=True)
class EditionView:
    id: uuid.UUID
    title: str
    format: str | None
    country: str | None
    date: str | None
    date_precision: str
    label: str | None
    catalog_number: str | None
    status: str | None  # official, cancelled, withdrawn …
    track_count: int | None
    album_id: uuid.UUID | None  # owned
    providers: list[str] = field(default_factory=list)


@dataclass(slots=True)
class TrackAvailability:
    """One track of the main edition and where the person stands with it."""

    position: int
    disc: int
    title: str
    recording_mbid: uuid.UUID | None
    available_since: str | None  # out on an earlier edition (a pre-released single)
    owned_track_id: uuid.UUID | None
    missing_recording_id: uuid.UUID | None
    state: str  # owned, released, upcoming, requested, missing


@dataclass(slots=True)
class ReleaseDetail:
    """``GET /watch/releases/{id}``: the release page's data. Sections whose owner isn't built are None."""

    summary: ReleaseSummary
    editions: list[EditionView]
    sources: list[dict[str, Any]]  # [{provider, external_id, checked_at}] (no URLs to private APIs)
    date_history: list[DateChange]
    changes: list[ChangeEventView]
    tracks: list[TrackAvailability]
    completion: dict[str, Any] | None  # {owned, released, total, partial} for the person
    collection_id: uuid.UUID | None  # the person's release collection, when they monitor it
    acquisition: dict[str, Any] | None  # {requested, in_progress, sources_available} for the person
    quality: dict[str, Any] | None  # from Quality (compliance of owned recordings), None without access
    storage: dict[str, Any] | None  # replication status from Storage, None without access
    regions: list[Any] | None = None  # availability.RegionAvailability


def list_releases(db: Session, user: User, filters: ReleaseFilters, *, limit: int = 50,
                  cursor: str | None = None) -> Page[ReleaseSummary]:  # fmt: skip
    """Release groups matching ``filters`` that the person may see, with followed/monitored/owned filled."""
    not_built("Release lists")


def detail(db: Session, user: User, release_group_id: uuid.UUID) -> ReleaseDetail:
    """One release group for the person (NotFound when restrictions hide it)."""
    not_built("Release details")


def summaries(db: Session, user: User, release_group_ids: list[uuid.UUID]) -> list[ReleaseSummary]:
    """Summaries of these groups for the person, in the given order, hidden ones left out (for WN, WD and WX)."""
    not_built("Release lists")


def metrics(db: Session, user: User) -> dict[str, Any]:
    """Overview metrics owned by WR: ``newly_discovered_recordings`` (last 7 days, the person's monitored scope) and
    ``recently_completed_releases`` (their release collections completed in the last 30 days)."""
    not_built("Release metrics")


__all__ = ["EditionView", "ReleaseDetail", "ReleaseFilters", "TrackAvailability", "detail", "list_releases",
           "metrics", "summaries"]  # fmt: skip
