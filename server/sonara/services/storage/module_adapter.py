"""Storage adapters provided by Sonara modules (contract §12): provider kind ``module``, flavor ``<module id>:<key>``.

A module declares adapters in its manifest's ``storage`` section (with the ``storage:adapter`` permission and the
``storage_integration`` capability) and serves the signed storage calls (``sonara_sdk.storage`` in the SDKs). This
module is Sonara's side: the flavors of usable modules (``GET /storage/flavors``), provider settings and credentials,
and :class:`ModuleStorageAdapter`, registered as the ``module`` kind, so a module adapter needs no other core change.

Calls
    JSON calls (``test``, ``list``, ``head``, ``copy``, ``delete``, ``usage``) and the two byte calls (``read``, a
    streamed answer with ``Content-Range``; ``PUT objects``, a streamed body described by ``X-Sonara-Storage-Request``)
    go through ``services/modules/client.py``, signed with the module's secret. Each carries ``config``: the location's
    settings, credentials included. Nothing here logs it, and module messages are cleaned of secret values before they
    reach errors, health records or notifications.

Keys
    The module sees full object keys (the location's prefix included). The adapter adds the prefix on the way out and
    strips it from what comes back, so callers keep using keys relative to the location like every other adapter.

Settings
    The adapter's ``config_schema`` (the module ``config_schema`` format). Fields marked ``secret`` are kept encrypted
    in the provider's credential (kind ``module``, ``extra_encrypted``); the others are ``provider.options.config``
    (shown in API responses). :func:`prepare_provider`, :func:`check_options` and :func:`prepare_credential` split and
    validate them; a secret value is never accepted in the options.

Availability
    A module that is switched off, paused after repeated failures, unregistered, no longer granted ``storage:adapter``
    or no longer declaring the adapter makes every call raise :class:`ModuleUnavailable`, a ``ProviderUnavailable``
    that opens the location's circuit at once. The location shows as unavailable (``storage.provider_unavailable``,
    one notification) and its files stay where they are: nothing is ever marked missing. :func:`module_changed`
    applies a module's new state to its locations right away (called by the module lifecycle).

Capabilities
    The manifest's capabilities (``list``, ``head``, ``read``, ``range_read``, ``write``, ``delete``,
    ``server_side_copy``, ``usage`` → ``usage_report``) are stored as the provider's ``declared`` capability rows, so
    every process sees them without the module flavor being loaded; connection tests then detect the real ones.
    Modules never make temporary links: streaming from them is always proxied through Sonara.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, ValidationFailed
from sonara.core.ids import uuid7
from sonara.core.timeutil import utcnow
from sonara.models import Module, ModulePermission, StorageCapability, StorageLocation, StorageProvider
from sonara.services.modules import client
from sonara.services.modules import manifest as mf
from sonara.services.storage import config as storage_config
from sonara.services.storage import flavors, health, registry
from sonara.services.storage.base import (
    ALL_CAPABILITIES,
    AccessDenied,
    Capability,
    ChecksumMismatch,
    InvalidKey,
    ListPage,
    NotSupported,
    ObjectArchived,
    ObjectInfo,
    ObjectNotFound,
    PreconditionFailed,
    ProviderUnavailable,
    QuotaExceeded,
    ReadStream,
    StorageAdapter,
    StorageError,
    TestReport,
    Usage,
    validate_key,
)
from sonara.services.storage.credentials import CredentialInput

logger = logging.getLogger("sonara.storage.module_adapter")

KIND = "module"
CHUNK = 1024 * 1024
MAX_DELIMITED_PAGES = 20  # a browse listing (delimiter emulated) reads at most this many pages of 1000
# manifest capability -> adapter capability
CAPABILITIES: dict[str, Capability] = {
    "list": Capability.LIST,
    "head": Capability.HEAD,
    "read": Capability.READ,
    "range_read": Capability.RANGE_READ,
    "write": Capability.WRITE,
    "delete": Capability.DELETE,
    "server_side_copy": Capability.SERVER_SIDE_COPY,
    "usage": Capability.USAGE_REPORT,
}
_EPOCH = datetime.fromtimestamp(0, UTC)


class ModuleUnavailable(ProviderUnavailable):
    """The module behind a location can't be used now (switched off, paused, not allowed, gone): fail fast and open
    the location's circuit at once (``health.record_failure``)."""

    open_circuit = True


# --- the module's declaration --------------------------------------------------------------------------------------


def split_flavor(flavor: str) -> tuple[str, str]:
    """``<module id>:<key>`` → ``(module id, key)``."""
    module_id, _, key = flavor.rpartition(":")
    return module_id, key


