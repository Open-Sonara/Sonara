"""Sonara Insights (Phase 43): the pages about storage, traffic, costs, downloads, automation, devices and the server.

A page is a period and sections. Every section has its own status, so one that can't be read doesn't take the others with it
(:class:`InsightsSection`). Most fields are answers of the query engine (``InsightsResult``): with their columns, what is known
of them, and the filter that leads to what is behind a row."""

from __future__ import annotations

import uuid
from datetime import date
from typing import Literal

from sonara.schemas.common import Schema, UTCDateTime
from sonara.schemas.insights import InsightsResult, InsightsSpan
from sonara.schemas.quality_streaming import OptimizationReportOut

SectionStatus = Literal["ok", "empty", "stale", "unavailable", "not_allowed"]


class InsightsSection[T](Schema):
    """``ok``; ``empty``: nothing to show, ``message`` says why; ``stale``: it couldn't be read now, ``data`` is from the last
    time it worked (``as_of``); ``unavailable``: it couldn't be read, and nothing is kept from before; ``not_allowed``: it needs
    a permission this person doesn't have. ``data`` is there with ``ok`` and ``stale`` only."""

    status: SectionStatus
    message: str | None
    as_of: UTCDateTime | None
    data: T | None


class InsightsPageOut(Schema):
    """``comparison``: the earlier period, when the page was asked to compare."""

    period: InsightsSpan
    comparison: InsightsSpan | None


class DayRange(Schema):
    """Both days included."""

    start: date
    end: date


# --- storage (58.25) --------------------------------------------------------------------------------------------------


class StorageNow(Schema):
    """The same bytes in four ways: show one at a time, never add them up. ``measured_on``: the day of the measurement."""

    measured_on: date
    by_category: InsightsResult
    by_backend: InsightsResult
    by_provider: InsightsResult
    by_location: InsightsResult


class ReplicatedFiles(Schema):
    """Files with other copies on storage locations. ``copies_without_size``: their provider never said how large they are,
    so ``bytes`` is at least that much."""

    files: int
    copies: int
    bytes: int
    copies_without_size: int


class DuplicateFiles(Schema):
    """Open groups of identical files and re-encodes; ``bytes``: all but the largest of each group."""

    groups: int
    files: int
    bytes: int


class StorageCopies(Schema):
    replicated: ReplicatedFiles
    duplicates: DuplicateFiles


class StorageGrowth(Schema):
    """Sizes are those at the end of each step."""

    total: InsightsResult
    over_time: InsightsResult
    by_category: InsightsResult
    by_location: InsightsResult


class StorageRoom(Schema):
    """A disk of this server, or a location with a limit. ``names``: the locations on it. ``used_bytes`` of a disk is everything on
    it, also what isn't Sonara's; growth is Sonara's only. ``growth_per_day`` and ``full_on`` are estimates from
    ``measured_days`` days (at least 14, at most the last 90). ``note`` says why there is no date: ``too_few_days``,
    ``not_growing``, ``far`` (more than five years) or ``full``. ``near``: at least 90% full, or full within 60 days."""

    kind: Literal["disk", "location"]
    names: list[str]
    location_ids: list[uuid.UUID]
    limit_bytes: int
    used_bytes: int
    free_bytes: int
    percent: float
    growth_per_day: int | None
    measured_days: int
    measured_since: date | None
    full_on: date | None
    note: Literal["too_few_days", "not_growing", "far", "full"] | None
    near: bool


class DatabasePart(Schema):
    key: Literal["lyrics", "history", "metadata", "other"]
    label: str
    bytes: int


class StorageDatabase(Schema):
    bytes: int
    parts: list[DatabasePart]


class StoragePageOut(InsightsPageOut):
    now: InsightsSection[StorageNow]
    copies: InsightsSection[StorageCopies]
    growth: InsightsSection[StorageGrowth]
    capacity: InsightsSection[list[StorageRoom]]
    database: InsightsSection[StorageDatabase]


# --- bandwidth (58.26) ------------------------------------------------------------------------------------------------


class TrafficOut(Schema):
    total: InsightsResult
    shares: InsightsResult
    over_time: InsightsResult
    by_way_over_time: InsightsResult


