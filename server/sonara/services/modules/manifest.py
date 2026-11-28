"""Module manifests: validation, compatibility and the vocabularies modules may use.

A manifest is JSON (see MODULES.md in Open-Sonara/Sonara-Docs). Validation is strict: unknown keys are refused, every list is
bounded, identifiers follow fixed patterns, and user-interface extensions are data, never code. Compatibility
is checked against this server (``sonara_api_version`` must be ``1``; ``minimum_sonara_version`` must not be
newer than the running version).
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator, model_validator

from sonara import __version__
from sonara.core.errors import ValidationFailed

API_VERSION = "1"
ID = re.compile(r"^[a-z0-9][a-z0-9-]*(\.[a-z0-9][a-z0-9-]*)+$")
SLUG = r"^[a-z0-9][a-z0-9_.-]{0,39}$"
SOURCE = r"^/[a-z0-9][a-z0-9/_.-]{0,100}$"
SEMVER = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:[-+][0-9A-Za-z.-]+)?$")

# Module categories (spec §43). "Interfaces" says how a category plugs into Sonara in this build.
CAPABILITIES: dict[str, str] = {
    "discovery_provider": "catalog provider interface (search, lookups, recommendations)",
    "metadata_provider": "catalog provider interface (lookups) and events",
    "external_service": "catalog provider interface",
    "music_video_provider": "catalog provider interface (music videos)",
    "recognition_provider": "recognition interface (identify fingerprints; audio clips with recognition:audio)",
    "acquisition_provider": "events and the Inbox: authorized files are handed over through the inbox folder",
    "library_scanner": "events and the REST API (imports, library)",
    "filesystem_integration": "events and the Inbox",
    "storage_integration": "events and the REST API",
    "notification_integration": "events",
    "automation_integration": "events and the REST API",
    "ui_extension": "declarative user-interface extensions",
    "audio_analysis": "events and the REST API",
    "recommendation_engine": "catalog provider interface (recommendations) and discovery sections",
    "export_provider": "events, the REST API and context actions",
    "theme": "declarative theme colors",
    "authentication_integration": "not available: modules can't sign people in",
}
UNSUPPORTED_CAPABILITIES = {"authentication_integration"}

# What a module may be granted. Each maps to Sonara permissions of its service account and API key scopes.
PERMISSIONS: dict[str, tuple[str, tuple[str, ...], tuple[str, ...]]] = {
    "library:read": ("Read the library: tracks, albums, artists, artwork, lyrics and search.",
                     ("library.view", "library.stream"), ("library:read",)),
    "library:write": ("Edit metadata, tags, ratings and favorites.", ("library.view", "metadata.edit"),
                      ("library:read", "library:write")),
    "playback:read": ("See what is playing (only for people who share their listening with modules).",
                      ("library.stream",), ("playback:read",)),
    "playback:write": ("Control playback on devices.", ("library.stream",), ("playback:write",)),
    "playlists:read": ("Read playlists.", ("library.view",), ("playlists:read",)),
    "playlists:write": ("Create and edit playlists.", ("library.view", "playlists.create"),
                        ("playlists:read", "playlists:write")),
    "statistics:read": ("Read listening statistics.", ("library.stream",), ("statistics:read",)),
    "imports:create": ("Start playlist imports.", ("imports.create",), ("imports:write",)),
    "downloads:read": ("See the download queue.", ("acquisition.request",), ("downloads:read",)),
    "downloads:request": ("Request downloads from authorized sources.", ("acquisition.request",),
                          ("downloads:read", "downloads:write")),
    "events:subscribe": ("Receive events (hooks).", (), ()),
    "recognition:audio": ("Receive short audio clips (about 15 seconds) of music being recognized, including "
                          "microphone recordings, and send them to the module's recognition service.", (), ()),
    "users:read": ("Receive user.created events (user name only).", (), ()),
}  # fmt: skip

# Events modules (and event webhooks) can receive. scope: system events, or user events (one person's activity).
HOOK_EVENTS: dict[str, tuple[str, str]] = {
    "track.discovered": ("system", "library:read"),
    "track.imported": ("system", "library:read"),
    "track.identification_requested": ("system", "library:read"),
    "track.metadata_updated": ("system", "library:read"),
    "track.analysis_completed": ("system", "library:read"),
    "track.duplicate_detected": ("system", "library:read"),
    "playlist.created": ("user", "playlists:read"),
    "playlist.updated": ("user", "playlists:read"),
    "playlist.sync_completed": ("user", "playlists:read"),
    "playback.started": ("user", "playback:read"),
    "playback.completed": ("user", "playback:read"),
    "discovery.requested": ("user", "library:read"),
    "library.scan_requested": ("system", "library:read"),
    "library.scan_completed": ("system", "library:read"),
    "download.requested": ("system", "downloads:read"),
    "download.completed": ("system", "downloads:read"),
    "rewind.generated": ("user", "statistics:read"),
    "user.created": ("system", "users:read"),
    "system.started": ("system", "events:subscribe"),
}

THEME_COLORS = frozenset({"background", "surface", "surface_alt", "text", "text_muted", "accent", "accent_text",
                          "border", "danger", "success", "warning", "focus"})  # fmt: skip
PROVIDER_CAPABILITIES = ("track_search", "album_search", "artist_search", "playlist_import", "catalog_metadata",
                         "artwork", "music_videos", "audio_previews", "recommendations")  # fmt: skip
SONARA_PERMISSIONS = ("library.view", "library.stream", "library.manage", "library.scan", "metadata.edit",
                      "playlists.create", "imports.create", "acquisition.request", "acquisition.approve",
                      "system.view", "system.manage")  # fmt: skip


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)


class _Item(_Strict):
    id: str = Field(pattern=SLUG)
    title: str = Field(min_length=1, max_length=60)
    description: str | None = Field(default=None, max_length=300)
    permission: str | None = None  # a Sonara permission the viewer needs

    @field_validator("permission")
    @classmethod
    def _permission(cls, value: str | None) -> str | None:
        if value is not None and value not in SONARA_PERMISSIONS:
            raise ValueError(f"unknown Sonara permission {value!r}")
        return value


class SidebarItem(_Item):
    icon: str | None = Field(default=None, pattern=r"^[a-z0-9-]{1,32}$")
    source: str = Field(pattern=SOURCE)  # declarative page content served by the module


class Card(_Item):
    source: str = Field(pattern=SOURCE)
    refresh_s: int = Field(default=300, ge=30, le=86400)


class Action(_Item):
    targets: list[Literal["track", "album", "artist", "playlist"]] = Field(min_length=1, max_length=4)
    action: str = Field(pattern=SLUG)
    confirm: str | None = Field(default=None, max_length=200)
    destructive: bool = False


class PageAction(_Item):
    """An action buttons on the module's own pages run (no targets)."""

    action: str = Field(pattern=SLUG)
    confirm: str | None = Field(default=None, max_length=200)
    destructive: bool = False