def provider_spec(module: Module | None, key: str) -> dict[str, Any] | None:
    """The manifest's ``storage.providers`` entry ``key`` of ``module`` (None when it doesn't declare it)."""
    if module is None:
        return None
    storage = (module.manifest or {}).get("storage") or {}
    for spec in storage.get("providers") or []:
        if isinstance(spec, dict) and spec.get("key") == key:
            return spec
    return None


def declared_capabilities(spec: dict[str, Any]) -> frozenset[Capability]:
    return frozenset(CAPABILITIES[c] for c in spec.get("capabilities") or [] if c in CAPABILITIES)


def _granted(db: Session, module_id: str) -> bool:
    status = db.scalar(select(ModulePermission.status).where(ModulePermission.module_id == module_id,
                                                             ModulePermission.permission == mf.STORAGE_PERMISSION))  # fmt: skip
    return status == "granted"


def unusable(db: Session, module: Module | None, key: str) -> str | None:
    """Why the module's adapter ``key`` can't be used now (None: it can). Pauses are checked on every call."""
    if module is None:
        return "The module that provided this storage adapter isn't registered any more."
    if module.status != "enabled":
        return f"The module “{module.name}” is switched off."
    if module.runtime == "static" or not module.entrypoint:
        return f"The module “{module.name}” has no service to call."
    if provider_spec(module, key) is None or mf.STORAGE_CAPABILITY not in (module.capabilities or []):
        return f"The module “{module.name}” no longer provides this storage adapter."
    if not _granted(db, module.id):
        return f"The module “{module.name}” isn't allowed to act as a storage adapter (storage:adapter isn't granted)."
    return None


# --- flavors -------------------------------------------------------------------------------------------------------


def _field(key: str, spec: dict[str, Any]) -> flavors.FormField:
    secret = bool(spec.get("secret"))
    enum = spec.get("enum")
    kind: flavors.FieldType
    options = None
    if secret:
        kind = "secret"
    elif enum:
        kind, options = "select", tuple((str(v), str(v)) for v in enum)
    elif spec.get("type") == "boolean":
        kind = "boolean"
    elif spec.get("type") in ("integer", "number"):
        kind = "number"
    else:
        kind = "string"
    default = spec.get("default")
    return flavors.FormField(key, str(spec.get("title") or key), kind, required=bool(spec.get("required")),
                             placeholder=str(default) if default is not None and not secret else None,
                             help=spec.get("description") or ("Stored encrypted. Sonara never shows it again."
                                                              if secret else None),
                             options=options, target="credential" if secret else "options")  # fmt: skip


def flavor_of(module: Module, spec: dict[str, Any]) -> flavors.Flavor:
    caps = declared_capabilities(spec)
    notes = [f"Provided by the module “{module.name}” ({module.id} {module.version}).",
             "Streaming always goes through Sonara: modules don't make temporary links.",
             "Settings marked secret are stored encrypted and sent to the module with every storage call."]  # fmt: skip
    limit = int(spec.get("max_object_mb") or 0)
    if limit:
        notes.append(f"Files larger than {limit} MB can't be stored here.")
    if Capability.WRITE not in caps:
        notes.append("This adapter only reads: use it for read-only locations.")
    schema = spec.get("config_schema") or {}
    return flavors.Flavor(KIND, f"{module.id}:{spec['key']}", str(spec.get("name") or spec["key"]),
                          str(spec.get("description") or ""),
                          fields=tuple(_field(k, v) for k, v in schema.items() if isinstance(v, dict)),
                          capabilities=caps, notes=tuple(notes), module={"id": module.id, "name": module.name})  # fmt: skip


def usable_modules(db: Session) -> list[Module]:
    """Enabled modules granted ``storage:adapter`` that declare storage providers."""
    rows = db.scalars(select(Module).join(ModulePermission, ModulePermission.module_id == Module.id)
                      .where(Module.status == "enabled", ModulePermission.permission == mf.STORAGE_PERMISSION,
                             ModulePermission.status == "granted").order_by(Module.name))  # fmt: skip
    return [m for m in rows if mf.STORAGE_CAPABILITY in (m.capabilities or []) and m.entrypoint
            and ((m.manifest or {}).get("storage") or {}).get("providers")]  # fmt: skip


def module_flavors(db: Session) -> list[flavors.Flavor]:
    out = []
    for module in usable_modules(db):
        for spec in (module.manifest.get("storage") or {}).get("providers") or []:
            if isinstance(spec, dict) and spec.get("key"):
                out.append(flavor_of(module, spec))
    return out


def _loader(db: Session | None) -> list[flavors.Flavor]:
    if db is not None:
        return module_flavors(db)
    from sonara.db.session import session_scope

    with session_scope() as own:
        return module_flavors(own)


# --- provider settings and credentials ----------------------------------------------------------------------------