class TrafficBreakdown(Schema):
    by_delivery: InsightsResult
    by_network: InsightsResult
    by_media: InsightsResult
    by_purpose: InsightsResult


class TrafficPlaces(Schema):
    by_provider: InsightsResult
    by_location: InsightsResult
    by_backend: InsightsResult


class TrafficPeople(Schema):
    by_person: InsightsResult
    by_device: InsightsResult


class CacheUse(Schema):
    total: InsightsResult
    over_time: InsightsResult


class PlaybackQualityOut(Schema):
    """As players reported it: without the person and the song."""

    total: InsightsResult
    over_time: InsightsResult
    by_client: InsightsResult
    by_delivery: InsightsResult
    by_network: InsightsResult
    by_error: InsightsResult


class ConversionsOut(Schema):
    total: InsightsResult
    over_time: InsightsResult
    by_codec: InsightsResult
    by_kind: InsightsResult


class StreamRequestsOut(Schema):
    total: InsightsResult
    by_media: InsightsResult
    by_delivery: InsightsResult


class MeasurementLimit(Schema):
    """Something these numbers can't show on this server. ``percent``: how much of the data it concerns, when that is known."""

    code: Literal["not_counted", "direct_links", "cdn", "network_unknown", "diagnostics_off", "external_apps", "device_unknown",
                  "playback_not_per_device"]  # fmt: skip
    message: str
    percent: float | None


class BandwidthPageOut(InsightsPageOut):
    traffic: InsightsSection[TrafficOut]
    breakdown: InsightsSection[TrafficBreakdown]
    places: InsightsSection[TrafficPlaces]
    people: InsightsSection[TrafficPeople]
    cache: InsightsSection[CacheUse]
    playback: InsightsSection[PlaybackQualityOut]
    conversions: InsightsSection[ConversionsOut]
    requests: InsightsSection[StreamRequestsOut]
    limits: InsightsSection[list[MeasurementLimit]]


# --- costs (58.27) ----------------------------------------------------------------------------------------------------


class CurrencyCosts(Schema):
    currency: str
    total: InsightsResult
    over_time: InsightsResult
    by_category: InsightsResult
    by_provider: InsightsResult
    by_location: InsightsResult


class CostEstimates(Schema):
    notice: str
    currencies: list[CurrencyCosts]


class BilledPeriod(Schema):
    """An earlier billing period: Sonara's estimate beside what was typed in from the provider's bill."""

    period_start: date
    period_end: date
    estimated: float | None
    billed: float
    currency: str | None


class ProviderAccount(Schema):
    """A provider's current billing period. ``estimated`` so far, ``projected`` to its end at the same pace, and ``billed``
    (typed in) are three different things: never add them up. ``prices``: ``manual``, ``preset`` or null (none set)."""

    id: uuid.UUID
    name: str
    backend: str
    currency: str | None
    prices: str | None
    billing_period: DayRange
    estimated: float | None
    projected: float | None
    billed: float | None
    earlier: list[BilledPeriod]


class ProviderUsage(Schema):
    total: InsightsResult
    over_time: InsightsResult
    by_provider: InsightsResult
    by_location: InsightsResult


class StorageLimit(Schema):
    """A budget or alert of Storage's settings. ``used`` null: not known here, or not yet
    (Storage checks a new budget within the hour). ``cache_hit_rate`` is the only one that is a
    minimum: ``used`` is the rate. ``stopped``: what it guards is paused or suspended now. ``scope_id``: the provider's or
    location's; ``person``: for each person on their own."""

    kind: Literal[
        "budget",
        "copies",
        "background_requests",
        "monthly_cost",
        "daily_downloads",
        "transfer",
        "requests",
        "cache_hit_rate",
    ]
    unit: Literal["money", "bytes", "count", "percent"]
    scope: Literal["installation", "provider", "location", "person"]
    scope_id: uuid.UUID | None
    name: str | None
    limit: float
    used: float | None
    percent: float | None
    currency: str | None
    period: DayRange | None
    basis: Literal["measured", "estimated"]
    stopped: bool


class StorageLimits(Schema):
    """``warns_at``: the percentages administrators are told about; ``suspends_at``: where cloud playback stops (null: never)."""

    notice: str
    warns_at: list[int]
    suspends_at: int | None
    items: list[StorageLimit]


