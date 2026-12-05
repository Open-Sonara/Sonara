"""Shared shapes of Sonara Watch: the dataclasses every builder returns and accepts, so services, routes and the web
client agree (contracts.md lists them). Routes serialize them with ``fastapi.encoders.jsonable_encoder``.

Implemented here (the foundation): the vocabularies, :func:`date_precision`, the item key helpers and the
``from_row`` constructors. Builders add fields only at the end, with defaults, and say so in their merge notes.
"""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Literal, Protocol

from sonara.models import CatalogChangeEvent, ExternalCatalogReference, MonitoringTarget, ReleaseGroup
from sonara.models.watch import (
    CHANGE_TYPES,
    DATE_CONFIDENCES,
    DATE_PRECISIONS,
    LIFECYCLES,
    LIFECYCLES_UPCOMING,
    TARGET_KINDS,
)

Lifecycle = Literal["unconfirmed", "announced", "scheduled", "pre_release", "partially_released", "released",
                    "available", "delayed", "cancelled", "withdrawn", "unavailable", "archived"]  # fmt: skip
DatePrecision = Literal["day", "month", "year", "window", "unknown"]
DateConfidence = Literal["official", "catalog", "unconfirmed", "conflicting"]
ChangeType = Literal["addition", "update", "removal", "correction", "lifecycle", "announcement", "collaboration",
                     "video", "version"]  # fmt: skip
TargetKind = Literal["label", "composition", "credit_role", "channel", "feed", "search", "module"]
# What a monitoring profile's per-type ``actions`` map says to do with a discovery (WP resolves it, WE/WS/WM apply it)
DiscoveryAction = Literal["auto", "ask", "wishlist", "notify", "ignore"]
DISCOVERY_ACTIONS = ("auto", "ask", "wishlist", "notify", "ignore")

# --- Discovery Inbox (WD aggregates; WE, WR, WS, WM provide items) ------------------------------------------------

INBOX_KINDS = (
    "announcement",  # an announced or unconfirmed release (WR; feeds: WS)
    "new_release",  # a newly released release of something monitored (WR)
    "catalog_addition",  # an edition or recording added to a known release (WR)
    "older_release",  # a newly discovered older release, never "new" (WR, WC33)
    "upcoming",  # an upcoming release worth a reminder (WR)
    "collaboration",  # a monitored artist appears on someone else's release (WS)
    "artist_proposal",  # a collaborator or enrollment candidate proposed for monitoring (WS, WE)
    "alternative_version",  # a cover, remix, nightcore… of a monitored composition (WS)
    "search_match",  # a discovery search result (WS)
    "label_release",  # a release of a monitored label (WS)
    "music_video",  # a video of something monitored (WM)
    "playlist_change",  # an external playlist changed (WM)
    "acquisition_opportunity",  # an authorized source found for something missing (WD from Collections review)
    "approval",  # something waits for approval (WD from Collections review)
    "monitoring_issue",  # a failing reference, a deferred refresh, a cap reached (WE)
)
INBOX_ACTIONS = ("play", "preview", "view_source", "acquire", "wishlist", "add_to_playlist", "monitor_artist",
                 "monitor_composition", "monitor_release", "remind", "approve", "dismiss", "snooze", "ignore", "done",
                 "restore", "adjust_profile")  # fmt: skip
# Stable item key prefixes (WX19): the same thing keeps the same key however often items are regenerated.
ITEM_KEY_PREFIXES = {
    "rg": "release group id",
    "edition": "release edition id",
    "change": "catalog change event id (announcements, feed items, collaborations without a release group)",
    "ext": "external recording id",
    "video": "music video id",
    "artist": "MusicBrainz artist id (artist:name:<name key> without one)",
    "missing": "missing recording id",
    "candidate": "discovery candidate id",
    "entry": "subscription entry id",
    "reference": "provider:kind:external id of a failing reference",
}


def item_key(prefix: str, value: object) -> str:
    """A stable Discovery Inbox key (``rg:<id>``, ``video:<id>`` …; at most 200 characters). Keys travel in URL paths
    (``/watch/discoveries/{item_key}``), so ``%`` and ``/`` in the value are escaped (``%25``, ``%2F``); clients
    send keys percent-encoded (``encodeURIComponent``) and use them as given otherwise."""
    if prefix not in ITEM_KEY_PREFIXES:
        raise ValueError(f"unknown item key prefix {prefix!r}")
    key = f"{prefix}:{str(value).replace('%', '%25').replace('/', '%2F')}"
    if len(key) > 200:
        raise ValueError("item keys are at most 200 characters")
    return key