def _schema_of(db: Session, flavor: str) -> tuple[Module, dict[str, Any]]:
    module_id, key = split_flavor(flavor)
    module = db.get(Module, module_id) if module_id else None
    spec = provider_spec(module, key)
    if module is None or spec is None:
        raise ValidationFailed({"flavor": ["this module's storage adapter isn't available"]})
    return module, spec


def _unknown(
    values: dict[str, Any], schema: dict[str, Any], where: str, errors: dict[str, list[str]]
) -> None:
    for key in values:
        if key not in schema:
            # the key is named only when it looks like a setting name: never echo arbitrary input
            name = f"{where}.{key}" if isinstance(key, str) and re.fullmatch(mf.CONFIG_KEY, key) else where
            errors.setdefault(name, []).append("isn't a setting of this adapter")


def _check(
    schema: dict[str, Any], values: dict[str, Any], *, secret: bool, errors: dict[str, list[str]]
) -> None:
    from sonara.services.modules.service import check_value

    where = "credential.values" if secret else "options.config"
    for key, field in schema.items():
        if not isinstance(field, dict) or bool(field.get("secret")) != secret:
            continue
        value = values.get(key, field.get("default"))
        if secret and value == "":
            value = None
        problem = check_value(field, value)
        if problem:
            errors.setdefault(f"{where}.{key}", []).append(problem)


def prepare_provider(
    db: Session, provider: StorageProvider, credential: CredentialInput | None
) -> CredentialInput | None:
    """Split and validate a module provider's settings (create, and ``POST /storage/test``).

    Non-secret values belong in ``options.config``; secret ones in the credential (``{kind: "module", values}``).
    Non-secret values sent in the credential are moved to ``options.config``; a secret value in the options is
    refused (options appear in responses). Returns the credential to store: the secret values only (or None)."""
    module, spec = _schema_of(db, provider.flavor)
    provider.module_id = module.id
    if credential is not None and credential.kind not in ("module", "none"):
        raise ValidationFailed({"credential.kind": ["must be module or none"]})
    schema: dict[str, Any] = spec.get("config_schema") or {}
    secret_keys = {k for k, f in schema.items() if isinstance(f, dict) and f.get("secret")}
    options = dict(provider.options or {})
    config: dict[str, Any] = dict(options.get("config") or {})
    values: dict[str, Any] = (
        dict(credential.values) if credential is not None and credential.kind == "module" else {}
    )
    errors: dict[str, list[str]] = {}
    _unknown(config, schema, "options.config", errors)
    _unknown(values, schema, "credential.values", errors)
    if any(k in secret_keys for k in config):
        errors.setdefault("options.config", []).append(
            "holds a secret setting: send secret settings as the credential"
        )
    if errors:
        raise ValidationFailed(errors)
    config = {**{k: v for k, v in values.items() if k not in secret_keys}, **config}
    secrets = {k: v for k, v in values.items() if k in secret_keys}
    _check(schema, config, secret=False, errors=errors)
    _check(schema, secrets, secret=True, errors=errors)
    if errors:
        raise ValidationFailed(errors)
    if config or "config" in options:
        options["config"] = config
    provider.options = options
    if not secrets and (credential is None or credential.kind == "none"):
        return credential
    return CredentialInput(
        kind="module", label=credential.label if credential is not None else "", values=secrets
    )


def check_options(db: Session, provider: StorageProvider, options: dict[str, Any]) -> None:
    """``PATCH /storage/providers/{id}`` of a module provider: ``options.config`` holds known, non-secret settings
    with valid values (secret ones change with a new credential)."""
    _module, spec = _schema_of(db, provider.flavor)
    schema: dict[str, Any] = spec.get("config_schema") or {}
    config = dict(options.get("config") or {})
    errors: dict[str, list[str]] = {}
    _unknown(config, schema, "options.config", errors)
    if any(isinstance(schema.get(k), dict) and schema[k].get("secret") for k in config):
        errors.setdefault("options.config", []).append(
            "holds a secret setting: add a new credential to change it"
        )
    if not errors:
        _check(schema, config, secret=False, errors=errors)
    if errors:
        raise ValidationFailed(errors)


def prepare_credential(
    db: Session, provider: StorageProvider, spec_input: CredentialInput
) -> CredentialInput:
    """``POST /storage/providers/{id}/credentials`` of a module provider: only the secret settings, all of them valid."""
    if spec_input.kind != "module":
        return spec_input
    _module, spec = _schema_of(db, provider.flavor)
    schema: dict[str, Any] = spec.get("config_schema") or {}
    values = dict(spec_input.values)
    errors: dict[str, list[str]] = {}
    _unknown(values, schema, "credential.values", errors)
    if any(isinstance(schema.get(k), dict) and not schema[k].get("secret") for k in values):
        errors.setdefault("credential.values", []).append(
            "only secret settings go in a credential; change the others on the provider"
        )
    if not errors:
        _check(schema, values, secret=True, errors=errors)
    if errors:
        raise ValidationFailed(errors)
    return CredentialInput(kind="module", label=spec_input.label, values=values)


