"""Module lifecycle: register, review permissions, enable, configure, reload, update, health, disable, unregister.

Nothing is installed or run by Sonara: an administrator starts the module's container (or service) and registers
its manifest here. Enabling creates the module's **service account** — a user that can't sign in and isn't
listed — with a role holding only the Sonara permissions behind the granted module permissions, and an API key
limited to the matching scopes. Its connection details (API key, signing secret, configuration) are pushed to the
module (``POST /sonara/v1/activate``) and can be shown again to copy into the module's environment.

Every request to a module, ``activate`` included, is signed with the module's secret, and the SDKs refuse an
activation they can't verify. So the secret is shared before the first activation, in either direction: the
administrator copies Sonara's secret into the module (``SONARA_MODULE_SECRET``, from the connection details), or
gives Sonara the secret the module was started with (when registering, or with ``set_secret``).
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import re
import secrets
import uuid
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.core.config import get_settings
from sonara.core.crypto import decrypt_secret, encrypt_secret
from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.security import hash_password, new_token
from sonara.core.timeutil import utcnow
from sonara.models import (
    ApiKey,
    Module,
    ModuleConfiguration,
    ModuleEventSubscription,
    ModuleHealthRecord,
    ModulePermission,
    ModuleVersion,
    Permission,
    Role,
    User,
    UserPreferences,
)
from sonara.services import audit, connections, hooks
from sonara.services.modules import client
from sonara.services.modules import manifest as mf

logger = logging.getLogger(__name__)
# A module secret given by an administrator (the one the module was started with): long and random enough.
SECRET = re.compile(r"^[A-Za-z0-9_\-+/=.~]{32,200}$")
SECRET_HINT = (
    "at least 32 characters: letters, digits and - _ + / = . ~ (for example from `openssl rand -base64 32`)"  # noqa: S105
)


# --- manifests ------------------------------------------------------------------------------------------------


def fetch_manifest(url: str) -> dict[str, Any]:
    """Download a manifest (administrators only: private addresses and http are allowed for local modules)."""
    try:
        response = outbound.send("GET", url, allow_private=True, allow_http=True, timeout=10.0, max_bytes=64_000,
                                 headers={"Accept": "application/json"})  # fmt: skip
    except outbound.UnsafeDestination as exc:
        raise ValidationFailed({"manifest_url": [str(exc)]}) from exc
    except Exception as exc:
        raise ValidationFailed({"manifest_url": [f"couldn't download it: {exc.__class__.__name__}"]}) from exc
    if response.status_code != 200:
        raise ValidationFailed({"manifest_url": [f"the address answered HTTP {response.status_code}"]})
    try:
        data = response.json()
    except ValueError as exc:
        raise ValidationFailed({"manifest_url": ["that address doesn't return JSON"]}) from exc
    if not isinstance(data, dict):
        raise ValidationFailed({"manifest_url": ["that address doesn't return a JSON object"]})
    return data


def report(data: dict[str, Any]) -> dict[str, Any]:
    """What an administrator reviews before registering: problems, warnings, permissions, capabilities."""
    manifest = mf.validate(data)
    problems = mf.compatibility(manifest)
    return {
        "manifest": manifest.model_dump(mode="json"),
        "compatible": not problems,
        "problems": problems,
        "warnings": mf.warnings(manifest),
        "permissions": [{"id": p, "description": mf.PERMISSIONS[p][0]} for p in manifest.permissions],
        "capabilities": [{"id": c, "interface": mf.CAPABILITIES[c]} for c in manifest.capabilities],
        "events": manifest.events,
        "network": mf.network(manifest),
        # Sonara Flow: the workflow triggers it can fire and the actions workflows can call
        "automation": {
            "triggers": [{"id": t.id, "label": t.label} for t in manifest.automation.triggers],
            "actions": [{"id": a.id, "label": a.label, "destructive": a.destructive, "permission": a.permission}
                        for a in manifest.automation.actions],
        } if manifest.automation is not None else {"triggers": [], "actions": []},
    }  # fmt: skip


# --- registry -------------------------------------------------------------------------------------------------


def get(db: Session, module_id: str) -> Module:
    module = db.get(Module, module_id)
    if module is None:
        raise NotFound("Module not found.")
    return module


def list_all(db: Session) -> list[Module]:
    return list(db.scalars(select(Module).order_by(Module.name)))


def permissions(db: Session, module_id: str) -> list[ModulePermission]:
    return list(db.scalars(select(ModulePermission).where(ModulePermission.module_id == module_id)
                           .order_by(ModulePermission.permission)))  # fmt: skip


def granted(db: Session, module_id: str) -> set[str]:
    return {p.permission for p in permissions(db, module_id) if p.status == "granted"}


def _apply_manifest(db: Session, module: Module, manifest: mf.Manifest, raw: dict[str, Any]) -> None:
    module.name, module.description = manifest.name, manifest.description
    module.author, module.license = manifest.author, manifest.license
    module.homepage, module.repository = manifest.homepage, manifest.repository
    module.version, module.sonara_api_version = manifest.version, manifest.sonara_api_version
    module.minimum_sonara_version, module.runtime = manifest.minimum_sonara_version, manifest.runtime
    module.entrypoint, module.capabilities = manifest.entrypoint, manifest.capabilities
    module.manifest = manifest.model_dump(mode="json")
    module.update_available = None
    existing = {p.permission: p for p in permissions(db, module.id)}
    for permission in manifest.permissions:
        if permission not in existing:
            db.add(ModulePermission(module_id=module.id, permission=permission, status="requested"))
    for permission, row in existing.items():
        if permission not in manifest.permissions:
            db.delete(row)  # no longer asked for
    db.execute(delete(ModuleEventSubscription).where(ModuleEventSubscription.module_id == module.id))
    for event_type in manifest.events:
        db.add(ModuleEventSubscription(module_id=module.id, event_type=event_type))
    db.flush()
    hooks.forget_targets()
    from sonara.providers.catalog import registry

    registry.forget_modules()


def _checked_secret(value: str) -> str:
    value = value.strip()
    if not SECRET.fullmatch(value):
        raise ValidationFailed({"secret": [SECRET_HINT]})
    return value


def register(db: Session, user: User, data: dict[str, Any], *, manifest_url: str | None = None,
             source: str = "manual", secret: str | None = None) -> Module:  # fmt: skip
    """Register a module (switched off). ``secret``: the one the module was started with (SONARA_MODULE_SECRET);
    without it Sonara makes one, to copy into the module before enabling it."""
    manifest = mf.validate(data)
    if db.get(Module, manifest.id) is not None:
        raise Conflict("A module with this id is already registered; update it instead.")
    if secret is not None:
        secret = _checked_secret(secret)
    problems = mf.compatibility(manifest)
    module = Module(id=manifest.id, name=manifest.name, version=manifest.version, manifest={},
                    sonara_api_version=manifest.sonara_api_version, minimum_sonara_version=manifest.minimum_sonara_version,
                    runtime=manifest.runtime, entrypoint=manifest.entrypoint, manifest_url=manifest_url,
                    status="incompatible" if problems else "registered", last_error="; ".join(problems) or None,
                    secret_encrypted=encrypt_secret(secret or secrets.token_urlsafe(32)), registered_by_id=user.id)  # fmt: skip
    db.add(module)
    db.flush()
    _apply_manifest(db, module, manifest, data)
    db.add(ModuleVersion(module_id=module.id, version=manifest.version, manifest=module.manifest,
                         checksum=mf.checksum(module.manifest), source=source, installed_by_id=user.id))  # fmt: skip
    db.flush()
    client.record(db, module, "lifecycle", "ok", f"registered version {manifest.version}")
    audit.record(db, "module.register", actor=user, target_type="module", details={"module": module.id,
                                                                                    "version": module.version})  # fmt: skip
    hooks.emit(db, "module.installed", {"module_id": module.id, "name": module.name, "version": module.version,
                                        "source": source, "status": module.status})  # fmt: skip
    return module


def decide(
    db: Session, user: User, module: Module, *, grant: list[str], deny: list[str]
) -> list[ModulePermission]:
    rows = {p.permission: p for p in permissions(db, module.id)}
    for name in [*grant, *deny]:
        if name not in rows:
            raise ValidationFailed({"permissions": [f"{name} was not requested by this module"]})
    for name, status in [*((g, "granted") for g in grant), *((d, "denied") for d in deny)]:
        rows[name].status, rows[name].decided_by_id, rows[name].decided_at = status, user.id, utcnow()
    db.flush()
    audit.record(db, "module.permissions", actor=user, target_type="module",
                 details={"module": module.id, "granted": sorted(grant), "denied": sorted(deny)})  # fmt: skip
    if module.status == "enabled":
        _sync_account(db, module)  # the service account follows the decision right away
        _push(db, module)
        _sync_assets(db, module)  # granting or revoking ui:custom_code fetches or removes component files
    hooks.forget_targets()
    _storage_changed(db, module)  # granting or revoking storage:adapter
    _versions_changed(db, module.id)  # granting or revoking versions:write
    _presets_changed(db, module)  # granting or revoking visualizer:extend
    return permissions(db, module.id)


def _versions_changed(db: Session, module_id: str) -> None:
    """Recording versions (Phase 33): the module's version types follow its state (active only while it's enabled
    and granted versions:write); slugs it can't take are noted in its log."""
    from sonara.services.versions import module_types

    module = db.get(Module, module_id)
    for problem in module_types.sync(db, module_id):
        if module is not None:
            client.record(db, module, "lifecycle", "error", problem)