def date_precision(value: str | None) -> DatePrecision:
    """The precision of a catalog date string (YYYY-MM-DD day, YYYY-MM month, YYYY year, else unknown)."""
    if not value:
        return "unknown"
    return {10: "day", 7: "month", 4: "year"}.get(len(value), "unknown")  # type: ignore[return-value]


# --- releases -----------------------------------------------------------------------------------------------------


@dataclass(slots=True)
class ReleaseSummary:
    """A release group as every Watch view shows it: what it is, its date with precision and confidence (never a
    day that wasn't given), and its catalog lifecycle. ``followed``/``monitored``/``owned`` are for the person asking
    (None: not computed by this query)."""

    release_group_id: uuid.UUID
    title: str
    artist_name: str | None
    artist_id: uuid.UUID | None
    musicbrainz_artist_id: uuid.UUID | None
    musicbrainz_release_group_id: uuid.UUID | None
    primary_type: str | None
    secondary_types: list[str]
    date: str | None  # YYYY, YYYY-MM or YYYY-MM-DD as the catalog gives it
    date_precision: DatePrecision
    date_confidence: DateConfidence | None
    release_timezone: str | None
    lifecycle: Lifecycle
    lifecycle_changed_at: datetime | None
    announced_at: datetime | None
    released_at: datetime | None
    checked_at: datetime | None
    genres: list[str] = field(default_factory=list)
    album_id: uuid.UUID | None = None  # an owned album that is one of its editions
    artwork_url: str | None = None  # the preferred edition's provider artwork (in-app only, never in feeds)
    followed: bool | None = None
    monitored: bool | None = None
    owned: bool | None = None
    acquisition_mode: str | None = (
        None  # WN: the person's acquisition mode for it (release collection, else follow)
    )

    @classmethod
    def from_group(cls, group: ReleaseGroup, **extra: Any) -> ReleaseSummary:
        return cls(release_group_id=group.id, title=group.title, artist_name=group.artist_name,
                   artist_id=group.artist_id, musicbrainz_artist_id=group.musicbrainz_artist_id,
                   musicbrainz_release_group_id=group.musicbrainz_release_group_id,
                   primary_type=group.primary_type, secondary_types=list(group.secondary_types or []),
                   date=group.first_release_date,
                   date_precision=group.date_precision,  # type: ignore[arg-type]
                   date_confidence=group.date_confidence,  # type: ignore[arg-type]
                   release_timezone=group.release_timezone,
                   lifecycle=group.lifecycle,  # type: ignore[arg-type]
                   lifecycle_changed_at=group.lifecycle_changed_at, announced_at=group.announced_at,
                   released_at=group.released_at, checked_at=group.checked_at, genres=list(group.genres or []),
                   **extra)  # fmt: skip


@dataclass(slots=True)
class Transition:
    """A lifecycle change of a release group (WR writes it; WN, WD and WX read it)."""

    release_group_id: uuid.UUID
    before: Lifecycle | None
    after: Lifecycle
    at: datetime
    reason: str  # date_passed, tracklist_listed, date_moved_later, edition_cancelled, edition_withdrawn, single_out…


@dataclass(slots=True)
class DateChange:
    """One row of ``release_date_history`` as views show it."""

    observed_at: datetime
    provider: str | None
    edition_id: uuid.UUID | None
    old_value: str | None
    new_value: str | None
    old_precision: DatePrecision | None
    new_precision: DatePrecision | None
    confidence: DateConfidence | None


