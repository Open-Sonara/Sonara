"""Vault destinations (owner: policies builder, decisions §3): creating and testing destinations, the role
assessment (is a copy independent of this server?), provider immutability, enabling encryption.

A destination is the built-in repository (``<SONARA_BACKUP_DIR>/vault/repo/``, made by the bootstrap) or a repository
under ``<prefix>`` on a Sonara Storage location. Creating one checks that the prefix doesn't overlap anything Sonara
stores on the location (media copies, backups, archives, another destination) and that nothing else is there, writes
the repository header (``sonara-vault.json``) and, when encrypted, the key files; an existing Sonara Vault repository
found at the prefix is adopted and its points registered. Encryption on anything but the built-in destination needs a
key with an independent recovery path (``keys.require_usable``).

**Roles** (:func:`classify`, spec §55.5, §55.8): ``local_rollback`` (copies die with this server: the built-in
folder, a folder on the same disk as a library or the backup folder, an S3 service running on this server, or
declared on this server's hardware), ``independent`` (another machine: a public cloud provider, or declared off-site or
on other hardware) or ``unknown`` (Sonara can't tell: a NAS share, another disk, a self-hosted S3 service; the
administrator declares it). A declared ``independent`` only counts while nothing Sonara detects contradicts it.

Deleting a destination never deletes data: it is refused while copies or objects are recorded there unless
``forget`` is set, which removes only Sonara's records of them (audited).
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import secrets
import time
import uuid
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from sqlalchemy import delete, func, literal, or_, select, update
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.timeutil import utcnow
from sonara.models import (
    Artwork,
    AudioBackup,
    BackupRecord,
    DuplicateBackup,
    LibraryRoot,
    MediaAssetLocation,
    MigrationJournalEntry,
    StorageLocation,
    StorageProvider,
    User,
    VaultDestination,
    VaultJob,
    VaultKey,
    VaultObject,
    VaultPointCopy,
    VaultPolicy,
    VaultProtectedAsset,
    VideoFile,
)
from sonara.models.vault import ENCRYPTION_SCHEMES
from sonara.services import audit
from sonara.services.vault import alerts, destinations_capabilities, registry

logger = logging.getLogger("sonara.vault.destinations")

__all__ = [
    "CLOUD_FLAVORS",
    "FAILURE_DOMAIN_KEYS",
    "ROLE_LABELS",
    "check_connection",
    "classify",
    "create_destination",
    "delete_destination",
    "describe",
    "effective_role",
    "ensure_repository",
    "get",
    "is_empty",
    "normalize_prefix",
    "update_destination",
    "usage_by_destination",
    "validate_failure_domain",
]

Role = Literal["local_rollback", "independent", "unknown"]
ROLE_LABELS = {
    "local_rollback": "Local rollback",
    "independent": "Independent",
    "unknown": "Unknown",
}
# Public clouds: their data centres are never this server (research §3.1)
CLOUD_FLAVORS = frozenset({"aws", "r2", "b2", "wasabi", "mega", "gcs"})
THIS_SERVER = "this server"  # the built-in destination's hardware group
SITES = ("onsite", "offsite", "unknown")
FAILURE_DOMAIN_KEYS = ("hardware_group", "site", "provider_account", "region", "offline", "notes")
# First prefix segments Sonara's own writers use on general locations (legacy backups, Quality backups, archives)
RESERVED_PREFIXES = ("backups", "audio-backups", "archived")
_SEGMENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
PROBE_PREFIX = ".probe/"
PROBE_BYTES = 4096
_LOOPBACK_NAMES = frozenset({"localhost", "host.docker.internal", "ip6-localhost"})


# --- roles ----------------------------------------------------------------------------------------------------------


def _device(path: str | Path) -> int | None:
    try:
        return os.stat(path).st_dev
    except OSError:
        return None


def _same_disk(db: Session, path: str | None) -> str | None:
    """What a local folder shares its disk with (a library's name, or this server's backup folder), or None."""
    if not path:
        return None
    device = _device(path)
    if device is None:
        return None
    for name, root_path in db.execute(select(LibraryRoot.name, LibraryRoot.path)):
        if root_path and not str(root_path).startswith("storage://") and _device(root_path) == device:
            return f"the library “{name}”"
    if _device(get_settings().resolved_backup_dir) == device:
        return "this server's backup folder"
    return None


def _loopback(endpoint: str | None) -> bool:
    host = (urlparse(endpoint or "").hostname or "").lower()
    if not host:
        return False
    if host in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def _location_and_provider(
    db: Session, destination: VaultDestination
) -> tuple[StorageLocation | None, StorageProvider | None]:
    if destination.storage_location_id is None:
        return None, None
    location = db.get(StorageLocation, destination.storage_location_id)
    provider = db.get(StorageProvider, location.provider_id) if location is not None else None
    return location, provider


def classify(db: Session, destination: VaultDestination) -> dict[str, Any]:
    """The destination's role with how it was decided: ``{role, source (detected | declared | default), reasons,
    contradicted (a declared independent role a detected fact overrules), facts}``."""
    domain = destination.failure_domain or {}
    declared_group = str(domain.get("hardware_group") or "").strip()
    facts: dict[str, Any] = {"kind": destination.kind}
    if destination.kind == "builtin":
        return {"role": "local_rollback", "source": "detected", "contradicted": False, "facts": facts,
                "reasons": ["Stored on this server, in its backup folder."]}  # fmt: skip
    location, provider = _location_and_provider(db, destination)
    local_fact: str | None = None
    if provider is not None and location is not None:
        facts.update({"provider_kind": provider.kind, "flavor": provider.flavor})
        if provider.kind == "local":
            shared = _same_disk(db, location.base_path)
            facts["same_disk"] = shared is not None if _device(location.base_path or "") is not None else None
            if shared is not None:
                local_fact = f"On the same disk as {shared}."
        elif _loopback(provider.endpoint_url):
            facts["loopback"] = True
            local_fact = "The storage service runs on this server."
    if local_fact is None and declared_group and declared_group.casefold() == THIS_SERVER:
        local_fact = "Declared on this server's hardware."
    if local_fact is not None:
        contradicted = destination.role_declared == "independent"
        reasons = [local_fact]
        if contradicted:
            reasons.insert(0, "Declared independent, but this copy wouldn't survive the loss of this server.")
        source = "declared" if local_fact.startswith("Declared") else "detected"
        return {"role": "local_rollback", "source": source, "contradicted": contradicted, "facts": facts,
                "reasons": reasons}  # fmt: skip
    if destination.role_declared == "local_rollback":
        return {"role": "local_rollback", "source": "declared", "contradicted": False, "facts": facts,
                "reasons": ["Declared local rollback."]}  # fmt: skip
    if destination.role_declared == "independent":
        return {"role": "independent", "source": "declared", "contradicted": False, "facts": facts,
                "reasons": ["Declared independent of this server."]}  # fmt: skip
    if domain.get("site") == "offsite":
        return {"role": "independent", "source": "declared", "contradicted": False, "facts": facts,
                "reasons": ["Declared off-site."]}  # fmt: skip
    if declared_group:
        return {"role": "independent", "source": "declared", "contradicted": False, "facts": facts,
                "reasons": [f"Declared on other hardware ({declared_group})."]}  # fmt: skip
    if domain.get("offline"):
        return {"role": "independent", "source": "declared", "contradicted": False, "facts": facts,
                "reasons": ["Declared offline or rotated media."]}  # fmt: skip
    if provider is not None and provider.kind == "s3" and provider.flavor in CLOUD_FLAVORS:
        return {"role": "independent", "source": "detected", "contradicted": False, "facts": facts,
                "reasons": ["A cloud provider: the copies are in its data centres, not on this server."]}  # fmt: skip
    if provider is not None and provider.kind == "local":
        reason = ("Another disk or a network share: Sonara can't tell whether it survives the loss of this server. "
                  "Declare where it is.")  # fmt: skip
    else:
        reason = "Sonara can't tell where this storage is. Declare its failure domain to count it."
    return {
        "role": "unknown",
        "source": "default",
        "contradicted": False,
        "facts": facts,
        "reasons": [reason],
    }


def effective_role(
    db: Session, destination: VaultDestination
) -> Literal["local_rollback", "independent", "unknown"]:
    """Whether copies on ``destination`` survive the loss of this server: ``local_rollback`` (same disk or host:
    this server's folder, a local location on the data disk), ``independent`` (another machine or a cloud
    provider) or ``unknown`` (couldn't tell; the user's declared role, ``role_declared``, settles it)."""
    role: Role = classify(db, destination)["role"]
    return role


# --- validation -----------------------------------------------------------------------------------------------------


def normalize_prefix(value: Any) -> str:
    """A destination prefix: one to four segments of letters, digits, ``.``, ``_`` and ``-`` (each starting with a letter or
    digit), without leading or trailing slashes; not one of Sonara's own folders."""
    text = str(value or "").strip().strip("/")
    parts = text.split("/") if text else []
    if not parts or len(parts) > 4 or any(not _SEGMENT.fullmatch(p) for p in parts):
        raise ValidationFailed({"prefix": ["Use a folder name like sonara-vault: letters, digits, '.', '_' and "
                                           "'-', up to four levels."]})  # fmt: skip
    if parts[0].casefold() in RESERVED_PREFIXES:
        raise ValidationFailed(
            {"prefix": [f"“{parts[0]}” is used by Sonara's other backups; choose another name."]}
        )
    return "/".join(parts)