def _presets_changed(db: Session, module: Module) -> None:
    """Sonara Visualizer (Phase 44): the presets the module brings along follow its state; those that don't fit are
    noted in its log."""
    from sonara.services.visualizer import extensions

    for problem in extensions.sync(db, module):
        client.record(db, module, "lifecycle", "error", problem)


def _storage_changed(db: Session, module: Module) -> None:
    """Sonara Storage: apply the module's state to the locations on its storage adapters (unavailable at once when it
    can't be used; probed again when it can)."""
    from sonara.services.storage import module_adapter

    module_adapter.module_changed(db, module.id)


def _sync_assets(db: Session, module: Module, *, force: bool = False) -> str | None:
    from sonara.services.modules import assets

    return assets.sync(db, module, force=force)


# --- the service account --------------------------------------------------------------------------------------


def _code(module_id: str) -> str:
    return "mod_" + hashlib.sha256(module_id.encode()).hexdigest()[:16]


def _sync_account(db: Session, module: Module) -> str:
    """Create or update the module's service account, role and API key; returns the API key."""
    from sonara.models.developer import API_SCOPES
    from sonara.services import api_keys

    allowed = granted(db, module.id)
    sonara_permissions = sorted({p for name in allowed for p in mf.PERMISSIONS[name][1]})
    known = (*API_SCOPES, *mf.MODULE_ONLY_SCOPES)
    scopes = sorted({s for name in allowed for s in mf.PERMISSIONS[name][2]} & set(known))
    code = _code(module.id)
    role = db.scalar(select(Role).where(Role.code == code))
    if role is None:
        role = Role(code=code, name=f"Module: {module.name}"[:64], description=f"Service account role of {module.id}",
                    is_system=False)  # fmt: skip
        db.add(role)
        db.flush()
    role.permissions = list(db.scalars(select(Permission).where(Permission.code.in_(sonara_permissions))))
    user = db.get(User, module.service_user_id) if module.service_user_id else None
    if user is None:
        user = User(username=code, display_name=module.name[:64], password_hash=hash_password(new_token()),
                    password_set=False, kind="module", history_enabled=False, roles=[role],
                    preferences=UserPreferences())  # fmt: skip
        db.add(user)
        db.flush()
        module.service_user_id = user.id
    user.is_active, user.display_name, user.roles = module.status == "enabled", module.name[:64], [role]
    connections.recheck(db, user.id)
    for key in db.scalars(select(ApiKey).where(ApiKey.user_id == user.id, ApiKey.revoked_at.is_(None))):
        key.revoked_at = utcnow()  # a fresh key for every change of grants
    db.flush()
    if not scopes:
        module.credentials_encrypted = None
        return ""
    _, token = api_keys.create(
        db, user, name=f"{module.name} service key", scopes=scopes, expires_in_days=None, allowed=known
    )
    module.credentials_encrypted = encrypt_secret(token)
    db.flush()
    return token