class ImportProvider(_Item):
    action: str = Field(pattern=SLUG)
    input: Literal["url", "text", "none"] = "url"


class MetadataField(_Item):
    entity: Literal["track", "album", "artist"]
    type: Literal["text", "number", "url", "date"] = "text"


class Theme(_Strict):
    id: str = Field(pattern=SLUG)
    name: str = Field(min_length=1, max_length=40)
    mode: Literal["dark", "light"] = "dark"
    colors: dict[str, str] = Field(max_length=16)

    @field_validator("colors")
    @classmethod
    def _colors(cls, value: dict[str, str]) -> dict[str, str]:
        for key, color in value.items():
            if key not in THEME_COLORS:
                raise ValueError(f"unknown color {key!r}")
            if not re.fullmatch(r"#[0-9a-fA-F]{6}", color):
                raise ValueError(f"{key}: use #rrggbb")
        return {k: v.lower() for k, v in value.items()}


class Frontend(_Strict):
    sidebar: list[SidebarItem] = Field(default_factory=list, max_length=10)
    settings_panels: list[_Item] = Field(default_factory=list, max_length=5)
    dashboard_cards: list[Card] = Field(default_factory=list, max_length=10)
    context_actions: list[Action] = Field(default_factory=list, max_length=20)
    page_actions: list[PageAction] = Field(default_factory=list, max_length=20)
    import_providers: list[ImportProvider] = Field(default_factory=list, max_length=5)
    discovery_sections: list[Card] = Field(default_factory=list, max_length=10)
    metadata_fields: list[MetadataField] = Field(default_factory=list, max_length=20)
    rewind_cards: list[Card] = Field(default_factory=list, max_length=5)
    right_panels: list[Card] = Field(default_factory=list, max_length=5)
    themes: list[Theme] = Field(default_factory=list, max_length=5)