def sync_declared(db: Session, provider: StorageProvider) -> None:
    """Store the module's declared capabilities as the provider's ``declared`` rows (overrides are kept)."""
    if provider.id is None or provider.kind != KIND:
        return
    module_id, key = split_flavor(provider.flavor)
    spec = provider_spec(db.get(Module, provider.module_id or module_id), key)
    if spec is None:
        return  # the module no longer declares it: keep what was declared (the location is unavailable anyway)
    caps = declared_capabilities(spec)
    now = utcnow()
    for name in ALL_CAPABILITIES:
        stmt = insert(StorageCapability).values(id=uuid7(), provider_id=provider.id, location_id=None, capability=name,
                                                supported=Capability(name) in caps, source="declared", checked_at=now)  # fmt: skip
        stmt = stmt.on_conflict_do_update(constraint="uq_storage_capabilities_scope",
                                          set_={"supported": stmt.excluded.supported, "checked_at": now},
                                          where=StorageCapability.source == "declared")  # fmt: skip
        db.execute(stmt)


# --- module lifecycle ----------------------------------------------------------------------------------------------


def providers_of(db: Session, module_id: str) -> list[StorageProvider]:
    return list(db.scalars(select(StorageProvider).where(StorageProvider.kind == KIND,
                                                         StorageProvider.module_id == module_id)))  # fmt: skip


def refuse_removal(db: Session, module: Module) -> None:
    """A module whose storage adapters are used by providers can't be removed (their files would be unreachable)."""
    used = providers_of(db, module.id)
    if used:
        names = ", ".join(sorted(p.name for p in used)[:5])
        raise Conflict(f"Storage providers use this module's storage adapters ({names}). Move the files elsewhere "
                       "and delete those providers first, or switch the module off instead.",
                       details={"storage_providers": [str(p.id) for p in used]})  # fmt: skip


def module_changed(db: Session, module_id: str) -> int:
    """Apply a module's new state (enabled, disabled, permissions decided, updated) to its storage locations: declared
    capabilities follow the manifest; when the module can't be used, each enabled location is probed now, which fails
    without contacting anything and opens its circuit (unavailable, one notification); when it can, the locations are
    probed by the next ``storage.health`` run. Returns the locations marked unavailable."""
    module = db.get(Module, module_id)
    marked = 0
    for provider in providers_of(db, module_id):
        sync_declared(db, provider)
        reason = unusable(db, module, split_flavor(provider.flavor)[1])
        for loc in db.scalars(select(StorageLocation).where(StorageLocation.provider_id == provider.id,
                                                            StorageLocation.enabled.is_(True))):  # fmt: skip
            if reason is not None:
                if not health.probe_location(db, loc):
                    marked += 1
            else:
                loc.next_probe_at = utcnow()
    db.flush()
    return marked


# --- the adapter ---------------------------------------------------------------------------------------------------


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


def _parse_time(value: Any) -> datetime:
    if not isinstance(value, str) or not value:
        return _EPOCH  # stable, so a listing never looks modified because the module didn't say
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return _EPOCH
    return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)


def _etag(value: Any) -> str | None:
    if not value:
        return None
    text = str(value).strip()
    text = text.removeprefix("W/").strip('"')
    return text[:200] or None