def connection(db: Session, module: Module) -> dict[str, Any]:
    """What a module needs to talk to Sonara (shown to administrators to copy into the module's environment)."""
    settings = get_settings()
    return {
        "module_id": module.id,
        "api_url": (settings.public_url.rstrip("/") + "/api/v1") if settings.public_url else None,
        "api_key": decrypt_secret(module.credentials_encrypted) if module.credentials_encrypted else None,
        "secret": client.secret(module),
        "granted": sorted(granted(db, module.id)),
        "scopes": sorted({s for name in granted(db, module.id) for s in mf.PERMISSIONS[name][2]}),
        "signature": "X-Sonara-Signature: sha256=HMAC-SHA256(secret, '<timestamp>.<METHOD>.<path>.<body>')",
    }


def config_values(db: Session, module: Module, *, reveal: bool = False) -> dict[str, Any]:
    row = db.get(ModuleConfiguration, module.id)
    schema = module.manifest.get("config_schema") or {}
    values = {k: v.get("default") for k, v in schema.items() if v.get("default") is not None}
    if row is not None:
        values.update(row.values or {})
        if row.secrets_encrypted:
            hidden = json.loads(decrypt_secret(row.secrets_encrypted))
            values.update(hidden if reveal else dict.fromkeys(hidden, "••••••"))
    return values