class ConfigField(_Strict):
    type: Literal["string", "integer", "number", "boolean"]
    title: str = Field(min_length=1, max_length=80)
    description: str | None = Field(default=None, max_length=300)
    default: Any = None
    enum: list[str | int | float] | None = Field(default=None, max_length=50)
    minimum: float | None = None
    maximum: float | None = None
    max_length: int | None = Field(default=None, ge=1, le=10_000)
    pattern: str | None = Field(default=None, max_length=200)
    secret: bool = False
    required: bool = False


class UrlPattern(_Strict):
    kind: Literal["track", "album", "artist", "playlist"]
    pattern: str = Field(min_length=5, max_length=300)

    @field_validator("pattern")
    @classmethod
    def _pattern(cls, value: str) -> str:
        if "(?P<id>" not in value or not value.startswith("^https://"):
            raise ValueError("an anchored https pattern with a named group (?P<id>…)")
        try:
            re.compile(value)
        except re.error as exc:
            raise ValueError(f"not a valid pattern: {exc}") from exc
        return value


class ProviderSpec(_Strict):
    name: str | None = Field(default=None, max_length=60)
    capabilities: list[str] = Field(min_length=1, max_length=len(PROVIDER_CAPABILITIES))
    url_patterns: list[UrlPattern] = Field(default_factory=list, max_length=5)

    @field_validator("capabilities")
    @classmethod
    def _capabilities(cls, value: list[str]) -> list[str]:
        unknown = [c for c in value if c not in PROVIDER_CAPABILITIES]
        if unknown:
            raise ValueError(f"unknown provider capabilities: {', '.join(unknown)}")
        return sorted(set(value))


class Hooks(_Strict):
    timeout_ms: int = Field(default=5000, ge=500, le=10_000)
    retries: int = Field(default=3, ge=0, le=5)


class Network(_Strict):
    required: bool = True


class Manifest(_Strict):
    id: str = Field(max_length=64)
    name: str = Field(min_length=1, max_length=100)
    version: str = Field(max_length=32)
    description: str = Field(default="", max_length=500)
    author: str = Field(default="", max_length=200)
    license: str = Field(default="", max_length=64)
    homepage: str | None = Field(default=None, max_length=500)
    repository: str | None = Field(default=None, max_length=500)
    documentation: str | None = Field(default=None, max_length=500)
    sonara_api_version: str
    minimum_sonara_version: str = "0.1.0"
    maximum_sonara_version: str | None = None
    runtime: Literal["container", "remote"]
    capabilities: list[str] = Field(default_factory=list, max_length=len(CAPABILITIES))
    permissions: list[str] = Field(default_factory=list, max_length=len(PERMISSIONS))
    events: list[str] = Field(default_factory=list, max_length=len(HOOK_EVENTS))
    network: Network = Field(default_factory=Network)
    entrypoint: str = Field(max_length=300)
    hooks: Hooks = Field(default_factory=Hooks)
    config_schema: dict[str, ConfigField] = Field(default_factory=dict, max_length=40)
    provider: ProviderSpec | None = None
    frontend: Frontend = Field(default_factory=Frontend)

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not ID.fullmatch(value):
            raise ValueError("a reverse-DNS style id like community.example.scanner (lower case)")
        return value

    @field_validator("version", "minimum_sonara_version", "maximum_sonara_version")
    @classmethod
    def _semver(cls, value: str | None) -> str | None:
        if value is not None and not SEMVER.fullmatch(value):
            raise ValueError("a version like 1.2.3")
        return value

    @field_validator("capabilities")
    @classmethod
    def _capabilities(cls, value: list[str]) -> list[str]:
        unknown = [c for c in value if c not in CAPABILITIES]
        if unknown:
            raise ValueError(f"unknown capabilities: {', '.join(unknown)}")
        return sorted(set(value))

    @field_validator("permissions")
    @classmethod
    def _permissions(cls, value: list[str]) -> list[str]:
        unknown = [p for p in value if p not in PERMISSIONS]
        if unknown:
            raise ValueError(f"unknown permissions: {', '.join(unknown)}")
        return sorted(set(value))

    @field_validator("events")
    @classmethod
    def _events(cls, value: list[str]) -> list[str]:
        unknown = [e for e in value if e not in HOOK_EVENTS]
        if unknown:
            raise ValueError(f"unknown events: {', '.join(unknown)}")
        return sorted(set(value))

    @field_validator("entrypoint")
    @classmethod
    def _entrypoint(cls, value: str) -> str:
        if not re.fullmatch(r"https?://[A-Za-z0-9.\-\[\]:]+(:\d{1,5})?(/[A-Za-z0-9._~/\-]*)?", value):
            raise ValueError("an http(s) address like http://example-module:8080")
        return value.rstrip("/")

    @field_validator("config_schema")
    @classmethod
    def _config_keys(cls, value: dict[str, ConfigField]) -> dict[str, ConfigField]:
        for key in value:
            if not re.fullmatch(r"[a-z][a-z0-9_]{0,39}", key):
                raise ValueError(f"config key {key!r}: lower case letters, digits and _")
        return value

    @model_validator(mode="after")
    def _consistency(self) -> Manifest:
        if self.events and "events:subscribe" not in self.permissions:
            raise ValueError("events need the events:subscribe permission")
        if self.provider is not None and not set(self.capabilities) & {"discovery_provider", "metadata_provider",
                                                                         "external_service", "music_video_provider",
                                                                         "recommendation_engine"}:  # fmt: skip
            raise ValueError("a provider section needs a provider capability")
        return self