class ModuleStorageAdapter(StorageAdapter):
    """A location on a module's storage adapter. Holds no database session (streaming threads use it)."""

    kind = KIND

    def __init__(
        self,
        *,
        target: client.Target | None,
        provider_key: str,
        config: dict[str, Any],
        secrets: Iterable[str],
        prefix: str,
        capabilities: frozenset[Capability],
        read_only: bool,
        location_id: uuid.UUID | None,
        provider_id: uuid.UUID | None,
        unavailable: str | None = None,
        connect_timeout_s: float = 5,
        read_timeout_s: float = 30,
        max_attempts: int = 3,
        backoff_base_ms: int = 200,
        max_object_bytes: int | None = None,
        staging_dir: Path | None = None,
    ) -> None:
        self.target = target
        self.provider_key = provider_key
        self.config = config
        self._secrets = sorted(
            {s for s in secrets if isinstance(s, str) and len(s) >= 4}, key=len, reverse=True
        )
        self.prefix = prefix
        self.capabilities = capabilities
        self.read_only = read_only
        self.location_id = location_id
        self.provider_id = provider_id
        self.unavailable = unavailable
        self.timeout = httpx.Timeout(float(read_timeout_s), connect=float(connect_timeout_s))
        self.max_attempts = max(1, int(max_attempts))
        self.backoff_s = max(0, int(backoff_base_ms)) / 1000
        self.max_object_bytes = max_object_bytes
        self.staging_dir = staging_dir

    def __repr__(self) -> str:  # never the configuration (it holds credentials)
        module = self.target.module_id if self.target else None
        return f"ModuleStorageAdapter(module={module!r}, provider={self.provider_key!r}, location={self.location_id})"

    @property
    def module_name(self) -> str:
        return self.target.name if self.target is not None else "The module"

    # --- helpers --------------------------------------------------------------------------------------------------

    def _ready(self) -> client.Target:
        if self.unavailable is not None or self.target is None:
            raise ModuleUnavailable(
                self.unavailable or "The module isn't available.", location_id=self.location_id
            )
        if client.paused(self.target.module_id):
            raise ModuleUnavailable(f"The module “{self.target.name}” failed repeatedly and is paused for a minute.",
                                    location_id=self.location_id)  # fmt: skip
        return self.target

    def _full(self, key: str) -> str:
        return self.prefix + validate_key(key, prefix=self.prefix)

    def _rel(self, full: str) -> str:
        return full[len(self.prefix) :] if full.startswith(self.prefix) else full

    def redact(self, text: str) -> str:
        """``text`` without any secret value of the configuration (module messages reach errors and health)."""
        for secret in self._secrets:
            text = text.replace(secret, "***")
        return text[:300]

    def _error(self, status: int, data: dict[str, Any], *, what: str) -> StorageError:
        code = str(data.get("error") or "")
        message = self.redact(str(data.get("message") or "")).strip()
        said = f" ({message})" if message else ""
        loc, name = self.location_id, self.module_name
        if code == "not_found" or (status == 404 and not code):
            return ObjectNotFound("The object doesn't exist.", location_id=loc)
        if code == "bad_signature" or status == 401:
            return AccessDenied(f"{name} refused Sonara's signature: the module's secret doesn't match. Check its "
                                "connection details.", location_id=loc)  # fmt: skip
        if code == "access_denied" or status == 403:
            return AccessDenied(f"The storage service refused the {what}{said}. Check the adapter's settings.",
                                location_id=loc)  # fmt: skip
        if code == "archived":
            return ObjectArchived("The object is archived; restore it first.", location_id=loc)
        if code in ("checksum_mismatch", "size_mismatch"):
            return ChecksumMismatch(f"The module refused the upload: its size or SHA-256 didn't match{said}.",
                                    location_id=loc)  # fmt: skip
        if code == "invalid_key":
            return InvalidKey(f"The module refused the object key{said}.", location_id=loc)
        if code == "precondition_failed" or status == 412:
            return PreconditionFailed(f"The storage service refused the change{said}.", location_id=loc)
        if code == "invalid_range" or status == 416:
            return PreconditionFailed("The requested range isn't inside the object.", location_id=loc)
        if code == "too_large" or status == 413:
            return QuotaExceeded(
                f"The object is larger than {name}'s storage adapter accepts.", location_id=loc
            )
        if code == "quota_exceeded" or status == 507:
            return QuotaExceeded(f"The storage service has no space left{said}.", location_id=loc)
        if code in ("not_supported", "method_not_allowed") or status in (405, 501):
            return NotSupported(f"{name}'s storage adapter doesn't support this{said}.", location_id=loc)
        if code in ("unavailable", "error") or status >= 500 or status == 429:
            return ProviderUnavailable(f"The storage service is having trouble{said}.", location_id=loc)
        return StorageError(f"{name} refused the {what}{said}.", location_id=loc)

    def _call(self, operation: str, body: dict[str, Any], *, what: str, retry: bool = True) -> dict[str, Any]:
        target = self._ready()
        payload = {"config": self.config, **body}
        for attempt in range(1, self.max_attempts + 1):
            try:
                status, data = client.storage_json(
                    target, self.provider_key, operation, payload, timeout=self.timeout
                )
            except client.ModuleCallError as exc:
                error: StorageError = ProviderUnavailable(exc.message, location_id=self.location_id)
            else:
                if status < 400:
                    return data
                error = self._error(status, data, what=what)
            if not (retry and error.transient and attempt < self.max_attempts):
                raise error
            _sleep(self.backoff_s * 2 ** (attempt - 1))
        raise ProviderUnavailable(
            "The module didn't answer.", location_id=self.location_id
        )  # pragma: no cover

    def _object(self, data: Any) -> ObjectInfo:
        if not isinstance(data, dict):
            raise ProviderUnavailable(
                f"{self.module_name} sent an object Sonara can't read.", location_id=self.location_id
            )
        key, size = data.get("key"), data.get("size")
        if (
            not isinstance(key, str)
            or not key
            or not isinstance(size, int)
            or isinstance(size, bool)
            or size < 0
        ):
            raise ProviderUnavailable(
                f"{self.module_name} sent an object Sonara can't read.", location_id=self.location_id
            )
        version = data.get("version")
        storage_class = data.get("storage_class")
        return ObjectInfo(key=self._rel(key), size=size, last_modified=_parse_time(data.get("last_modified")),
                          etag=_etag(data.get("etag")), version=str(version)[:200] if version else None,
                          storage_class=str(storage_class)[:64] if storage_class else None,
                          archived=data.get("archived") is True)  # fmt: skip

    def _check_size(self, size: int) -> None:
        if self.max_object_bytes and size > self.max_object_bytes:
            raise QuotaExceeded(f"The file is larger than the {self.max_object_bytes // (1024 * 1024)} MB "
                                f"{self.module_name}'s storage adapter accepts.", location_id=self.location_id)  # fmt: skip

    # --- reading --------------------------------------------------------------------------------------------------

    def list(
        self, prefix: str = "", *, cursor: str | None = None, limit: int = 1000, delimiter: str | None = None
    ) -> ListPage:
        if prefix and (
            prefix.startswith("/") or any(ord(c) < 0x20 for c in prefix) or ".." in prefix.split("/")
        ):
            raise InvalidKey("The prefix must be a relative path.", location_id=self.location_id)
        if delimiter:
            return self._list_delimited(prefix, cursor, limit, delimiter)
        data = self._call("list", {"prefix": self.prefix + prefix, "cursor": cursor,
                                   "limit": max(1, min(int(limit), client.STORAGE_MAX_LIST))}, what="listing")  # fmt: skip
        objects = []
        for item in data.get("objects") or []:
            if not isinstance(item, dict) or not str(item.get("key") or "").startswith(self.prefix + prefix):
                continue  # never anything outside the location (or the asked prefix)
            try:
                info = self._object(item)
            except ProviderUnavailable:
                logger.debug("module listing entry skipped", extra={"location_id": str(self.location_id)})
                continue
            if not info.key.endswith("/"):
                objects.append(info)
        next_cursor = data.get("cursor")
        return ListPage(objects=objects, cursor=str(next_cursor) if next_cursor else None)

    def _list_delimited(self, prefix: str, cursor: str | None, limit: int, delimiter: str) -> ListPage:
        """One level below ``prefix`` (browse): the protocol lists every object at any depth, so folders are made
        from the keys, reading pages until ``limit`` entries (or :data:`MAX_DELIMITED_PAGES` pages)."""
        objects: list[ObjectInfo] = []
        folders: list[str] = []
        next_cursor, pages = cursor, 0
        while True:
            page = self.list(prefix, cursor=next_cursor, limit=client.STORAGE_MAX_LIST)
            for info in page.objects:
                head, sep, _ = info.key[len(prefix) :].partition(delimiter)
                if sep:
                    folder = prefix + head + delimiter
                    if folder not in folders:
                        folders.append(folder)
                else:
                    objects.append(info)
            next_cursor, pages = page.cursor, pages + 1
            if next_cursor is None or len(objects) + len(folders) >= limit or pages >= MAX_DELIMITED_PAGES:
                return ListPage(objects=objects, cursor=next_cursor, prefixes=folders)

    def head(self, key: str) -> ObjectInfo:
        return self._object(self._call("head", {"key": self._full(key)}, what="lookup"))

    def open(self, key: str, *, start: int = 0, end: int | None = None) -> ReadStream:
        target = self._ready()
        body = {"config": self.config, "key": self._full(key), "start": int(start), "end": end}
        answer = None
        for attempt in range(1, self.max_attempts + 1):
            try:
                answer = client.storage_read(target, self.provider_key, body, timeout=self.timeout)
            except client.ModuleCallError as exc:
                error: StorageError = ProviderUnavailable(exc.message, location_id=self.location_id)
            else:
                if answer.status_code in (200, 206):
                    break
                error = self._failed_read(answer)
                answer = None
            if not (error.transient and attempt < self.max_attempts):
                raise error
            _sleep(self.backoff_s * 2 ** (attempt - 1))
        assert answer is not None
        return self._stream(answer)

    def _failed_read(self, answer: Any) -> StorageError:
        """The error answer of a read: ``{error, message}`` (an unreadable one maps by its status)."""
        try:
            raw = answer.read(client.MAX_BYTES)
        except Exception:
            raw = b""  # the status says enough
        finally:
            answer.close()
        try:
            data = json.loads(raw) if raw else {}
        except ValueError:
            data = {}
        return self._error(answer.status_code, data if isinstance(data, dict) else {}, what="download")

    def _stream(self, answer: Any) -> ReadStream:
        headers = answer.headers
        length_raw = headers.get("content-length")
        if not length_raw or not str(length_raw).isdigit():
            answer.close()
            raise ProviderUnavailable(
                f"{self.module_name} didn't say how long its answer is.", location_id=self.location_id
            )
        length = int(length_raw)
        content_range = headers.get("content-range") if answer.status_code == 206 else None
        total: int | None = length
        if content_range:
            tail = str(content_range).rsplit("/", 1)[-1]
            total = int(tail) if tail.isdigit() else None
        received = 0
        name, loc = self.module_name, self.location_id

        def chunks() -> Iterator[bytes]:
            nonlocal received
            try:
                for chunk in answer.iter_bytes(CHUNK):
                    received += len(chunk)
                    if received > length:
                        raise ProviderUnavailable(
                            f"{name} sent more bytes than it announced.", location_id=loc
                        )
                    yield chunk
            except httpx.HTTPError:
                raise ProviderUnavailable(f"{name} stopped sending the object after {received} of {length} bytes.",
                                          location_id=loc) from None  # fmt: skip
            if received < length:
                raise ProviderUnavailable(f"{name} stopped sending the object after {received} of {length} bytes.",
                                          location_id=loc)  # fmt: skip

        return ReadStream(chunks(), content_length=length, content_range=content_range, total_size=total,
                          etag=_etag(headers.get("etag")), close=answer.close)  # fmt: skip

    # --- writing --------------------------------------------------------------------------------------------------

    def _refuse_existing(self, key: str) -> None:
        """``If-None-Match`` without conditional writes in the protocol: refuse a key that already exists."""
        try:
            self.head(key)
        except ObjectNotFound:
            return
        raise PreconditionFailed("An object with this key already exists.", location_id=self.location_id)

    def _put(self, key: str, body: Callable[[], Iterable[bytes]], *, size: int, digest: bytes,
             replayable: bool) -> ObjectInfo:  # fmt: skip
        target = self._ready()
        header = client.storage_request_header(self.config, self._full(key), size, digest.hex())
        for attempt in range(1, self.max_attempts + 1):
            try:
                status, data = client.storage_write(target, self.provider_key, header, body(), size=size,
                                                    timeout=self.timeout)  # fmt: skip
            except client.ModuleCallError as exc:
                error: StorageError = ProviderUnavailable(exc.message, location_id=self.location_id)
            else:
                if status < 400:
                    return self._object(data)
                error = self._error(status, data, what="upload")
            if not (replayable and error.transient and attempt < self.max_attempts):
                raise error
            _sleep(self.backoff_s * 2 ** (attempt - 1))
        raise ProviderUnavailable(
            "The module didn't answer.", location_id=self.location_id
        )  # pragma: no cover

    def write_file(self, key: str, path: Path, *, content_type: str | None = None, sha256: bytes | None = None,
                   storage_class: str | None = None, if_none_match: bool = False) -> ObjectInfo:  # fmt: skip
        self.check_writable()
        self.require(Capability.WRITE)
        size = path.stat().st_size
        self._check_size(size)
        digest = sha256 or _sha256_file(path)
        if if_none_match:
            self._refuse_existing(key)

        def body() -> Iterator[bytes]:
            with path.open("rb") as fh:
                while chunk := fh.read(CHUNK):
                    yield chunk

        return self._put(key, body, size=size, digest=digest, replayable=True)

    def write_stream(self, key: str, chunks: Iterable[bytes], *, size: int | None, content_type: str | None = None,
                     sha256: bytes | None = None, storage_class: str | None = None,
                     if_none_match: bool = False) -> ObjectInfo:  # fmt: skip
        self.check_writable()
        self.require(Capability.WRITE)
        if size is None or sha256 is None:
            # the request header carries the size and SHA-256 up front: spool the bytes to learn them
            spool = (self.staging_dir or storage_config.staging_dir()) / f".module-upload-{uuid.uuid4().hex}"
            spool.parent.mkdir(parents=True, exist_ok=True)
            try:
                digest = hashlib.sha256()
                with spool.open("wb") as out:
                    for chunk in chunks:
                        digest.update(chunk)
                        out.write(chunk)
                if sha256 is not None and digest.digest() != sha256:
                    raise ChecksumMismatch(
                        "The bytes don't match the expected SHA-256.", location_id=self.location_id
                    )
                return self.write_file(key, spool, content_type=content_type, sha256=digest.digest(),
                                       if_none_match=if_none_match)  # fmt: skip
            finally:
                spool.unlink(missing_ok=True)
        self._check_size(size)
        if if_none_match:
            self._refuse_existing(key)
        return self._put(key, lambda: chunks, size=size, digest=sha256, replayable=False)

    def copy(self, src_key: str, dest_key: str, *, src: StorageAdapter | None = None) -> ObjectInfo:
        self.check_writable()
        source: StorageAdapter = getattr(src, "inner", src) if src is not None else self
        same = (isinstance(source, ModuleStorageAdapter) and source.provider_id == self.provider_id
                and source.provider_key == self.provider_key)  # fmt: skip
        if same and self.supports(Capability.SERVER_SIDE_COPY):
            assert isinstance(source, ModuleStorageAdapter)
            data = self._call("copy", {"source_key": source._full(src_key), "dest_key": self._full(dest_key)},
                              what="copy")  # fmt: skip
            return self._object(data)
        if src is None:
            raise NotSupported("Server-side copy isn't supported here.", location_id=self.location_id)
        stream = src.open(src_key)
        try:
            return self.write_stream(dest_key, stream, size=stream.content_length)
        finally:
            stream.close()

    def delete(self, key: str, *, version: str | None = None) -> None:
        self.check_writable()
        self.require(Capability.DELETE)
        self._call("delete", {"key": self._full(key)}, what="delete")

    def usage(self) -> Usage | None:
        if not self.supports(Capability.USAGE_REPORT):
            return None
        data = self._call("usage", {}, what="usage report")
        used, count = data.get("used_bytes"), data.get("object_count")
        if not isinstance(used, int) or isinstance(used, bool) or used < 0:
            raise ProviderUnavailable(f"{self.module_name} sent a usage report Sonara can't read.",
                                      location_id=self.location_id)  # fmt: skip
        return Usage(
            used_bytes=used,
            object_count=count if isinstance(count, int) and not isinstance(count, bool) else None,
        )

    # --- connection test --------------------------------------------------------------------------------------------

    def test(self) -> TestReport:
        """The module's own check of the settings first, then the usual probes through the protocol."""
        report = TestReport()
        started = time.monotonic()
        with report.step("module", "Ask the module to check the settings") as step:
            data = self._call("test", {"prefix": self.prefix}, what="test", retry=False)
            detail = self.redact(str(data.get("detail") or "")).strip()
            caps = data.get("capabilities")
            if isinstance(caps, dict):
                for name, value in caps.items():
                    if name in CAPABILITIES and isinstance(value, bool):
                        report.capabilities[CAPABILITIES[name].value] = value
            if data.get("ok") is not True:
                raise StorageError(
                    detail or "The module's check of the settings failed.", location_id=self.location_id
                )
            step.detail = detail or None
        if report.problems:
            return report.finish()
        if not self.read_only and not self.supports(Capability.WRITE):
            report.problems.append("This storage adapter can't write: make the location read-only to use it.")
            return report.finish()
        probes = super().test()
        report.steps.extend(probes.steps)
        report.capabilities.update(probes.capabilities)
        report.problems.extend(probes.problems)
        report.warnings.extend(probes.warnings)
        report.latency_ms = int((time.monotonic() - started) * 1000)
        return report.finish()