def validate_failure_domain(value: Any) -> dict[str, Any]:
    """``failure_domain``: ``hardware_group`` (≤ 100), ``site`` (onsite | offsite | unknown), ``provider_account``
    (≤ 100), ``region`` (≤ 64), ``offline`` (bool), ``notes`` (≤ 500); unknown keys refused."""
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ValidationFailed({"failure_domain": ["An object."]})
    problems: dict[str, list[str]] = {}
    out: dict[str, Any] = {}
    for key, item in value.items():
        field = f"failure_domain.{key}"
        if key not in FAILURE_DOMAIN_KEYS:
            problems[field] = ["Unknown field."]
        elif key == "offline":
            if not isinstance(item, bool):
                problems[field] = ["true or false."]
            else:
                out[key] = item
        elif key == "site":
            if item is not None and item not in SITES:
                problems[field] = ["onsite, offsite or unknown."]
            elif item is not None:
                out[key] = item
        elif item is not None:
            limit = {"hardware_group": 100, "provider_account": 100, "region": 64, "notes": 500}[key]
            if not isinstance(item, str) or len(item.strip()) > limit:
                problems[field] = [f"Text of at most {limit} characters."]
            elif item.strip():
                out[key] = item.strip()
    if problems:
        raise ValidationFailed(problems)
    return out