class CostsPageOut(InsightsPageOut):
    estimates: InsightsSection[CostEstimates]
    accounts: InsightsSection[list[ProviderAccount]]
    usage: InsightsSection[ProviderUsage]
    limits: InsightsSection[StorageLimits]


# --- optimization (58.28) -----------------------------------------------------------------------------------------------


class OptimizationPageOut(Schema):
    """``report`` is Quality's (``GET /quality/optimization``), kept for a quarter of an hour: previews and confirming are there."""

    report: InsightsSection[OptimizationReportOut]


# --- acquisition (58.30) ------------------------------------------------------------------------------------------------


class AcquisitionDownloads(Schema):
    total: InsightsResult
    details: InsightsResult
    over_time: InsightsResult


class AcquisitionSources(Schema):
    by_provider: InsightsResult
    by_module: InsightsResult
    by_origin: InsightsResult


class AcquisitionFailures(Schema):
    by_reason: InsightsResult
    by_provider: InsightsResult


class AcquisitionFormats(Schema):
    by_quality: InsightsResult
    by_codec: InsightsResult
    by_media: InsightsResult


class AcquisitionPending(Schema):
    """Now, whatever the period. ``waiting_to_retry`` is part of ``queued``."""

    queued: int
    running: int
    awaiting_approval: int
    paused: int
    waiting_to_retry: int


class AcquisitionUpgrades(Schema):
    """Better files that were looked for and ended in this period. ``success_rate``: ``taken`` of all ``decided``."""

    downloads: InsightsResult
    taken: int
    refused: int
    failed: int
    open: int
    decided: int
    success_rate: float | None


class MatchingAccuracy(Schema):
    """Only imported entries a person looked at. ``accuracy`` (percent: ``suggestion_taken`` of ``reviewed``) is null below
    ``needed`` of them."""

    reviewed: int
    suggestion_taken: int
    other_track_chosen: int
    refused: int
    accuracy: float | None
    needed: int


class UnplayedDownloads(Schema):
    tracks: int
    never_played: int
    percent: float


class EarlierDownloads(Schema):
    """What arrived before downloads were recorded. What failed then isn't known, so there are no rates."""

    files: int
    bytes: int
    first_at: UTCDateTime
    last_at: UTCDateTime


class AcquisitionPageOut(InsightsPageOut):
    scope: Literal["own", "everyone"]
    downloads: InsightsSection[AcquisitionDownloads]
    sources: InsightsSection[AcquisitionSources]
    failures: InsightsSection[AcquisitionFailures]
    formats: InsightsSection[AcquisitionFormats]
    pending: InsightsSection[AcquisitionPending]
    upgrades: InsightsSection[AcquisitionUpgrades]
    matching: InsightsSection[MatchingAccuracy]
    unplayed: InsightsSection[UnplayedDownloads]
    earlier: InsightsSection[EarlierDownloads]


# --- one's own devices (58.29) ----------------------------------------------------------------------------------------


class DeviceUse(Schema):
    """A device or app and what was played on it in the period. ``key`` is its id in the rows of the dataset ``devices``.
    ``device_id`` is there for devices that can still be renamed, grouped or removed (``/devices/{id}``); the fields from ``app`` to
    ``remote_quality`` are those devices'. ``mostly``: the quality most of its plays arrived in, of the ``plays_with_quality`` whose
    quality is known; ``converted_plays``: percent of those that the server converted."""

    key: str
    name: str
    type: str | None
    group: str | None
    device_id: uuid.UUID | None
    app: str | None
    app_version: str | None
    last_active_at: UTCDateTime | None
    hidden: bool
    quality: str | None
    remote_quality: str | None
    plays: int
    listened_ms: int
    mostly: Literal["lossless", "lossy", "transcoded"] | None
    converted_plays: float | None
    plays_with_quality: int


class AppSignIn(Schema):
    """An app password or key and the app that used it last. ``key``: its id in the rows of ``device_traffic``."""

    key: str
    name: str
    app: str | None
    last_used_at: UTCDateTime | None


class DeviceList(Schema):
    """``more``: how many there are beyond the 200 listed."""

    items: list[DeviceUse]
    more: int
    sign_ins: list[AppSignIn]