def _sha256_file(path: Path) -> bytes:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(CHUNK):
            digest.update(chunk)
    return digest.digest()


# --- building ------------------------------------------------------------------------------------------------------


def _factory(ctx: registry.BuildContext) -> StorageAdapter:
    provider = ctx.provider
    module_id, key = split_flavor(provider.flavor)
    module = (
        ctx.db.get(Module, provider.module_id or module_id) if (provider.module_id or module_id) else None
    )
    spec = provider_spec(module, key)
    reason = unusable(ctx.db, module, key)
    config: dict[str, Any] = dict((provider.options or {}).get("config") or {})
    secrets: list[str] = []
    target = None
    if reason is None and module is not None:
        resolved = ctx.credential()
        values = dict(resolved.extra) if resolved is not None and resolved.kind == KIND else {}
        secrets = [v for v in values.values() if isinstance(v, str)]
        config = {**config, **values}
        target = client.Target.of(module)
    limit = int((spec or {}).get("max_object_mb") or 0)
    # saved providers have their declared capabilities as rows (plus what tests detected); unsaved ones (POST
    # /storage/test) take them from the manifest
    capabilities = (
        ctx.capabilities if provider.id is not None or spec is None else declared_capabilities(spec)
    )
    return ModuleStorageAdapter(target=target, provider_key=key, config=config, secrets=secrets,
                                prefix=ctx.location.prefix or "", capabilities=capabilities, read_only=ctx.read_only,
                                location_id=ctx.location.id, provider_id=provider.id, unavailable=reason,
                                connect_timeout_s=provider.connect_timeout_s or 5,
                                read_timeout_s=provider.read_timeout_s or 30, max_attempts=provider.max_attempts or 3,
                                backoff_base_ms=provider.backoff_base_ms if provider.backoff_base_ms is not None else 200,
                                max_object_bytes=limit * 1024 * 1024 if limit else None,
                                staging_dir=storage_config.staging_dir())  # fmt: skip


registry.register_kind(KIND, _factory)
flavors.add_module_loader(_loader)