def _push(db: Session, module: Module) -> str | None:
    """Send the connection details and configuration to the module; returns a warning when it can't."""
    if module.runtime == "static":
        return None  # nothing to tell: it has no service
    body = {**connection(db, module), "config": config_values(db, module, reveal=True),
            "events": module.manifest.get("events") or []}  # fmt: skip
    try:
        client.call(db, module, "POST", "/activate", body, kind="lifecycle", timeout=10.0)
        return None
    except client.ModuleCallError as exc:
        if exc.status == 401:
            return (f"{module.name} refused the activation: it doesn't know this module's secret yet. Start it with "
                    "SONARA_MODULE_SECRET set to the secret in the connection details, or enter the secret it was "
                    "started with (Module secret), then reload it.")  # fmt: skip
        return f"{exc.message} Copy the connection details into the module, or reload it when it is running."


def set_secret(db: Session, user: User, module: Module, secret: str) -> str | None:
    """Use the secret the module was started with (pre-shared), then activate it again when it's enabled."""
    module.secret_encrypted = encrypt_secret(_checked_secret(secret))
    db.flush()
    client.record(db, module, "lifecycle", "ok", "module secret replaced")
    audit.record(db, "module.secret", actor=user, target_type="module", details={"module": module.id})
    return _push(db, module) if module.status == "enabled" else None