def _validate_numbers(immutable_days: Any, quota_bytes: Any) -> None:
    problems: dict[str, list[str]] = {}
    if immutable_days is not None and (
        isinstance(immutable_days, bool)
        or not isinstance(immutable_days, int)
        or not 1 <= immutable_days <= 36500
    ):
        problems["immutable_days"] = ["Days between 1 and 36500, or null."]
    if quota_bytes is not None and (
        isinstance(quota_bytes, bool) or not isinstance(quota_bytes, int) or quota_bytes < 1
    ):
        problems["quota_bytes"] = ["A positive number of bytes, or null."]
    if problems:
        raise ValidationFailed(problems)


def _nested(a: str, b: str) -> bool:
    a, b = a.strip("/"), b.strip("/")
    return a == b or a.startswith(b + "/") or b.startswith(a + "/")


def _like(prefix: str) -> str:
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "/%"


def _prefix_conflict(
    db: Session, location_id: uuid.UUID, prefix: str, *, exclude: uuid.UUID | None
) -> str | None:
    """Why ``prefix`` can't hold a repository on this location (another destination's prefix, or files Sonara
    stores there), or None."""
    query = select(VaultDestination).where(VaultDestination.storage_location_id == location_id)
    if exclude is not None:
        query = query.where(VaultDestination.id != exclude)
    for other in db.scalars(query):
        if _nested(other.prefix, prefix):
            return f"The destination “{other.name}” already uses this folder or one around it."
    like = _like(prefix)
    keyed = (
        (
            MediaAssetLocation.location_id,
            MediaAssetLocation.object_key,
            MediaAssetLocation.state != "deleted",
        ),
        (BackupRecord.storage_location_id, BackupRecord.object_key, None),
        (DuplicateBackup.storage_location_id, DuplicateBackup.object_key, None),
        (AudioBackup.location_id, AudioBackup.object_key, None),
        (Artwork.storage_location_id, Artwork.storage_path, None),
        (VideoFile.storage_location_id, VideoFile.relative_path, None),
    )
    for location_column, key_column, extra in keyed:
        conditions = [
            location_column == location_id,
            or_(key_column == prefix, key_column.like(like, escape="\\")),
        ]
        if extra is not None:
            conditions.append(extra)
        if db.scalar(select(literal(1)).where(*conditions).limit(1)) is not None:
            return "Sonara already stores media, backups or archives in this folder of the location."
    return None


def is_empty(db: Session, destination: VaultDestination) -> bool:
    """Whether Sonara has recorded nothing on the destination yet (no point copies, no objects)."""
    copies = db.scalar(select(literal(1)).where(VaultPointCopy.destination_id == destination.id,
                                                VaultPointCopy.state != "deleted").limit(1))  # fmt: skip
    objects = db.scalar(select(literal(1)).where(VaultObject.destination_id == destination.id,
                                                 VaultObject.state != "deleted").limit(1))  # fmt: skip
    return copies is None and objects is None


# --- repository ---------------------------------------------------------------------------------------------------


def _store_error(exc: Exception) -> Conflict:
    return Conflict(
        f"The destination couldn't be reached: {exc}", details={"reason": "destination_unreachable"}
    )


def _key_ids(db: Session, destination: VaultDestination) -> list[str]:
    key = db.get(VaultKey, destination.key_id) if destination.key_id else None
    return [key.key_id] if key is not None and destination.encryption == "age" else []


def ensure_repository(db: Session, destination: VaultDestination, *, store: Any = None) -> Any:
    """Write the repository header (and the key files when encrypted) if they aren't there yet; returns the header.
    Raises store and repository errors."""
    from sonara.services.migrate.instance import instance_id
    from sonara.services.vault import keys, repository
    from sonara.services.vault.store import open_store

    store = store if store is not None else open_store(db, destination)
    header = repository.init_repository(store, repository_id=destination.repository_id,
                                        encrypted=destination.encryption == "age", instance_id=instance_id(db),
                                        key_ids=_key_ids(db, destination))  # fmt: skip
    if destination.encryption == "age" and destination.key_id:
        key = db.get(VaultKey, destination.key_id)
        if key is not None:
            keys.publish_key_files(db, key, [destination])
    return header


