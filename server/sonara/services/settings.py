"""Operator settings stored in ``system_settings``, one validated JSON document per group."""

from __future__ import annotations

import re
import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import NotFound
from sonara.core.network import DEFAULT_LOCAL_NETWORKS, parse_networks
from sonara.models import SystemSetting, User

AudioFormat = Literal["flac", "alac", "wav", "opus", "ogg", "m4a", "aac", "mp3"]
StreamingQuality = Literal["original", "lossless", "high", "standard", "data_saver"]
SyncFrequency = Literal["hourly", "every_6_hours", "every_12_hours", "daily", "weekly", "manual"]

TEMPLATE_PLACEHOLDERS = frozenset(
    {
        "artist",
        "album_artist",
        "album",
        "year",
        "disc",
        "track",
        "disc_track",
        "genre",
        "title",
        "recording_id",
        "track_number",
        "disc_number",
        "decade",
        "primary_genre",
        "language",
        "codec",
        "bitrate",
        "source",
        "date_added",
        "ext",
        "version_type",
        "original_artist",
        "original_title",
        "performing_artist",
        "remix_artist",
        "editor",
        "composition_id",
    }
)
_PLACEHOLDER_RE = re.compile(r"\{([a-z_]+)\}")


def validate_template(value: str) -> str:
    """A relative path template with known placeholders and {title}; ``.{ext}`` may end it."""
    value = value.strip()
    if not value or len(value) > 300:
        raise ValueError("template must be 1-300 characters")
    if value.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", value):
        raise ValueError("template must be a relative path")
    segments = re.split(r"[/\\]", value)
    if any(seg.strip() in {"", ".", ".."} for seg in segments):
        raise ValueError("template segments must not be empty, '.' or '..'")
    names = set(_PLACEHOLDER_RE.findall(value))
    unknown = names - TEMPLATE_PLACEHOLDERS
    if unknown:
        raise ValueError(f"unknown placeholder(s): {', '.join(sorted(unknown))}")
    if "title" not in names:
        raise ValueError("template must include {title}")
    if "ext" in names and not value.endswith(".{ext}"):
        raise ValueError("{ext} may only end the template, as .{ext}")
    stray = _PLACEHOLDER_RE.sub("", value)
    if "{" in stray or "}" in stray:
        raise ValueError("unbalanced braces in template")
    return value


_DEFAULT_FORMATS: tuple[AudioFormat, ...] = ("flac", "opus", "m4a", "mp3")
EnrichmentProvider = Literal["embedded", "musicbrainz", "coverartarchive", "lastfm"]
_DEFAULT_PROVIDERS: tuple[EnrichmentProvider, ...] = ("embedded", "musicbrainz", "coverartarchive")


class _Group(BaseModel):
    model_config = ConfigDict(extra="forbid")


class TranscodingSettings(_Group):
    enabled: bool = True
    codec: Literal["opus", "aac", "mp3"] = "opus"
    high_kbps: int = Field(default=256, ge=32, le=512)
    standard_kbps: int = Field(default=160, ge=32, le=512)
    data_saver_kbps: int = Field(default=64, ge=32, le=512)
    cache_limit_gb: int = Field(default=10, ge=1, le=10000)

    @model_validator(mode="after")
    def _ordered(self) -> TranscodingSettings:
        if not (self.data_saver_kbps <= self.standard_kbps <= self.high_kbps):
            raise ValueError("bitrates must satisfy data_saver_kbps <= standard_kbps <= high_kbps")
        return self


class AudioSettings(_Group):
    preferred_formats: list[AudioFormat] = Field(default_factory=lambda: list(_DEFAULT_FORMATS))
    default_streaming_quality: StreamingQuality = "original"
    # Phase 34: the default on remote connections (None: the same as default_streaming_quality).
    default_remote_streaming_quality: StreamingQuality | None = None
    transcoding: TranscodingSettings = Field(default_factory=TranscodingSettings)
    storage_limit_gb: int | None = Field(default=None, ge=1, le=1_000_000)
    # Lets the web app keep chosen tracks in the browser for offline listening.
    offline_downloads: bool = True

    @field_validator("preferred_formats")
    @classmethod
    def _unique_formats(cls, value: list[str]) -> list[str]:
        if not value:
            raise ValueError("at least one preferred format is required")
        if len(set(value)) != len(value):
            raise ValueError("formats must not repeat")
        return value


class EnrichmentSettings(_Group):
    enabled: bool = True
    providers: list[EnrichmentProvider] = Field(default_factory=lambda: list(_DEFAULT_PROVIDERS))
    fetch_artwork: bool = True
    prefer_embedded_artwork: bool = True


class LibrarySettings(_Group):
    """``version_templates`` maps a version type's slug to the folder template its recordings use (organizing,
    downloads and the Inbox), e.g. ``{"nightcore": "{original_artist}/Nightcore/{title}"}``; the track's main version
    type picks it. Everything else keeps ``organization_template`` (or the library's own template)."""

    organization_template: str = "{album_artist}/{album}/{disc_track} - {title}"
    version_templates: dict[str, str] = Field(default_factory=dict, max_length=50)
    excluded_patterns: list[str] = Field(
        default_factory=lambda: ["**/.*", "**/@eaDir/**", "**/#recycle/**", "**/#snapshot/**"],
        max_length=100,
    )
    enrichment: EnrichmentSettings = Field(default_factory=EnrichmentSettings)

    @field_validator("organization_template")
    @classmethod
    def _template(cls, value: str) -> str:
        return validate_template(value)

    @field_validator("version_templates")
    @classmethod
    def _version_templates(cls, value: dict[str, str]) -> dict[str, str]:
        cleaned: dict[str, str] = {}
        for slug, template in value.items():
            if not re.fullmatch(r"[a-z0-9_]{1,32}", slug):
                raise ValueError(f"{slug!r}: a version type's slug (lower-case letters, digits and _)")
            if template is None or not str(template).strip():
                continue  # an empty template: that type uses the library's template
            try:
                cleaned[slug] = validate_template(str(template))
            except ValueError as exc:
                raise ValueError(f"{slug}: {exc}") from exc
        return cleaned

    @field_validator("excluded_patterns")
    @classmethod
    def _patterns(cls, value: list[str]) -> list[str]:
        cleaned = []
        for pattern in value:
            pattern = pattern.strip()
            if not pattern or len(pattern) > 200 or "\x00" in pattern:
                raise ValueError("patterns must be 1-200 characters")
            cleaned.append(pattern)
        return cleaned


class BackgroundSettings(_Group):
    scan_enabled: bool = True
    scan_interval_minutes: int = Field(default=360, ge=15, le=10080)
    watch_filesystem: bool = False
    playlist_sync_default: SyncFrequency = "daily"
    download_concurrency: int = Field(default=2, ge=1)
    metadata_refresh_days: int = Field(default=30, ge=1, le=365)
    auto_categorize: bool = True
    maintenance_enabled: bool = True
    maintenance_hour: int = Field(default=4, ge=0, le=23)

    @field_validator("download_concurrency")
    @classmethod
    def _concurrency(cls, value: int) -> int:
        ceiling = get_settings().max_download_concurrency
        if value > ceiling:
            raise ValueError(f"must be at most {ceiling} (SONARA_MAX_DOWNLOAD_CONCURRENCY)")
        return value


class AccountSettings(_Group):
    public_registration: bool = False
    default_role: Literal["user", "restricted"] = "user"


class MatchingSettings(_Group):
    """Confidence thresholds for linking imported/synchronized entries to local tracks."""

    auto_threshold: int = Field(default=95, ge=50, le=100)
    review_threshold: int = Field(default=80, ge=40, le=99)

    @model_validator(mode="after")
    def _ordered(self) -> MatchingSettings:
        if self.review_threshold >= self.auto_threshold:
            raise ValueError("review_threshold must be lower than auto_threshold")
        return self


class AcquisitionSettings(_Group):
    """Policy for acquiring media from authorized sources."""

    enabled: bool = True
    paused: bool = False
    require_approval: bool = True
    destination_root_id: str | None = None
    max_file_size_mb: int = Field(default=500, ge=10, le=4096)
    min_duration_s: int = Field(default=30, ge=0, le=3600)
    max_duration_s: int = Field(default=1800, ge=60, le=6 * 3600)
    min_free_space_gb: int = Field(default=5, ge=0, le=10_000)
    # Internet Archive items download only with a Creative Commons or public-domain license. Turning this off
    # makes the administrator responsible for what's downloaded from the archive, as for any authorized source.
    archive_open_license_only: bool = True
    # People who may authorize sources (acquisition.manage) download from any source they ask for, without adding
    # it to the authorized sources first. Off: the list applies to them too.
    admins_any_source: bool = True

    @model_validator(mode="after")
    def _durations(self) -> AcquisitionSettings:
        if self.min_duration_s >= self.max_duration_s:
            raise ValueError("min_duration_s must be lower than max_duration_s")
        return self