def enable(db: Session, user: User, module: Module) -> str | None:
    if module.status == "incompatible":
        raise Conflict(f"This module can't run on this server: {module.last_error or 'incompatible'}")
    pending = [p.permission for p in permissions(db, module.id) if p.status == "requested"]
    if pending:
        raise Conflict(f"Review the requested permissions first: {', '.join(pending)}.")
    module.status, module.enabled_at, module.consecutive_failures = "enabled", utcnow(), 0
    _sync_account(db, module)
    hooks.forget_targets()
    from sonara.providers.catalog import registry

    registry.forget_modules()
    warning = _push(db, module)
    warning = _sync_assets(db, module) or warning
    check_health(db, module)
    _storage_changed(db, module)
    _versions_changed(db, module.id)
    _presets_changed(db, module)
    client.record(db, module, "lifecycle", "ok", "enabled")
    audit.record(db, "module.enable", actor=user, target_type="module", details={"module": module.id})
    return warning


def disable(db: Session, user: User | None, module: Module, *, reason: str | None = None) -> None:
    """Stop using a module right away (no restart needed): no hooks, calls, providers or extensions."""
    module.status = "disabled"
    if module.service_user_id:
        account = db.get(User, module.service_user_id)
        if account is not None:
            account.is_active = False  # its API key stops working at once
            connections.recheck(db, account.id)
    db.flush()
    hooks.forget_targets()
    from sonara.providers.catalog import registry

    registry.forget_modules()
    with contextlib.suppress(client.ModuleCallError):  # it may well be the reason it was disabled
        client.call(db, module, "POST", "/deactivate", {"module_id": module.id}, kind="lifecycle", timeout=3.0,
                    require_enabled=False)  # fmt: skip
    _storage_changed(db, module)  # its storage locations become unavailable (never missing)
    _versions_changed(db, module.id)  # its version types are kept but inactive
    _presets_changed(db, module)  # its presets are kept but nobody sees them
    client.record(db, module, "lifecycle", "ok", f"disabled{f': {reason}' if reason else ''}")
    audit.record(db, "module.disable", actor=user, target_type="module", details={"module": module.id})


def configure(
    db: Session, user: User, module: Module, values: dict[str, Any]
) -> tuple[dict[str, Any], str | None]:
    schema: dict[str, Any] = module.manifest.get("config_schema") or {}
    from sonara.services.vault import revisions_config

    revisions_config.capture_module_config(db, module, user)
    current = config_values(db, module, reveal=True)
    clean: dict[str, Any] = {}
    hidden: dict[str, Any] = {}
    errors: dict[str, list[str]] = {}
    for key in values:
        if key not in schema:
            errors[f"config.{key}"] = ["not a setting of this module"]
    for key, spec in schema.items():
        value = values.get(key, current.get(key))
        if spec.get("secret") and value == "••••••":
            value = current.get(key)
        problem = _check(spec, value)
        if problem:
            errors[f"config.{key}"] = [problem]
            continue
        if value is not None:
            (hidden if spec.get("secret") else clean)[key] = value
    if errors:
        raise ValidationFailed(errors)
    row = db.get(ModuleConfiguration, module.id)
    if row is None:
        row = ModuleConfiguration(module_id=module.id)
        db.add(row)
    row.values = clean
    row.secrets_encrypted = encrypt_secret(json.dumps(hidden)) if hidden else None
    row.updated_by_id = user.id
    db.flush()
    warning = None
    if module.status == "enabled":
        try:
            client.call(db, module, "POST", "/configure", {"config": {**clean, **hidden}}, kind="lifecycle")
        except client.ModuleCallError as exc:
            warning = f"Saved, but the module wasn't told: {exc.message}"
    audit.record(db, "module.configure", actor=user, target_type="module",
                 details={"module": module.id, "keys": sorted(clean) + sorted(hidden)})  # fmt: skip
    return config_values(db, module), warning


def check_value(spec: dict[str, Any], value: Any) -> str | None:
    """What's wrong with ``value`` for a config_schema field (None: it's fine). Storage adapters' settings use it too."""
    return _check(spec, value)