def _adopt_or_check_empty(db: Session, destination: VaultDestination, store: Any) -> dict[str, Any] | None:
    """Before the first write: adopt a Sonara Vault repository found at the prefix (same encryption), refuse anything
    else stored there. Returns what adopting registered, or None when the prefix was empty."""
    from sonara.services.vault import repository
    from sonara.services.vault.store import StoreError

    try:
        header = repository.read_header(store)
    except (repository.RepositoryNewer, repository.NotARepository) as exc:
        raise Conflict(str(exc), details={"reason": "prefix_in_use"}) from None
    except StoreError as exc:
        raise _store_error(exc) from None
    if header is None:
        try:
            found = next(iter(store.list("")), None)
        except StoreError as exc:
            raise _store_error(exc) from None
        if found is not None:
            raise Conflict("This folder already holds other files. Choose an empty folder (prefix) for the "
                           "repository.", details={"reason": "prefix_in_use"})  # fmt: skip
        return None
    if header.encrypted != (destination.encryption == "age"):
        raise Conflict("This folder holds a Sonara Vault repository that is "
                       f"{'encrypted' if header.encrypted else 'not encrypted'}; set encryption the same way to use "
                       "it.", details={"reason": "repository_mismatch"})  # fmt: skip
    repository_id = uuid.UUID(header.repository_id)
    other = db.scalar(select(VaultDestination.name).where(VaultDestination.repository_id == repository_id,
                                                          VaultDestination.id != destination.id))  # fmt: skip
    if other is not None:
        raise Conflict(f"This repository is already the destination “{other}”.",
                       details={"reason": "repository_in_use"})  # fmt: skip
    destination.repository_id = repository_id
    db.flush()
    try:
        return dict(repository.sync_from_destination(db, destination, store=store))
    except Exception:
        logger.warning("registering the points of an adopted Vault repository failed", exc_info=True)
        return {"error": "The repository's points couldn't all be read."}


def _rewrite_header(db: Session, destination: VaultDestination, store: Any) -> None:
    """Encryption switched on or off while the destination is empty: rewrite our own header with the new scheme
    (only the header and key files may be there; anything else is refused)."""
    from sonara.services.migrate.instance import instance_id
    from sonara.services.vault import repository

    header = repository.read_header(store)
    if header is None:
        _adopt_or_check_empty(db, destination, store)
        return
    if header.repository_id != str(destination.repository_id):
        raise Conflict(
            "This folder holds another Sonara Vault repository.", details={"reason": "prefix_in_use"}
        )
    for item in store.list(""):
        if item.name != repository.HEADER and not item.name.startswith(("keys/", PROBE_PREFIX)):
            raise Conflict("The repository already holds data; its encryption can't change.",
                           details={"reason": "not_empty"})  # fmt: skip
    encrypted = destination.encryption == "age"
    repository.write_header(store, repository.Header(
        repository_id=str(destination.repository_id), created_at=header.created_at, instance_id=instance_id(db),
        scheme="age" if encrypted else "none", naming="hmac-sha256" if encrypted else "sha256",
        keys=_key_ids(db, destination)))  # fmt: skip


# --- create, update, delete -----------------------------------------------------------------------------------------


def _usable_location(db: Session, location_id: uuid.UUID) -> StorageLocation:
    location = db.get(StorageLocation, location_id)
    if location is None:
        raise ValidationFailed({"storage_location_id": ["Choose a storage location."]})
    if location.purpose == "library":
        raise ValidationFailed({"storage_location_id": ["This location holds a music library; choose a location "
                                                        "for backups."]})  # fmt: skip
    if location.mode == "read_only":
        raise ValidationFailed({"storage_location_id": ["This location is read-only."]})
    if not location.enabled:
        raise ValidationFailed({"storage_location_id": ["Test and enable the location under Storage first."]})
    return location


def _set_encryption(db: Session, destination: VaultDestination, key_ref: str | None) -> VaultKey:
    """Encrypt ``destination`` with the key whose public id (``vk_…``) is ``key_ref``, else the active key."""
    from sonara.services.vault import keys

    key = keys.get_key(db, key_ref) if key_ref is not None else keys.active_key(db)
    if key is None:
        if key_ref is not None:
            raise ValidationFailed({"key_id": ["Unknown key."]})
        raise Conflict("Create an encryption key first.", details={"reason": "no_key"})
    keys.require_usable(key, destination)
    keys.ensure_naming_key(db, destination)
    destination.encryption, destination.key_id = "age", key.id
    db.flush()
    return key


