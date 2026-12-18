"""Request and response shapes of the storage API (``/api/v1/storage``; contract §13, docs/API.md "Storage").

Secret fields are ``SecretStr`` so they never show up in a ``repr`` or a log line; responses never contain them.
"""

from __future__ import annotations

import uuid
from typing import Annotated, Any, Literal

from pydantic import BaseModel, ConfigDict, Field, SecretStr, field_validator
from sqlalchemy.orm import Session

from sonara.models import LibraryRoot, StorageCredential, StorageLocation, StorageProvider
from sonara.schemas.common import UTCDateTime

Kind = Literal["local", "s3", "module"]
Addressing = Literal["auto", "path", "virtual"]
Purpose = Literal["library", "general"]
Mode = Literal["read_write", "read_only"]
Tier = Literal["hot", "warm", "cold", "archive"]
StreamingMode = Literal["proxied", "direct", "auto", "gateway"]
CachePreference = Literal["default", "always", "never"]
RoutePreference = Literal["prefer", "allow", "avoid"]
ContentType = Literal["audio", "lossless", "archived", "video", "album_artwork", "artist_artwork", "backups", "lyrics",
                      "analysis", "waveform", "acquisition_temp", "transcode_cache", "module_assets",
                      "audio_backups"]  # fmt: skip