def _check(spec: dict[str, Any], value: Any) -> str | None:
    if value is None:
        return "required" if spec.get("required") else None
    kind = spec.get("type")
    if kind == "boolean" and not isinstance(value, bool):
        return "true or false"
    if kind == "integer" and (isinstance(value, bool) or not isinstance(value, int)):
        return "a whole number"
    if kind == "number" and (isinstance(value, bool) or not isinstance(value, int | float)):
        return "a number"
    if kind == "string":
        if not isinstance(value, str):
            return "text"
        if spec.get("max_length") and len(value) > spec["max_length"]:
            return f"at most {spec['max_length']} characters"
        if spec.get("pattern"):
            import re

            try:
                if not re.fullmatch(spec["pattern"], value):
                    return "doesn't have the expected format"
            except re.error:
                return None
    if kind in ("integer", "number"):
        if spec.get("minimum") is not None and value < spec["minimum"]:
            return f"at least {spec['minimum']:g}"
        if spec.get("maximum") is not None and value > spec["maximum"]:
            return f"at most {spec['maximum']:g}"
    if spec.get("enum") is not None and value not in spec["enum"]:
        return f"one of {', '.join(str(e) for e in spec['enum'])}"
    return None


def check_health(db: Session, module: Module) -> str:
    """Ask the module how it is (``GET /sonara/v1/health``): healthy, degraded or unhealthy."""
    previous = module.health
    if module.runtime == "static":
        module.health, module.health_checked_at = "healthy", utcnow()
        module.health_detail = ("Static module: no service to check." if not module.assets_error
                                else f"Its files couldn't be downloaded: {module.assets_error}")  # fmt: skip
        if module.assets_error:
            module.health = "degraded"
        db.flush()
        return module.health
    try:
        data = client.call(db, module, "GET", "/health", kind="health", timeout=5.0, require_enabled=False)
        state = str(data.get("status") or "ok")
        module.health = "healthy" if state == "ok" else "degraded" if state == "degraded" else "unhealthy"
        module.health_detail = str(data.get("message") or "")[:500] or None
        reported = data.get("version")
        if reported and reported != module.version:
            module.health_detail = f"It reports version {reported}; registered version {module.version}."
    except client.ModuleCallError as exc:
        module.health, module.health_detail = "unhealthy", exc.message
    module.health_checked_at = utcnow()
    db.flush()
    if module.health == "unhealthy" and previous != "unhealthy" and module.status == "enabled":
        hooks.emit(db, "integration.unavailable", {"integration": module.id, "name": module.name, "kind": "module",
                                                   "detail": (module.health_detail or "")[:300] or None})  # fmt: skip
    return module.health


def reload(db: Session, user: User, module: Module) -> dict[str, Any]:
    """Push the connection details again, check health, and look for a newer manifest at its address."""
    warning = _push(db, module) if module.status == "enabled" else None
    if module.status == "enabled":
        warning = _sync_assets(db, module, force=True) or warning
        _presets_changed(db, module)
    health = check_health(db, module)
    if module.manifest_url:
        try:
            latest = mf.validate(fetch_manifest(module.manifest_url))
            if latest.id == module.id and mf.parse_version(latest.version) > mf.parse_version(module.version):
                module.update_available = latest.version
        except ValidationFailed as exc:
            warning = warning or f"Couldn't check for updates: {exc}"
    client.record(db, module, "lifecycle", "ok", "reloaded")
    audit.record(db, "module.reload", actor=user, target_type="module", details={"module": module.id})
    return {"health": health, "warning": warning, "update_available": module.update_available}