def create_destination(
    db: Session,
    *,
    actor: User,
    name: str,
    storage_location_id: uuid.UUID,
    prefix: str = "sonara-vault",
    encryption: str = "none",
    key_id: str | None = None,
    role_declared: str = "auto",
    failure_domain: dict[str, Any] | None = None,
    immutable_days: int | None = None,
    quota_bytes: int | None = None,
    enabled: bool = True,
    ip_address: str | None = None,
) -> tuple[VaultDestination, dict[str, Any] | None]:
    """A destination on a storage location, its repository written (or an existing one adopted). Returns the
    destination and what adopting registered (None for a new repository)."""
    from sonara.services.vault.store import LocationStore, StoreError, open_store

    name = (name or "").strip()
    if not name or len(name) > 100:
        raise ValidationFailed({"name": ["1 to 100 characters."]})
    if (
        db.scalar(select(VaultDestination.id).where(func.lower(VaultDestination.name) == name.lower()))
        is not None
    ):
        raise Conflict("Another destination has this name.", details={"reason": "name_taken"})
    if encryption not in ENCRYPTION_SCHEMES:
        raise ValidationFailed({"encryption": ["none or age."]})
    if role_declared not in registry.DESTINATION_ROLES:
        raise ValidationFailed({"role_declared": ["auto, local_rollback or independent."]})
    domain = validate_failure_domain(failure_domain)
    _validate_numbers(immutable_days, quota_bytes)
    location = _usable_location(db, storage_location_id)
    prefix = normalize_prefix(prefix)
    conflict = _prefix_conflict(db, location.id, prefix, exclude=None)
    if conflict is not None:
        raise Conflict(conflict, details={"reason": "prefix_overlap"})
    destination = VaultDestination(name=name, kind="location", storage_location_id=location.id, prefix=prefix,
                                   enabled=enabled, encryption="none", role_declared=role_declared,
                                   failure_domain=domain, quota_bytes=quota_bytes, health="unknown",
                                   created_by_id=actor.id)  # fmt: skip
    db.add(destination)
    db.flush()
    if encryption == "age":
        _set_encryption(db, destination, key_id)
    from sonara.services.vault import repository

    try:
        store = open_store(db, destination)
        adopted = _adopt_or_check_empty(db, destination, store)
        destinations_capabilities.refresh(db, destination, store=store)
        if immutable_days is not None:
            _check_immutable(destination, immutable_days)
            destination.immutable_days = immutable_days
            if isinstance(store, LocationStore):
                store.retention = destinations_capabilities.write_retention(destination)
        ensure_repository(db, destination, store=store)
    except StoreError as exc:
        raise _store_error(exc) from None
    except repository.RepositoryError as exc:
        raise Conflict(str(exc), details={"reason": "prefix_in_use"}) from None
    destination.health, destination.last_check_at, destination.last_error = "ok", utcnow(), None
    db.flush()
    audit.record(db, "vault.destination.create", actor=actor, target_type="vault_destination",
                 target_id=destination.id, ip_address=ip_address,
                 details={"name": destination.name, "location": location.name, "encryption": destination.encryption,
                          "adopted": adopted is not None})  # fmt: skip
    return destination, adopted


def _check_immutable(destination: VaultDestination, days: int | None) -> None:
    if days is None:
        return
    if destination.kind != "location" or not destinations_capabilities.object_lock_enabled(destination):
        raise Conflict("Per-object retention needs a bucket with S3 Object Lock enabled; this destination's bucket "
                       "doesn't have it (or it hasn't been detected: test the destination).",
                       details={"reason": "object_lock_unavailable"})  # fmt: skip


UPDATABLE = ("name", "prefix", "enabled", "encryption", "key_id", "role_declared", "failure_domain", "immutable_days",
             "quota_bytes")  # fmt: skip


