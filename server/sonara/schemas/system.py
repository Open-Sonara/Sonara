from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import Field, model_validator

from sonara.models import AuditLog, LibraryRoot
from sonara.schemas.accounts import UserRef
from sonara.schemas.common import Schema, UTCDateTime
from sonara.schemas.storage import RootStorageOut
from sonara.services.health import ServiceHealth, StorageUsage
from sonara.services.integrations import IntegrationInfo
from sonara.services.library_roots import BrowseResult
from sonara.services.library_roots import health as root_health


class HealthOut(Schema):
    status: str


class ReadinessOut(Schema):
    status: Literal["ok", "unavailable"]
    checks: dict[str, str]


class MaintenanceInfo(Schema):
    enabled: bool
    message: str


class SystemInfo(Schema):
    name: str
    version: str
    api_version: str
    setup_completed: bool
    registration_open: bool
    demo_mode: bool = False
    server_time: UTCDateTime
    maintenance: MaintenanceInfo


class UpdateStatusOut(Schema):
    current: str
    latest: str | None
    url: str | None
    available: bool
    checked_at: str | None
    error: str | None
    enabled: bool


class BackupOut(Schema):
    id: uuid.UUID
    kind: str
    status: str
    filename: str | None
    size_bytes: int | None
    details: dict[str, Any]
    error: str | None
    created_at: UTCDateTime
    started_at: UTCDateTime | None
    finished_at: UTCDateTime | None
    file_present: bool
    # Phase 31: the storage location holding the file when a routing rule sent it there
    storage_location: dict[str, Any] | None = None


class ServiceHealthOut(Schema):
    status: Literal["ok", "degraded", "down"]
    latency_ms: float | None = None
    detail: str | None = None
    last_heartbeat_at: UTCDateTime | None = None

    @classmethod
    def from_health(cls, h: ServiceHealth) -> ServiceHealthOut:
        return cls(
            status=h.status,
            latency_ms=h.latency_ms,
            detail=h.detail,
            last_heartbeat_at=h.last_heartbeat_at,
        )


class StorageOut(Schema):
    label: str
    path: str
    total_bytes: int | None
    free_bytes: int | None
    used_bytes: int | None

    @classmethod
    def from_usage(cls, u: StorageUsage) -> StorageOut:
        return cls(
            label=u.label,
            path=u.path,
            total_bytes=u.total_bytes,
            free_bytes=u.free_bytes,
            used_bytes=u.used_bytes,
        )


class SystemStatus(Schema):
    version: str
    started_at: UTCDateTime
    services: dict[str, ServiceHealthOut]
    storage: list[StorageOut]


class IntegrationOut(Schema):
    id: str
    name: str
    description: str
    available: bool
    available_in: str | None
    configured: bool
    status: Literal["unavailable", "not_configured", "configured", "error"]

    @classmethod
    def from_info(cls, info: IntegrationInfo) -> IntegrationOut:
        return cls(
            id=info.id,
            name=info.name,
            description=info.description,
            available=info.available,
            available_in=info.available_in,
            configured=info.configured,
            status=info.status,
        )


class SetupStatusOut(Schema):
    completed: bool
    admin_exists: bool
    requires_setup_token: bool
    steps: dict[str, bool]


class RootHealthOut(Schema):
    exists: bool
    readable: bool
    writable: bool
    free_bytes: int | None
    total_bytes: int | None


class LibraryRootOut(Schema):
    id: uuid.UUID
    name: str
    path: str
    read_only: bool
    managed: bool
    enabled: bool
    excluded_patterns: list[str]
    created_at: UTCDateTime
    updated_at: UTCDateTime
    last_scan_started_at: UTCDateTime | None
    last_scan_completed_at: UTCDateTime | None
    health: RootHealthOut
    storage: RootStorageOut

    @classmethod
    def from_root(cls, root: LibraryRoot) -> LibraryRootOut:
        h = root_health(root)
        return cls(
            id=root.id,
            name=root.name,
            path=root.path,
            read_only=root.read_only,
            managed=root.managed,
            enabled=root.enabled,
            excluded_patterns=list(root.excluded_patterns or []),
            created_at=root.created_at,
            updated_at=root.updated_at,
            last_scan_started_at=root.last_scan_started_at,
            last_scan_completed_at=root.last_scan_completed_at,
            health=RootHealthOut(
                exists=h.exists,
                readable=h.readable,
                writable=h.writable,
                free_bytes=h.free_bytes,
                total_bytes=h.total_bytes,
            ),
            storage=RootStorageOut.of(root),
        )


