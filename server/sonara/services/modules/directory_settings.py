"""Where the module directories are, set by administrators in Settings → Modules → Directory.

Each directory (the Sonara registry, and the older official and community directories) has an address and the key its
index is signed with; the registry also has the key official entries are signed with. Where each value comes from,
first match wins:

1. saved on the page (a directory saved there replaces everything below as a whole; an empty address turns it off);
2. its environment variables, when the address variable is set (``SONARA_REGISTRY_URL`` …; set but empty: off). A
   directory configured there takes its keys from its variables too, never from the defaults;
3. the Sonara project's official addresses and keys (:data:`DEFAULTS`).

``docker-compose.yml`` passes the same official values, so an empty line in ``.env`` turns a directory off. This is the
other way round from API keys for other services, where the environment wins: here the environment is usually a compose
default rather than a choice.

Saved values live in ``system_settings`` (``module_directories``) and reach every process within ``CACHE_S``.
"""

from __future__ import annotations

import binascii
import os
import threading
import time
from typing import Any, Literal, get_args
from urllib.parse import urlsplit

from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.errors import ValidationFailed
from sonara.services.settings import DirectoryOverride, ModuleDirectoryStore, get_group, put_group

CACHE_S = 15.0
GROUP = "module_directories"

Kind = Literal["registry", "official", "community"]
Field = Literal["url", "public_key", "official_public_key"]
FIELDS: tuple[Field, ...] = get_args(Field)

# Each directory's settings and their environment variables (the config attribute is the name without SONARA_).
SETTINGS: dict[Kind, dict[Field, str]] = {
    "registry": {"url": "registry_url", "public_key": "registry_public_key", "official_public_key": "official_public_key"},
    "official": {"url": "official_modules_url", "public_key": "official_modules_public_key"},
    "community": {"url": "community_modules_url", "public_key": "community_modules_public_key"},
}  # fmt: skip
TITLES: dict[Kind, str] = {"registry": "Sonara registry", "official": "Official directory",
                           "community": "Community directory"}  # fmt: skip
# The Sonara project's official directories, used when nothing else is configured.
OFFICIAL_KEY = "On9oem6eztY1RJrXERwLe7Vvu5dPBvmMs+63A0OsP9g="
_RAW = "https://raw.githubusercontent.com/Open-Sonara"
DEFAULTS: dict[Kind, dict[Field, str]] = {
    "registry": {"url": f"{_RAW}/Sonara-Registry/main/registry.json", "public_key": OFFICIAL_KEY,
                 "official_public_key": OFFICIAL_KEY},
    "official": {"url": f"{_RAW}/Sonara-Modules/main/registry.json", "public_key": OFFICIAL_KEY},
    "community": {"url": f"{_RAW}/Sonara-Registry/main/community.json", "public_key": OFFICIAL_KEY},
}  # fmt: skip
PROJECT_REGISTRY = DEFAULTS["registry"]  # kept in the listing for 1.3.0 clients

_lock = threading.Lock()
_cache: tuple[float, dict[Kind, DirectoryOverride]] | None = None


def invalidate() -> None:
    global _cache
    with _lock:
        _cache = None


def _env_value(kind: Kind, field: Field) -> str | None:
    raw = getattr(get_settings(), SETTINGS[kind][field], None)
    text = str(raw).strip() if raw is not None else ""
    return text or None


def _configured_by_environment(kind: Kind) -> bool:
    """Whether the directory's address variable is set, even to nothing (empty values never reach the settings)."""
    name = SETTINGS[kind]["url"]
    return getattr(get_settings(), name, None) is not None or f"SONARA_{name.upper()}" in os.environ


def _without_page(kind: Kind) -> tuple[Literal["environment", "default"], dict[Field, str | None]]:
    """What the directory uses when nothing is saved on the page: its variables, else the official defaults."""
    if _configured_by_environment(kind):
        return "environment", {field: _env_value(kind, field) for field in SETTINGS[kind]}
    return "default", {field: DEFAULTS[kind][field] for field in SETTINGS[kind]}


def _environment(kind: Kind, field: Field) -> str | None:
    return _without_page(kind)[1][field]


def _saved() -> dict[Kind, DirectoryOverride]:
    global _cache
    now = time.monotonic()
    cached = _cache
    if cached is not None and now - cached[0] < CACHE_S:
        return cached[1]
    from sonara.db.session import session_scope

    with session_scope() as db:
        saved = dict(get_group(db, GROUP, ModuleDirectoryStore).directories)
    with _lock:
        _cache = (now, saved)
    return saved