def parse_version(value: str) -> tuple[int, int, int]:
    match = SEMVER.fullmatch(value)
    if not match:
        return (0, 0, 0)
    return int(match.group(1)), int(match.group(2)), int(match.group(3))


def validate(data: Any) -> Manifest:
    """Parse a manifest or raise ``ValidationFailed`` with field paths (``manifest.frontend.sidebar.0.id``)."""
    if not isinstance(data, dict):
        raise ValidationFailed({"manifest": ["a JSON object"]})
    if len(json.dumps(data)) > 64_000:
        raise ValidationFailed({"manifest": ["at most 64 KB"]})
    try:
        return Manifest.model_validate(data)
    except ValidationError as exc:
        errors: dict[str, list[str]] = {}
        for err in exc.errors():
            loc = ".".join(str(p) for p in ("manifest", *err["loc"]))
            errors.setdefault(loc, []).append(str(err["msg"]).removeprefix("Value error, "))
        raise ValidationFailed(errors) from exc


def compatibility(manifest: Manifest, current: str = __version__) -> list[str]:
    """Reasons this server can't run the module (empty when compatible)."""
    return requirements(manifest.sonara_api_version, manifest.minimum_sonara_version,
                        manifest.maximum_sonara_version, current)  # fmt: skip


def requirements(
    api_version: str, minimum: str, maximum: str | None, current: str = __version__
) -> list[str]:
    """Reasons a module needing this API version and Sonara version range can't run here."""
    problems = []
    if api_version != API_VERSION:
        problems.append(f"It needs Sonara API version {api_version}; this server has {API_VERSION}.")
    if parse_version(minimum) > parse_version(current):
        problems.append(f"It needs Sonara {minimum} or newer; this server runs {current}.")
    if maximum and parse_version(maximum) < parse_version(current):
        problems.append(f"It supports Sonara up to {maximum}; this server runs {current}.")
    return problems


def warnings(manifest: Manifest) -> list[str]:
    out = []
    for cap in manifest.capabilities:
        if cap in UNSUPPORTED_CAPABILITIES:
            out.append(f"{cap}: {CAPABILITIES[cap]}.")
    if "library:write" in manifest.permissions:
        out.append("It asks to edit your library's metadata.")
    if "downloads:request" in manifest.permissions:
        out.append("It asks to request downloads; only your authorized sources are ever used.")
    if manifest.entrypoint.startswith("http://") and manifest.runtime == "remote":
        out.append("Its address is not encrypted (http) and it runs outside this server.")
    return out


def checksum(data: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(data, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()