@dataclass(slots=True)
class ChangeEventView:
    """One ``catalog_change_events`` row as views show it (activity, Discovery Inbox, release history)."""

    id: uuid.UUID
    change_type: ChangeType
    subject_kind: str
    field: str | None
    old_value: Any
    new_value: Any
    title: str | None
    provider: str | None
    confidence: DateConfidence | None
    is_new_release: bool
    observed_at: datetime
    artist_id: uuid.UUID | None = None
    musicbrainz_artist_id: uuid.UUID | None = None
    release_group_id: uuid.UUID | None = None
    edition_id: uuid.UUID | None = None
    track_id: uuid.UUID | None = None
    external_recording_id: uuid.UUID | None = None
    music_video_id: uuid.UUID | None = None

    @classmethod
    def from_row(cls, row: CatalogChangeEvent) -> ChangeEventView:
        return cls(id=row.id, change_type=row.change_type,  # type: ignore[arg-type]
                   subject_kind=row.subject_kind, field=row.field, old_value=row.old_value,
                   new_value=row.new_value, title=row.title, provider=row.provider,
                   confidence=row.confidence,  # type: ignore[arg-type]
                   is_new_release=row.is_new_release, observed_at=row.observed_at, artist_id=row.artist_id,
                   musicbrainz_artist_id=row.musicbrainz_artist_id, release_group_id=row.release_group_id,
                   edition_id=row.edition_id, track_id=row.track_id,
                   external_recording_id=row.external_recording_id, music_video_id=row.music_video_id)  # fmt: skip


# --- targets ------------------------------------------------------------------------------------------------------


@dataclass(slots=True, frozen=True)
class ReferenceKey:
    """The shared ``external_catalog_references`` row a target (or a follow) is refreshed through."""

    provider: str
    kind: str
    external_id: str


@dataclass(slots=True)
class TargetView:
    """A person's monitoring target as views show it, with its shared reference's schedule."""

    id: uuid.UUID
    kind: TargetKind
    name: str
    reference: ReferenceKey
    module_type: str | None
    state: str  # active, paused, archived
    paused_reason: str | None
    monitoring: str
    acquisition_mode: str
    profile_id: uuid.UUID | None
    filters: dict[str, Any]
    overrides: dict[str, Any]
    priority: int
    origin: str
    artist_id: uuid.UUID | None
    composition_id: uuid.UUID | None
    created_at: datetime
    paused_at: datetime | None
    last_matched_at: datetime | None
    last_checked_at: datetime | None = None  # the reference's checked_at
    next_check_at: datetime | None = None  # the reference's next_refresh_at
    last_error: str | None = None  # the reference's last_error (plain text, no URLs)
    matches: int | None = None
    url: str | None = None  # WS: the address a feed or channel target watches (its owner's view only)

    @classmethod
    def from_row(cls, row: MonitoringTarget, ref: ExternalCatalogReference | None = None) -> TargetView:
        return cls(id=row.id, kind=row.kind,  # type: ignore[arg-type]
                   name=row.name, reference=ReferenceKey(row.ref_provider, row.ref_kind, row.ref_external_id),
                   module_type=row.module_type, state=row.state, paused_reason=row.paused_reason,
                   monitoring=row.monitoring, acquisition_mode=row.acquisition_mode, profile_id=row.profile_id,
                   filters=dict(row.filters or {}), overrides=dict(row.overrides or {}), priority=row.priority,
                   origin=row.origin, artist_id=row.artist_id, composition_id=row.composition_id,
                   created_at=row.created_at, paused_at=row.paused_at, last_matched_at=row.last_matched_at,
                   last_checked_at=ref.checked_at if ref is not None else None,
                   next_check_at=ref.next_refresh_at if ref is not None else None,
                   last_error=ref.last_error if ref is not None else None)  # fmt: skip


# --- Discovery Inbox ----------------------------------------------------------------------------------------------


@dataclass(slots=True, frozen=True)
class InboxReason:
    """Why an item is shown (or ranked), for its owner only: ``code`` is stable (``follows_artist``,
    ``monitors_composition``, ``listens_often``, ``favourite_genre``, ``prefers_version``, ``search_match``,
    ``recent``, ``high_confidence``, ``collection_requirement``, ``better_quality`` …), ``text`` a plain sentence."""

    code: str
    text: str


