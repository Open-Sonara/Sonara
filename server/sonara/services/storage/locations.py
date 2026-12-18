"""Storage providers and locations: create, change, delete, test, enable, usage, browse, provider events and CORS.

Routers call these; they validate, audit and keep the invariants:

* the built-in provider "This server" always exists and can't be changed or deleted;
* a location starts disabled and can only be enabled within 24 hours of a successful connection test;
* a location backing a library root can't be disabled, deleted or moved elsewhere (change the library instead);
* local locations must be inside a library base, the data folder or ``SONARA_STORAGE_LOCAL_BASES``, and never
  overlap a library, another location or Sonara's own folders (a copy inside a library would be scanned as a new
  file);
* credentials never appear in what these return or record.
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import secrets
import uuid
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

from sqlalchemy import delete, func, or_, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import Conflict, NotFound, PathNotAllowed, SonaraError, ValidationFailed
from sonara.core.paths import paths_overlap, resolve_within_bases
from sonara.core.timeutil import utcnow
from sonara.models import (
    Artwork,
    BackupRecord,
    CacheEntry,
    DuplicateBackup,
    LibraryRoot,
    MediaAssetLocation,
    StorageCapability,
    StorageLocation,
    StorageMigrationJob,
    StorageProvider,
    StorageReplicationJob,
    StorageRoutingRule,
    User,
    VaultDestination,
    VaultObject,
    VideoFile,
)
from sonara.models.storage import CONTENT_TYPES
from sonara.services import audit
from sonara.services.storage import credentials, endpoints, flavors, health, registry, usage
from sonara.services.storage.base import (
    AccessDenied,
    Capability,
    EndpointNotAllowed,
    NotSupported,
    StorageError,
    TestReport,
    normalize_prefix,
)
from sonara.services.storage.credentials import CredentialInput, ResolvedCredential

logger = logging.getLogger("sonara.storage.locations")

BUILTIN_PROVIDER_ID = uuid.UUID("0193a4f0-0000-7000-8000-000000000001")  # seeded by migration 0049
BUILTIN_PROVIDER_NAME = "This server"
TEST_VALID_FOR = timedelta(hours=24)
LOCAL_LIBRARY_MESSAGE = (
    "a folder on this server becomes a music library by adding it in Settings > Library folders"
)
ACTIVE_JOB_STATES = ("estimating", "ready", "scheduled", "running", "pausing", "paused", "rolling_back")
OPTION_KEYS = frozenset({"checksum_mode", "payload_signing", "list_version", "account_id", "multipart_threshold_bytes",
                         "multipart_part_bytes", "config"})  # fmt: skip
PROVIDER_FIELDS = ("name", "endpoint_url", "region", "addressing_style", "allow_private_network", "ca_certificate",
                   "connect_timeout_s", "read_timeout_s", "max_attempts", "options", "pricing")  # fmt: skip
LOCATION_FIELDS = ("name", "purpose", "bucket", "prefix", "base_path", "mode", "quota_bytes", "priority", "tier",
                   "media_types", "storage_class", "streaming_mode", "url_expiry_s", "max_concurrency",
                   "requests_per_second", "cache_policy", "fetch_for_analysis", "pricing", "thresholds",
                   "paid_fallback", "route_local", "route_remote", "playback_allowed")  # fmt: skip
WHERE_FIELDS = ("bucket", "prefix", "base_path")


class TestRequired(SonaraError):
    """``POST /storage/locations/{id}/enable`` before a successful connection test in the last 24 hours."""

    __test__ = False
    status_code, code = 409, "test_required"


# --- the built-in provider ----------------------------------------------------------------------------------------


def builtin_provider(db: Session) -> StorageProvider:
    """ "This server" (local/disk). Seeded by the migration; recreated if it's ever missing."""
    provider = db.scalar(select(StorageProvider).where(StorageProvider.builtin.is_(True)))
    if provider is None:
        provider = StorageProvider(id=BUILTIN_PROVIDER_ID, name=BUILTIN_PROVIDER_NAME, kind="local", flavor="disk",
                                   builtin=True)  # fmt: skip
        db.add(provider)
        db.flush()
    return provider


# --- lookups ------------------------------------------------------------------------------------------------------


def list_providers(db: Session) -> list[StorageProvider]:
    builtin_provider(db)
    return list(
        db.scalars(select(StorageProvider).order_by(StorageProvider.builtin.desc(), StorageProvider.name))
    )


def get_provider(db: Session, provider_id: uuid.UUID) -> StorageProvider:
    provider = db.get(StorageProvider, provider_id)
    if provider is None:
        raise NotFound("Storage provider not found.")
    return provider


def location_counts(db: Session) -> dict[uuid.UUID, int]:
    rows = db.execute(select(StorageLocation.provider_id, func.count()).group_by(StorageLocation.provider_id))
    return {pid: int(n) for pid, n in rows}


def list_locations(db: Session, *, purpose: str | None = None) -> list[StorageLocation]:
    stmt = select(StorageLocation).order_by(StorageLocation.priority, StorageLocation.name)
    if purpose:
        stmt = stmt.where(StorageLocation.purpose == purpose)
    return list(db.scalars(stmt))


def get_location(db: Session, location_id: uuid.UUID) -> StorageLocation:
    location = db.get(StorageLocation, location_id)
    if location is None:
        raise NotFound("Storage location not found.")
    return location


def library_root_of(db: Session, location: StorageLocation) -> LibraryRoot | None:
    return db.scalar(select(LibraryRoot).where(LibraryRoot.storage_location_id == location.id))


def library_roots_by_location(db: Session) -> dict[uuid.UUID, LibraryRoot]:
    return {r.storage_location_id: r for r in db.scalars(select(LibraryRoot))}


# --- validation ---------------------------------------------------------------------------------------------------


def _name(value: Any, field_name: str = "name") -> str:
    text = str(value or "").strip()
    if not text or len(text) > 100 or any(ord(c) < 0x20 for c in text):
        raise ValidationFailed({field_name: ["must be 1-100 characters"]})
    return text


def _unique_provider_name(db: Session, name: str, *, exclude: uuid.UUID | None = None) -> None:
    stmt = select(StorageProvider.id).where(func.lower(StorageProvider.name) == name.lower())
    if exclude is not None:
        stmt = stmt.where(StorageProvider.id != exclude)
    if db.scalar(stmt) is not None:
        raise Conflict(
            "A storage provider with this name already exists.",
            details={"fields": {"name": ["already used"]}},
        )