def update_destination(
    db: Session,
    destination: VaultDestination,
    changes: dict[str, Any],
    *,
    actor: User,
    ip_address: str | None = None,
) -> VaultDestination:
    """Change what may change: the name; the prefix only while nothing is stored; enabled; encryption (switched on or
    off only while nothing is stored; another key any time while encrypted: new objects use it, old ones stay
    readable with the old key); the declared role and failure domain; per-object retention days (needs Object Lock);
    the quota."""
    from sonara.services.vault.store import StoreError, open_store

    unknown = sorted(set(changes) - set(UPDATABLE))
    if unknown:
        raise ValidationFailed({k: ["Can't be changed."] for k in unknown})
    changed: list[str] = []
    builtin = destination.kind == "builtin"
    if "name" in changes:
        name = str(changes["name"] or "").strip()
        if not name or len(name) > 100:
            raise ValidationFailed({"name": ["1 to 100 characters."]})
        taken = db.scalar(select(VaultDestination.id).where(func.lower(VaultDestination.name) == name.lower(),
                                                            VaultDestination.id != destination.id))  # fmt: skip
        if taken is not None:
            raise Conflict("Another destination has this name.", details={"reason": "name_taken"})
        if name != destination.name:
            destination.name = name
            changed.append("name")
    if "role_declared" in changes:
        if builtin:
            raise ValidationFailed({"role_declared": ["The built-in destination is always local rollback."]})
        if changes["role_declared"] not in registry.DESTINATION_ROLES:
            raise ValidationFailed({"role_declared": ["auto, local_rollback or independent."]})
        destination.role_declared = changes["role_declared"]
        changed.append("role_declared")
    if "failure_domain" in changes:
        if builtin:
            raise ValidationFailed({"failure_domain": ["The built-in destination is on this server."]})
        destination.failure_domain = validate_failure_domain(changes["failure_domain"])
        changed.append("failure_domain")
    if "quota_bytes" in changes or "immutable_days" in changes:
        _validate_numbers(changes.get("immutable_days"), changes.get("quota_bytes"))
    if "quota_bytes" in changes:
        destination.quota_bytes = changes["quota_bytes"]
        changed.append("quota_bytes")
    if "immutable_days" in changes:
        _check_immutable(destination, changes["immutable_days"])
        destination.immutable_days = changes["immutable_days"]
        changed.append("immutable_days")
    if "enabled" in changes:
        if not isinstance(changes["enabled"], bool):
            raise ValidationFailed({"enabled": ["true or false."]})
        if not changes["enabled"] and destination.enabled:
            users = [p for p in _policies_using(db, destination) if p.enabled]
            if users:
                raise Conflict("Enabled policies back up to this destination: "
                               f"{', '.join(p.name for p in users)}. Change them first.",
                               details={"reason": "in_use", "policies": [str(p.id) for p in users]})  # fmt: skip
        destination.enabled = changes["enabled"]
        changed.append("enabled")
    empty = is_empty(db, destination)
    if "prefix" in changes and not builtin:
        prefix = normalize_prefix(changes["prefix"])
        if prefix != destination.prefix:
            if not empty:
                raise Conflict("Backups are stored under this prefix; it can't change.",
                               details={"reason": "not_empty"})  # fmt: skip
            assert destination.storage_location_id is not None
            conflict = _prefix_conflict(db, destination.storage_location_id, prefix, exclude=destination.id)
            if conflict is not None:
                raise Conflict(conflict, details={"reason": "prefix_overlap"})
            destination.prefix = prefix
            destination.repository_id = uuid.uuid4()
            changed.append("prefix")
    elif "prefix" in changes and builtin and changes["prefix"] not in (None, destination.prefix):
        raise ValidationFailed({"prefix": ["The built-in destination's folder can't change."]})
    encryption = changes.get("encryption", destination.encryption)
    if encryption not in ENCRYPTION_SCHEMES:
        raise ValidationFailed({"encryption": ["none or age."]})
    current_key = db.get(VaultKey, destination.key_id) if destination.key_id else None
    key_changed = (
        "key_id" in changes and changes["key_id"] is not None
        and changes["key_id"] != (current_key.key_id if current_key is not None else None)
    )  # fmt: skip
    if encryption != destination.encryption:
        if not empty:
            raise Conflict("Backups are stored on this destination; encryption can only be switched on or off while "
                           "it's empty. Add another destination instead.", details={"reason": "not_empty"})  # fmt: skip
        if encryption == "age":
            _set_encryption(db, destination, changes.get("key_id"))
        else:
            destination.encryption, destination.key_id, destination.naming_key_encrypted = "none", None, None
            if _policies_requiring_encryption(db, destination):
                raise Conflict("A policy that requires encryption backs up here.",
                               details={"reason": "encryption_required"})  # fmt: skip
        changed.append("encryption")
    elif key_changed and destination.encryption == "age":
        _set_encryption(db, destination, changes["key_id"])
        changed.append("key_id")
    if {"prefix", "encryption", "key_id"} & set(changed):
        from sonara.services.vault import repository

        try:
            store = open_store(db, destination)
            if "prefix" in changed:
                _adopt_or_check_empty(db, destination, store)
            elif "encryption" in changed:
                _rewrite_header(db, destination, store)
            ensure_repository(db, destination, store=store)
        except StoreError as exc:
            raise _store_error(exc) from None
        except repository.RepositoryError as exc:
            raise Conflict(str(exc), details={"reason": "prefix_in_use"}) from None
    db.flush()
    if changed:
        audit.record(db, "vault.destination.update", actor=actor, target_type="vault_destination",
                     target_id=destination.id, ip_address=ip_address,
                     details={"name": destination.name, "changed": sorted(set(changed))})  # fmt: skip
    return destination


def _policies_using(db: Session, destination: VaultDestination) -> list[VaultPolicy]:
    return list(db.scalars(select(VaultPolicy).where(VaultPolicy.destination_ids.contains([destination.id]))
                           .order_by(VaultPolicy.name)))  # fmt: skip


def _policies_requiring_encryption(db: Session, destination: VaultDestination) -> list[VaultPolicy]:
    return [p for p in _policies_using(db, destination) if p.encryption_required]