class DeviceListening(Schema):
    total: InsightsResult
    over_time: InsightsResult
    by_device: InsightsResult
    by_type: InsightsResult
    by_group: InsightsResult
    by_quality: InsightsResult
    by_source: InsightsResult
    by_network: InsightsResult


class DeviceTrafficOut(Schema):
    total: InsightsResult
    over_time: InsightsResult
    by_device: InsightsResult
    by_type: InsightsResult
    by_media: InsightsResult


class DevicesPageOut(InsightsPageOut):
    devices: InsightsSection[DeviceList]
    listening: InsightsSection[DeviceListening]
    traffic: InsightsSection[DeviceTrafficOut]
    limits: InsightsSection[list[MeasurementLimit]]


# --- automation (58.31) -------------------------------------------------------------------------------------------------


class AutomationRuns(Schema):
    total: InsightsResult
    times: InsightsResult
    over_time: InsightsResult
    by_trigger: InsightsResult


class AutomationWorkflows(Schema):
    most_runs: InsightsResult
    most_failures: InsightsResult


class FailingStep(Schema):
    node: str
    label: str
    steps: int
    failed: int
    failure_rate: float


class AutomationSteps(Schema):
    """``by_step`` and ``by_error`` for those who manage automations, ``failing`` for one's own and shared workflows (from the
    runs that are still kept)."""

    by_step: InsightsResult | None
    by_error: InsightsResult | None
    failing: list[FailingStep] | None


class AutomationRun(Schema):
    """A run, to be opened in Flow. ``reason``: why it was skipped or stopped, as a code."""

    id: uuid.UUID
    workflow_id: uuid.UUID
    workflow: str
    state: str
    reason: str | None
    started_by: str
    test: bool
    started_at: UTCDateTime | None
    finished_at: UTCDateTime | None
    running_ms: int


class AutomationEffects(Schema):
    """What workflows started in this period, from the downloads and jobs that are still listed."""

    downloads: int
    downloads_completed: int
    downloads_failed: int
    downloaded_bytes: int
    storage_jobs: int
    storage_files: int
    storage_bytes: int
    quality_jobs: int


class AutomationPageOut(InsightsPageOut):
    scope: Literal["own", "everyone"]
    runs: InsightsSection[AutomationRuns]
    workflows: InsightsSection[AutomationWorkflows]
    steps: InsightsSection[AutomationSteps]
    recent: InsightsSection[list[AutomationRun]]
    effects: InsightsSection[AutomationEffects]


# --- the server (58.45) -------------------------------------------------------------------------------------------------


class ServerPart(Schema):
    key: Literal["database", "redis", "workers", "scheduler"]
    label: str
    status: Literal["ok", "degraded", "down"]
    detail: str | None
    latency_ms: float | None
    last_heartbeat_at: UTCDateTime | None


class StreamsNow(Schema):
    streams: int
    remote: int


class ServerStreams(Schema):
    now: StreamsNow | None
    total: InsightsResult
    over_time: InsightsResult
    by_scope: InsightsResult


class FailingTask(Schema):
    task: str
    label: str
    last_run_at: UTCDateTime | None


class ServerTasks(Schema):
    total: InsightsResult
    over_time: InsightsResult
    by_task: InsightsResult
    slowest: InsightsResult
    failing_now: list[FailingTask]


class QueueNow(Schema):
    queue: str
    label: str
    waiting: int


class ServerQueues(Schema):
    now: list[QueueNow]
    by_queue: InsightsResult
    over_time: InsightsResult


class ServerCache(Schema):
    key: Literal["conversions", "remote"]
    label: str
    files: int
    bytes: int
    limit_bytes: int
    percent: float | None
    enabled: bool


class ServerVisualizer(Schema):
    """Pictures of the Visualizer (Phase 44) that failed, were too slow or got lost, as devices reported them."""

    total: InsightsResult
    over_time: InsightsResult
    by_drawing: InsightsResult
    by_client: InsightsResult


class ServerPageOut(InsightsPageOut):
    health: InsightsSection[list[ServerPart]]
    streams: InsightsSection[ServerStreams]
    conversions: InsightsSection[ConversionsOut]
    tasks: InsightsSection[ServerTasks]
    queues: InsightsSection[ServerQueues]
    caches: InsightsSection[list[ServerCache]]
    visualizer: InsightsSection[ServerVisualizer]