def _unique_location_name(db: Session, name: str, *, exclude: uuid.UUID | None = None) -> None:
    stmt = select(StorageLocation.id).where(func.lower(StorageLocation.name) == name.lower())
    if exclude is not None:
        stmt = stmt.where(StorageLocation.id != exclude)
    if db.scalar(stmt) is not None:
        raise Conflict(
            "A storage location with this name already exists.",
            details={"fields": {"name": ["already used"]}},
        )


def _ca_certificate(value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    pem = value.strip()
    if len(pem) > 64 * 1024:
        raise ValidationFailed({"ca_certificate": ["is too large"]})
    from cryptography import x509

    try:
        certs = x509.load_pem_x509_certificates(pem.encode("ascii"))
    except (ValueError, UnicodeEncodeError):
        raise ValidationFailed({"ca_certificate": ["isn't a PEM certificate"]}) from None
    if not certs:
        raise ValidationFailed({"ca_certificate": ["isn't a PEM certificate"]})
    return pem


def _without_nulls(value: Any) -> dict[str, Any]:
    if hasattr(value, "model_dump"):
        value = value.model_dump(exclude_none=True)
    return {k: v for k, v in dict(value or {}).items() if v is not None}


def _pricing(value: Any, stored: dict[str, Any] | None = None) -> dict[str, Any]:
    """A pricing profile as stored: validated by the API's schema, without null values (Phase 34). Other prices than the
    ``stored`` ones apply from today unless the request says from when (Phase 43, ``pricing.revised``)."""
    from sonara.services.storage import pricing

    said = getattr(value, "model_fields_set", None)
    given = frozenset(said if said is not None else dict(value or {})) & set(pricing.DATE_KEYS)
    prices, today = pricing.tidied(_without_nulls(value)), utcnow().date()
    if wrong := pricing.problems(prices, today=today):
        raise ValidationFailed(wrong)
    return pricing.revised(stored, prices, today=today, given=given)


def _options(value: dict[str, Any] | None, *, flavor: flavors.Flavor) -> dict[str, Any]:
    options = dict(value or {})
    unknown = sorted(k for k in options if k not in OPTION_KEYS)
    if unknown:
        raise ValidationFailed({"options": [f"unknown options: {', '.join(unknown)}"]})
    if "checksum_mode" in options and options["checksum_mode"] not in ("when_required", "when_supported"):
        raise ValidationFailed({"options.checksum_mode": ["must be when_required or when_supported"]})
    if "list_version" in options and options["list_version"] not in (1, 2):
        raise ValidationFailed({"options.list_version": ["must be 1 or 2"]})
    if "payload_signing" in options and not isinstance(options["payload_signing"], bool):
        raise ValidationFailed({"options.payload_signing": ["must be true or false"]})
    for key in ("multipart_threshold_bytes", "multipart_part_bytes"):
        if key in options and (
            not isinstance(options[key], int) or not 5 * 1024**2 <= options[key] <= 5 * 1024**3
        ):
            raise ValidationFailed({f"options.{key}": ["must be between 5 MiB and 5 GiB"]})
    if "account_id" in options:
        account = str(options["account_id"] or "").strip().lower()
        if not flavors.valid_account_id(account):
            raise ValidationFailed({"options.account_id": ["must be the 32-character account ID"]})
        options["account_id"] = account
    if "config" in options and (
        not isinstance(options["config"], dict) or len(str(options["config"])) > 16 * 1024
    ):
        raise ValidationFailed({"options.config": ["must be an object"]})
    return options


def _validate_provider(db: Session, provider: StorageProvider, flavor: flavors.Flavor) -> None:
    """Connection settings of an S3 provider (endpoint shape and addresses, region)."""
    if provider.kind != "s3":
        provider.endpoint_url = provider.region = None
        return
    if provider.region is not None:
        provider.region = provider.region.strip() or None
    if provider.region and not flavors.valid_region(provider.region):
        raise ValidationFailed({"region": ["isn't a valid region"]})
    if flavor.requires_region and not provider.region:
        raise ValidationFailed({"region": ["is required"]})
    if provider.endpoint_url is not None:
        provider.endpoint_url = provider.endpoint_url.strip() or None
    endpoint = endpoints.endpoint_for(provider, flavor)
    if endpoint is None and flavor.requires_endpoint:
        raise ValidationFailed({"endpoint_url": ["is required"]})
    if endpoint is None and flavor.flavor == "r2":
        # R2's endpoint comes from the account ID: the endpoint itself, or options.account_id to derive it
        raise ValidationFailed(
            {"endpoint_url": ["is required (https://<account id>.r2.cloudflarestorage.com)"]}
        )
    if endpoint is not None:
        try:
            normalized = endpoints.validate(
                endpoint, allow_private=endpoints.private_allowed(db, provider.allow_private_network)
            )
        except EndpointNotAllowed as exc:
            raise ValidationFailed({"endpoint_url": [exc.message]}) from None
        if provider.endpoint_url:
            provider.endpoint_url = normalized


def local_bases() -> list[Path]:
    """Folders local locations may use: the library bases, the data folder and ``SONARA_STORAGE_LOCAL_BASES``."""
    settings = get_settings()
    return [*settings.library_bases, settings.data_dir, *settings.storage_local_bases]


def _protected_dirs() -> list[Path]:
    s = get_settings()
    return [s.resolved_config_dir, s.resolved_cache_dir, s.resolved_artwork_dir, s.resolved_backup_dir]


def _check_local_path(db: Session, raw: str | None, *, exclude: uuid.UUID | None = None) -> str:
    if not raw:
        raise ValidationFailed({"base_path": ["is required for a local location"]})
    try:
        resolved, _base = resolve_within_bases(raw, local_bases())
    except PathNotAllowed as exc:
        raise ValidationFailed({"base_path": [exc.message]}) from None
    if not resolved.is_dir():
        raise ValidationFailed({"base_path": ["the folder doesn't exist"]})
    settings = get_settings()
    if resolved == Path(str(settings.data_dir)).resolve():
        raise ValidationFailed(
            {"base_path": ["choose a folder inside the data folder, not the data folder itself"]}
        )
    for protected in _protected_dirs():
        if paths_overlap(resolved, protected.resolve()):
            raise ValidationFailed(
                {"base_path": ["overlaps one of Sonara's own folders (config, cache, artwork, backups)"]}
            )
    for root in db.scalars(select(LibraryRoot)):
        if root.path.startswith("storage://") or root.storage_location_id == exclude:
            continue
        if paths_overlap(resolved, Path(root.path)):
            raise ValidationFailed({"base_path": [f"overlaps the library “{root.name}”: files placed there would "
                                                  "be scanned as new music"]})  # fmt: skip
    for other in db.scalars(select(StorageLocation).where(StorageLocation.base_path.is_not(None))):
        if other.id == exclude or other.base_path is None:
            continue
        if paths_overlap(resolved, Path(other.base_path)):
            raise ValidationFailed({"base_path": [f"overlaps the location “{other.name}”"]})
    return str(resolved)


def _check_bucket(db: Session, location: StorageLocation) -> None:
    bucket = (location.bucket or "").strip()
    if (
        not 3 <= len(bucket) <= 255
        or not all(c.isalnum() or c in ".-_" for c in bucket)
        or bucket[0] in ".-_"
    ):
        raise ValidationFailed({"bucket": ["isn't a valid bucket name"]})
    location.bucket = bucket
    for other in db.scalars(select(StorageLocation).where(StorageLocation.provider_id == location.provider_id,
                                                          StorageLocation.bucket == bucket)):  # fmt: skip
        if other.id == location.id:
            continue
        if other.prefix.startswith(location.prefix) or location.prefix.startswith(other.prefix):
            raise ValidationFailed({"prefix": [f"overlaps the location “{other.name}” in the same bucket"]})


def _validate_location(db: Session, location: StorageLocation, provider: StorageProvider) -> None:
    flavor = flavors.get(provider.kind, provider.flavor)
    try:
        location.prefix = normalize_prefix(location.prefix)
    except StorageError:
        raise ValidationFailed(
            {"prefix": ["must be a relative path (letters, digits and / between folders)"]}
        ) from None
    unknown = sorted(set(location.media_types or []) - set(CONTENT_TYPES))
    if unknown:
        raise ValidationFailed({"media_types": [f"unknown content types: {', '.join(unknown)}"]})
    if provider.kind == "local":
        if location.bucket:
            raise ValidationFailed({"bucket": ["local locations have a folder, not a bucket"]})
        location.base_path = _check_local_path(db, location.base_path, exclude=location.id)
        location.prefix = ""
    else:
        if location.base_path:
            raise ValidationFailed({"base_path": ["only local locations have a folder"]})
        if provider.kind == "s3":
            _check_bucket(db, location)
    if location.storage_class:
        names = {c.name for c in flavor.storage_classes} if flavor else set()
        if names and location.storage_class.upper() not in names:
            raise ValidationFailed({"storage_class": [f"must be one of {', '.join(sorted(names))}"]})
        location.storage_class = location.storage_class.upper()
    if location.quota_bytes is not None and location.quota_bytes <= 0:
        location.quota_bytes = None
    if location.purpose == "library" and location.playback_allowed is False:
        # Phase 36: a library is what plays; only general-purpose locations can be backup-only
        raise ValidationFailed({"playback_allowed": ["a library location always allows playback"]})
    if location.streaming_mode == "gateway":
        from sonara.services.storage import gateway

        gateway.check_mode(db, location, provider)


# --- providers ----------------------------------------------------------------------------------------------------


def create_provider(
    db: Session, data: dict[str, Any], credential: CredentialInput | None, *, actor: User,
    ip_address: str | None = None,
) -> StorageProvider:  # fmt: skip
    kind, flavor_name = str(data.get("kind")), str(data.get("flavor"))
    if kind == "module" and not registry.has_kind("module"):
        raise ValidationFailed({"kind": ["module storage adapters aren't available on this server"]})
    flavor = next((f for f in flavors.listing(db) if f.kind == kind and f.flavor == flavor_name), None)
    if flavor is None:
        raise ValidationFailed({"flavor": [f"unknown {kind} flavor"]})
    name = _name(data.get("name"))
    _unique_provider_name(db, name)
    provider = StorageProvider(
        name=name, kind=kind, flavor=flavor_name, builtin=False,
        endpoint_url=data.get("endpoint_url"), region=data.get("region"),
        addressing_style=data.get("addressing_style") or "auto",
        allow_private_network=bool(data.get("allow_private_network")),
        ca_certificate=_ca_certificate(data.get("ca_certificate")),
        connect_timeout_s=data.get("connect_timeout_s") or 5, read_timeout_s=data.get("read_timeout_s") or 30,
        max_attempts=data.get("max_attempts") or 3, options=_options(data.get("options"), flavor=flavor),
        pricing=_pricing(data.get("pricing")), created_by_id=actor.id,
    )  # fmt: skip
    if kind == "module":
        from sonara.services.storage import module_adapter

        # the adapter's settings: non-secret ones in options.config, secret ones in the credential (validated)
        credential = module_adapter.prepare_provider(db, provider, credential)
    _validate_provider(db, provider, flavor)
    expected = {"local": ("none",), "s3": ("static", "env", "file", "none"), "module": ("module", "none")}[
        kind
    ]
    if credential is None and kind == "s3":
        raise ValidationFailed({"credential": ["is required (use kind none for public buckets)"]})
    if credential is not None and credential.kind not in expected:
        raise ValidationFailed({"credential.kind": [f"must be one of {', '.join(expected)}"]})
    if credential is not None:
        credentials.validate(credential)
    db.add(provider)
    db.flush()
    if credential is not None and kind != "local":
        cred = credentials.create(db, provider, credential, actor=actor, state="active")
        provider.credential_id = cred.id
        db.flush()
    if kind == "module":
        from sonara.services.storage import module_adapter

        module_adapter.sync_declared(db, provider)  # the module's declared capabilities, for every process
    audit.record(db, "storage.provider.create", actor=actor, target_type="storage_provider", target_id=provider.id,
                 ip_address=ip_address, details={"name": provider.name, "kind": kind, "flavor": flavor_name,
                                                 "endpoint_url": provider.endpoint_url,
                                                 "credential_kind": credential.kind if credential else None})  # fmt: skip
    return provider


def update_provider(
    db: Session,
    provider: StorageProvider,
    changes: dict[str, Any],
    *,
    actor: User,
    ip_address: str | None = None,
) -> StorageProvider:
    if provider.builtin:
        raise Conflict("The built-in provider “This server” can't be changed.")
    flavor = next(
        (f for f in flavors.listing(db) if f.kind == provider.kind and f.flavor == provider.flavor), None
    )
    if flavor is None:
        raise Conflict("This provider's kind isn't available on this server any more.")
    changed: list[str] = []
    for key in PROVIDER_FIELDS:
        if key not in changes:
            continue
        value = changes[key]
        if key == "name":
            value = _name(value)
            _unique_provider_name(db, value, exclude=provider.id)
        elif key == "ca_certificate":
            value = _ca_certificate(value)
        elif key == "options":
            value = _options(value, flavor=flavor)
            if provider.kind == "module":
                from sonara.services.storage import module_adapter

                module_adapter.check_options(db, provider, value)
        elif (
            key in ("connect_timeout_s", "read_timeout_s", "max_attempts", "addressing_style")
            and value is None
        ):
            continue
        elif key == "allow_private_network":
            value = bool(value)
        elif key == "pricing":
            value = _pricing(value, provider.pricing)
        if getattr(provider, key) != value:
            setattr(provider, key, value)
            changed.append(key)
    _validate_provider(db, provider, flavor)
    provider.updated_at = utcnow()
    db.flush()
    registry.forget(provider.id)
    audit.record(db, "storage.provider.update", actor=actor, target_type="storage_provider", target_id=provider.id,
                 ip_address=ip_address, details={"name": provider.name, "changed": changed})  # fmt: skip
    return provider


def delete_provider(
    db: Session, provider: StorageProvider, *, actor: User, ip_address: str | None = None
) -> None:
    if provider.builtin:
        raise Conflict("The built-in provider “This server” can't be deleted.")
    count = db.scalar(
        select(func.count()).select_from(StorageLocation).where(StorageLocation.provider_id == provider.id)
    )
    if count:
        raise Conflict(f"This provider still has {count} storage location(s). Delete them first.",
                       details={"locations": int(count or 0)})  # fmt: skip
    audit.record(db, "storage.provider.delete", actor=actor, target_type="storage_provider", target_id=provider.id,
                 ip_address=ip_address, details={"name": provider.name, "kind": provider.kind, "flavor": provider.flavor})  # fmt: skip
    provider.credential_id = None
    db.flush()
    registry.forget(provider.id)
    db.delete(provider)
    db.flush()


def add_credential(
    db: Session,
    provider: StorageProvider,
    spec: CredentialInput,
    *,
    actor: User,
    ip_address: str | None = None,
) -> Any:
    if provider.builtin or provider.kind == "local":
        raise Conflict("Local providers don't use credentials.")
    allowed = ("static", "env", "file", "none") if provider.kind == "s3" else ("module", "none")
    if spec.kind not in allowed:
        raise ValidationFailed({"kind": [f"must be one of {', '.join(allowed)}"]})
    if provider.kind == "module":
        from sonara.services.storage import module_adapter

        spec = module_adapter.prepare_credential(db, provider, spec)  # the secret settings only
    cred = credentials.create(db, provider, spec, actor=actor, state="pending")
    audit.record(db, "storage.credential.add", actor=actor, target_type="storage_provider", target_id=provider.id,
                 ip_address=ip_address, details={"provider": provider.name, "credential_id": str(cred.id),
                                                 "label": cred.label, "kind": cred.kind})  # fmt: skip
    return cred


# --- locations ----------------------------------------------------------------------------------------------------


def _apply_location_fields(location: StorageLocation, data: dict[str, Any]) -> list[str]:
    changed = []
    for key in LOCATION_FIELDS:
        if key not in data:
            continue
        value = data[key]
        if key == "name":
            value = _name(value)
        elif key == "pricing":
            value = _pricing(value, location.pricing)
        elif key == "thresholds":
            value = _without_nulls(value)
        elif key == "media_types":
            value = sorted(set(value or []))
        elif key in ("purpose", "mode", "tier", "streaming_mode", "cache_policy", "priority", "url_expiry_s",
                     "max_concurrency", "fetch_for_analysis", "paid_fallback", "route_local",
                     "route_remote", "playback_allowed") and value is None:  # fmt: skip
            continue
        elif key == "prefix" and value is None:
            value = ""
        if getattr(location, key) != value:
            setattr(location, key, value)
            changed.append(key)
    return changed


def create_location(
    db: Session, data: dict[str, Any], *, actor: User, ip_address: str | None = None
) -> StorageLocation:
    provider = get_provider(db, data["provider_id"])
    name = _name(data.get("name"))
    _unique_location_name(db, name)
    location = StorageLocation(provider_id=provider.id, name=name, purpose="general", prefix="", mode="read_write",
                               enabled=False, priority=100, tier="hot", media_types=[], streaming_mode="proxied",
                               url_expiry_s=300, max_concurrency=4, cache_policy="default", fetch_for_analysis=True,
                               pricing={}, thresholds={}, health_status="unknown", created_by_id=actor.id)  # fmt: skip
    _apply_location_fields(location, {k: v for k, v in data.items() if k != "name"})
    if location.purpose == "library" and provider.kind == "local":
        # a folder on this server becomes a library by adding it as one; a remote location is made first (here),
        # tested and enabled, then added as a library (library_roots.create_remote_root)
        raise ValidationFailed({"purpose": [LOCAL_LIBRARY_MESSAGE]})
    flavor = flavors.get(provider.kind, provider.flavor)
    if flavor and flavor.pricing_defaults and not location.pricing:
        location.pricing = dict(flavor.pricing_defaults)
    _validate_location(db, location, provider)
    db.add(location)
    db.flush()
    audit.record(db, "storage.location.create", actor=actor, target_type="storage_location", target_id=location.id,
                 ip_address=ip_address, details={"name": location.name, "provider": provider.name,
                                                 "bucket": location.bucket, "prefix": location.prefix,
                                                 "base_path": location.base_path, "mode": location.mode})  # fmt: skip
    return location


def update_location(
    db: Session,
    location: StorageLocation,
    changes: dict[str, Any],
    *,
    actor: User,
    ip_address: str | None = None,
) -> StorageLocation:
    provider = get_provider(db, location.provider_id)
    root = library_root_of(db, location)
    if "name" in changes:
        _unique_location_name(db, _name(changes["name"]), exclude=location.id)
    if root is not None:
        moved = [k for k in WHERE_FIELDS if k in changes and changes[k] != getattr(location, k)]
        if moved:
            raise Conflict(f"This location holds the library “{root.name}”; its place can't change. "
                           "Move the music with a migration instead.")  # fmt: skip
        if "mode" in changes and changes["mode"] is not None and changes["mode"] != location.mode:
            raise Conflict(f"This location holds the library “{root.name}”: change read-only in the "
                           "library's settings.")  # fmt: skip
        if changes.get("purpose") not in (None, "library"):
            raise Conflict(f"This location holds the library “{root.name}”.")
    elif changes.get("purpose") == "library" and location.purpose != "library":
        if provider.kind == "local":
            raise ValidationFailed({"purpose": [LOCAL_LIBRARY_MESSAGE]})
        refs = references(db, location)
        if any(v for k, v in refs.items() if k != "library_root"):
            raise Conflict("This location already stores other things (copies, backups, artwork or videos), so it "
                           "can't become a music library. Use an unused location.", details={"references": refs})  # fmt: skip
    where_before = tuple(getattr(location, k) for k in WHERE_FIELDS)
    changed = _apply_location_fields(location, changes)
    if "gateway" in changes:  # the cloud gateway (Phase 34): its address and secret, or None to remove it
        from sonara.services.storage import gateway

        changed += gateway.configure(db, location, provider, changes["gateway"], actor=actor,
                                     ip_address=ip_address)  # fmt: skip
    _validate_location(db, location, provider)
    if tuple(getattr(location, k) for k in WHERE_FIELDS) != where_before:
        refs = references(db, location)
        if any(refs[k] for k in ("copies", "cache_entries", "videos", "artwork", "backups", "archives",
                                 "vault_destinations", "vault_objects")):  # fmt: skip
            raise Conflict("Files are stored on this location; its bucket, prefix or folder can't change.",
                           details={"references": refs})  # fmt: skip
        # a different place needs a new connection test before it's used again
        location.enabled, location.last_test_ok = False, None
        changed.append("enabled")
        db.execute(delete(StorageCapability).where(StorageCapability.location_id == location.id))
        _forget_location(location)
    db.flush()
    audit.record(db, "storage.location.update", actor=actor, target_type="storage_location", target_id=location.id,
                 ip_address=ip_address, details={"name": location.name, "changed": sorted(set(changed))})  # fmt: skip
    return location


def references(db: Session, location: StorageLocation) -> dict[str, Any]:
    """What still uses a location (a delete answers 409 with this while anything does): ``library_root`` is
    ``{id, name}`` or None; everything else is a count. ``vault_destinations`` and ``vault_objects`` (Phase 40): Sonara
    Vault destinations on it and the backup objects they hold (deleting the destination with ``forget`` frees it)."""

    def count(model: Any, *conditions: Any) -> int:
        return int(db.scalar(select(func.count()).select_from(model).where(*conditions)) or 0)

    active_jobs = count(StorageMigrationJob, StorageMigrationJob.destination_location_id == location.id,
                        StorageMigrationJob.state.in_(ACTIVE_JOB_STATES)) + \
        count(StorageReplicationJob, StorageReplicationJob.destination_location_id == location.id,
              StorageReplicationJob.state.in_(ACTIVE_JOB_STATES))  # fmt: skip
    root = library_root_of(db, location)
    return {
        "library_root": {"id": str(root.id), "name": root.name} if root is not None else None,
        "copies": count(MediaAssetLocation, MediaAssetLocation.location_id == location.id,
                        MediaAssetLocation.state != "deleted"),
        "cache_entries": count(CacheEntry, CacheEntry.source_location_id == location.id),
        "rules": count(StorageRoutingRule, StorageRoutingRule.location_id == location.id),
        "jobs": active_jobs,
        "videos": count(VideoFile, VideoFile.storage_location_id == location.id),
        "artwork": count(Artwork, Artwork.storage_location_id == location.id),
        "backups": count(BackupRecord, BackupRecord.storage_location_id == location.id),
        "archives": count(DuplicateBackup, DuplicateBackup.storage_location_id == location.id),
        "vault_destinations": count(VaultDestination, VaultDestination.storage_location_id == location.id),
        "vault_objects": count(VaultObject, VaultObject.destination_id.in_(
            select(VaultDestination.id).where(VaultDestination.storage_location_id == location.id)),
            VaultObject.state != "deleted"),
    }  # fmt: skip


def delete_location(
    db: Session, location: StorageLocation, *, actor: User, ip_address: str | None = None
) -> None:
    refs = references(db, location)
    if any(refs.values()):
        raise Conflict("This location is still in use. Move or remove what's stored there first.",
                       details={"references": refs})  # fmt: skip
    # Deleted media_asset_locations rows (history) don't block the delete; drop them with the location.
    db.execute(delete(MediaAssetLocation).where(MediaAssetLocation.location_id == location.id))
    from sonara.services.storage import gateway

    gateway.forget_location(db, location)
    audit.record(db, "storage.location.delete", actor=actor, target_type="storage_location", target_id=location.id,
                 ip_address=ip_address, details={"name": location.name})  # fmt: skip
    _forget_location(location)
    db.delete(location)
    db.flush()


def _forget_location(location: StorageLocation) -> None:
    from sonara.services.storage import media

    health.reset(location.id)
    media.invalidate_remote_flag()


# --- library roots ------------------------------------------------------------------------------------------------


def _free_location_name(db: Session, wanted: str) -> str:
    base = (wanted or "Library").strip()[:90] or "Library"
    taken = {n.lower() for n in db.scalars(select(StorageLocation.name))}
    name, counter = base, 2
    while name.lower() in taken:
        name = f"{base} ({counter})"
        counter += 1
    return name


def create_local_root_location(
    db: Session, *, name: str, path: str, read_only: bool, actor: User | None
) -> StorageLocation:
    """The location of a new local library root (called by ``library_roots.create_root``). It's enabled at once:
    a library folder is checked by the root itself, exactly as before storage locations existed."""
    location = StorageLocation(
        provider_id=builtin_provider(db).id, name=_free_location_name(db, name), purpose="library", prefix="",
        base_path=path, mode="read_only" if read_only else "read_write", enabled=True, priority=100, tier="hot",
        media_types=[], streaming_mode="proxied", url_expiry_s=300, max_concurrency=4, cache_policy="default",
        fetch_for_analysis=True, pricing={}, thresholds={}, health_status="healthy", health_checked_at=utcnow(),
        created_by_id=actor.id if actor else None,
    )  # fmt: skip
    db.add(location)
    db.flush()
    return location


def sync_root(db: Session, root: LibraryRoot) -> None:
    """Keep a root's location in step with it: ``read_only`` is authoritative for the mode, and a local root's path
    is the location's folder."""
    location = db.get(StorageLocation, root.storage_location_id)
    if location is None:
        return
    location.mode = "read_only" if root.read_only else "read_write"
    if not root.path.startswith("storage://"):
        location.base_path = root.path


def release_root_location(db: Session, location: StorageLocation) -> None:
    """A root was deleted: drop its local location when nothing else uses it; otherwise (a remote location, or one
    with copies) keep it as a general location."""
    refs = references(db, location)
    provider = db.get(StorageProvider, location.provider_id)
    if (
        provider is not None
        and provider.kind == "local"
        and not any(v for k, v in refs.items() if k != "library_root")
    ):
        db.execute(delete(MediaAssetLocation).where(MediaAssetLocation.location_id == location.id))
        _forget_location(location)
        db.delete(location)
    else:
        location.purpose = "general"
    db.flush()


# --- connection tests ---------------------------------------------------------------------------------------------


def _run_test(
    db: Session, location: StorageLocation, provider: StorageProvider,
    resolve: Callable[[], ResolvedCredential | None] | None, *, cacheable: bool,
) -> TestReport:  # fmt: skip
    """§6: endpoint, credentials, then the adapter's own probes."""
    report = TestReport()
    flavor = flavors.get(provider.kind, provider.flavor)
    if provider.kind == "s3" and flavor is not None:
        with report.step("endpoint", "Check the endpoint"):
            endpoint = endpoints.endpoint_for(provider, flavor)
            if endpoint:
                endpoints.validate(
                    endpoint, allow_private=endpoints.private_allowed(db, provider.allow_private_network)
                )
            elif flavor.requires_endpoint:
                raise EndpointNotAllowed("Enter the provider's endpoint.")
    elif provider.kind == "local":
        with report.step("folder", "Check the folder"):
            try:
                resolve_within_bases(location.base_path or "", local_bases())
            except PathNotAllowed as exc:
                raise EndpointNotAllowed(exc.message) from None
    resolved: ResolvedCredential | None = None
    if not report.problems:
        with report.step("credentials", "Read the credentials"):
            resolved = (
                resolve() if resolve is not None else credentials.resolve(credentials.active(db, provider))
            )
    if report.problems:
        return report.finish()
    try:
        adapter = registry.raw_adapter(db, location, provider=provider,
                                       credential=resolved or ResolvedCredential(id=None, kind="none"),
                                       cacheable=cacheable)  # fmt: skip
    except StorageError as exc:
        with report.step("connect", "Connect"):
            raise exc
        return report.finish()
    probes = adapter.test()
    report.steps.extend(probes.steps)
    report.capabilities.update(probes.capabilities)
    report.problems.extend(probes.problems)
    report.warnings.extend(probes.warnings)
    report.latency_ms = probes.latency_ms
    return report.finish()


def _store_detected(db: Session, location: StorageLocation, report: TestReport) -> None:
    from sqlalchemy.dialects.postgresql import insert

    from sonara.core.ids import uuid7

    now = utcnow()
    for name, supported in report.capabilities.items():
        if name not in {c.value for c in Capability}:
            continue
        stmt = insert(StorageCapability).values(id=uuid7(), provider_id=location.provider_id, location_id=location.id,
                                                capability=name, supported=bool(supported), source="detected",
                                                checked_at=now)  # fmt: skip
        stmt = stmt.on_conflict_do_update(
            constraint="uq_storage_capabilities_scope",
            set_={"supported": stmt.excluded.supported, "source": "detected", "checked_at": now},
            where=StorageCapability.source != "override",
        )
        db.execute(stmt)


def test_location(db: Session, location: StorageLocation, *, actor: User | None) -> TestReport:
    """Test a saved location; detected capabilities are stored and the result recorded (enabling needs it)."""
    provider = get_provider(db, location.provider_id)
    report = _run_test(db, location, provider, None, cacheable=False)
    now = utcnow()
    _store_detected(db, location, report)
    location.last_test_at, location.last_test_ok = now, report.ok
    provider.last_test_at, provider.last_test_ok = now, report.ok
    health.record(db, location.id, ok=report.ok, latency_ms=report.latency_ms, error_kind=None if report.ok else "test",
                  message="Connection test passed." if report.ok else "; ".join(report.problems)[:2000])  # fmt: skip
    if report.ok:
        if not health.record_success(location.id, db=db) and location.health_status in (
            "unknown",
            "degraded",
        ):
            location.health_status, location.health_error = "healthy", None
        location.health_checked_at = now
    db.flush()
    return report


def test_unsaved(
    db: Session, provider_data: dict[str, Any], credential: CredentialInput | None, location_data: dict[str, Any],
) -> TestReport:  # fmt: skip
    """``POST /storage/test``: the same probes for a provider and location that aren't saved. Nothing is stored."""
    kind, flavor_name = str(provider_data.get("kind")), str(provider_data.get("flavor"))
    flavor = next((f for f in flavors.listing(db) if f.kind == kind and f.flavor == flavor_name), None)
    if flavor is None:
        raise ValidationFailed({"provider.flavor": [f"unknown {kind} flavor"]})
    provider = StorageProvider(
        name=str(provider_data.get("name") or "test"), kind=kind, flavor=flavor_name, builtin=False,
        endpoint_url=provider_data.get("endpoint_url"), region=provider_data.get("region"),
        addressing_style=provider_data.get("addressing_style") or "auto",
        allow_private_network=bool(provider_data.get("allow_private_network")),
        ca_certificate=_ca_certificate(provider_data.get("ca_certificate")),
        connect_timeout_s=provider_data.get("connect_timeout_s") or 5,
        read_timeout_s=provider_data.get("read_timeout_s") or 30, max_attempts=provider_data.get("max_attempts") or 3,
        options=_options(provider_data.get("options"), flavor=flavor),
    )  # fmt: skip
    if kind == "s3":
        try:
            _validate_provider(db, provider, flavor)
        except ValidationFailed as exc:
            fields = (exc.details or {}).get("fields", {})
            problem = "; ".join(f"{k}: {v[0]}" for k, v in fields.items()) or exc.message
        else:
            problem = ""
        if problem:
            report = TestReport()
            with report.step("endpoint", "Check the endpoint"):
                raise EndpointNotAllowed(problem)
            return report.finish()
    location = StorageLocation(name="test", purpose="general", prefix="", mode="read_write", enabled=False,
                               media_types=[], max_concurrency=4, streaming_mode="proxied", url_expiry_s=300)  # fmt: skip
    for key in ("bucket", "prefix", "base_path", "mode", "storage_class"):
        if location_data.get(key) is not None:
            setattr(location, key, location_data[key])
    try:
        location.prefix = normalize_prefix(location.prefix)
    except StorageError:
        raise ValidationFailed({"location.prefix": ["must be a relative path"]}) from None
    if kind == "local":
        # the same rules as saving: never a test object inside a library or one of Sonara's own folders
        location.base_path = _check_local_path(db, location.base_path)
    if kind == "module":
        from sonara.services.storage import module_adapter

        credential = module_adapter.prepare_provider(db, provider, credential)
    spec = credential or CredentialInput(kind="none")

    def resolve() -> ResolvedCredential | None:
        return credentials.resolve_input(spec)

    return _run_test(db, location, provider, resolve, cacheable=False)


def test_credential(db: Session, provider: StorageProvider, cred: Any, *, actor: User | None) -> TestReport:
    """Provider-level probes for one credential (e.g. a pending one before activating it): the endpoint, the
    credential, then a listing of the provider's first location (or its buckets)."""
    report = TestReport()
    flavor = flavors.get(provider.kind, provider.flavor)
    if provider.kind == "s3" and flavor is not None:
        with report.step("endpoint", "Check the endpoint"):
            endpoint = endpoints.endpoint_for(provider, flavor)
            if endpoint:
                endpoints.validate(
                    endpoint, allow_private=endpoints.private_allowed(db, provider.allow_private_network)
                )
    resolved: ResolvedCredential | None = None
    if not report.problems:
        with report.step("credentials", "Read the credentials"):
            resolved = credentials.resolve(cred)
    if report.problems:
        return report.finish()
    first = db.scalar(select(StorageLocation).where(StorageLocation.provider_id == provider.id)
                      .order_by(StorageLocation.name).limit(1))  # fmt: skip
    started = utcnow()
    with report.step("auth", "Sign in and list"):
        if first is not None:
            registry.raw_adapter(db, first, provider=provider, credential=resolved, cacheable=False).probe()
        elif provider.kind == "s3":
            _bucket_lister(db, provider, resolved).list_buckets()
        else:
            raise NotSupported("Add a location to test this credential.")
    report.latency_ms = int((utcnow() - started).total_seconds() * 1000)
    return report.finish()


def _bucket_lister(db: Session, provider: StorageProvider, resolved: ResolvedCredential | None) -> Any:
    probe = StorageLocation(id=None, name="buckets", bucket="sonara-bucket-listing", prefix="", mode="read_only",
                            max_concurrency=4)  # fmt: skip
    return registry.raw_adapter(db, probe, provider=provider,
                                credential=resolved or ResolvedCredential(id=None, kind="none"), cacheable=False)  # fmt: skip


def list_buckets(db: Session, provider: StorageProvider) -> list[dict[str, Any]]:
    if provider.kind != "s3":
        raise NotSupported("Only S3 providers have buckets.")
    resolved = credentials.resolve(credentials.active(db, provider))
    try:
        buckets: list[dict[str, Any]] = _bucket_lister(db, provider, resolved).list_buckets()
    except AccessDenied:
        # common for credentials limited to one bucket: say so, and let the person type the bucket's name
        raise NotSupported("These credentials can't list buckets. Enter the bucket's name instead.") from None
    return buckets


# --- enable, disable, usage ---------------------------------------------------------------------------------------


def enable(
    db: Session, location: StorageLocation, *, actor: User, ip_address: str | None = None
) -> StorageLocation:
    if location.enabled:
        return location
    fresh = location.last_test_at is not None and utcnow() - location.last_test_at <= TEST_VALID_FOR
    if not (location.last_test_ok and fresh):
        raise TestRequired(
            "Test the connection first: a location can be enabled within 24 hours of a successful test."
        )
    location.enabled = True
    location.next_probe_at = utcnow() + timedelta(seconds=health.policy(db).interval_s)
    db.flush()
    _forget_location(location)
    audit.record(db, "storage.location.enable", actor=actor, target_type="storage_location", target_id=location.id,
                 ip_address=ip_address, details={"name": location.name})  # fmt: skip
    return location


def disable(
    db: Session, location: StorageLocation, *, actor: User, ip_address: str | None = None
) -> StorageLocation:
    root = library_root_of(db, location)
    if root is not None:
        raise Conflict(f"This location holds the library “{root.name}”. Disable the library instead.")
    if not location.enabled:
        return location
    location.enabled = False
    db.flush()
    _forget_location(location)
    audit.record(db, "storage.location.disable", actor=actor, target_type="storage_location", target_id=location.id,
                 ip_address=ip_address, details={"name": location.name})  # fmt: skip
    return location


def refresh_usage(db: Session, location: StorageLocation) -> StorageLocation:
    """Recompute stored bytes and objects (a library folder counts the audio files on it, ``sizes.on_disk``: not the
    missing ones nor replaced originals that were removed; anything else asks the adapter), record today's snapshot and
    check the quota (``storage.quota_exceeded``)."""
    from sonara.models import AudioFile
    from sonara.services.storage import objects, sizes

    root = library_root_of(db, location)
    provider = get_provider(db, location.provider_id)
    if root is not None and provider.kind == "local":
        used, count = db.execute(select(func.coalesce(func.sum(AudioFile.size_bytes), 0), func.count())
                                 .where(AudioFile.library_root_id == root.id, sizes.on_disk())).one()  # fmt: skip
        used, count = int(used), int(count)
    else:
        result = registry.adapter_for(db, location).usage()
        if result is None:
            raise NotSupported("This location can't report how much it stores.")
        used, count = result.used_bytes, int(result.object_count or 0)
    location.used_bytes, location.object_count, location.usage_checked_at = used, count, utcnow()
    usage.record_snapshot(db, location.id, stored_bytes=used, object_count=count)
    objects.quota_status(db, location, used)
    db.flush()
    return location


def refresh_all_usage() -> int:
    """``storage.usage_refresh`` (daily): every enabled location, each in its own transaction."""
    from sonara.db.session import session_scope

    with session_scope() as db:
        ids = list(db.scalars(select(StorageLocation.id).where(StorageLocation.enabled.is_(True))))
    done = 0
    for location_id in ids:
        try:
            with session_scope() as db:
                location = db.get(StorageLocation, location_id)
                if location is not None:
                    refresh_usage(db, location)
                    done += 1
        except StorageError as exc:
            logger.info(
                "storage usage not refreshed", extra={"location_id": str(location_id), "error": exc.code}
            )
    return done


def cleanup_multipart() -> int:
    """``storage.multipart_cleanup`` (daily): abort multipart uploads older than a day under Sonara's prefixes."""
    from sonara.db.session import session_scope

    with session_scope() as db:
        ids = list(db.scalars(select(StorageLocation.id).join(StorageProvider)
                              .where(StorageLocation.enabled.is_(True), StorageProvider.kind == "s3",
                                     StorageLocation.mode == "read_write")))  # fmt: skip
    aborted = 0
    for location_id in ids:
        try:
            with session_scope() as db:
                location = db.get(StorageLocation, location_id)
                if location is None:
                    continue
                adapter = registry.adapter_for(db, location)
                if adapter.supports(Capability.MULTIPART_UPLOAD):
                    aborted += int(adapter.abort_stale_multipart())
        except StorageError as exc:
            logger.info(
                "multipart cleanup skipped", extra={"location_id": str(location_id), "error": exc.code}
            )
    return aborted


# --- browse, events, CORS, media origins --------------------------------------------------------------------------


def browse(
    db: Session, location: StorageLocation, *, prefix: str = "", cursor: str | None = None
) -> dict[str, Any]:
    value = (prefix or "").lstrip("/")
    if any(ord(c) < 0x20 for c in value) or ".." in value.split("/") or len(value) > 1024:
        raise ValidationFailed({"prefix": ["must be a relative path"]})
    page = registry.adapter_for(db, location).list(value, cursor=cursor, limit=200, delimiter="/")
    return {"prefixes": page.prefixes,
            "objects": [{"key": o.key, "size": o.size, "last_modified": o.last_modified} for o in page.objects],
            "cursor": page.cursor}  # fmt: skip


def _token_hash(token: str) -> bytes:
    return hashlib.sha256(token.encode("utf-8")).digest()


def rotate_events_token(
    db: Session, location: StorageLocation, *, actor: User, ip_address: str | None = None
) -> str:
    """A new provider-event address for the location (shown once; the old one stops working)."""
    token = secrets.token_urlsafe(32)
    location.event_token_hash, location.events_enabled = _token_hash(token), True
    db.flush()
    audit.record(db, "storage.location.update", actor=actor, target_type="storage_location", target_id=location.id,
                 ip_address=ip_address, details={"name": location.name, "changed": ["events_token"]})  # fmt: skip
    base = (get_settings().public_url or "").rstrip("/")
    return f"{base}/api/v1/storage/locations/{location.id}/events?token={token}"


def verify_events_token(location: StorageLocation, token: str | None) -> bool:
    """Whether ``token`` is the location's current provider-event token (constant time)."""
    if not token or not location.events_enabled or location.event_token_hash is None:
        return False
    return secrets.compare_digest(_token_hash(token), bytes(location.event_token_hash))


def configure_cors(
    db: Session,
    location: StorageLocation,
    *,
    actor: User,
    origins: list[str] | None = None,
    request_origin: str | None = None,
    ip_address: str | None = None,
) -> tuple[bool, str]:
    """Allow GET and HEAD on the bucket from the addresses people open Sonara from (direct streaming with Web Audio).

    ``origins`` are already normalized (:func:`endpoints.web_origin`); without them, the address of the page asking
    (``request_origin``). ``SONARA_PUBLIC_URL`` is always added when set. Sonara's own rule is replaced, other rules
    on the bucket stay.
    """
    allowed = list(origins or [])
    if not allowed and request_origin:
        with contextlib.suppress(ValueError):
            allowed.append(endpoints.web_origin(request_origin))
    public = (get_settings().public_url or "").strip()
    if public:
        with contextlib.suppress(ValueError):
            allowed.append(endpoints.web_origin(endpoints.origin(public)))
    allowed = list(dict.fromkeys(allowed))
    if not allowed:
        return False, "Sonara doesn't know which address to allow: enter the address you open Sonara from."
    listed = ", ".join(allowed)
    adapter = registry.adapter_for(db, location)
    if not adapter.supports(Capability.CORS_CONFIG):
        return False, "This provider doesn't let Sonara configure CORS. Allow GET and HEAD from "                       f"{listed} in its own settings."  # fmt: skip
    if location.mode == "read_only":
        return False, "The location is read-only, so Sonara doesn't change its bucket settings."
    try:
        adapter.configure_cors(allowed)
    except StorageError as exc:
        return False, exc.message
    audit.record(db, "storage.location.update", actor=actor, target_type="storage_location", target_id=location.id,
                 ip_address=ip_address, details={"name": location.name, "changed": ["cors"], "origins": allowed})  # fmt: skip
    return True, f"GET and HEAD are allowed from {listed}."


def media_origins(db: Session) -> list[str]:
    """Origins direct streaming and cloud gateways send browsers to: the web server adds them to the page's Content
    Security Policy."""
    from sonara.services.storage import gateway

    origins: set[str] = set()
    # one query, as before: locations that stream direct, and (Phase 34) those with a cloud gateway set up
    for location in db.scalars(select(StorageLocation).where(
            StorageLocation.enabled.is_(True),
            or_(StorageLocation.streaming_mode.in_(("direct", "auto")), StorageLocation.options.has_key("gateway")))):  # fmt: skip
        gateway_origin = gateway.origin_of(location)
        if gateway_origin:
            origins.add(gateway_origin)
        if location.streaming_mode not in ("direct", "auto"):
            continue
        try:
            adapter = registry.raw_adapter(db, location)
            if not adapter.supports(Capability.PRESIGNED_URLS):
                continue
            origins.add(endpoints.origin(adapter.presign(".sonara-origin", expires_s=60)))
        except StorageError:
            continue
    return sorted(origins)