def delete_destination(
    db: Session,
    destination: VaultDestination,
    *,
    actor: User,
    forget: bool = False,
    ip_address: str | None = None,
) -> dict[str, int]:
    """Remove a destination. Never deletes anything stored there. Refused for the built-in destination, while a
    policy uses it or a job runs on it, and while copies or objects are recorded unless ``forget``: then only
    Sonara's records of them go (point copies, objects, protected-asset rows); the points stay with their other
    copies. Audited."""
    if destination.kind == "builtin":
        raise Conflict("The built-in destination can't be removed.", details={"reason": "builtin"})
    policies = _policies_using(db, destination)
    if policies:
        raise Conflict(f"Policies back up to this destination: {', '.join(p.name for p in policies)}. Remove it "
                       "from them first.", details={"reason": "in_use", "policies": [str(p.id) for p in policies]})  # fmt: skip
    running = db.scalar(select(literal(1)).where(VaultJob.destination_id == destination.id,
                                                 VaultJob.status.in_(registry.JOB_ACTIVE)).limit(1))  # fmt: skip
    if running is not None:
        raise Conflict("A Vault job is working on this destination.", details={"reason": "job_active"})
    copies = int(db.scalar(select(func.count()).select_from(VaultPointCopy)
                           .where(VaultPointCopy.destination_id == destination.id)) or 0)  # fmt: skip
    objects = int(db.scalar(select(func.count()).select_from(VaultObject)
                            .where(VaultObject.destination_id == destination.id)) or 0)  # fmt: skip
    live = not is_empty(db, destination)
    if live and not forget:
        raise Conflict("Backups are recorded on this destination. Removing it only makes Sonara forget them (nothing "
                       "is deleted there); confirm with forget.",
                       details={"reason": "not_empty", "copies": copies, "objects": objects})  # fmt: skip
    object_ids = select(VaultObject.id).where(VaultObject.destination_id == destination.id)
    held = db.scalar(select(literal(1)).where(or_(
        select(AudioBackup.id).where(AudioBackup.vault_object_id.in_(object_ids)).exists(),
        select(MigrationJournalEntry.id).where(MigrationJournalEntry.vault_object_id.in_(object_ids)).exists()))
    )  # fmt: skip
    if held is not None:
        raise Conflict("Sonara Quality backups or Sonara Migration's undo information are stored only on this "
                       "destination; Sonara can't forget it while they are.",
                       details={"reason": "objects_referenced"})  # fmt: skip
    db.execute(update(VaultJob).where(VaultJob.destination_id == destination.id).values(destination_id=None))
    db.execute(delete(VaultProtectedAsset).where(VaultProtectedAsset.destination_id == destination.id))
    db.execute(delete(VaultPointCopy).where(VaultPointCopy.destination_id == destination.id))
    db.execute(delete(VaultObject).where(VaultObject.destination_id == destination.id))
    alerts.resolve_subject(db, ("destination", str(destination.id)))
    audit.record(db, "vault.destination.delete", actor=actor, target_type="vault_destination", target_id=destination.id,
                 ip_address=ip_address, details={"name": destination.name, "forget": bool(forget), "copies": copies,
                                                 "objects": objects})  # fmt: skip
    db.delete(destination)
    db.flush()
    return {"copies_forgotten": copies, "objects_forgotten": objects}


# --- connection test ------------------------------------------------------------------------------------------------


def _ms(started: float) -> int:
    return int((time.monotonic() - started) * 1000)


def check_connection(
    db: Session, destination: VaultDestination, *, actor: User | None = None
) -> dict[str, Any]:
    """Write a small probe under ``<prefix>/.probe/``, read it back, delete it; report each step's time and error,
    refresh the capabilities (the probe's head shows a bucket's default retention) and write the repository header
    and key files when they're missing. Updates the destination's health; a failure opens the
    ``destination_unavailable`` alert, a success resolves it. Background transfer windows and pauses don't apply
    to the probe (it is a few kilobytes asked for by a person)."""
    from sonara.services.vault.store import StoreError, open_store

    steps: list[dict[str, Any]] = []
    payload = secrets.token_bytes(PROBE_BYTES)
    name = f"{PROBE_PREFIX}{uuid.uuid4().hex}"
    probe_lock: dict[str, Any] | None = None
    ok = True
    error: str | None = None

    def step(label: str, fn: Any) -> Any:
        nonlocal ok, error
        if not ok:
            steps.append({"step": label, "ok": None, "ms": None, "error": None})
            return None
        started = time.monotonic()
        try:
            result = fn()
        except StoreError as exc:  # the store's own messages name no paths, addresses or objects
            ok, error = False, str(exc) or type(exc).__name__
            steps.append({"step": label, "ok": False, "ms": _ms(started), "error": error})
            return None
        except OSError:  # its text holds a local path
            ok, error = False, "A local file couldn't be written or read."
            steps.append({"step": label, "ok": False, "ms": _ms(started), "error": error})
            return None
        except Exception as exc:  # an adapter's own error type
            ok, error = False, _safe_error(exc)
            steps.append({"step": label, "ok": False, "ms": _ms(started), "error": error})
            return None
        steps.append({"step": label, "ok": True, "ms": _ms(started), "error": None})
        return result

    store: Any = step("connect", lambda: open_store(db, destination))
    ops = _ProbeOps(store) if store is not None else None
    written = step("write", lambda: ops.put(name, payload)) if ops is not None else None
    data = step("read", lambda: ops.get(name)) if ops is not None else None
    if ok and data != payload:
        ok, error = False, "The probe read back differs from what was written."
        steps[-1].update({"ok": False, "error": error})
    if ops is not None and written is not None:
        probe_lock = ops.lock(name)
        step("delete", lambda: ops.remove(name, written))
    if ok and store is not None:
        step("repository", lambda: ensure_repository(db, destination, store=store))
    if store is not None:
        try:
            destinations_capabilities.refresh(db, destination, store=store, probe_lock=probe_lock)
        except Exception:
            logger.warning("vault destination capability refresh failed", exc_info=True)
    destination.last_check_at = utcnow()
    subject = ("destination", str(destination.id))
    if ok:
        destination.health, destination.last_error = "ok", None
        alerts.resolve(db, "destination_unavailable", subject)
    else:
        destination.health, destination.last_error = "unavailable", (error or "The test failed.")[:2000]
        alerts.open_alert(db, "destination_unavailable", subject,
                          f"The backup destination “{destination.name}” failed its connection test.")  # fmt: skip
    db.flush()
    if actor is not None:
        audit.record(db, "vault.destination.test", actor=actor, target_type="vault_destination",
                     target_id=destination.id, details={"name": destination.name, "ok": ok})  # fmt: skip
    return {"ok": ok, "steps": steps, "error": error, "health": destination.health,
            "capabilities": destination.capabilities, "immutability": destinations_capabilities.immutability(destination),
            "role": classify(db, destination)}  # fmt: skip