class IntegrationSettings(_Group):
    """Credentials for optional integrations. Values here are not secret (PKCE needs no client secret)."""

    spotify_client_id: str | None = Field(default=None, max_length=64)
    spotify_redirect_uri: str | None = Field(default=None, max_length=500)
    # Where TIDAL sends people back after signing in (registered in your TIDAL app); default from SONARA_PUBLIC_URL.
    tidal_redirect_uri: str | None = Field(default=None, max_length=500)
    # Music-service providers an administrator turned off (they are never contacted).
    disabled_providers: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("spotify_client_id")
    @classmethod
    def _client_id(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip()
        if not re.fullmatch(r"[0-9a-fA-F]{32}", value):
            raise ValueError("a Spotify client ID is 32 hexadecimal characters")
        return value.lower()

    @field_validator("spotify_redirect_uri", "tidal_redirect_uri")
    @classmethod
    def _redirect(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip()
        if not (value.startswith("https://") or value.startswith(("http://127.0.0.1", "http://[::1]"))):
            raise ValueError("use an https:// address or a http://127.0.0.1 loopback address")
        return value


class MetadataSettings(_Group):
    """How effective track metadata is chosen. Locked (hand-edited) fields always win."""

    precedence: list[Literal["authoritative", "embedded", "enrichment", "inferred"]] = Field(
        default=["authoritative", "embedded", "enrichment", "inferred"], min_length=4, max_length=4
    )

    @field_validator("precedence")
    @classmethod
    def _permutation(cls, value: list[str]) -> list[str]:
        if sorted(value) != sorted(["authoritative", "embedded", "enrichment", "inferred"]):
            raise ValueError("list each of authoritative, embedded, enrichment and inferred exactly once")
        return value


class AnalysisSettings(_Group):
    """Local audio analysis (FFmpeg + numpy, CPU only). Machine-learning analysis, embeddings and GPU
    acceleration are not part of this build."""

    enabled: bool = True
    max_minutes: int = Field(default=15, ge=1, le=60)


LyricsProvider = Literal["embedded", "sidecar", "lrclib", "lrcred", "retimed"]
LYRICS_PROVIDERS: tuple[LyricsProvider, ...] = ("embedded", "sidecar", "lrclib", "lrcred", "retimed")


class LyricsSettings(_Group):
    """Lyrics come from tags and ``.lrc`` files first; LRCLIB fills the gaps. Everything is stored locally.

    ``prefetch`` looks lyrics up in the background, not only when someone opens them. ``write_sidecar`` also
    saves fetched synced lyrics as a ``.lrc`` next to the audio, in managed library roots only. ``sharing`` lets
    people with ``lyrics.share`` publish lyrics to LRCLIB and report wrong ones (off by default: it's public and
    permanent).

    ``provider_order`` (Phase 33) ranks where lyrics come from: synced lyrics always beat plain text, and among them
    the earlier source wins (word timings beat line timings within a source, and within the file's tags and its
    ``.lrc`` file when they're next to each other). ``retimed`` is a speed edit's original lyrics retimed to it (the
    original's stored lyrics when it's in the library, else its LRCLIB lyrics). ``retimed_lyrics``: ``apply`` keeps
    them automatically when the edit has no synced lyrics of its own; ``suggest`` only offers them in the lyrics
    chooser. ``lrcred_enabled`` also asks lrc.red (off by default); its terms ask for a contact email address in
    every request (``lrcred_contact``), and lrc.red is credited and linked wherever its lyrics are shown.
    """

    lrclib_enabled: bool = True
    prefetch: bool = True
    write_sidecar: bool = False
    # People with ``lyrics.share`` may publish lyrics to LRCLIB (public, permanent) and report wrong ones.
    sharing: bool = False
    provider_order: list[LyricsProvider] = Field(default_factory=lambda: list(LYRICS_PROVIDERS))
    retimed_lyrics: Literal["apply", "suggest"] = "apply"
    lrcred_enabled: bool = False
    lrcred_contact: str | None = Field(default=None, max_length=200)

    @field_validator("provider_order")
    @classmethod
    def _order(cls, value: list[str]) -> list[str]:
        if len(set(value)) != len(value):
            raise ValueError("each source may appear only once")
        missing = [p for p in LYRICS_PROVIDERS if p not in value]
        return [*value, *missing]  # sources left out go last, in their usual order

    @model_validator(mode="after")
    def _lrcred(self) -> LyricsSettings:
        from sonara.providers.metadata.lrcred import valid_contact

        self.lrcred_contact = (self.lrcred_contact or "").strip() or None
        if self.lrcred_contact is not None and not valid_contact(self.lrcred_contact):
            raise ValueError("lrcred_contact: enter an email address lrc.red can reach you at")
        if self.lrcred_enabled and self.lrcred_contact is None:
            raise ValueError(
                "lrcred_contact: lrc.red asks every app for a contact email address; enter one first"
            )
        return self


class SubscriptionSettings(_Group):
    """How often subscriptions are checked unless one says otherwise: ``default_schedule`` (and ``default_cron`` for
    ``custom``) is what new subscriptions start with; "apply to all" (``POST /subscriptions/apply-schedule``) gives it to
    every existing one too."""

    default_schedule: Literal[
        "hourly", "every_6_hours", "every_12_hours", "daily", "weekly", "manual", "custom"
    ] = "daily"
    default_cron: str | None = Field(default=None, max_length=128)

    @model_validator(mode="after")
    def _cron(self) -> SubscriptionSettings:
        if self.default_schedule != "custom":
            self.default_cron = None
            return self
        from croniter import croniter

        if not self.default_cron or not croniter.is_valid(self.default_cron):
            raise ValueError("default_cron: enter a valid cron expression, e.g. '0 */6 * * *'")
        self.default_cron = self.default_cron.strip()
        return self


class NotificationSettings(_Group):
    """Webhooks send notifications to Discord or other services. They only reach public internet addresses
    unless ``allow_private_networks`` is on (needed for services on your own network); this server's own
    addresses and link-local networks are always refused."""

    webhooks_enabled: bool = True
    allow_private_networks: bool = False


class OidcSettings(_Group):
    """Single sign-on with an OpenID Connect provider. The client secret, if the provider needs one, is kept apart: it
    is an API key (``services.service_keys``: saved encrypted, or ``SONARA_OIDC_CLIENT_SECRET``). Register the redirect URI
    ``<public URL>/api/v1/auth/oidc/callback`` at the provider."""

    enabled: bool = False
    provider_name: str = Field(default="Single sign-on", min_length=1, max_length=40)
    issuer: str | None = Field(default=None, max_length=500)
    client_id: str | None = Field(default=None, max_length=255)
    scopes: str = Field(default="openid profile email", max_length=300)
    username_claim: str = Field(default="preferred_username", min_length=1, max_length=64)
    auto_register: bool = False
    default_role: Literal["user", "restricted"] = "user"
    link_by_email: bool = False
    groups_claim: str = Field(default="groups", min_length=1, max_length=64)
    allowed_groups: list[str] = Field(default_factory=list, max_length=50)

    @field_validator("issuer")
    @classmethod
    def _issuer(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        value = value.strip()
        loopback = value.startswith(("http://localhost", "http://127.0.0.1", "http://[::1]"))
        if not (value.startswith("https://") or loopback):
            raise ValueError("must be an https:// address (http:// only for localhost)")
        return value

    @field_validator("client_id")
    @classmethod
    def _client(cls, value: str | None) -> str | None:
        return value.strip() or None if value is not None else None

    @field_validator("scopes")
    @classmethod
    def _scopes(cls, value: str) -> str:
        scopes = value.split()
        if "openid" not in scopes:
            raise ValueError("must include openid")
        return " ".join(dict.fromkeys(scopes))

    @model_validator(mode="after")
    def _complete(self) -> OidcSettings:
        if self.enabled and not (self.issuer and self.client_id):
            raise ValueError("issuer and client_id are required to turn single sign-on on")
        return self


class StorageSettings(_Group):
    """Sonara Storage (Phase 31). ``allow_private_endpoints`` lets providers whose own setting allows it use
    endpoints on private networks (and plain http there). Health: a location is probed every
    ``health_check_interval_s``; after ``failure_threshold`` failures in a row its circuit opens for
    ``circuit_base_s``, doubling up to ``circuit_max_s`` while it keeps failing. ``staging_max_gb`` bounds
    temporary downloads of remote files (for analysis, tags or transcoding); ``background_fetch_daily_gb`` bounds
    what background work (analysis, fingerprints, prefetch) downloads per location per day (0: no limit).
    ``verify_by_readback`` reads uploads back to check them when the provider can't check a SHA-256 itself.
    Backups sent to remote locations leave out the secret key unless ``remote_backups_include_secret_key``."""

    allow_private_endpoints: bool = False
    default_url_expiry_s: int = Field(default=300, ge=30, le=604800)
    health_check_interval_s: int = Field(default=300, ge=30, le=86400)
    failure_threshold: int = Field(default=3, ge=1, le=100)
    circuit_base_s: int = Field(default=30, ge=5, le=3600)
    circuit_max_s: int = Field(default=900, ge=30, le=86400)
    staging_max_gb: int = Field(default=10, ge=1, le=100_000)
    background_fetch_daily_gb: int = Field(default=50, ge=0, le=1_000_000)
    default_scan_rps: int = Field(default=20, ge=1, le=1000)
    integrity_daily_sample: int = Field(default=50, ge=0, le=100_000)
    verify_by_readback: bool = True
    remote_backups_include_secret_key: bool = False

    @model_validator(mode="after")
    def _circuit(self) -> StorageSettings:
        if self.circuit_max_s < self.circuit_base_s:
            raise ValueError("circuit_max_s must be at least circuit_base_s")
        return self


class TransferAlert(BaseModel):
    """A transfer allowance Sonara reports on (it never blocks anything): crossing each of the budget's
    ``warning_percents`` emits ``storage.bandwidth_threshold_reached`` and notifies administrators once. ``scope_id``
    names the provider, location or user; for ``user`` without one, it applies to every user separately. Bytes are
    counted exactly; ``count_estimated`` adds what direct streaming is estimated to have transferred."""

    model_config = ConfigDict(extra="forbid")

    scope: Literal["installation", "provider", "location", "user"]
    scope_id: str | None = Field(default=None, max_length=36)
    period: Literal["day", "week", "month", "billing"] = "month"
    limit_gb: float = Field(gt=0, le=10**9)
    count_estimated: bool = False

    @model_validator(mode="after")
    def _scope_id(self) -> TransferAlert:
        _check_scope_id(self.scope, self.scope_id, allow_all_users=True)
        return self


class RequestAlert(BaseModel):
    """A storage request allowance Sonara reports on: requests of every class Sonara made to the provider (plus, with
    ``count_estimated``, one read per signed link it handed out). Emits ``storage.request_threshold_reached``."""

    model_config = ConfigDict(extra="forbid")

    scope: Literal["installation", "provider", "location"]
    scope_id: str | None = Field(default=None, max_length=36)
    period: Literal["day", "week", "month", "billing"] = "billing"
    limit: int = Field(gt=0, le=10**15)
    count_estimated: bool = False

    @model_validator(mode="after")
    def _scope_id(self) -> RequestAlert:
        _check_scope_id(self.scope, self.scope_id, allow_all_users=False)
        return self


def _check_scope_id(scope: str, scope_id: str | None, *, allow_all_users: bool) -> None:
    import uuid as _uuid

    if scope == "installation":
        if scope_id:
            raise ValueError("an installation-wide alert has no scope_id")
        return
    if not scope_id:
        if scope == "user" and allow_all_users:
            return
        raise ValueError(f"choose the {scope} this alert is for")
    try:
        _uuid.UUID(scope_id)
    except ValueError as exc:
        raise ValueError("scope_id must be an id") from exc


class StorageBudgetSettings(_Group):
    """Billing cycles, estimated cost budgets and the transfer and request alerts of Sonara Storage (Phase 34).
    Everything is off until set.

    ``billing_cycle_day`` is the day of the month billing periods start (installation default; a provider's pricing
    profile can override it; 29-31 mean the month's last day in shorter months). ``monthly_allowance`` (in
    ``currency``) and ``provider_allowances`` (provider id → amount, in that provider's currency) are **estimated**
    cost allowances: an estimate, not a spending cap; a provider's bill can differ and arrive later. Crossing each of
    ``warning_percents`` notifies administrators once per billing period and emits
    ``storage.budget_threshold_reached``. At ``emergency_suspend_percent`` (off when null) cloud playback is
    suspended until the period ends or the allowance is raised (``costs.suspended``; playback falls back to local
    copies where the quota enforcement allows, and nothing is marked missing) and background work pauses.
    ``max_replication_storage_gb`` pauses replication when stored copies reach it; ``max_background_requests``
    pauses background work for the rest of the billing period once background work made that many requests.
    ``cache_hit_rate_floor`` (percent) emits ``storage.cache_hit_rate_low`` when the cache's hit rate over
    ``cache_hit_rate_days`` falls below it (with at least ``cache_hit_rate_min_lookups`` lookups)."""

    billing_cycle_day: int = Field(default=1, ge=1, le=31)
    currency: str | None = Field(default=None, min_length=3, max_length=3, pattern=r"^[A-Z]{3}$")
    monthly_allowance: float | None = Field(default=None, gt=0, le=10**9)
    provider_allowances: dict[str, float] = Field(default_factory=dict, max_length=50)
    warning_percents: list[int] = Field(default_factory=lambda: [50, 75, 90, 100], max_length=10)
    emergency_suspend_percent: int | None = Field(default=None, ge=50, le=1000)
    max_replication_storage_gb: float | None = Field(default=None, gt=0, le=10**9)
    max_background_requests: int | None = Field(default=None, gt=0, le=10**15)
    transfer_alerts: list[TransferAlert] = Field(default_factory=list, max_length=50)
    request_alerts: list[RequestAlert] = Field(default_factory=list, max_length=50)
    cache_hit_rate_floor: float | None = Field(default=None, gt=0, le=100)
    cache_hit_rate_days: int = Field(default=7, ge=1, le=90)
    cache_hit_rate_min_lookups: int = Field(default=100, ge=1, le=10**9)

    @field_validator("currency", mode="before")
    @classmethod
    def _upper(cls, value: Any) -> Any:
        return value.upper() if isinstance(value, str) else value

    @field_validator("warning_percents")
    @classmethod
    def _percents(cls, values: list[int]) -> list[int]:
        if any(v < 1 or v > 1000 for v in values):
            raise ValueError("percentages must be between 1 and 1000")
        return sorted(set(values))

    @field_validator("provider_allowances")
    @classmethod
    def _allowances(cls, values: dict[str, float]) -> dict[str, float]:
        import uuid as _uuid

        out: dict[str, float] = {}
        for key, amount in values.items():
            try:
                provider_id = str(_uuid.UUID(key))
            except ValueError as exc:
                raise ValueError("provider allowances are keyed by provider id") from exc
            if not 0 < float(amount) <= 10**9:
                raise ValueError("an allowance must be more than 0")
            out[provider_id] = float(amount)
        return out

    def configured(self) -> bool:
        """Whether anything here needs evaluating (budget checks skip everything otherwise)."""
        return bool(self.monthly_allowance or self.provider_allowances or self.max_replication_storage_gb
                    or self.max_background_requests or self.transfer_alerts or self.request_alerts
                    or self.cache_hit_rate_floor)  # fmt: skip


class StorageCacheSettings(_Group):
    """The local cache of remote media (Phase 31, ``data_dir/cache/storage``): what Sonara keeps on this server so
    remote music plays without downloading it again, and keeps playing while its provider is down.

    ``max_size_gb`` and ``min_free_gb`` bound the cache (whichever is reached first); when space runs out the
    least recently (``lru``) or least often (``lfu``) used files go first. Pinned files are never removed to make
    room. ``expiration_days`` removes files nobody used for that long (0 keeps them until space is needed).
    ``cache_on_play`` keeps what's played; ``prefetch`` downloads what the cache policies ask for every
    ``prefetch_interval_minutes``. ``auto_cleanup`` removes expired files and shrinks the cache to its limits on
    that schedule. Turning the cache off stops new downloads; files already cached are still used until evicted."""

    enabled: bool = True
    max_size_gb: float = Field(default=20, gt=0, le=1_000_000)
    min_free_gb: float = Field(default=5, ge=0, le=1_000_000)
    expiration_days: int = Field(default=30, ge=0, le=3650)
    eviction: Literal["lru", "lfu"] = "lru"
    cache_on_play: bool = True
    prefetch: bool = True
    prefetch_interval_minutes: int = Field(default=60, ge=5, le=10_080)
    max_concurrent_downloads: int = Field(default=2, ge=1, le=32)
    auto_cleanup: bool = True
    max_item_mb: int = Field(default=2048, ge=1, le=1_048_576)


PROTECTIVE_RESPONSES = (
    "notify",
    "reduce_concurrency",
    "disable_prefetch",
    "suspend_cloud",
    "require_reauth",
    "force_proxy",
    "restrict_account",
)
ProtectiveResponse = Literal[
    "notify",
    "reduce_concurrency",
    "disable_prefetch",
    "suspend_cloud",
    "require_reauth",
    "force_proxy",
    "restrict_account",
]


class AbnormalUsageThresholds(BaseModel):
    """Per account and detection window: what counts as unusual. ``transfer_mb`` served bytes; ``distinct_tracks``
    different recordings requested (rapid sequential requests across the library); ``full_downloads`` requests for
    a whole file; ``parallel_streams`` media requests in flight at once; ``signed_urls`` temporary links issued;
    ``requests`` stream authorization requests; ``sessions`` devices or sign-ins streaming; ``seeks`` range requests
    that don't start at the beginning. Offline downloads and sync never count."""

    model_config = ConfigDict(extra="forbid")

    transfer_mb: int = Field(default=4096, ge=1, le=10_000_000)
    distinct_tracks: int = Field(default=300, ge=1, le=1_000_000)
    full_downloads: int = Field(default=150, ge=1, le=1_000_000)
    parallel_streams: int = Field(default=6, ge=1, le=1000)
    signed_urls: int = Field(default=300, ge=1, le=1_000_000)
    requests: int = Field(default=5000, ge=1, le=10_000_000)
    sessions: int = Field(default=8, ge=1, le=1000)
    seeks: int = Field(default=1500, ge=1, le=10_000_000)


class StorageProtectionSettings(_Group):
    """Phase 34: playback authorization, proxied transfer bounds and abnormal usage detection (spec §50.21.10-11).
    Every limit is off (0) by default; allowances themselves are rows (``/storage/allowances``).

    ``stream_requests_per_minute`` limits stream authorization requests (``/stream``, ``/stream-info``, video
    streams) per account; ``signed_urls_per_minute`` the temporary links made for direct streaming. A stream holds a
    lease for ``stream_lease_s`` after its last request or playback report. ``proxy_open_range_cap_mb`` caps what an
    open-ended range request (``bytes=N-``) of a proxied stream returns; ``proxy_min_read_kb`` reads at least that
    much from the provider for tiny ranges and keeps it briefly for the next request; ``reservation_step_kb`` is how
    much a strict allowance reserves at a time while proxying.

    Detection (``detection_enabled``) looks at each account's last ``detection_window_minutes``: an account is
    flagged in a window when ``detection_score`` indicators are over their ``thresholds`` (scaled by the devices it
    used, up to ``household_devices``), and acted on only after ``detection_persistence`` flagged windows in a row.
    ``responses`` last ``response_minutes``; ``reduced_streams`` is the limit ``reduce_concurrency`` sets."""

    stream_requests_per_minute: int = Field(default=0, ge=0, le=100_000)
    signed_urls_per_minute: int = Field(default=0, ge=0, le=10_000)
    stream_lease_s: int = Field(default=90, ge=30, le=900)
    proxy_open_range_cap_mb: int = Field(default=0, ge=0, le=4096)
    proxy_min_read_kb: int = Field(default=0, ge=0, le=4096)
    reservation_step_kb: int = Field(default=1024, ge=64, le=65_536)
    detection_enabled: bool = False
    detection_window_minutes: int = Field(default=15, ge=5, le=1440)
    detection_persistence: int = Field(default=2, ge=1, le=24)
    detection_score: int = Field(default=2, ge=1, le=8)
    household_devices: int = Field(default=4, ge=1, le=50)
    thresholds: AbnormalUsageThresholds = Field(default_factory=AbnormalUsageThresholds)
    responses: list[ProtectiveResponse] = Field(
        default_factory=lambda: list[ProtectiveResponse](["notify"]), max_length=7
    )
    response_minutes: int = Field(default=60, ge=5, le=43_200)
    reduced_streams: int = Field(default=1, ge=1, le=20)

    @field_validator("responses")
    @classmethod
    def _unique(cls, value: list[ProtectiveResponse]) -> list[ProtectiveResponse]:
        return list(dict.fromkeys(value))

    @model_validator(mode="after")
    def _never_one_event(self) -> StorageProtectionSettings:
        if self.detection_persistence < 2 and self.detection_score < 2:
            raise ValueError(
                "detection needs at least two flagged windows in a row or two indicators at once (never one event)"
            )
        return self


TransferKind = Literal["replication", "migration", "scanning", "metadata", "fingerprinting", "analysis", "backups",
                       "restores", "cache_warming"]  # fmt: skip
_CLOCK = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")


class TransferLimits(BaseModel):
    """Limits of one kind of background transfer (``storage_background.kinds``). ``mbps``: the most it transfers
    to and from remote locations, shared by every worker (None: no limit); ``max_jobs``: replication and migration
    jobs running at once; ``window_start``/``window_end`` (HH:MM, both or neither; the end may be after midnight):
    when it may run; ``pause_during_remote_streams``: wait while someone streams from outside the home network.
    Which settings apply to which kind: ``services.storage.background.KIND_OPTIONS``."""

    model_config = ConfigDict(extra="forbid")

    mbps: float | None = Field(default=None, gt=0, le=100_000)
    max_jobs: int | None = Field(default=None, ge=1, le=64)
    window_start: str | None = None
    window_end: str | None = None
    pause_during_remote_streams: bool = False

    @model_validator(mode="after")
    def _window(self) -> TransferLimits:
        for name in ("window_start", "window_end"):
            value = getattr(self, name)
            if value is not None and not _CLOCK.fullmatch(value):
                raise ValueError(f"{name} must be a time like 22:00")
        if (self.window_start is None) != (self.window_end is None):
            raise ValueError("set both window_start and window_end, or neither")
        if self.window_start is not None and self.window_start == self.window_end:
            raise ValueError("the window must not start and end at the same time")
        return self


class StorageBackgroundSettings(_Group):
    """The background transfer manager (Phase 34, ``services.storage.background``): limits per kind of background
    work on remote locations. Off by default: nothing changes until ``enabled``. ``total_mbps`` caps all kinds
    together; ``timezone`` is the one transfer windows are in. Playback is never limited."""

    enabled: bool = False
    timezone: str = Field(default="UTC", max_length=64)
    total_mbps: float | None = Field(default=None, gt=0, le=100_000)
    kinds: dict[TransferKind, TransferLimits] = Field(default_factory=dict)

    @field_validator("timezone")
    @classmethod
    def _zone(cls, value: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            raise ValueError("unknown time zone") from None
        return value


class BackgroundPause(BaseModel):
    """A pause of background transfers (``storage_background_state.paused``): until when (None: until resumed)."""

    model_config = ConfigDict(extra="forbid")

    until: str | None = None
    reason: str = Field(default="", max_length=300)
    at: str | None = None


class StorageBackgroundState(_Group):
    """Pauses of background transfers made by people or workflows (internal; ``services.storage.background``).
    Keyed by transfer kind, or ``all``."""

    paused: dict[str, BackgroundPause] = Field(default_factory=dict)


class VariantProfile(BaseModel):
    """A stored streaming variant (Phase 34): ``quality`` is the streaming quality it serves (its codec and bitrate
    replace the transcoding settings' for that quality while variants are on). ``sample_rate_hz`` None keeps the
    source's (Opus is always 48 kHz). ``location_id`` is the general-purpose storage location variants are uploaded
    to (None: this server's variant folder)."""

    model_config = ConfigDict(extra="forbid")

    key: str = Field(pattern=r"^[a-z0-9_]{1,32}$")
    label: str = Field(min_length=1, max_length=60)
    codec: Literal["opus", "aac", "mp3"] = "opus"
    bitrate_kbps: int = Field(ge=32, le=512)
    sample_rate_hz: Literal[44100, 48000] | None = None
    channels: Literal[1, 2] = 2
    quality: Literal["high", "standard", "data_saver"] | None = None
    location_id: uuid.UUID | None = None
    enabled: bool = True

    @field_validator("label")
    @classmethod
    def _label(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("must not be blank")
        return value.strip()


def _default_profiles() -> list[VariantProfile]:
    return [
        VariantProfile(
            key="remote_opus_128", label="Remote Opus 128", codec="opus", bitrate_kbps=128, quality="standard"
        ),
        VariantProfile(
            key="data_saver_opus_64",
            label="Data saver Opus 64",
            codec="opus",
            bitrate_kbps=64,
            quality="data_saver",
        ),
    ]


class StreamingSettings(_Group):
    """Network-aware playback routing and stored streaming variants (Phase 34, part of Sonara Storage).

    ``local_networks``: client addresses on these networks count as local (the rest as remote) for each location's
    routing preferences and for local/remote quality preferences. It only changes which copy and quality are chosen,
    never what anyone may access.

    Variants (off by default): reusable transcodes kept per audio file and profile, served instead of transcoding on
    every request. ``variants_on_import`` queues them for new files; ``variants_on_request`` queues one when a stream
    had to be transcoded on demand. ``variant_daily_limit`` caps how many are made per day (background work)."""

    local_networks: list[str] = Field(default_factory=lambda: list(DEFAULT_LOCAL_NETWORKS), max_length=64)
    variants_enabled: bool = False
    variant_profiles: list[VariantProfile] = Field(default_factory=_default_profiles, max_length=10)
    variants_on_import: bool = False
    variants_on_request: bool = False
    variant_daily_limit: int = Field(default=500, ge=1, le=100_000)

    @field_validator("local_networks")
    @classmethod
    def _networks(cls, value: list[str]) -> list[str]:
        cleaned: list[str] = []
        for item in value:
            try:
                network = parse_networks([item])
            except ValueError as exc:
                raise ValueError(f"{item!r} isn't a network (use CIDR, such as 192.168.0.0/16)") from exc
            if network:
                cleaned.append(str(network[0]))
        return list(dict.fromkeys(cleaned))

    @field_validator("variant_profiles")
    @classmethod
    def _profiles(cls, value: list[VariantProfile]) -> list[VariantProfile]:
        keys = [p.key for p in value]
        if len(set(keys)) != len(keys):
            raise ValueError("profile keys must not repeat")
        qualities = [p.quality for p in value if p.enabled and p.quality]
        if len(set(qualities)) != len(qualities):
            raise ValueError("only one enabled profile can serve each quality")
        return value


class BackupSettings(_Group):
    """Scheduled backups of the database, secret key and artwork into ``SONARA_BACKUP_DIR``. Music isn't
    included. Keep copies somewhere else too: a backup on the same disk doesn't survive that disk.
    ``keep_local_copy``: when a storage routing rule sends backups to a location, also keep the file in the backup
    folder (off: it's deleted once the upload is verified)."""

    enabled: bool = True
    interval: Literal["daily", "weekly"] = "daily"
    keep: int = Field(default=7, ge=1, le=100)
    include_secret_key: bool = True
    include_artwork: bool = True
    keep_local_copy: bool = False


class MaintenanceSettings(_Group):
    """``maintenance_mode`` keeps everyone but administrators (``system.manage``) out of the app, with
    ``message`` shown to them; background work continues. ``check_for_updates`` asks GitHub once a day
    whether a newer Sonara release exists (off by default; nothing about this server is sent)."""

    maintenance_mode: bool = False
    message: str = Field(default="", max_length=500)
    check_for_updates: bool = False


class SubsonicSettings(_Group):
    """Subsonic apps (Phase 39): ``enabled`` answers the OpenSubsonic API at ``/rest``; ``token_auth`` accepts the
    Subsonic token sign-in (``t`` = md5(app password + salt) with ``s``), which older apps need but which sends a weak
    proof of the password. App passwords (``p``) and Subsonic API keys work either way."""

    enabled: bool = True
    token_auth: bool = True


class UpdateState(_Group):
    """Result of the last update check (internal)."""

    latest: str | None = None
    url: str | None = None
    checked_at: str | None = None
    error: str | None = None


class RecognitionSettings(_Group):
    """Recognizing music whose identity is unknown (untagged files, names like "track01", unknown artists).

    Sonara compares Chromaprint fingerprints with its own fingerprint database first; with
    an AcoustID key (``services.service_keys``) and ``acoustid`` on, unresolved files are looked up on AcoustID (free for
    non-commercial use, three requests a second), and the recordings found are described from MusicBrainz.
    Matches scoring at least ``auto_apply_score`` (with a clear lead over the next candidate) are applied when
    ``auto_apply`` is on; the rest wait for review.

    The optional paid services AudD and ACRCloud (keys in ``services.service_keys``) receive a
    short audio clip, only when the free providers weren't conclusive, and at most ``paid_daily_limit`` requests a
    day in all. With ``microphone`` on, listeners can identify music playing nearby through one of them."""

    enabled: bool = True
    auto_queue: bool = True
    acoustid: bool = True
    audd: bool = True
    acrcloud: bool = True
    paid_daily_limit: int = Field(default=100, ge=0, le=100000)
    microphone: bool = True
    auto_apply: bool = True
    auto_apply_score: float = Field(default=0.9, ge=0.5, le=1.0)


class DuplicateSettings(_Group):
    """What to do with duplicates. Automatic actions only ever apply to tier 1 (identical file contents) and
    tier 2 (the same recording by fingerprint) with at least ``min_confidence``; everything else waits for review.
    Files are never deleted. With ``move_files``, an automatic merge moves the other copies out of writable libraries
    into ``backup_folder`` (empty: the ``duplicates`` folder in the quarantine folder), a folder no library or inbox
    folder scans, where they can be restored; ``quarantine`` is ``keep_best`` with ``move_files``. A merge on the
    duplicates page asks each time (``move_files`` is its default)."""

    action: Literal["ask", "keep_both", "keep_best", "keep_original", "keep_smallest", "prefer_lossless",
                    "quarantine", "ignore"] = "ask"  # fmt: skip
    min_confidence: float = Field(default=0.97, ge=0.9, le=1.0)
    show_related: bool = True
    move_files: bool = False
    backup_folder: str | None = Field(default=None, max_length=1000)

    @field_validator("backup_folder")
    @classmethod
    def _folder(cls, value: str | None) -> str | None:
        from pathlib import Path

        value = (value or "").strip()
        if not value:
            return None
        if "\x00" in value or not (value.startswith("/") or Path(value).is_absolute()):
            raise ValueError(
                "Use an absolute path, as Sonara sees it (in Docker, a path inside the container)."
            )
        return value


class VersionSettings(_Group):
    """Alternative versions and recording relationships (covers, nightcore, remixes, live…).

    Version types written in titles, source titles and tags count as confirmed from ``type_auto_confirm``.
    Relationships between recordings need evidence beyond a shared title (the same performer, the original
    artist named, a MusicBrainz work, a tempo- and pitch-consistent speed change, a fingerprint match); they're
    applied from ``auto_confirm`` and wait for review from ``review_floor``. Titles shared by more than
    ``max_title_group`` recordings ("Intro") never link automatically. MusicBrainz relationships are used when
    MusicBrainz enrichment is on and ``use_musicbrainz`` is set. Text alone (titles, names, tags) never confirms a
    link (Phase 33). With ``tempo_detection``, each detection pass compares up to ``audio_matches_per_run`` pairs of
    recordings by sound after undoing a measured speed or pitch change (FFmpeg; 0 turns that off)."""

    enabled: bool = True
    use_musicbrainz: bool = True
    tempo_detection: bool = True
    type_auto_confirm: float = Field(default=0.8, ge=0.5, le=1.0)
    auto_confirm: float = Field(default=0.9, ge=0.6, le=1.0)
    review_floor: float = Field(default=0.5, ge=0.3, le=0.9)
    max_title_group: int = Field(default=30, ge=5, le=500)
    audio_matches_per_run: int = Field(default=40, ge=0, le=1000)  # Phase 33

    @model_validator(mode="after")
    def _order(self) -> VersionSettings:
        if self.review_floor >= self.auto_confirm:
            raise ValueError("review_floor must be below auto_confirm")
        return self


class DiscoverySettings(_Group):
    """External discovery: music from enabled providers that isn't in the library yet. Suggestions are refreshed
    every ``refresh_hours`` for people who listened recently (and on request). ``hidden_gem_fans`` is the fan count
    under which an artist counts as a hidden gem; ``new_release_days`` how recent a release must be. With
    ``originals_enabled``, missing originals of alternative versions are searched (``originals_per_run`` at a time,
    the ones searched longest ago first). ``auto_acquire_quota_gb`` caps the storage that automatic acquisitions
    (rules and automatic originals) may use in the library; 0 turns automatic acquisition off.

    Phase 33: ``default_original_mode`` and ``default_original_overrides`` apply to people who never chose their
    own; automatic actions on originals and other versions need at least ``min_confidence_floor`` (people may ask
    for more, not less); ``max_auto_per_day`` / ``max_auto_per_week`` cap each person's automatic acquisitions of
    originals and other versions (their own limits can't exceed them)."""

    enabled: bool = True
    refresh_hours: int = Field(default=24, ge=1, le=24 * 14)
    hidden_gem_fans: int = Field(default=50_000, ge=0, le=10_000_000)
    new_release_days: int = Field(default=30, ge=1, le=365)
    originals_enabled: bool = True
    originals_per_run: int = Field(default=100, ge=1, le=1000)
    auto_acquire_quota_gb: int = Field(default=25, ge=0, le=100_000)  # Phase 27
    default_original_mode: Literal["disabled", "suggest", "ask", "wishlist", "auto"] = "suggest"
    default_original_overrides: dict[str, Literal["disabled", "suggest", "ask", "wishlist", "auto"]] = Field(
        default_factory=dict
    )
    min_confidence_floor: float = Field(default=0.7, ge=0.5, le=1.0)
    max_auto_per_day: int = Field(default=10, ge=0, le=200)
    max_auto_per_week: int = Field(default=40, ge=0, le=1000)

    @field_validator("default_original_overrides")
    @classmethod
    def _override_keys(cls, value: dict[str, str]) -> dict[str, str]:
        if len(value) > 40 or any(not re.fullmatch(r"[a-z0-9_]{1,32}", k) for k in value):
            raise ValueError("version type slugs (letters, digits and _), at most 40")
        return value


class CompilationSettings(_Group):
    """The compilation importer: long recordings (album compilations, DJ mixes, concerts, CUE files) turned into
    tracks. With ``enabled`` off, new imports, processing and turning parts into files are refused (existing
    imports stay readable). ``default_mode`` is what the importer suggests (``virtual`` keeps one file and needs no
    FFmpeg; ``split`` makes files). Silence detection uses ``silence_noise_db`` and ``silence_min_ms``; segments
    shorter than ``min_segment_s`` are not made (and transition detection expects songs at least that long)."""

    enabled: bool = True
    default_mode: Literal["virtual", "split"] = "virtual"
    min_segment_s: int = Field(default=10, ge=1, le=600)
    silence_noise_db: float = Field(default=-40.0, ge=-90.0, le=-10.0)
    silence_min_ms: int = Field(default=1500, ge=200, le=30_000)


class VideoSettings(_Group):
    """Music videos. YouTube, Vimeo and Dailymotion videos play in their embedded players; local and uploaded files
    stream from Sonara (converted with FFmpeg when browsers can't play them, optionally on a hardware encoder), with
    captions from sidecar files, embedded subtitles or uploads. Audio never depends on videos."""

    enabled: bool = True
    auto_match: bool = False  # search YouTube for official videos of tracks as they are added
    allow_uploads: bool = True
    max_upload_mb: int = Field(default=2048, ge=10, le=51200)
    quota_gb: int = Field(default=50, ge=1, le=100000)
    transcode: bool = True
    # H.264 encoder for conversions: software, or hardware (NVIDIA NVENC, Intel Quick Sync, VA-API, Apple
    # VideoToolbox). The device must be passed to the container; failures fall back to software.
    hardware_acceleration: Literal["none", "nvenc", "qsv", "vaapi", "videotoolbox"] = "none"


class InboxRule(BaseModel):
    """Send matching files to another library. Rules are tried by ``priority`` (lowest first)."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=60)
    priority: int = Field(default=100, ge=0, le=1000)
    field: Literal["codec", "lossless", "genre", "language", "album_type", "artist", "album_artist",
                   "compilation", "soundtrack", "version_type"]  # fmt: skip
    operator: Literal["equals", "contains", "in"] = "equals"
    value: str = Field(min_length=1, max_length=200)
    root_id: str = Field(min_length=36, max_length=36)


class InboxTemplates(BaseModel):
    """Folder templates; the first that applies wins (unidentified, soundtrack, various artists, compilation,
    multi-disc, single, album), then ``default``. Empty templates fall through to the next. Music videos always
    use ``music_video``, inside the music videos folder."""

    model_config = ConfigDict(extra="forbid")

    default: str = "{album_artist}/{album}/{disc_track} - {title}"
    single: str | None = None
    album: str | None = None
    compilation: str | None = "Compilations/{album}/{disc_track} - {artist} - {title}"
    various_artists: str | None = None
    soundtrack: str | None = None
    multi_disc: str | None = None
    unidentified: str | None = "Unidentified/{title}"
    music_video: str = "{artist}/{title}"

    @field_validator("default", "music_video")
    @classmethod
    def _default(cls, value: str) -> str:
        return validate_template(value)

    @field_validator(
        "single", "album", "compilation", "various_artists", "soundtrack", "multi_disc", "unidentified"
    )
    @classmethod
    def _templates(cls, value: str | None) -> str | None:
        if value is None or not value.strip():
            return None
        return validate_template(value)


class InboxSettings(_Group):
    """The Sonara Inbox: music dropped into the inbox folder is identified, organized and imported.

    Off by default. Files are processed once they are complete: unchanged for ``stable_seconds`` (the whole
    folder), or when the folder contains ``marker_name``. ``operation`` copies, moves (copy-and-verify across
    filesystems; the original is removed only after the copy is verified), hard-links or reflinks into the
    destination library. Files that can't be classified safely go to the quarantine folder for review.

    ``enabled``, ``mode``, ``operation`` and ``default_root_id`` are the main inbox's (``SONARA_INBOX_DIR``); each
    extra watched folder has its own. ``continuous`` watches for filesystem events (``watch_method: "auto"``) with
    a check every minute as a safety net, or only checks every minute (``"polling"``, also used automatically on
    network filesystems). ``unsupported`` decides about files Sonara can't catalog (left alone, or quarantined).
    ``lookup_metadata`` asks MusicBrainz (when enrichment uses it) for the album details before routing."""

    enabled: bool = False
    mode: Literal["continuous", "every_5_minutes", "hourly", "daily", "manual"] = "every_5_minutes"
    watch_method: Literal["auto", "polling"] = "auto"
    readiness: Literal["stable", "marker"] = "stable"
    stable_seconds: int = Field(default=120, ge=10, le=86400)
    marker_name: str = Field(default=".sonara-ready", min_length=1, max_length=100)
    operation: Literal["move", "copy", "hardlink", "reflink"] = "move"
    default_root_id: str | None = Field(default=None, max_length=36)
    rules: list[InboxRule] = Field(default_factory=list, max_length=50)
    templates: InboxTemplates = Field(default_factory=InboxTemplates)
    identify: bool = True
    unidentified: Literal["quarantine", "import"] = "quarantine"
    duplicates: Literal["quarantine", "skip", "import"] = "quarantine"
    unsupported: Literal["leave", "quarantine"] = "leave"
    lookup_metadata: bool = True
    quarantine_operation: Literal["move", "copy"] = "move"
    remove_empty_folders: bool = True

    @field_validator("marker_name")
    @classmethod
    def _marker(cls, value: str) -> str:
        value = value.strip()
        if not value or "/" in value or "\\" in value or value in (".", "..") or "\x00" in value:
            raise ValueError("enter a file name without folders")
        return value


class FlowSettings(_Group):
    """Sonara Flow (Phase 29): server-wide switches and the limits every workflow runs within.

    ``enabled`` off: no trigger fires and no run starts; waiting runs stay waiting. ``suspended`` is the emergency
    stop: like off, shown as an alert, and running executions stop as ``cancelled`` (reason ``suspended``) after
    the node they're on. Per-workflow ``options`` may lower or raise the per-workflow values within these limits.
    """

    enabled: bool = True
    suspended: bool = False
    max_concurrent: int = Field(default=4, ge=1, le=64)
    max_depth: int = Field(default=3, ge=0, le=10)
    max_actions: int = Field(default=200, ge=1, le=10000)
    max_minutes: int = Field(default=60, ge=1, le=1440)
    max_runs_per_hour: int = Field(default=60, ge=1, le=10000)
    chain_events: bool = False
    max_loop_items: int = Field(default=500, ge=1, le=10000)
    daily_acquisitions: int = Field(default=25, ge=0, le=1000)
    # reports, files, playlists and cards from Insights (Phase 43)
    daily_insights: int = Field(default=25, ge=0, le=1000)
    history_days: int = Field(default=30, ge=1, le=365)


class CollectionPriorityWeights(BaseModel):
    """Points added to (or taken from) a missing recording's acquisition priority (§51.19). ``age_per_day`` is added
    for every day a recording has waited, so lower-priority recordings are never starved."""

    model_config = ConfigDict(extra="forbid")

    explicit_request: int = Field(default=50, ge=-100, le=100)
    favorite_artist: int = Field(default=30, ge=-100, le=100)
    almost_complete: int = Field(default=25, ge=-100, le=100)  # the release is at least 90 % complete
    wishlist: int = Field(default=20, ge=-100, le=100)
    missing_original: int = Field(default=15, ge=-100, le=100)
    frequently_played_artist: int = Field(default=15, ge=-100, le=100)
    frequently_played_release: int = Field(default=10, ge=-100, le=100)
    recent_release: int = Field(default=10, ge=-100, le=100)
    collection_importance: int = Field(default=10, ge=-100, le=100)
    high_confidence: int = Field(default=10, ge=-100, le=100)
    source_available: int = Field(default=5, ge=-100, le=100)
    large_file: int = Field(default=-10, ge=-100, le=100)  # music videos and other large downloads
    low_storage: int = Field(default=-15, ge=-100, le=100)
    low_bandwidth: int = Field(default=-10, ge=-100, le=100)
    age_per_day: int = Field(default=1, ge=0, le=20)


# Phase 35 (B2): the server's monitoring defaults.
class CollectionMonitoringDefaults(BaseModel):
    """The last level of monitoring inheritance (an artist or release → its profile → a person's library defaults →
    these). ``existing``, ``future``, ``alternatives`` and ``videos`` apply when ``mode`` is ``custom``; the other
    modes preset them (and ``studio`` presets ``release_types``)."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["manual", "selected", "studio", "existing", "future", "full", "completionist", "custom"] = (
        "full"
    )
    release_types: list[
        Literal["album", "single", "ep", "broadcast", "other", "live", "compilation", "soundtrack", "remix", "dj_mix",
                "mixtape", "demo", "spokenword", "interview", "audiobook", "audio_drama", "field_recording"]
    ] = Field(default_factory=lambda: ["album", "ep"], min_length=1, max_length=17)  # type: ignore[arg-type]  # fmt: skip
    existing: bool = True
    future: bool = True
    alternatives: bool = False
    videos: bool = False
    acquisition_mode: Literal["disabled", "suggest", "ask", "wishlist", "auto"] = "disabled"
    notify: bool = True


class CollectionSettings(_Group):
    """Sonara Collections (Phase 35). Everything that acts on its own is off by default: monitoring (catalog refreshes
    of monitored artists and releases), automatic acquisition and automatic enrollment. With ``enabled`` off nobody
    can create collections and no Collections background work runs (existing collections stay readable).

    Catalog requests (MusicBrainz allows one per second for the whole server) are capped per run and per day;
    ``refresh_interval_hours`` is how long a monitored artist's or release's catalog stays fresh. Limits apply on
    top of the acquisition engine's and Sonara Storage's own (they never replace them): per server and per person
    for automatic acquisitions, per person for monitored artists and releases, per collection for requirements.
    0 means "no extra limit" only where noted. ``confirm_over_requirements`` / ``confirm_over_gb``: completion
    previews above these need explicit confirmation. ``digest_frequency`` is the default for people who didn't
    choose. History is kept ``history_days``."""

    enabled: bool = True
    monitoring_enabled: bool = False
    auto_acquire_enabled: bool = False
    enrollment_enabled: bool = False
    refresh_interval_hours: int = Field(default=168, ge=6, le=24 * 90)
    catalog_requests_per_run: int = Field(default=60, ge=1, le=3600)
    catalog_requests_per_day: int = Field(default=2000, ge=0, le=86_400)
    max_collections_per_user: int = Field(default=200, ge=1, le=10_000)
    max_monitored_artists_per_user: int = Field(default=50, ge=0, le=10_000)
    max_monitored_releases_per_user: int = Field(default=200, ge=0, le=100_000)
    max_requirements_per_collection: int = Field(default=5000, ge=10, le=100_000)
    max_auto_acquisitions_per_day: int = Field(default=25, ge=0, le=10_000)  # server-wide
    max_auto_acquisitions_per_week: int = Field(default=100, ge=0, le=50_000)
    max_auto_acquisitions_per_user_day: int = Field(default=10, ge=0, le=10_000)
    max_auto_acquisitions_per_user_week: int = Field(default=40, ge=0, le=50_000)
    max_concurrent_acquisitions: int = Field(default=2, ge=1, le=32)
    max_storage_gb: int = Field(default=25, ge=0, le=1_000_000)  # 0: no extra limit
    max_video_storage_gb: int = Field(default=10, ge=0, le=1_000_000)  # 0: no extra limit
    max_download_mbps: int = Field(default=0, ge=0, le=10_000)  # 0: no limit
    max_versions_per_composition: int = Field(default=3, ge=1, le=50)
    min_free_space_gb: int = Field(default=20, ge=0, le=100_000)
    min_cloud_free_gb: int = Field(default=0, ge=0, le=1_000_000)
    min_match_confidence: float = Field(default=0.9, ge=0.5, le=1.0)
    priority_weights: CollectionPriorityWeights = Field(default_factory=CollectionPriorityWeights)
    confirm_over_requirements: int = Field(default=50, ge=1, le=100_000)
    confirm_over_gb: int = Field(default=5, ge=0, le=100_000)
    digest_frequency: Literal["off", "daily", "weekly"] = "daily"
    # Phase 37: 400 days, so Rewind in January still reads the whole previous year (WX25)
    history_days: int = Field(default=400, ge=30, le=3650)
    # Phase 35 (B2): monitoring defaults for people who didn't choose (their library defaults and profiles win).
    monitoring_defaults: CollectionMonitoringDefaults = Field(default_factory=CollectionMonitoringDefaults)

    @model_validator(mode="after")
    def _person_within_server(self) -> CollectionSettings:
        if self.max_auto_acquisitions_per_user_day > self.max_auto_acquisitions_per_day:
            raise ValueError("max_auto_acquisitions_per_user_day can't exceed max_auto_acquisitions_per_day")
        if self.max_auto_acquisitions_per_user_week > self.max_auto_acquisitions_per_week:
            raise ValueError(
                "max_auto_acquisitions_per_user_week can't exceed max_auto_acquisitions_per_week"
            )
        if self.max_auto_acquisitions_per_day > self.max_auto_acquisitions_per_week:
            raise ValueError("max_auto_acquisitions_per_day can't exceed max_auto_acquisitions_per_week")
        return self


# Provider ids in Watch's per-provider maps: catalog providers and modules' (mod_<hash>)
WATCH_PROVIDER_KEY = re.compile(r"^[a-z][a-z0-9_]{1,23}$")


class WatchSettings(_Group):
    """Sonara Watch (Phase 37): the new monitoring knobs. Existing monitoring caps and switches stay in
    ``collections`` (``monitoring_enabled``, ``catalog_requests_per_day`` — the total every provider's requests count
    against —, ``max_monitored_artists_per_user`` …); the Watch settings page edits both groups.

    * Batched detection (``batch_detection``): ListenBrainz's fresh releases once a day, only while an automatic
      monitor with a MusicBrainz artist exists (a server that never monitors makes no requests), looking
      ``batch_detection_days`` back and ahead.
    * ``provider_requests_per_day``: per-provider daily caps under the total (a provider missing from the map has
      only the total; 0 keeps Watch from asking that provider).
    * Adaptive refresh intervals (hours): ``interval_due_hours`` around a release date (within
      ``due_window_days``), ``interval_near_hours`` while something is announced within ``near_days``,
      ``interval_far_hours`` otherwise for active artists (a release within ``active_days``),
      ``interval_inactive_hours`` for the rest; ``jitter_pct`` spreads them; failures back off from
      ``backoff_min_minutes`` to ``backoff_max_hours`` keeping the last verified state.
    * ``release_retry_hours``: the release-week retry curve for freshly released requirements (then the normal
      weekly retry), within Collections' searches per run.
    * Per-person caps (``max_*_per_user``; ``max_targets_per_user`` counts every monitoring target;
      ``max_monitored_playlists_per_user`` the external playlists Watch acts on), discoveries per
      refresh, discovery search results per run and their minimum interval, feed and channel check intervals.
    * Enrollment: above ``enrollment_confirm_over`` candidates, automatic enrollment proposes (Discovery Inbox)
      instead of enrolling.
    * Calendar feeds (``calendar_feeds_enabled``, per-person cap), reminder offsets in days, Release Radar and
      snapshot defaults, the Watch digest's default frequency, and retention (days) of change events, the notification
      ledger, Discovery Inbox decisions and provider usage."""

    batch_detection: bool = True
    batch_detection_days: int = Field(default=30, ge=1, le=90)
    provider_requests_per_day: dict[str, int] = Field(
        default_factory=lambda: {"musicbrainz": 2000, "deezer": 2000, "listenbrainz": 24}
    )
    interval_due_hours: int = Field(default=4, ge=1, le=48)
    due_window_days: int = Field(default=3, ge=0, le=14)
    interval_near_hours: int = Field(default=24, ge=2, le=24 * 7)
    near_days: int = Field(default=30, ge=1, le=365)
    interval_far_hours: int = Field(default=24 * 7, ge=6, le=24 * 30)
    active_days: int = Field(default=180, ge=7, le=3650)
    interval_inactive_hours: int = Field(default=24 * 14, ge=24, le=24 * 90)
    jitter_pct: int = Field(default=15, ge=0, le=50)
    backoff_min_minutes: int = Field(default=60, ge=5, le=24 * 60)
    backoff_max_hours: int = Field(default=24 * 7, ge=1, le=24 * 30)
    release_retry_hours: list[int] = Field(default_factory=lambda: [1, 6, 24, 72], min_length=1, max_length=6)
    max_followed_artists_per_user: int = Field(default=500, ge=0, le=100_000)
    max_targets_per_user: int = Field(default=100, ge=0, le=10_000)
    max_compositions_per_user: int = Field(default=50, ge=0, le=10_000)
    max_labels_per_user: int = Field(default=25, ge=0, le=10_000)
    max_credit_targets_per_user: int = Field(default=10, ge=0, le=1000)
    max_searches_per_user: int = Field(default=10, ge=0, le=1000)
    max_feeds_per_user: int = Field(default=25, ge=0, le=1000)
    max_channels_per_user: int = Field(default=25, ge=0, le=1000)
    # external playlists with Watch behaviour on (notifications, a discovery playlist, Watch-chosen acquisition)
    max_monitored_playlists_per_user: int = Field(default=25, ge=0, le=1000)
    max_module_targets_per_user: int = Field(default=25, ge=0, le=1000)
    max_discoveries_per_refresh: int = Field(default=50, ge=1, le=1000)
    search_results_per_run: int = Field(default=25, ge=1, le=100)
    search_min_interval_hours: int = Field(default=24, ge=24, le=24 * 30)
    feed_interval_minutes: int = Field(default=360, ge=60, le=24 * 60 * 7)
    channel_feeds_enabled: bool = True
    enrollment_confirm_over: int = Field(default=10, ge=0, le=1000)  # 0: always propose
    calendar_feeds_enabled: bool = True
    max_calendar_feeds_per_user: int = Field(default=5, ge=0, le=100)
    reminder_offsets_days: list[int] = Field(default_factory=lambda: [7, 1, 0], max_length=5)
    radar_refresh_hours: int = Field(default=24, ge=1, le=24 * 7)
    radar_size: int = Field(default=50, ge=10, le=500)
    radar_age_days: int = Field(default=14, ge=1, le=90)
    snapshot_keep_weeks: int = Field(default=8, ge=1, le=104)
    digest_frequency: Literal["off", "daily", "weekly"] = "daily"
    change_events_days: int = Field(default=400, ge=30, le=3650)
    ledger_days: int = Field(default=400, ge=30, le=3650)
    inbox_state_days: int = Field(default=365, ge=30, le=3650)
    usage_days: int = Field(default=90, ge=7, le=3650)

    @field_validator("provider_requests_per_day")
    @classmethod
    def _providers(cls, value: dict[str, int]) -> dict[str, int]:
        if len(value) > 50:
            raise ValueError("at most 50 providers")
        for key, cap in value.items():
            if not WATCH_PROVIDER_KEY.fullmatch(key):
                raise ValueError(f"{key!r}: a provider id (lower case letters, digits and _)")
            if not 0 <= cap <= 86_400:
                raise ValueError(f"{key}: between 0 and 86400 requests a day")
        return dict(sorted(value.items()))

    @field_validator("release_retry_hours")
    @classmethod
    def _retry_curve(cls, value: list[int]) -> list[int]:
        if any(not 1 <= h <= 24 * 14 for h in value):
            raise ValueError("each retry between 1 and 336 hours after release")
        if value != sorted(set(value)):
            raise ValueError("retries in increasing order, each once")
        return value

    @field_validator("reminder_offsets_days")
    @classmethod
    def _offsets(cls, value: list[int]) -> list[int]:
        if any(not 0 <= d <= 365 for d in value):
            raise ValueError("each reminder between 0 and 365 days before")
        return sorted(set(value), reverse=True)

    @model_validator(mode="after")
    def _intervals(self) -> WatchSettings:
        if not self.interval_due_hours <= self.interval_near_hours <= self.interval_far_hours:
            raise ValueError("interval_due_hours ≤ interval_near_hours ≤ interval_far_hours")
        if self.interval_far_hours > self.interval_inactive_hours:
            raise ValueError("interval_far_hours can't exceed interval_inactive_hours")
        if self.backoff_min_minutes > self.backoff_max_hours * 60:
            raise ValueError("backoff_min_minutes can't exceed backoff_max_hours")
        return self


QualityIntegrityLevel = Literal[
    "metadata", "container", "partial_decode", "full_decode", "checksum", "comprehensive"
]
QualityReplacement = Literal["keep_both", "replace_with_backup", "replace_after_retention", "manual_cleanup",
                             "never_replace", "replace_without_backup"]  # fmt: skip
QualityRetention = Literal["7d", "30d", "90d", "1y", "indefinite", "keep_latest", "keep_versions",
                           "preserve_originals", "custom"]  # fmt: skip


class QualityVerificationDepth(BaseModel):
    """How deep Sonara Quality verifies audio integrity for each trigger (decisions 18): ``container`` for every
    acquisition (keeps imports fast), ``full_decode`` for an upgrade candidate before it may replace anything,
    ``partial_decode`` for scheduled library scans (which are opt-in), ``full_decode`` before a restored asset is used
    again. ``full_decode`` and ``comprehensive`` decode whole files: scheduled scans run them only inside the window."""

    model_config = ConfigDict(extra="forbid")

    acquisition: QualityIntegrityLevel = "container"
    upgrade_candidate: QualityIntegrityLevel = "full_decode"
    library_scan: QualityIntegrityLevel = "partial_decode"
    restore: QualityIntegrityLevel = "full_decode"


class QualitySettings(_Group):
    """Sonara Quality (Phase 36). Everything that acts on its own is off by default: analysis and verification scans
    of the library (``analysis_scan_enabled``, ``verification_scan_enabled``), upgrade monitoring
    (``monitoring_enabled``), automatic upgrades (``auto_upgrade_enabled``), backup verification and retention
    (``backup_maintenance_enabled``) and automatic cleanup of expired backups (``automatic_cleanup``). A server that
    never opens Quality does no extra work beyond a header probe of newly imported files (``probe_on_import``).

    The runner (schedule ``quality.run``) starts the scheduled library scans only inside ``window_start``-``window_end``
    (HH:MM in ``timezone``, an IANA zone; both or neither; the end may be after midnight; none: any time), and a
    scheduled scan stops at the window's end or after ``max_minutes_per_run`` minutes and takes at most
    ``max_files_per_run`` files. Upgrade searches don't use the window (their own limits follow). Every scan works on
    ``max_concurrency`` files at once with at most ``max_temp_gb`` of temporary space; ``low_priority`` runs the
    decoders of every analysis and verification at a low CPU priority. ``analyze_non_primary``: other present files of
    a track are analysed after the primaries.

    Upgrades: ``replacement_default`` is the strategy when a profile doesn't choose one; ``replace_without_backup`` is
    refused unless ``replace_without_backup_allowed``. Monitoring searches are capped per run and per day and back off
    from ``search_backoff_hours`` up to ``max_backoff_days`` after empty searches; a recording is searched at most
    ``max_search_attempts`` times unless its profile sets ``monitoring.max_attempts``. ``auto_upgrade_enabled`` applies
    only to recordings whose monitoring is ``auto``. ``inbox_candidates_to_review``: a file the Inbox quarantines as a
    quality variant of an owned recording is an upgrade candidate either way; on, the candidate waits in the review
    queue (never used automatically). The file stays quarantined either way.

    Backups of replaced assets go where Sonara Storage routes the ``audio_backups`` content type; without such a
    location "replace with backup" waits. ``backup_retention`` (``custom``: ``backup_retention_days``;
    ``keep_versions``: ``backup_keep_versions``), ``backup_protection`` and ``backup_quota_gb`` (0: no separate quota)
    are the defaults a profile may override (a protected backup within its retention is left alone by cleanups and by
    Storage, and only an administrator can delete it). Expiring backups are announced ``backup_expiring_notice_days``
    ahead; cleanup previews of more than ``cleanup_confirm_over`` backups need an administrator's explicit
    confirmation. ``automatic_cleanup`` works only with ``backup_maintenance_enabled``: each daily pass deletes up to
    ``cleanup_confirm_over`` expired backups and tells the managers about the rest.

    ``alternate_asset_fallback``: when every copy of a track's preferred asset is unreachable, another present asset
    may play (never in the "original only" mode). ``digest_frequency`` is the default of the ``quality`` notification
    category for people who didn't choose; ``notification_min_severity`` the default threshold. History is kept
    ``history_days`` (0: forever)."""

    probe_on_import: bool = True
    analysis_scan_enabled: bool = False
    verification_scan_enabled: bool = False
    analyze_non_primary: bool = True
    window_start: str | None = "01:00"
    window_end: str | None = "06:00"
    timezone: str = Field(default="UTC", max_length=64)
    max_concurrency: int = Field(default=1, ge=1, le=8)
    max_minutes_per_run: int = Field(default=60, ge=5, le=1440)
    max_files_per_run: int = Field(default=500, ge=1, le=100_000)
    max_temp_gb: int = Field(default=5, ge=1, le=1000)
    low_priority: bool = True
    verification: QualityVerificationDepth = Field(default_factory=QualityVerificationDepth)
    spectrogram_cache_mb: int = Field(default=512, ge=16, le=100_000)
    monitoring_enabled: bool = False
    searches_per_run: int = Field(default=20, ge=1, le=1000)
    searches_per_day: int = Field(default=200, ge=0, le=100_000)
    search_backoff_hours: int = Field(default=24, ge=1, le=24 * 30)
    max_backoff_days: int = Field(default=30, ge=1, le=365)
    max_search_attempts: int = Field(default=10, ge=1, le=1000)
    auto_upgrade_enabled: bool = False
    inbox_candidates_to_review: bool = False
    replacement_default: QualityReplacement = "replace_with_backup"
    replace_without_backup_allowed: bool = False
    backup_maintenance_enabled: bool = False
    backup_retention: QualityRetention = "90d"
    backup_retention_days: int = Field(default=90, ge=1, le=36_500)
    backup_keep_versions: int = Field(default=1, ge=1, le=100)
    backup_protection: Literal["protected", "standard"] = "protected"
    backup_quota_gb: int = Field(default=0, ge=0, le=1_000_000)
    backup_verify_interval_days: int = Field(default=30, ge=1, le=3650)
    backup_expiring_notice_days: int = Field(default=7, ge=0, le=365)
    automatic_cleanup: bool = False
    cleanup_confirm_over: int = Field(default=20, ge=1, le=100_000)
    alternate_asset_fallback: bool = True
    digest_frequency: Literal["off", "daily", "weekly"] = "off"
    notification_min_severity: Literal["info", "warning", "error"] = "info"
    history_days: int = Field(default=0, ge=0, le=36_500)

    @model_validator(mode="after")
    def _consistent(self) -> QualitySettings:
        for name in ("window_start", "window_end"):
            value = getattr(self, name)
            if value is not None and not _CLOCK.fullmatch(value):
                raise ValueError(f"{name} must be a time like 22:00")
        if (self.window_start is None) != (self.window_end is None):
            raise ValueError("set both window_start and window_end, or neither")
        if self.window_start is not None and self.window_start == self.window_end:
            raise ValueError("the window must not start and end at the same time")
        if self.replacement_default == "replace_without_backup" and not self.replace_without_backup_allowed:
            raise ValueError("replacing without a backup must be allowed (replace_without_backup_allowed) before it "
                             "can be the default")  # fmt: skip
        if self.history_days and self.history_days < 30:
            raise ValueError("history_days must be 0 (forever) or at least 30")
        return self

    @field_validator("timezone")
    @classmethod
    def _zone(cls, value: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            raise ValueError("unknown time zone") from None
        return value


class MigrationSettings(_Group):
    """Sonara Migration (Phase 38, spec §54). Network: server-scope sources (administrators only) may reach private
    networks when ``allow_private_networks`` (the common case is a Navidrome, Plex or Jellyfin on the LAN) and this
    machine only when ``allow_loopback``; personal sources only reach their fixed public endpoints. Uploads are capped
    at ``max_upload_mb`` (the gateway allows this route a larger body than the others) and deleted after
    ``upload_retention_hours`` unless a job in progress still uses them; temporary files go after
    ``temp_retention_hours``. At most ``max_concurrent_jobs`` migration jobs run at once (others wait for resources).
    ``default_automation_policy`` is what a new plan starts with (``suppress``: no automation reacts to imported data;
    ``defer``: Flow-bound events are kept for a follow-up preview). Imported listening events from different sources
    within ``history_dedupe_seconds`` of each other are probable duplicates (plans may override). Records are handled in
    batches of ``batch_size``, each its own transaction and checkpoint. ``keep_credentials_default`` decides for a
    credential whose keeping the person connecting left at "As this server does by default" (``remove_after``
    unset): off, a password is deleted when the source's next migration finishes, while API keys and tokens are kept
    until the source is disconnected; on, passwords are kept too. Bandwidth, transfer windows and budgets are Sonara
    Storage's settings."""

    allow_private_networks: bool = True
    allow_loopback: bool = False
    max_upload_mb: int = Field(default=2048, ge=1, le=65_536)
    upload_retention_hours: int = Field(default=72, ge=1, le=24 * 90)
    max_concurrent_jobs: int = Field(default=2, ge=1, le=16)
    default_automation_policy: Literal["suppress", "defer"] = "suppress"
    history_dedupe_seconds: int = Field(default=60, ge=0, le=3600)
    batch_size: int = Field(default=1000, ge=50, le=1000)
    keep_credentials_default: bool = False
    temp_retention_hours: int = Field(default=24, ge=1, le=24 * 30)


# Sonara Vault (Phase 40): the default protection requirement of each protected operation kind (§55.20, decisions
# §10). Frozen here so the settings model validates without importing the Vault services.
VAULT_PROTECTION_DEFAULTS: dict[str, str] = {
    "library_root.remove": "required",
    "tracks.purge": "required",
    "audio_file.purge": "required",
    "duplicates.merge": "best_effort",
    "inbox.rollback": "required",
    "inbox.delete_file": "required",
    "compilations.remove_original": "required",
    "quality.replace": "required",
    "storage.delete_source": "required",
    "library.rewrite_tags": "best_effort",
    "library.organize": "off",
    "metadata.merge": "best_effort",
    "metadata.bulk_edit": "off",
    "playlist.replace": "best_effort",
    "migration.import": "best_effort",
    "user.delete": "required",
    "flow.replace": "off",
    "settings.change": "off",
    "db.upgrade": "required",
    "collections.cleanup": "best_effort",
    "privacy.delete": "off",
    "flow.checkpoint": "off",  # a workflow's "create operation recovery point" step: recorded, never guarded
}
ProtectionRequirement = Literal["required", "best_effort", "off"]


class TimeMachineSettings(_Group):
    """Sonara Time Machine (Phase 41, spec §56). ``enabled`` false makes every Time Machine route except a person's
    preferences, deleting their Time Machine data and their own shares answer 409 ``timemachine_disabled``, hides the center and its sidebar destination and stops its
    background jobs (data is kept). At most ``max_concurrent_jobs`` Time Machine jobs run at once (rollup rebuilds,
    analyses, large soundtracks). ``allow_sharing``: people may share Time Machine snapshots with other people or roles
    of this server (no public links)."""

    enabled: bool = True
    max_concurrent_jobs: int = Field(default=1, ge=1, le=4)
    allow_sharing: bool = True


class BlendSettings(_Group):
    """Sonara Blend (Phase 42, spec §57). ``enabled`` false makes every ``/blends`` route answer 409
    ``blends_disabled``, hides the center, its sidebar items and stops its background jobs; nothing is deleted.
    Limits: ``max_participants`` per Blend (guests included), ``max_tracks`` per playlist, ``max_blends_per_person`` a
    person may own, ``min_interval_hours`` between automatic refreshes of one Blend, ``manual_cooldown_minutes`` between
    refreshes people or workflows ask for, ``max_concurrent_jobs``, ``refreshes_per_tick`` (due refreshes started every
    15 minutes) and ``snapshots_kept`` past playlists per Blend (those marked to keep don't count). ``allow_links``:
    invitation links for people with an account, valid at most ``invitation_max_days``. ``guests_enabled`` (off): links
    for people without an account, at most ``guests_per_blend`` guests for at most ``guest_max_days``.
    ``external_discovery``: Blends may look for new music at the configured discovery providers.
    ``advanced_analysis`` off compares genres and artists only, without loading the whole library's sound index (for small
    machines). ``digest_frequency`` "daily" or "weekly": people get the routine Blend notifications as one per Blend and
    period unless they choose otherwise ("off": at once, for everyone)."""

    enabled: bool = True
    max_participants: int = Field(default=10, ge=2, le=50)
    max_tracks: int = Field(default=200, ge=10, le=500)
    max_blends_per_person: int = Field(default=20, ge=1, le=200)
    min_interval_hours: int = Field(default=1, ge=1, le=168)
    manual_cooldown_minutes: int = Field(default=5, ge=0, le=1440)
    max_concurrent_jobs: int = Field(default=1, ge=1, le=4)
    refreshes_per_tick: int = Field(default=5, ge=1, le=100)
    snapshots_kept: int = Field(default=30, ge=5, le=365)
    allow_links: bool = True
    invitation_max_days: int = Field(default=30, ge=1, le=365)
    guests_enabled: bool = False
    guests_per_blend: int = Field(default=10, ge=1, le=50)
    guest_max_days: int = Field(default=30, ge=1, le=365)
    external_discovery: bool = True
    advanced_analysis: bool = True
    digest_frequency: Literal["off", "daily", "weekly"] = "off"


class InsightsRetention(_Group):
    """How long detailed data is kept, in days (``None``: for good). ``play_details``: pauses, seeks, clock corrections
    and device names of plays; ``raw_plays``: single plays, whose months are summarized for good first; ``report_runs``,
    ``exports``, ``offers`` (recommendations shown), ``sessions`` (the sessions of summarized plays; those of single plays
    are worked out from them), ``transfers`` (whose traffic it was and on which device; the server's totals per day
    stay), ``metrics`` (the server's own measurements), ``acquisition`` (the steps of downloads)."""

    play_details: int | None = Field(default=None, ge=30, le=36500)
    raw_plays: int | None = Field(default=None, ge=400, le=36500)
    report_runs: int | None = Field(default=None, ge=7, le=36500)
    sessions: int | None = Field(default=None, ge=90, le=36500)
    offers: int = Field(default=180, ge=30, le=3650)
    exports: int = Field(default=7, ge=1, le=90)
    metrics: int = Field(default=730, ge=30, le=36500)
    acquisition: int = Field(default=730, ge=30, le=36500)
    transfers: int | None = Field(default=None, ge=30, le=36500)


class InsightsSettings(_Group):
    """Sonara Insights (Phase 43, spec §58). ``enabled`` false makes every ``/insights`` route answer 409
    ``insights_disabled`` and hides the pages; plays are still recorded and Statistics, Rewind, Time Machine and Blend
    keep working. A play counts once ``play_min_seconds`` or ``play_min_percent`` of the track (whichever is less) was
    heard and is complete from ``complete_percent`` on; a change applies to new plays only. Queries may take
    ``query_timeout_s``, each person may ask ``query_rate_per_minute``. ``public_sharing`` (off): people may make links
    and a public page of chosen statistics, links valid at most ``link_max_days``. ``meter_local_streams``: count the
    bytes of every stream, also on servers without remote storage. ``diagnostics``: players report start-up time,
    stalls and errors, stored per day without the person or the track. ``record_offers``: remember which recommendations
    were offered, shown and chosen. Rollups follow new plays every ``aggregation_interval_min``. ``digest_frequency``:
    people who turned on notifications about achievements get them as one daily or weekly summary by default ("off": at
    once). When the library's completeness score falls by ``completeness_drop_points`` from one day to the next, the event
    ``insights.completeness_dropped`` is sent (0: never)."""

    enabled: bool = True
    play_min_seconds: int = Field(default=30, ge=1, le=600)
    play_min_percent: int = Field(default=50, ge=1, le=100)
    complete_percent: int = Field(default=90, ge=50, le=100)
    query_timeout_s: int = Field(default=10, ge=1, le=120)
    query_rate_per_minute: int = Field(default=60, ge=5, le=600)
    max_dashboards: int = Field(default=12, ge=1, le=100)
    max_reports: int = Field(default=50, ge=1, le=500)
    max_exports: int = Field(default=3, ge=1, le=20)
    max_concurrent_jobs: int = Field(default=1, ge=1, le=4)
    public_sharing: bool = False
    link_max_days: int = Field(default=365, ge=1, le=3650)
    meter_local_streams: bool = True
    diagnostics: bool = True
    record_offers: bool = True
    aggregation_interval_min: int = Field(default=60, ge=15, le=1440)
    digest_frequency: Literal["off", "daily", "weekly"] = "off"
    completeness_drop_points: int = Field(default=5, ge=0, le=100)
    retention: InsightsRetention = Field(default_factory=InsightsRetention)


class VisualizerSettings(_Group):
    """Sonara Visualizer (Phase 44, spec §59). ``enabled`` false makes every ``/visualizer`` route answer 409
    ``visualizer_disabled`` and hides the pages; visualizers of modules and music go on. ``stored_analysis``: the
    server may prepare the sound of a song for the picture (bands, beats, sections) when somebody asks for it, kept in a
    cache of at most ``stored_analysis_cache_mb``. ``displays``: another screen can show what plays here. ``overlays``:
    people can make a page for streaming software. ``external_streams``: programs and modules with the scope
    ``visualizer:read`` can follow their own person's analysis, at most ``max_hz`` times a second (also the limit for
    displays). ``lights_enabled`` (off): the lights an administrator entered may be used. ``usage_statistics``: people may
    switch on counting which presets they use, for themselves. A person keeps at most ``max_presets`` presets and
    ``max_images`` pictures in them."""

    enabled: bool = True
    stored_analysis: bool = True
    stored_analysis_cache_mb: int = Field(default=256, ge=16, le=10240)
    displays: bool = True
    overlays: bool = True
    external_streams: bool = True
    max_hz: int = Field(default=30, ge=1, le=30)
    lights_enabled: bool = False
    usage_statistics: bool = True
    max_presets: int = Field(default=500, ge=1, le=10000)
    max_images: int = Field(default=200, ge=0, le=5000)


class ScrobblingSettings(_Group):
    """Scrobbling (Phase 43, spec §58.44): people may connect their own accounts at listening services, which then get
    their plays. Nothing leaves the server until a person connects one. ``enabled`` false stops all of it; ``lastfm``
    and ``listenbrainz`` stop one service (Last.fm also needs the API key and shared secret in Settings > Integrations >
    API keys); turning one off drops what was waiting for it. ``custom_servers``: people may enter the address of their
    own server that speaks ListenBrainz's protocol (Maloja, a self-hosted ListenBrainz…), on the internet over https;
    ``allow_private_networks`` (off) also lets such an address be on a private network, plain http included. This
    machine itself is never reached. Independent of the ``insights`` group."""

    enabled: bool = True
    lastfm: bool = True
    listenbrainz: bool = True
    custom_servers: bool = True
    allow_private_networks: bool = False


class InsightsThresholds(_Group):
    """What a play had to be before the thresholds were changed (internal; ``services/insights/methodology.py``):
    ``{"until": day, "play_min_seconds", "play_min_percent", "complete_percent"}``, the latest last."""

    before: list[dict[str, Any]] = Field(default_factory=list)


class VaultSettings(_Group):
    """Sonara Vault (Phase 40, spec §55). ``timezone``: the zone schedules, retention buckets and reports use when a
    policy doesn't name its own. At most ``max_concurrent_jobs`` Vault jobs run at once. Protected operations store
    their media on ``operation_destination_id`` (None: the built-in local destination) and reuse a database point no
    older than ``operation_point_max_age_min``; operation and upgrade points are kept ``operation_points_days``.
    ``protection`` overrides the requirement of an operation kind (``required`` blocks the operation when protection
    fails, ``best_effort`` records the failure and continues, ``off`` protects nothing); kinds left out use
    ``VAULT_PROTECTION_DEFAULTS``. The recycle bin keeps entries ``recycle_bin_days`` and deletes held files on expiry
    only when ``recycle_bin_purge_files`` (off: Sonara never deletes audio by default). Revisions are kept
    ``revision_days``, at most ``revision_max_per_entity`` per entity, one per ``revision_window_min`` unless a change
    is significant; metadata history is trimmed after ``metadata_history_days`` (0: kept). Vault notifications below
    ``notification_min_severity`` aren't sent unless a person chose otherwise (critical ones always are); with
    ``digest_frequency`` "daily" or "weekly" people get the routine ones as a digest by default ("off": at once); a
    backup summary report is made every week unless ``weekly_report`` is off."""

    timezone: str = Field(default="UTC", max_length=64)
    max_concurrent_jobs: int = Field(default=1, ge=1, le=4)
    operation_destination_id: str | None = Field(default=None, max_length=36)
    operation_points_days: int = Field(default=30, ge=1, le=3650)
    operation_point_max_age_min: int = Field(default=60, ge=1, le=24 * 60)
    protection: dict[str, ProtectionRequirement] = Field(default_factory=dict)
    recycle_bin_days: int = Field(default=30, ge=1, le=3650)
    recycle_bin_purge_files: bool = False
    revision_days: int = Field(default=365, ge=1, le=36500)
    revision_max_per_entity: int = Field(default=100, ge=1, le=10_000)
    revision_window_min: int = Field(default=10, ge=0, le=24 * 60)
    metadata_history_days: int = Field(default=0, ge=0, le=36500)
    notification_min_severity: Literal["info", "warning", "critical"] = "info"
    digest_frequency: Literal["off", "daily", "weekly"] = "off"
    weekly_report: bool = True

    @field_validator("timezone")
    @classmethod
    def _zone(cls, value: str) -> str:
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

        try:
            ZoneInfo(value)
        except (ZoneInfoNotFoundError, ValueError, OSError):
            raise ValueError("unknown time zone") from None
        return value

    @field_validator("operation_destination_id")
    @classmethod
    def _destination(cls, value: str | None) -> str | None:
        if value is None:
            return None
        try:
            return str(uuid.UUID(value))
        except ValueError:
            raise ValueError("not a destination id") from None

    @field_validator("protection")
    @classmethod
    def _kinds(cls, value: dict[str, str]) -> dict[str, str]:
        unknown = sorted(set(value) - set(VAULT_PROTECTION_DEFAULTS))
        if unknown:
            raise ValueError(f"unknown operation kinds: {', '.join(unknown)}")
        if value.get("flow.checkpoint", "off") != "off":
            raise ValueError("flow.checkpoint stays off: a workflow's own recovery point is only recorded")
        return value

    def requirement(self, kind: str) -> str:
        """The requirement in force for an operation kind (the override, else the default)."""
        return self.protection.get(kind) or VAULT_PROTECTION_DEFAULTS[kind]


class VaultRecoveryState(_Group):
    """Recovery mode after an instance restore (internal; ``services/vault/recovery_mode.py``). While ``active`` the
    scheduler runs only essential system tasks, Flow starts nothing and acquisitions, automatic actions and outbound
    deliveries wait until a ``vault.manage`` holder approves production activation. ``checklist`` is the restore
    checklist (step → {status, message}); ``point_id`` the restored recovery point."""

    active: bool = False
    point_id: str | None = Field(default=None, max_length=36)
    restored_at: str | None = None
    checklist: dict[str, Any] = Field(default_factory=dict)
    approved_by_id: str | None = Field(default=None, max_length=36)
    approved_at: str | None = None


class VaultBootstrapState(_Group):
    """What Sonara Vault's start-up work did once and must not do again (internal; ``services/vault/engine_legacy.py``):
    ``essential_checked_at`` is when it first looked for policies (creating Essential Protection when there were none),
    so an installation whose policies were all deleted on purpose doesn't get one back at the next start."""

    essential_checked_at: str | None = None


class InstanceState(_Group):
    """This installation's identity (internal; see ``services/migrate/instance.py``): a random id generated once,
    named in exported migration bundles so an import can tell "from this server" from "from another server" (restored
    backups share every row UUID, so rows can't tell)."""

    instance_id: str | None = Field(default=None, max_length=64)


class ServiceKeyStore(_Group):
    """API keys for other services saved in Settings → Integrations (internal; see ``services.service_keys``).
    ``values`` holds ids and other non-secret values, ``secrets`` Fernet tokens of the secret ones."""

    values: dict[str, str] = Field(default_factory=dict)
    secrets: dict[str, str] = Field(default_factory=dict)


class DirectoryOverride(BaseModel):
    """One module directory set on the page: its address (None: off) and keys."""

    model_config = ConfigDict(extra="ignore")

    url: str | None = Field(default=None, max_length=500)
    public_key: str | None = Field(default=None, max_length=500)
    official_public_key: str | None = Field(default=None, max_length=500)  # the Sonara registry only


class ModuleDirectoryStore(_Group):
    """Module directories set in Settings → Modules → Directory (internal; see ``services.modules.directory_settings``).
    A directory listed here replaces its environment variables; the others follow them."""

    directories: dict[Literal["registry", "official", "community"], DirectoryOverride] = Field(
        default_factory=dict
    )


class SetupState(_Group):
    completed: bool = False
    completed_at: str | None = None
    audio_saved: bool = False
    integrations_reviewed: bool = False
    background_saved: bool = False


GROUPS: dict[str, type[_Group]] = {
    "audio": AudioSettings,
    "library": LibrarySettings,
    "background": BackgroundSettings,
    "accounts": AccountSettings,
    "matching": MatchingSettings,
    "acquisition": AcquisitionSettings,
    "integrations": IntegrationSettings,
    "metadata": MetadataSettings,
    "analysis": AnalysisSettings,
    "lyrics": LyricsSettings,
    "notifications": NotificationSettings,
    "oidc": OidcSettings,
    "backups": BackupSettings,
    "maintenance": MaintenanceSettings,
    "subsonic": SubsonicSettings,
    "recognition": RecognitionSettings,
    "duplicates": DuplicateSettings,
    "inbox": InboxSettings,
    "videos": VideoSettings,
    "versions": VersionSettings,
    "compilations": CompilationSettings,
    "discovery": DiscoverySettings,
    "flow": FlowSettings,
    "collections": CollectionSettings,
    "quality": QualitySettings,
    "watch": WatchSettings,
    "migration": MigrationSettings,
    "vault": VaultSettings,
    "timemachine": TimeMachineSettings,
    "blend": BlendSettings,
    "insights": InsightsSettings,
    "visualizer": VisualizerSettings,
    "scrobbling": ScrobblingSettings,
    "subscriptions": SubscriptionSettings,
    "storage": StorageSettings,
    "storage_cache": StorageCacheSettings,
    "storage_budget": StorageBudgetSettings,
    "storage_protection": StorageProtectionSettings,
    "storage_background": StorageBackgroundSettings,
    "storage_streaming": StreamingSettings,
}
_INTERNAL_GROUPS: dict[str, type[_Group]] = {
    "storage_background_state": StorageBackgroundState,
    "setup": SetupState,
    "update_state": UpdateState,
    "service_keys": ServiceKeyStore,
    "module_directories": ModuleDirectoryStore,
    "instance": InstanceState,
    "vault_recovery": VaultRecoveryState,
    "vault_bootstrap": VaultBootstrapState,
    "insights_thresholds": InsightsThresholds,
}


def _schema(group: str) -> type[_Group]:
    schema = GROUPS.get(group) or _INTERNAL_GROUPS.get(group)
    if schema is None:
        raise NotFound(f"Unknown settings group '{group}'.")
    return schema


def _from_row[T: _Group](model: type[T], row: SystemSetting | None) -> T:
    if row is None:
        return model()
    # Stored documents are re-validated on read; fields added in newer versions receive their defaults
    # and fields removed in newer versions are dropped.
    return model.model_validate({k: v for k, v in row.value.items() if k in model.model_fields})


def get_group[T: _Group](db: Session, group: str, schema: type[T]) -> T:
    if _schema(group) is not schema:
        raise ValueError(f"schema mismatch for settings group {group!r}")
    return _from_row(schema, db.get(SystemSetting, group))


def put_group(
    db: Session, group: str, value: _Group | dict[str, Any], *, actor: User | None = None
) -> _Group:
    model = _schema(group)
    validated = value if isinstance(value, model) else model.model_validate(value)
    if group in GROUPS:  # Phase 40: the public groups keep revisions of what they held before
        from sonara.services.vault import revisions_config

        revisions_config.capture_settings(db, group, validated, actor)
    stmt = insert(SystemSetting).values(
        key=group, value=validated.model_dump(mode="json"), updated_by_id=actor.id if actor else None
    )
    stmt = stmt.on_conflict_do_update(
        index_elements=[SystemSetting.key],
        set_={
            "value": stmt.excluded.value,
            "updated_by_id": stmt.excluded.updated_by_id,
            "updated_at": stmt.excluded.updated_at,
        },
    )
    db.execute(stmt)
    for obj in list(db.identity_map.values()):
        if isinstance(obj, SystemSetting) and obj.key == group:
            db.expire(obj)
    return validated


def all_public_groups(db: Session) -> dict[str, _Group]:
    rows = {row.key: row for row in db.scalars(select(SystemSetting).where(SystemSetting.key.in_(GROUPS)))}
    return {name: _from_row(model, rows.get(name)) for name, model in GROUPS.items()}