def value(kind: Kind, field: Field) -> str | None:
    """A directory setting: saved on the page, else its environment variables, else the official default."""
    override = _saved().get(kind)
    if override is not None:
        return getattr(override, field) or None
    return _environment(kind, field)


# --- the settings page -----------------------------------------------------------------------------------------


def _key_problem(raw: str | None) -> str | None:
    from sonara.services.modules.registry import load_key

    try:
        load_key(raw)
    except (ValueError, binascii.Error, TypeError) as exc:
        return f"not an Ed25519 public key ({exc.__class__.__name__})"
    return None


def listing(db: Session) -> dict[str, Any]:
    saved = get_group(db, GROUP, ModuleDirectoryStore).directories
    directories = []
    for kind, settings in SETTINGS.items():
        override = saved.get(kind)
        fallback_source, environment = _without_page(kind)
        effective: dict[str, str | None] = (
            {field: (getattr(override, field) or None) for field in settings}
            if override
            else {str(k): v for k, v in environment.items()}
        )
        entry: dict[str, Any] = {
            "kind": kind, "title": TITLES[kind], "source": "settings" if override else fallback_source,
            **effective, "environment": environment, "environment_source": fallback_source,
            "env": {f: "SONARA_" + name.upper() for f, name in settings.items()}, "default": DEFAULTS[kind],
            "problems": {f: p for f in settings if f != "url" and (p := _key_problem(effective[f]))},
        }  # fmt: skip
        directories.append(entry)
    return {"directories": directories, "defaults": DEFAULTS, "project_registry": PROJECT_REGISTRY}


def _clean_url(raw: str | None) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    parts = urlsplit(text)
    if len(text) > 500 or parts.scheme not in ("http", "https") or not parts.hostname:
        raise ValueError("an address like https://example.org/registry.json")
    if parts.username or parts.password:
        raise ValueError("an address without a user name or password in it")
    return text


def _clean_key(raw: str | None) -> str | None:
    text = (raw or "").strip()
    if not text:
        return None
    if len(text) > 500:
        raise ValueError("at most 500 characters")
    problem = _key_problem(text)
    if problem:
        raise ValueError(problem + ": base64 of the 32 raw bytes, or a PEM block")
    return text


def save(db: Session, kind: Kind, values: dict[str, str | None], *, actor: Any = None) -> dict[str, Any]:
    """Set a directory here (replacing its environment variables). An empty address turns it off."""
    errors: dict[str, list[str]] = {}
    cleaned: dict[str, str | None] = {}
    for field in SETTINGS[kind]:
        try:
            cleaned[field] = (
                _clean_url(values.get(field)) if field == "url" else _clean_key(values.get(field))
            )
        except ValueError as exc:
            errors[field] = [str(exc)]
    for name in sorted(set(values) - set(SETTINGS[kind])):
        errors[name] = [f"the {TITLES[kind].lower()} has no such setting"]
    if errors:
        raise ValidationFailed(errors)
    _store(db, kind, DirectoryOverride(**cleaned), actor=actor)
    return listing(db)


def reset(db: Session, kind: Kind, *, actor: Any = None) -> dict[str, Any]:
    """Go back to the directory's environment variables."""
    _store(db, kind, None, actor=actor)
    return listing(db)


def _store(db: Session, kind: Kind, override: DirectoryOverride | None, *, actor: Any) -> None:
    from sonara.core.redis import get_redis
    from sonara.services import audit
    from sonara.services.modules.registry import CACHE_KEY

    store = get_group(db, GROUP, ModuleDirectoryStore)
    directories = dict(store.directories)
    before = directories.get(kind)
    if override is None:
        directories.pop(kind, None)
    else:
        directories[kind] = override
    if before == override:
        return
    put_group(db, GROUP, ModuleDirectoryStore(directories=directories), actor=actor)
    invalidate()
    # A new key for the same address must be checked again, not served from the six-hour copy.
    get_redis().delete(f"{CACHE_KEY}:{kind}")
    audit.record(db, "modules.directories.update", actor=actor, target_type="module_directory", target_id=None,
                 details={"directory": kind, "source": "settings" if override else "environment",
                          "url": override.url if override else _environment(kind, "url")})  # fmt: skip


__all__ = ["CACHE_S", "FIELDS", "SETTINGS", "Kind", "invalidate", "listing", "reset", "save", "value"]