class _In(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --- credentials --------------------------------------------------------------------------------------------------


class StaticCredentialIn(_In):
    kind: Literal["static"]
    access_key_id: str = Field(min_length=1, max_length=256)
    secret_access_key: SecretStr = Field(min_length=1, max_length=4096)
    session_token: SecretStr | None = Field(default=None, max_length=8192)
    label: str = Field(default="", max_length=100)


class EnvCredentialIn(_In):
    kind: Literal["env"]
    access_key_env: str = Field(min_length=1, max_length=128)
    secret_env: str = Field(min_length=1, max_length=128)
    label: str = Field(default="", max_length=100)


class FileCredentialIn(_In):
    kind: Literal["file"]
    access_key_file: str = Field(min_length=1, max_length=1024)
    secret_file: str = Field(min_length=1, max_length=1024)
    label: str = Field(default="", max_length=100)


class NoCredentialIn(_In):
    kind: Literal["none"]
    label: str = Field(default="", max_length=100)


class ModuleCredentialIn(_In):
    kind: Literal["module"]
    values: dict[str, Any] = Field(default_factory=dict, max_length=40)
    label: str = Field(default="", max_length=100)


CredentialIn = Annotated[
    StaticCredentialIn | EnvCredentialIn | FileCredentialIn | NoCredentialIn | ModuleCredentialIn,
    Field(discriminator="kind"),
]


def credential_input(body: Any) -> Any:
    """The service-layer ``CredentialInput`` of a request's credential (secrets unwrapped only here)."""
    from sonara.services.storage.credentials import CredentialInput

    if body is None:
        return None
    if isinstance(body, StaticCredentialIn):
        return CredentialInput(kind="static", label=body.label, access_key_id=body.access_key_id,
                               secret_access_key=body.secret_access_key.get_secret_value(),
                               session_token=body.session_token.get_secret_value() if body.session_token else None)  # fmt: skip
    if isinstance(body, EnvCredentialIn):
        return CredentialInput(
            kind="env", label=body.label, access_key_env=body.access_key_env, secret_env=body.secret_env
        )
    if isinstance(body, FileCredentialIn):
        return CredentialInput(kind="file", label=body.label, access_key_file=body.access_key_file,
                               secret_file=body.secret_file)  # fmt: skip
    if isinstance(body, ModuleCredentialIn):
        return CredentialInput(kind="module", label=body.label, values=dict(body.values))
    return CredentialInput(kind="none", label=body.label)


class CredentialOut(BaseModel):
    id: uuid.UUID
    label: str
    kind: str
    state: str
    key_hint: str | None
    reference: dict[str, str]
    created_at: UTCDateTime
    activated_at: UTCDateTime | None
    last_used_at: UTCDateTime | None

    @classmethod
    def of(cls, cred: StorageCredential) -> CredentialOut:
        from sonara.services.storage import credentials

        return cls.model_validate(credentials.out(cred))


# --- providers ----------------------------------------------------------------------------------------------------


class TierIn(_In):
    """A pricing tier: ``price`` per GB (or GB-month) up to ``up_to`` GB of the period's total (null: no limit)."""

    up_to: float | None = Field(default=None, gt=0, le=10**12)
    price: float = Field(ge=0, le=100000)


def _check_tiers(tiers: list[TierIn] | None) -> list[TierIn] | None:
    if not tiers:
        return tiers
    bounds = [t.up_to for t in tiers]
    if any(b is None for b in bounds[:-1]):
        raise ValueError("only the last tier can be unlimited")
    numbers = [b for b in bounds if b is not None]
    if numbers != sorted(numbers) or len(set(numbers)) != len(numbers):
        raise ValueError("tiers must go up")
    return tiers


class _Prices(_In):
    """Prices (see ``services/storage/pricing.py``). ``per_1k_class_a`` / ``per_1k_class_b`` are the older keys for
    write+list and read."""

    currency: str | None = Field(default=None, min_length=3, max_length=3, pattern=r"^[A-Za-z]{3}$")
    source: Literal["manual", "preset"] | None = None
    preset: str | None = Field(default=None, max_length=64)
    preset_as_of: str | None = Field(default=None, max_length=10, pattern=r"^\d{4}-\d{2}-\d{2}$")
    per_gb_month: float | None = Field(default=None, ge=0, le=100000)
    per_gb_egress: float | None = Field(default=None, ge=0, le=100000)
    per_gb_ingress: float | None = Field(default=None, ge=0, le=100000)
    per_1k_class_a: float | None = Field(default=None, ge=0, le=100000)
    per_1k_class_b: float | None = Field(default=None, ge=0, le=100000)
    per_1k_write: float | None = Field(default=None, ge=0, le=100000)
    per_1k_list: float | None = Field(default=None, ge=0, le=100000)
    per_1k_read: float | None = Field(default=None, ge=0, le=100000)
    retrieval_per_gb: dict[str, float] | None = Field(default=None, max_length=20)
    per_1k_restore: float | None = Field(default=None, ge=0, le=100000)
    minimum_storage_days: int | None = Field(default=None, ge=0, le=3650)
    free_storage_gb: float | None = Field(default=None, ge=0, le=10**12)
    free_egress_gb: float | None = Field(default=None, ge=0, le=10**12)
    free_class_a_requests: int | None = Field(default=None, ge=0, le=10**15)
    free_class_b_requests: int | None = Field(default=None, ge=0, le=10**15)
    free_egress_multiple_of_stored: float | None = Field(default=None, ge=0, le=1000)
    storage_tiers: list[TierIn] | None = Field(default=None, max_length=10)
    egress_tiers: list[TierIn] | None = Field(default=None, max_length=10)
    gateway_per_1m_requests: float | None = Field(default=None, ge=0, le=100000)
    gateway_compute_per_1m_requests: float | None = Field(default=None, ge=0, le=100000)

    @field_validator("currency")
    @classmethod
    def _upper(cls, value: str | None) -> str | None:
        return value.upper() if value else value

    @field_validator("retrieval_per_gb")
    @classmethod
    def _retrieval(cls, value: dict[str, float] | None) -> dict[str, float] | None:
        if value is None:
            return None
        for name, price in value.items():
            if not name or len(name) > 64 or not 0 <= float(price) <= 100000:
                raise ValueError("use a storage class name and a price of 0 or more")
        return value

    @field_validator("storage_tiers", "egress_tiers")
    @classmethod
    def _tiers(cls, value: list[TierIn] | None) -> list[TierIn] | None:
        return _check_tiers(value)


class _AccountPrices(_Prices):
    """What only a provider's profile holds (Phase 43), because it's about the account's bill. The formula, the days and
    their order are checked by the service (``pricing.problems``), which can say what is wrong."""

    unit: Literal["gb", "gib"] | None = None
    fixed_monthly: float | None = Field(default=None, ge=0, le=10**9)
    minimum_monthly: float | None = Field(default=None, ge=0, le=10**9)
    formula: str | None = Field(default=None, max_length=2000)


class EarlierPricesIn(_Prices):
    """Prices that applied before: from ``valid_from`` (null for the oldest: always) until the next began."""

    valid_from: str | None = Field(default=None, max_length=32)


class EarlierProviderPricesIn(_AccountPrices):
    valid_from: str | None = Field(default=None, max_length=32)


class PricingIn(_Prices):
    """A location's prices: they override its provider's profile key by key. Saving other prices keeps the ones before
    for the days before. ``valid_from`` says since when the new ones apply (left out: today; null: always);
    ``history`` replaces what is kept."""

    valid_from: str | None = Field(default=None, max_length=32)
    history: list[EarlierPricesIn] | None = Field(default=None, max_length=100)


class ProviderPricingIn(_AccountPrices):
    """A provider's pricing profile: also ``billing_cycle_day`` (overrides the installation's)."""

    billing_cycle_day: int | None = Field(default=None, ge=1, le=31)
    valid_from: str | None = Field(default=None, max_length=32)
    history: list[EarlierProviderPricesIn] | None = Field(default=None, max_length=100)


class _ProviderFields(_In):
    endpoint_url: str | None = Field(default=None, max_length=500)
    region: str | None = Field(default=None, max_length=64)
    addressing_style: Addressing | None = None
    allow_private_network: bool | None = None
    ca_certificate: str | None = Field(default=None, max_length=65536)
    connect_timeout_s: int | None = Field(default=None, ge=1, le=120)
    read_timeout_s: int | None = Field(default=None, ge=1, le=600)
    max_attempts: int | None = Field(default=None, ge=1, le=10)
    options: dict[str, Any] | None = Field(default=None, max_length=20)
    pricing: ProviderPricingIn | None = None


class ProviderIn(_ProviderFields):
    name: str = Field(min_length=1, max_length=100)
    kind: Kind
    flavor: str = Field(min_length=1, max_length=64)
    credential: CredentialIn | None = None


class ProviderPatch(_ProviderFields):
    name: str | None = Field(default=None, min_length=1, max_length=100)


class ProviderOut(BaseModel):
    id: uuid.UUID
    name: str
    kind: str
    flavor: str
    builtin: bool
    endpoint_url: str | None
    region: str | None
    addressing_style: str
    allow_private_network: bool
    has_ca_certificate: bool
    connect_timeout_s: int
    read_timeout_s: int
    max_attempts: int
    options: dict[str, Any]
    pricing: dict[str, Any]
    credential: CredentialOut | None
    credentials: list[CredentialOut]
    locations: int
    last_test_at: UTCDateTime | None
    last_test_ok: bool | None
    created_at: UTCDateTime

    @classmethod
    def of(cls, db: Session, provider: StorageProvider, *, locations: int | None = None) -> ProviderOut:
        from sonara.services.storage import credentials
        from sonara.services.storage import locations as location_service

        creds = credentials.list_for(db, provider)
        active = next((c for c in creds if c.id == provider.credential_id), None)
        count = (
            locations if locations is not None else location_service.location_counts(db).get(provider.id, 0)
        )
        return cls(
            id=provider.id, name=provider.name, kind=provider.kind, flavor=provider.flavor, builtin=provider.builtin,
            endpoint_url=provider.endpoint_url, region=provider.region, addressing_style=provider.addressing_style,
            allow_private_network=provider.allow_private_network, has_ca_certificate=bool(provider.ca_certificate),
            connect_timeout_s=provider.connect_timeout_s, read_timeout_s=provider.read_timeout_s,
            max_attempts=provider.max_attempts, options=dict(provider.options or {}),
            pricing=dict(provider.pricing or {}), credential=CredentialOut.of(active) if active else None,
            credentials=[CredentialOut.of(c) for c in creds], locations=count,
            last_test_at=provider.last_test_at, last_test_ok=provider.last_test_ok, created_at=provider.created_at,
        )  # fmt: skip


# --- locations ----------------------------------------------------------------------------------------------------


class ThresholdsIn(_In):
    monthly_cost_warning: float | None = Field(default=None, ge=0, le=10**9)
    daily_egress_gb_limit: float | None = Field(default=None, ge=0, le=10**9)
    restrict_background: bool | None = None
    # Phase 34: also count direct streaming's estimated transfer (off: exact bytes only)
    count_estimated: bool | None = None


class _LocationFields(_In):
    purpose: Purpose | None = None
    bucket: str | None = Field(default=None, max_length=255)
    prefix: str | None = Field(default=None, max_length=900)
    base_path: str | None = Field(default=None, max_length=4096)
    mode: Mode | None = None
    quota_bytes: int | None = Field(default=None, ge=1)
    priority: int | None = Field(default=None, ge=0, le=10000)
    tier: Tier | None = None
    media_types: list[ContentType] | None = Field(default=None, max_length=14)
    storage_class: str | None = Field(default=None, max_length=64)
    streaming_mode: StreamingMode | None = None
    url_expiry_s: int | None = Field(default=None, ge=30, le=604800)
    max_concurrency: int | None = Field(default=None, ge=1, le=64)
    requests_per_second: float | None = Field(default=None, gt=0, le=10000)
    cache_policy: CachePreference | None = None
    fetch_for_analysis: bool | None = None
    # Phase 34: how this location's copies rank for clients on a local network and for remote clients.
    route_local: RoutePreference | None = None
    route_remote: RoutePreference | None = None
    pricing: PricingIn | None = None
    thresholds: ThresholdsIn | None = None
    # Phase 34: an exhausted allowance may switch playback to this location (outage failover never needs it)
    paid_fallback: bool | None = None
    # Phase 36: false makes it a backup-only location: playback never reads from it on its own (a library location
    # always allows playback)
    playback_allowed: bool | None = None

    def changes(self) -> dict[str, Any]:
        """The fields the request set (pricing and thresholds as plain dicts)."""
        out: dict[str, Any] = {}
        for name in self.model_fields_set:
            value = getattr(self, name)
            out[name] = value.model_dump(exclude_none=True) if isinstance(value, BaseModel) else value
        return out


class LocationIn(_LocationFields):
    provider_id: uuid.UUID
    name: str = Field(min_length=1, max_length=100)


class GatewayIn(_In):
    """The location's cloud gateway (Phase 34). ``secret`` is write-only: a new one becomes the secret Sonara signs
    with, and the previous one stays accepted until ``retire_previous``."""

    url: str = Field(min_length=9, max_length=2048)
    secret: SecretStr | None = Field(default=None, min_length=32, max_length=512)
    retire_previous: bool = False
    max_streams_per_user: int | None = Field(default=None, ge=0, le=100)


class LocationPatch(_LocationFields):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    # null removes the gateway (the streaming mode must be something else by then)
    gateway: GatewayIn | None = None


class LocationSpecIn(_LocationFields):
    """A location that isn't saved (``POST /storage/test``)."""

    name: str | None = Field(default=None, max_length=100)


class UnsavedTestIn(_In):
    provider: ProviderIn
    location: LocationSpecIn


class ProviderRef(BaseModel):
    id: uuid.UUID
    name: str
    kind: str
    flavor: str


class HealthOut(BaseModel):
    status: str
    checked_at: UTCDateTime | None
    error: str | None
    unavailable_since: UTCDateTime | None


class NamedRef(BaseModel):
    id: uuid.UUID
    name: str


class EventsOut(BaseModel):
    enabled: bool
    configured: bool


class GatewaySecretOut(BaseModel):
    id: uuid.UUID
    fingerprint: str | None
    set_at: UTCDateTime | None
    last_used_at: UTCDateTime | None


class GatewayWorkerOut(BaseModel):
    location_id: str
    bucket: str | None
    key_prefix: str


class GatewayOut(BaseModel):
    """The cloud gateway's settings: never a secret, only its fingerprint."""

    url: str
    secret: GatewaySecretOut | None
    previous_secret: GatewaySecretOut | None
    max_streams_per_user: int
    worker: GatewayWorkerOut


class LocationOut(BaseModel):
    id: uuid.UUID
    name: str
    purpose: str
    provider: ProviderRef
    bucket: str | None
    prefix: str
    base_path: str | None
    mode: str
    enabled: bool
    quota_bytes: int | None
    priority: int
    tier: str
    media_types: list[str]
    storage_class: str | None
    streaming_mode: str
    url_expiry_s: int
    max_concurrency: int
    requests_per_second: float | None
    cache_policy: str
    fetch_for_analysis: bool
    route_local: str = "allow"
    route_remote: str = "allow"
    pricing: dict[str, Any]
    effective_pricing: dict[str, Any]
    thresholds: dict[str, Any]
    background_restricted: bool
    restricted_reason: str | None
    enforcement: dict[str, Any]
    paid_fallback: bool = False
    playback_allowed: bool = True
    health: HealthOut
    capabilities: dict[str, bool]
    used_bytes: int | None
    object_count: int | None
    usage_checked_at: UTCDateTime | None
    library_root: NamedRef | None
    events: EventsOut
    gateway: GatewayOut | None = None
    last_test_at: UTCDateTime | None
    last_test_ok: bool | None
    created_at: UTCDateTime

    @classmethod
    def of(
        cls, db: Session, location: StorageLocation, *, root: LibraryRoot | Literal[False] | None = False
    ) -> LocationOut:
        from sonara.services.storage import gateway, health, locations, metering, pricing, registry

        provider = location.provider
        if root is False:
            root = locations.library_root_of(db, location)
        return cls(
            id=location.id, name=location.name, purpose=location.purpose,
            provider=ProviderRef(id=provider.id, name=provider.name, kind=provider.kind, flavor=provider.flavor),
            bucket=location.bucket, prefix=location.prefix, base_path=location.base_path, mode=location.mode,
            enabled=location.enabled, quota_bytes=location.quota_bytes, priority=location.priority, tier=location.tier,
            media_types=list(location.media_types or []), storage_class=location.storage_class,
            streaming_mode=location.streaming_mode, url_expiry_s=location.url_expiry_s,
            max_concurrency=location.max_concurrency, requests_per_second=location.requests_per_second,
            cache_policy=location.cache_policy, fetch_for_analysis=location.fetch_for_analysis,
            route_local=location.route_local or "allow", route_remote=location.route_remote or "allow",
            pricing=dict(location.pricing or {}),
            effective_pricing=pricing.effective(provider.pricing, location.pricing),
            thresholds=dict(location.thresholds or {}),
            background_restricted=location.background_restricted, restricted_reason=location.restricted_reason,
            enforcement=metering.capabilities(db, location),
            paid_fallback=location.paid_fallback, playback_allowed=location.playback_allowed,
            health=HealthOut.model_validate(health.status(location)),
            capabilities=registry.capability_map(db, location, provider),
            used_bytes=location.used_bytes, object_count=location.object_count,
            usage_checked_at=location.usage_checked_at,
            library_root=NamedRef(id=root.id, name=root.name) if root else None,
            events=EventsOut(enabled=location.events_enabled, configured=location.event_token_hash is not None),
            gateway=GatewayOut.model_validate(gw) if (gw := gateway.describe(db, location)) else None,
            last_test_at=location.last_test_at, last_test_ok=location.last_test_ok, created_at=location.created_at,
        )  # fmt: skip


# --- tests, health, browse ----------------------------------------------------------------------------------------


class TestStepOut(BaseModel):
    __test__ = False

    key: str
    label: str
    ok: bool
    skipped: bool
    detail: str | None
    duration_ms: int | None


class TestReportOut(BaseModel):
    __test__ = False

    ok: bool
    latency_ms: int | None
    steps: list[TestStepOut]
    capabilities: dict[str, bool]
    problems: list[str]
    warnings: list[str]


class HealthRecordOut(BaseModel):
    checked_at: UTCDateTime
    ok: bool
    latency_ms: int | None
    error_kind: str | None
    message: str | None


class BrowseObjectOut(BaseModel):
    key: str
    size: int
    last_modified: UTCDateTime


class BrowseOut(BaseModel):
    prefixes: list[str]
    objects: list[BrowseObjectOut]
    cursor: str | None


class BucketOut(BaseModel):
    name: str
    created_at: UTCDateTime | None


class EventsUrlOut(BaseModel):
    url: str


class CorsIn(_In):
    """The addresses people open Sonara from, which the bucket lets read through signed links. Empty: the address
    of the page sending the request (its ``Origin`` header). ``SONARA_PUBLIC_URL`` is always added when set."""

    origins: list[str] = Field(default_factory=list, max_length=10)

    @field_validator("origins")
    @classmethod
    def _web_origins(cls, values: list[str]) -> list[str]:
        from sonara.services.storage.endpoints import web_origin

        return list(dict.fromkeys(web_origin(v) for v in values))


class CorsOut(BaseModel):
    ok: bool
    detail: str | None


class OriginsOut(BaseModel):
    origins: list[str]


class RootStorageOut(BaseModel):
    """``storage`` in library root responses."""

    location_id: uuid.UUID
    kind: str
    flavor: str
    location_name: str
    health_status: str
    remote: bool

    @classmethod
    def of(cls, root: LibraryRoot) -> RootStorageOut:
        from sonara.services.storage import health
        from sonara.services.storage.media import is_remote_root

        location = root.storage_location
        provider = location.provider
        return cls(location_id=location.id, kind=provider.kind, flavor=provider.flavor, location_name=location.name,
                   health_status=health.status(location)["status"], remote=is_remote_root(root))  # fmt: skip


# --- track storage and the direct playback check (stream builder) ------------------------------------------------


class CopyLocationOut(BaseModel):
    id: uuid.UUID
    name: str
    tier: str
    kind: str


class RestoreOut(BaseModel):
    in_progress: bool
    expires_at: UTCDateTime | None


class CopyOut(BaseModel):
    """One physical copy of a file (``id`` is null for the primary copy: it isn't a ``media_asset_locations`` row)."""

    id: uuid.UUID | None
    location: CopyLocationOut
    key: str
    role: Literal["primary", "secondary", "backup", "replica", "archive"]
    state: Literal["copying", "present", "missing", "archived", "restoring", "failed", "deleted"]
    size_bytes: int | None
    verified_at: UTCDateTime | None
    verify_ok: bool | None
    preferred: bool
    archived: bool
    restore: RestoreOut | None


class CacheStateOut(BaseModel):
    state: Literal["downloading", "ready", "failed"]
    pinned: bool
    size_bytes: int | None
    last_access_at: UTCDateTime | None


class TrackStorageOut(BaseModel):
    """``GET /tracks/{id}/storage``."""

    availability: Literal["available", "cached", "unavailable", "archived", "missing"]
    primary: CopyOut
    copies: list[CopyOut]
    cache: CacheStateOut | None


class DirectCheckOut(BaseModel):
    """``POST /storage/locations/{id}/direct-check``: a temporary link to a short silent WAV."""

    url: str
    expires_at: UTCDateTime