class LibraryRootCreateIn(Schema):
    """A folder library (``path``) or, Phase 31, a library on a remote storage location (``storage_location_id``)."""

    name: str = Field(min_length=1, max_length=100)
    path: str | None = Field(default=None, min_length=1, max_length=4096)
    storage_location_id: uuid.UUID | None = None
    read_only: bool = False
    managed: bool = False
    enabled: bool = True
    excluded_patterns: list[str] = Field(default_factory=list, max_length=100)
    create: bool = False

    @model_validator(mode="after")
    def _one_place(self) -> LibraryRootCreateIn:
        if (self.path is None) == (self.storage_location_id is None):
            raise ValueError("give either a folder (path) or a storage location (storage_location_id)")
        return self


class LibraryRootUpdateIn(Schema):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    read_only: bool | None = None
    managed: bool | None = None
    enabled: bool | None = None
    excluded_patterns: list[str] | None = Field(default=None, max_length=100)


class BrowseEntryOut(Schema):
    name: str
    path: str
    readable: bool
    writable: bool


class BrowseOut(Schema):
    path: str | None
    parent: str | None
    bases: list[str]
    entries: list[BrowseEntryOut]

    @classmethod
    def from_result(cls, r: BrowseResult) -> BrowseOut:
        return cls(
            path=r.path,
            parent=r.parent,
            bases=r.bases,
            entries=[
                BrowseEntryOut(name=e.name, path=e.path, readable=e.readable, writable=e.writable)
                for e in r.entries
            ],
        )


class SetupSummary(Schema):
    library_roots: list[LibraryRootOut]
    settings: dict[str, dict[str, Any]]
    integrations: list[IntegrationOut]
    services: dict[str, ServiceHealthOut]


class AuditLogOut(Schema):
    id: uuid.UUID
    actor: UserRef | None
    action: str
    target_type: str | None
    target_id: str | None
    ip_address: str | None
    details: dict[str, Any]
    created_at: UTCDateTime

    @classmethod
    def from_entry(cls, e: AuditLog) -> AuditLogOut:
        return cls(
            id=e.id,
            actor=UserRef(id=e.actor.id, username=e.actor.username) if e.actor else None,
            action=e.action,
            target_type=e.target_type,
            target_id=e.target_id,
            ip_address=str(e.ip_address) if e.ip_address else None,
            details=e.details or {},
            created_at=e.created_at,
        )


class LibraryFigures(Schema):
    tracks: int
    missing_tracks: int
    albums: int
    artists: int
    playlists: int
    audio_bytes: int
    audio_files: int


class PeopleFigures(Schema):
    users: int
    active_users: int
    signed_in_last_24h: int
    with_sessions: int


class PlaybackFigures(Schema):
    devices_online: int
    users_online: int
    playing_now: int


class DownloadFigures(Schema):
    queued: int
    running: int
    awaiting_approval: int
    failed_last_7_days: int


class RecentImport(Schema):
    id: str
    name: str
    state: str
    total: int
    matched: int
    finished_at: UTCDateTime | None


class LastScan(Schema):
    state: str
    kind: str
    created_at: UTCDateTime
    finished_at: UTCDateTime | None
    files_added: int
    files_missing: int
    errors: int


class FailingTask(Schema):
    task: str
    error: str | None
    last_run_at: UTCDateTime | None


class JobFigures(Schema):
    downloads: DownloadFigures
    imports_active: int
    recent_imports: list[RecentImport]
    last_scan: LastScan | None
    failing_tasks: list[FailingTask]
    failing_subscriptions: int


class AdminOverview(Schema):
    version: str
    generated_at: UTCDateTime
    library: LibraryFigures
    people: PeopleFigures
    playback: PlaybackFigures
    jobs: JobFigures