@dataclass(slots=True)
class InboxItem:
    """One Discovery Inbox item. ``item_key`` is stable (:func:`item_key`); ``actions`` lists what this person may do
    with it (each action calls the existing service, which checks permissions again)."""

    item_key: str
    kind: str  # INBOX_KINDS
    title: str
    subtitle: str | None
    source: str  # the providing area: releases, changes, targets, collaborations, videos, playlists, review, engine
    observed_at: datetime
    reasons: list[InboxReason] = field(default_factory=list)
    actions: list[str] = field(default_factory=list)  # INBOX_ACTIONS
    playable: bool = False  # an owned recording can play now
    release_group_id: uuid.UUID | None = None
    artist_id: uuid.UUID | None = None
    musicbrainz_artist_id: uuid.UUID | None = None
    track_id: uuid.UUID | None = None
    external_recording_id: uuid.UUID | None = None
    music_video_id: uuid.UUID | None = None
    target_id: uuid.UUID | None = None
    collection_id: uuid.UUID | None = None
    missing_recording_id: uuid.UUID | None = None
    change_event_id: uuid.UUID | None = None
    score: float | None = None  # relevance (WD); None when sorted chronologically
    state: str | None = None  # watch_inbox_state: dismissed, snoozed, ignored, done; None = open
    snooze_until: datetime | None = None
    details: dict[str, Any] = field(default_factory=dict)  # ids, names and counts only


class InboxSource(Protocol):
    """A Discovery Inbox source (WR ``changes.inbox_items``, WS ``targets.inbox_items`` and
    ``collaborations.inbox_items``, WM ``videos.inbox_items`` and ``playlists.inbox_items``, WE
    ``schedule.inbox_items``): the person's open candidates, newest first, at most ``limit``, restrictions applied.
    Sources never read or write ``watch_inbox_state`` (WD applies decisions)."""

    def __call__(self, db: Any, user: Any, *, since: datetime | None, limit: int) -> list[InboxItem]: ...


# --- budgets (WE owns them; WS, WM and the module targets spend them) ---------------------------------------------


class RequestBudget(Protocol):
    """The monitoring request budget of one pass: the global catalog budget (``collections.catalog_requests_*``)
    and the per-provider daily caps (``watch.provider_requests_per_day``), with 429 blocks. ``spend`` returns False
    (and spends nothing) when the provider or the total is exhausted or blocked: defer, never fail."""

    def spend(self, provider: str, n: int = 1) -> bool: ...

    def left(self, provider: str) -> int: ...

    def blocked(self, provider: str) -> bool: ...

    @property
    def empty(self) -> bool: ...


# --- the Watch center (WX) ----------------------------------------------------------------------------------------

# Dashboard widget keys = the §53.33 metrics (workspace panel ``watch_dashboard``); each comes from its owner's
# ``metrics(db, user)``, and a metric whose owner isn't built is left out, never faked.
METRICS = ("monitored_artists", "upcoming_releases", "releases_this_week", "newly_discovered_recordings",
           "pending_approvals", "acquisition_opportunities", "recently_completed_releases",
           "temporary_quality_fallbacks", "active_monitoring_jobs", "provider_failures", "deferred_jobs",
           "monitoring_request_usage")  # fmt: skip


@dataclass(slots=True)
class ProviderStatus:
    """One catalog provider as the Provider Status page shows it (WE ``providers.status``)."""

    provider: str
    name: str
    configured: bool
    capabilities: list[str]
    unavailable: list[dict[str, str]]  # [{capability, reason}]: what this provider can't do, plainly
    health: str  # ok, degraded, blocked, failing, unused
    requests_today: int
    cap_today: int | None  # None: only the total applies
    errors_today: int
    throttled_today: int
    blocked_until: datetime | None
    last_success_at: datetime | None


__all__ = [
    "CHANGE_TYPES",
    "DATE_CONFIDENCES",
    "DATE_PRECISIONS",
    "DISCOVERY_ACTIONS",
    "INBOX_ACTIONS",
    "INBOX_KINDS",
    "ITEM_KEY_PREFIXES",
    "LIFECYCLES",
    "LIFECYCLES_UPCOMING",
    "METRICS",
    "TARGET_KINDS",
    "ChangeEventView",
    "ChangeType",
    "DateChange",
    "DateConfidence",
    "DatePrecision",
    "DiscoveryAction",
    "InboxItem",
    "InboxReason",
    "InboxSource",
    "Lifecycle",
    "ProviderStatus",
    "ReferenceKey",
    "ReleaseSummary",
    "RequestBudget",
    "TargetKind",
    "TargetView",
    "Transition",
    "date_precision",
    "item_key",
]