def _safe_error(exc: Exception) -> str:
    from sonara.services.storage.base import StorageError

    if isinstance(exc, StorageError):
        return str(exc)
    return f"Unexpected error ({type(exc).__name__})."


class _ProbeOps:
    """The probe's write, read, lock lookup and delete, straight through the adapter (no transfer windows)."""

    def __init__(self, store: Any) -> None:
        self.store = store
        self.adapter = getattr(store, "adapter", None)

    def put(self, name: str, data: bytes) -> Any:
        if self.adapter is None:
            return self.store.put_bytes(name, data, if_none_match=False)
        from sonara.services.vault import paths

        with paths.scratch("probe") as folder:
            temp = folder / "probe"
            temp.write_bytes(data)
            return self.adapter.write_file(self.store._key(name), temp, if_none_match=False)

    def get(self, name: str) -> bytes:
        if self.adapter is None:
            data: bytes = self.store.get_bytes(name, max_bytes=PROBE_BYTES * 2)
            return data
        stream = self.adapter.open(self.store._key(name))
        try:
            return b"".join(iter(stream))
        finally:
            stream.close()

    def lock(self, name: str) -> dict[str, Any] | None:
        inner = getattr(self.adapter, "inner", self.adapter)
        method = getattr(inner, "object_lock", None)
        if method is None:
            return None
        try:
            found = method(self.store._key(name))
        except Exception:
            return None
        until = found.get("retain_until")
        return {"mode": found.get("mode"), "retain_until": until.isoformat() if until else None}

    def remove(self, name: str, written: Any) -> None:
        if self.adapter is None:
            self.store.delete(name)
            return
        key = self.store._key(name)
        version = getattr(written, "version", None)
        try:
            self.adapter.delete(key, version=version)
        except Exception:
            if version is None:
                raise
            # a locked version (the bucket's default retention): leave a delete marker; the version expires
            self.adapter.delete(key)


# --- descriptions ---------------------------------------------------------------------------------------------------


def usage_by_destination(db: Session) -> dict[uuid.UUID, dict[str, int]]:
    rows = db.execute(select(VaultObject.destination_id, func.count(), func.coalesce(func.sum(
        func.coalesce(VaultObject.stored_size, VaultObject.plaintext_size)), 0))
        .where(VaultObject.state != "deleted").group_by(VaultObject.destination_id))  # fmt: skip
    return {row[0]: {"objects": int(row[1]), "stored_bytes": int(row[2])} for row in rows}


def describe(
    db: Session, destination: VaultDestination, *, usage: dict[str, int] | None = None
) -> dict[str, Any]:
    """A destination for the API: health, usage, role, capabilities, immutability and encryption. No credentials,
    no key material, no object names; the location by id and name."""
    location, provider = _location_and_provider(db, destination)
    key = db.get(VaultKey, destination.key_id) if destination.key_id else None
    if usage is None:
        usage = usage_by_destination(db).get(destination.id, {"objects": 0, "stored_bytes": 0})
    role = classify(db, destination)
    copies = int(db.scalar(select(func.count()).select_from(VaultPointCopy).where(
        VaultPointCopy.destination_id == destination.id, VaultPointCopy.state.in_(("stored", "verified")))) or 0)  # fmt: skip
    caps = destination.capabilities or {}
    return {
        "id": destination.id, "name": destination.name, "kind": destination.kind, "enabled": destination.enabled,
        "storage_location": {"id": location.id, "name": location.name, "provider_kind": provider.kind if provider else None,
                             "flavor": provider.flavor if provider else None} if location is not None else None,
        "prefix": destination.prefix if destination.kind == "location" else None,
        "encryption": destination.encryption,
        "key": {"id": key.id, "label": key.label, "status": key.status} if key is not None else None,
        "role_declared": destination.role_declared, "role": role["role"], "role_label": ROLE_LABELS[role["role"]],
        "role_source": role["source"], "role_reasons": role["reasons"], "role_contradicted": role["contradicted"],
        "failure_domain": destination.failure_domain or {},
        "capabilities": {k: v for k, v in caps.items() if k != "errors"}, "capability_errors": caps.get("errors") or {},
        "immutability": destinations_capabilities.immutability(destination),
        "immutable_days": destination.immutable_days, "quota_bytes": destination.quota_bytes,
        "health": destination.health, "last_check_at": destination.last_check_at, "last_error": destination.last_error,
        "usage": {"stored_bytes": usage["stored_bytes"], "objects": usage["objects"], "points": copies,
                  "quota_bytes": destination.quota_bytes},
        "empty": is_empty(db, destination),
        "created_at": destination.created_at, "updated_at": destination.updated_at,
    }  # fmt: skip


def get(db: Session, destination_id: uuid.UUID) -> VaultDestination:
    destination = db.get(VaultDestination, destination_id)
    if destination is None:
        raise NotFound("Destination not found.")
    return destination