def update(
    db: Session, user: User, module: Module, data: dict[str, Any], *, source: str = "manual"
) -> Module:
    """Move to another manifest version. New permissions wait for review; the module keeps its other grants."""
    manifest = mf.validate(data)
    if manifest.id != module.id:
        raise ValidationFailed({"manifest.id": ["this manifest belongs to another module"]})
    problems = mf.compatibility(manifest)
    if problems:
        raise Conflict("This version can't run on this server: " + " ".join(problems))
    previous = module.version
    _apply_manifest(db, module, manifest, data)
    if module.status == "incompatible":
        module.status, module.last_error = "registered", None
    db.add(ModuleVersion(module_id=module.id, version=manifest.version, manifest=module.manifest,
                         checksum=mf.checksum(module.manifest), source=source, installed_by_id=user.id))  # fmt: skip
    db.flush()
    if module.status == "enabled":
        _sync_account(db, module)
        _push(db, module)
        _sync_assets(db, module)
    _storage_changed(db, module)  # declared storage capabilities follow the new manifest
    _versions_changed(db, module.id)  # declared version types follow the new manifest
    _presets_changed(db, module)  # and the presets it brings along
    client.record(db, module, "lifecycle", "ok", f"updated {previous} → {manifest.version}")
    audit.record(db, "module.update", actor=user, target_type="module",
                 details={"module": module.id, "from": previous, "to": manifest.version})  # fmt: skip
    hooks.emit(db, "module.updated", {"module_id": module.id, "name": module.name, "version": manifest.version,
                                      "previous_version": previous, "source": source})  # fmt: skip
    return module


def unregister(db: Session, user: User, module: Module, *, remove_data: bool) -> None:
    """Remove a module: its service account, role, key, settings, log and (on request) the data Sonara kept for it."""
    from sonara.services.storage import module_adapter

    module_adapter.refuse_removal(db, module)  # storage providers still use its adapters
    with contextlib.suppress(client.ModuleCallError):
        client.call(db, module, "POST", "/uninstall", {"remove_data": remove_data}, kind="lifecycle", timeout=5.0,
                    require_enabled=False)  # fmt: skip
    if module.service_user_id:
        account = db.get(User, module.service_user_id)
        if account is not None:
            db.delete(account)
            db.flush()
    db.execute(delete(Role).where(Role.code == _code(module.id)))
    removed: dict[str, int] = {}
    if remove_data:
        from sonara.services.modules import data

        removed = data.remove(db, module.id)
    audit.record(db, "module.unregister", actor=user, target_type="module",
                 details={"module": module.id, "removed_data": remove_data, "removed": removed})  # fmt: skip
    module_id = module.id
    db.delete(module)
    db.flush()
    _versions_changed(db, module_id)  # without its data, its version types stay inactive
    hooks.forget_targets()
    from sonara.providers.catalog import registry

    registry.forget_modules()


def logs(db: Session, module: Module, *, limit: int = 100) -> list[ModuleHealthRecord]:
    return list(db.scalars(select(ModuleHealthRecord).where(ModuleHealthRecord.module_id == module.id)
                           .order_by(ModuleHealthRecord.created_at.desc()).limit(limit)))  # fmt: skip


def check_all() -> dict[str, int]:
    """Scheduled health checks of enabled modules; old log entries are trimmed."""
    from sqlalchemy import func

    from sonara.db.session import session_scope

    counts = {"healthy": 0, "degraded": 0, "unhealthy": 0}
    with session_scope() as db:
        ids = list(db.scalars(select(Module.id).where(Module.status == "enabled")))
    for module_id in ids:
        with session_scope() as db:
            module = db.get(Module, module_id)
            if module is None:
                continue
            state = check_health(db, module)
            counts[state] = counts.get(state, 0) + 1
            cutoff = db.scalar(select(ModuleHealthRecord.created_at).where(ModuleHealthRecord.module_id == module_id)
                               .order_by(ModuleHealthRecord.created_at.desc()).offset(client.KEEP_RECORDS).limit(1))  # fmt: skip
            if cutoff is not None:
                db.execute(delete(ModuleHealthRecord).where(ModuleHealthRecord.module_id == module_id,
                                                            ModuleHealthRecord.created_at <= cutoff))  # fmt: skip
            _ = func
    return counts


def module_for_service_user(db: Session, user_id: uuid.UUID) -> Module | None:
    return db.scalar(select(Module).where(Module.service_user_id == user_id))
