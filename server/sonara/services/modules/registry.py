"""The optional directories of modules, themes and templates (spec §43).

**The Sonara registry** (``SONARA_REGISTRY_URL``, ``registry_version`` 2) is one index of modules, themes and
templates. Its index may be signed (``SONARA_REGISTRY_PUBLIC_KEY``); an entry counts as official only when it
carries an ``official_signature`` made with the official key (``SONARA_OFFICIAL_PUBLIC_KEY``) over the entry's
canonical JSON, so official and community entries can share one index. Official releases' manifests are signed
with the same key.

**The older directories** (``registry_version`` 1), still read when configured: one for official modules and one for
community modules.

A directory is one JSON index (``registry.json``) listing modules and their releases: repository and
documentation links, supported Sonara versions, the security review status, categories, and for every release
the manifest address with its SHA-256 checksum. Each directory has its own address and key
(``SONARA_OFFICIAL_MODULES_URL``/``_PUBLIC_KEY``, ``SONARA_COMMUNITY_MODULES_URL``/``_PUBLIC_KEY``). With a key
set, the index must carry a valid Ed25519 signature (``<index url>.sig``), and releases may carry their own
manifest signatures. Administrators can set every directory on the website instead of these variables
(``directory_settings``: a directory saved there replaces its variables).

Sonara never installs or updates a module by itself. An administrator picks a release; Sonara downloads its
manifest, checks the checksum (and signature), and registers it like any other module: switched off, with its
permissions waiting for review. Modules count as official only when they come from the official directory and
its signature was verified; a module listed in both directories is taken from the official one.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import logging
import re
import time
from datetime import UTC, datetime
from typing import Any, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara import __version__
from sonara.core import outbound
from sonara.core.errors import Conflict, NotFound, ValidationFailed
from sonara.core.redis import get_redis
from sonara.models import Module, User
from sonara.services import audit
from sonara.services.modules import directory_settings
from sonara.services.modules import manifest as mf
from sonara.services.modules import service as svc

logger = logging.getLogger(__name__)

INDEX_VERSION = 1
REGISTRY_VERSION = 2
TYPES = {"module": "modules", "theme": "themes", "template": "templates"}
CACHE_KEY = "modules:registry"
CACHE_S = 6 * 3600
MAX_INDEX_BYTES = 2_000_000
# a release's manifest; a template is its own manifest, and a report of Insights may be 512 KB
MAX_MANIFEST_BYTES, MAX_TEMPLATE_BYTES = 64_000, 600_000
SHA256 = re.compile(r"^[0-9a-f]{64}$")
HTTPS = r"^https://\S{4,500}$"


class _Open(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)


class Release(_Open):
    version: str = Field(max_length=32)
    manifest_url: str = Field(pattern=HTTPS)
    manifest_sha256: str
    manifest_signature: str | None = Field(default=None, max_length=200)
    released_at: datetime | None = None
    notes: str | None = Field(default=None, max_length=2000)
    changelog_url: str | None = Field(default=None, pattern=HTTPS)
    sonara_api_version: str = "1"
    minimum_sonara_version: str = "0.1.0"
    maximum_sonara_version: str | None = None
    image: str | None = Field(default=None, max_length=300)
    image_digest: str | None = Field(default=None, pattern=r"^sha256:[0-9a-f]{64}$")
    runtime: Literal["container", "remote", "static"] | None = None  # what the release's manifest says

    @field_validator("version", "minimum_sonara_version", "maximum_sonara_version")
    @classmethod
    def _semver(cls, value: str | None) -> str | None:
        if value is not None and not mf.SEMVER.fullmatch(value):
            raise ValueError("a version like 1.2.3")
        return value

    @field_validator("manifest_sha256")
    @classmethod
    def _sha(cls, value: str) -> str:
        value = value.lower().removeprefix("sha256:")
        if not SHA256.fullmatch(value):
            raise ValueError("a SHA-256 checksum (64 hexadecimal characters)")
        return value


class SecurityReview(_Open):
    status: Literal["reviewed", "unreviewed", "flagged"] = "unreviewed"
    reviewed_at: datetime | None = None
    reviewer: str | None = Field(default=None, max_length=200)
    notes: str | None = Field(default=None, max_length=1000)
    report_url: str | None = Field(default=None, pattern=HTTPS)


class Entry(_Open):
    id: str = Field(max_length=64)
    name: str = Field(min_length=1, max_length=100)
    description: str = Field(default="", max_length=1000)
    author: str = Field(default="", max_length=200)
    license: str = Field(default="", max_length=64)
    official: bool = False
    categories: list[str] = Field(default_factory=list, max_length=20)
    repository: str | None = Field(default=None, pattern=HTTPS)
    documentation: str | None = Field(default=None, pattern=HTTPS)
    homepage: str | None = Field(default=None, pattern=HTTPS)
    security_review: SecurityReview = Field(default_factory=SecurityReview)
    releases: list[Release] = Field(min_length=1, max_length=200)

    @field_validator("id")
    @classmethod
    def _id(cls, value: str) -> str:
        if not mf.ID.fullmatch(value):
            raise ValueError("a reverse-DNS style id like community.example.scanner")
        return value

    @field_validator("categories")
    @classmethod
    def _categories(cls, value: list[str]) -> list[str]:
        return [c for c in dict.fromkeys(value) if c in mf.CAPABILITIES]  # unknown categories are dropped


class ThemeEntry(Entry):
    categories: list[str] = Field(default_factory=list, max_length=20)

    @field_validator("categories")
    @classmethod
    def _categories(cls, value: list[str]) -> list[str]:
        return [c[:40] for c in dict.fromkeys(value) if isinstance(c, str)][:20]


class TemplateRequires(_Open):
    """What a workflow template needs (from its file), shown before anyone uses it."""

    permissions: list[str] = Field(default_factory=list, max_length=100)
    modules: list[dict[str, str]] = Field(default_factory=list, max_length=50)

    @field_validator("permissions")
    @classmethod
    def _permissions(cls, value: list[str]) -> list[str]:
        return [p[:64] for p in value if isinstance(p, str)]

    @field_validator("modules")
    @classmethod
    def _modules(cls, value: list[dict[str, str]]) -> list[dict[str, str]]:
        return [{"id": str(m.get("id"))[:64], "version": str(m.get("version") or "")[:40]} for m in value
                if mf.ID.fullmatch(str(m.get("id")))]  # fmt: skip


class TemplateVisualizer(_Open):
    """What the directory says of a preset or collection of Sonara Visualizer, for a list: how much it flashes and moves and
    what a browser needs. Worked out again from the file before anybody installs it (``GET /registry/templates/{id}``)."""

    category: str | None = Field(default=None, max_length=40)
    flashing: Literal["none", "mild", "strong"] | None = None
    motion: Literal["still", "low", "medium", "high"] | None = None
    backends: list[str] = Field(default_factory=list, max_length=10)
    presets: int | None = Field(default=None, ge=0, le=1000)


class TemplateEntry(ThemeEntry):
    kind: Literal["layout", "smart_playlist", "widget", "organization", "inbox_rules", "workflow", "collection_profile",
                  "collection", "quality_profile", "migration_plan", "backup_policy", "blend_artwork",
                  "insights_dashboard", "insights_report", "insights_card", "visualizer_preset",
                  "visualizer_collection", "visualizer_timeline", "visualizer_overlay"]  # fmt: skip
    requires: TemplateRequires | None = None  # workflow templates
    visualizer: TemplateVisualizer | None = None  # Phase 44


MODELS: dict[str, type[Entry]] = {"module": Entry, "theme": ThemeEntry, "template": TemplateEntry}
TEMPLATE_KINDS = frozenset(get_args(TemplateEntry.model_fields["kind"].annotation))
# An entry type or template kind that looks like a name but isn't one this version knows comes from a newer Sonara:
# it is counted (``newer``), not reported as unreadable.
_NAME = re.compile(r"[a-z][a-z0-9_-]{0,39}")


def _newer(item: dict[str, Any]) -> bool:
    kind = item.get("type", "module")
    if isinstance(kind, str) and kind not in MODELS:
        return bool(_NAME.fullmatch(kind))
    sub = item.get("kind")
    return (
        kind == "template"
        and isinstance(sub, str)
        and sub not in TEMPLATE_KINDS
        and bool(_NAME.fullmatch(sub))
    )


# --- configuration and signatures -----------------------------------------------------------------------------

Kind = Literal["registry", "official", "community"]
KINDS: tuple[Kind, ...] = ("registry", "official", "community")
LABELS: dict[Kind, str] = {"registry": "Sonara registry", "official": "official directory",
                           "community": "community directory"}  # fmt: skip


def configured_url(kind: Kind) -> str | None:
    """The directory's address: set in Settings → Modules → Directory, else its environment variable."""
    return directory_settings.value(kind, "url")


def public_key(kind: Kind) -> Any | None:
    """The directory's Ed25519 public key (base64 of the 32 raw bytes, or a PEM block), or None."""
    return load_key(directory_settings.value(kind, "public_key"))


def official_key() -> Any | None:
    """The key official registry entries and releases are signed with (falls back to the official directory's)."""
    return load_key(directory_settings.value("registry", "official_public_key")
                    or directory_settings.value("official", "public_key"))  # fmt: skip


def canonical(entry: dict[str, Any]) -> bytes:
    """The bytes an entry's ``official_signature`` covers: its JSON without ``official`` and the signature, keys
    sorted, no spaces, UTF-8."""
    body = {k: v for k, v in entry.items() if k not in ("official", "official_signature")}
    return json.dumps(body, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode("utf-8")


def load_key(raw: str | None) -> Any | None:
    if not raw:
        return None
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
    from cryptography.hazmat.primitives.serialization import load_pem_public_key

    text = raw.strip()
    if text.startswith("-----BEGIN"):
        key = load_pem_public_key(text.encode())
        if not isinstance(key, Ed25519PublicKey):
            raise ValueError("not an Ed25519 key")
        return key
    return Ed25519PublicKey.from_public_bytes(base64.b64decode(text.removeprefix("ed25519:"), validate=True))


def verify_signature(key: Any, data: bytes, signature: str) -> bool:
    from cryptography.exceptions import InvalidSignature

    try:
        key.verify(base64.b64decode(signature.strip(), validate=True), data)
    except (InvalidSignature, binascii.Error, ValueError):
        return False
    return True


def _download(url: str, *, max_bytes: int, allow_private: bool) -> bytes:
    try:
        response = outbound.send("GET", url, allow_private=allow_private, allow_http=allow_private, timeout=15.0,
                                 max_bytes=max_bytes, headers={"Accept": "application/json, text/plain"})  # fmt: skip
    except outbound.UnsafeDestination as exc:
        raise ValidationFailed({"url": [f"{url}: {exc}"]}) from exc
    except Exception as exc:
        raise ValidationFailed({"url": [f"couldn't download {url}: {exc.__class__.__name__}"]}) from exc
    if response.status_code != 200:
        raise ValidationFailed({"url": [f"{url} answered HTTP {response.status_code}"]})
    return response.content


# --- the indexes ----------------------------------------------------------------------------------------------


def parse(raw: bytes, *, kind: Kind, verified: bool) -> dict[str, Any]:
    """Parse an index. Broken entries are skipped (and reported) instead of hiding the whole directory.

    The directory decides what is official, never the entry: modules count as official only when they come from
    the official directory and its signature was verified.
    """
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ValidationFailed({"registry": ["the index isn't JSON"]}) from exc
    if kind == "registry":
        return parse_registry(data)
    if not isinstance(data, dict) or not isinstance(data.get("modules"), list):
        raise ValidationFailed({"registry": ["the index needs a modules list"]})
    if int(data.get("registry_version") or 0) != INDEX_VERSION:
        raise ValidationFailed({"registry": [f"this server reads registry_version {INDEX_VERSION}"]})
    entries: list[dict[str, Any]] = []
    skipped: list[dict[str, Any]] = []
    seen: set[str] = set()
    for position, item in enumerate(data["modules"][:1000]):
        try:
            entry = Entry.model_validate(item)
        except ValidationError as exc:
            problems = [".".join(str(p) for p in e["loc"]) + ": " + str(e["msg"]) for e in exc.errors()][:5]
            skipped.append({"position": position, "id": item.get("id") if isinstance(item, dict) else None,
                            "problems": problems})  # fmt: skip
            continue
        if entry.id in seen:
            skipped.append({"position": position, "id": entry.id, "problems": ["listed twice"]})
            continue
        seen.add(entry.id)
        dumped = entry.model_dump(mode="json")
        dumped["official"] = kind == "official" and verified
        dumped["directory"] = kind
        entries.append(dumped)
    return {"name": str(data.get("name") or "Module directory")[:100], "updated_at": data.get("updated_at"),
            "modules": entries, "themes": [], "templates": [], "skipped": skipped}  # fmt: skip


def parse_registry(data: Any) -> dict[str, Any]:
    """A registry_version 2 index: modules, themes and templates. Official only with a valid official signature."""
    if not isinstance(data, dict) or not isinstance(data.get("entries"), list):
        raise ValidationFailed({"registry": ["the index needs an entries list"]})
    if int(data.get("registry_version") or 0) != REGISTRY_VERSION:
        raise ValidationFailed(
            {"registry": [f"the Sonara registry setting reads registry_version {REGISTRY_VERSION}"]}
        )
    key = official_key()
    out: dict[str, list[dict[str, Any]]] = {"modules": [], "themes": [], "templates": []}
    skipped: list[dict[str, Any]] = []
    seen: set[tuple[str, str]] = set()
    newer = 0
    for position, item in enumerate(data["entries"][:3000]):
        if isinstance(item, dict) and _newer(item):
            newer += 1
            continue
        kind = item.get("type", "module") if isinstance(item, dict) else None
        model = MODELS.get(str(kind))
        if model is None:
            skipped.append({"position": position, "id": item.get("id") if isinstance(item, dict) else None,
                            "problems": [f"unknown type {kind!r}"]})  # fmt: skip
            continue
        try:
            entry = model.model_validate(item)
        except ValidationError as exc:
            problems = [".".join(str(p) for p in e["loc"]) + ": " + str(e["msg"]) for e in exc.errors()][:5]
            skipped.append({"position": position, "id": item.get("id"), "problems": problems})
            continue
        if (str(kind), entry.id) in seen:
            skipped.append({"position": position, "id": entry.id, "problems": ["listed twice"]})
            continue
        seen.add((str(kind), entry.id))
        signature = item.get("official_signature")
        dumped = entry.model_dump(mode="json")
        dumped["type"] = kind
        dumped["official"] = bool(key is not None and isinstance(signature, str)
                                  and verify_signature(key, canonical(item), signature))  # fmt: skip
        dumped["directory"] = "registry"
        out[TYPES[str(kind)]].append(dumped)
    return {"name": str(data.get("name") or "Sonara registry")[:100], "updated_at": data.get("updated_at"), **out,
            "skipped": skipped, "newer": newer}  # fmt: skip


def _empty(kind: Kind, url: str | None, *, error: str | None = None) -> dict[str, Any]:
    return {"kind": kind, "configured": url is not None, "url": url, "name": None, "verified": False,
            "signature_required": False, "fetched_at": None, "error": error, "modules": [], "themes": [],
            "templates": [], "skipped": []}  # fmt: skip


def fetch(kind: Kind, *, force: bool = False) -> dict[str, Any]:
    """One directory's index, from a six-hour cache unless ``force``. Failures keep the last good copy."""
    url = configured_url(kind)
    if url is None:
        return _empty(kind, None)
    cache = get_redis()
    cache_key = f"{CACHE_KEY}:{kind}"
    cached_raw = cache.get(cache_key)
    cached: dict[str, Any] | None = json.loads(cached_raw) if cached_raw else None
    if cached and cached.get("url") == url and not force and time.time() - cached.get("_ts", 0) < CACHE_S:
        return cached
    try:
        key = public_key(kind)
    except (ValueError, binascii.Error) as exc:
        return _empty(kind, url, error=f"The directory's signing key is not valid: {exc}")
    try:
        raw = _download(
            url, max_bytes=MAX_INDEX_BYTES, allow_private=True
        )  # an address the administrator set
        verified = False
        if key is not None:
            signature = _download(url + ".sig", max_bytes=1000, allow_private=True).decode("ascii", "replace")
            if not verify_signature(key, raw, signature):
                raise ValidationFailed({"registry": ["the index signature doesn't match the configured key"]})
            verified = True
        parsed = parse(raw, kind=kind, verified=verified)
    except ValidationFailed as exc:
        message = "; ".join(
            m for msgs in (exc.details or {}).get("fields", {}).values() for m in msgs
        ) or str(exc)
        logger.warning("module directory unavailable", extra={"directory": kind, "error": message})
        if cached and cached.get("url") == url:
            return {**cached, "error": message}
        return _empty(kind, url, error=message)
    state = {"kind": kind, "configured": True, "url": url, "verified": verified, "signature_required": key is not None,
             "fetched_at": datetime.now(UTC).isoformat(), "error": None, **parsed, "_ts": time.time()}  # fmt: skip
    cache.set(cache_key, json.dumps(state), ex=CACHE_S * 4)
    return state


def cached() -> dict[Kind, dict[str, Any]]:
    """The directories as they were fetched last, without asking anybody: only those that were read and are still
    configured. For lists that say whether something installed has a newer version."""
    cache, found = get_redis(), {}
    for kind in KINDS:
        url = configured_url(kind)
        raw = cache.get(f"{CACHE_KEY}:{kind}") if url is not None else None
        state = json.loads(raw) if raw else None
        if state and state.get("url") == url:
            found[kind] = state
    return found


def fetch_all(*, force: bool = False) -> dict[Kind, dict[str, Any]]:
    return {kind: fetch(kind, force=force) for kind in KINDS}


def entries(states: dict[Kind, dict[str, Any]], kind: str = "modules") -> list[dict[str, Any]]:
    """The directories' modules (or themes, templates): the registry first, then the official directory, then the
    community one. An id listed earlier is never taken from a later directory."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    for directory in KINDS:
        for entry in states.get(directory, {}).get(kind) or []:
            if entry["id"] not in seen:
                seen.add(entry["id"])
                out.append(entry)
    return out


def _compatible(release: dict[str, Any]) -> list[str]:
    return mf.requirements(release["sonara_api_version"], release["minimum_sonara_version"],
                           release.get("maximum_sonara_version"))  # fmt: skip


def _sorted(releases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return sorted(releases, key=lambda r: mf.parse_version(r["version"]), reverse=True)


def latest_compatible(entry: dict[str, Any]) -> dict[str, Any] | None:
    return next((r for r in _sorted(entry["releases"]) if not _compatible(r)), None)


def listing(db: Session, states: dict[Kind, dict[str, Any]]) -> dict[str, Any]:
    """Both directories with what is installed here, what runs on this server and which updates exist."""
    installed = {m.id: m for m in db.scalars(select(Module))}
    directories = []
    earlier: dict[str, Kind] = {}
    for kind in KINDS:
        public = {k: v for k, v in states[kind].items()
                  if not k.startswith("_") and k not in ("modules", "themes", "templates")}  # fmt: skip
        skipped = list(public.get("skipped") or [])
        for e in states[kind]["modules"]:
            if e["id"] in earlier:
                skipped.append(
                    {
                        "position": None,
                        "id": e["id"],
                        "problems": [f"also listed in the {LABELS[earlier[e['id']]]}"],
                    }
                )
            else:
                earlier[e["id"]] = kind
        directories.append({**public, "skipped": skipped, "newer": int(public.get("newer") or 0),
                            "module_count": len(states[kind]["modules"]),
                            "theme_count": len(states[kind].get("themes") or []),
                            "template_count": len(states[kind].get("templates") or [])})  # fmt: skip
    modules = []
    for entry in entries(states):
        releases = _sorted(entry["releases"])
        best = latest_compatible(entry)
        module = installed.get(entry["id"])
        current = module.version if module else None
        update = (best["version"] if best and current
                  and mf.parse_version(best["version"]) > mf.parse_version(current) else None)  # fmt: skip
        modules.append({
            **{k: v for k, v in entry.items() if k != "releases"},
            "releases": [{**r, "problems": _compatible(r)} for r in releases],
            "latest": releases[0]["version"],
            "latest_compatible": best["version"] if best else None,
            "compatible": best is not None,
            "installed_version": current,
            "installed_status": module.status if module else None,
            "update_available": update,
        })  # fmt: skip
    return {
        "configured": any(d["configured"] for d in directories),
        "server_version": __version__,
        "directories": directories,
        "modules": modules,
    }


def flag_updates(db: Session, states: dict[Kind, dict[str, Any]]) -> int:
    """Mark installed modules that have a newer compatible release in a directory (nothing is installed)."""
    flagged = 0
    by_id = {e["id"]: e for e in entries(states)}
    for module in db.scalars(select(Module).where(Module.id.in_(list(by_id)))):
        best = latest_compatible(by_id[module.id])
        newer = best is not None and mf.parse_version(best["version"]) > mf.parse_version(module.version)
        if best is not None and newer and module.update_available != best["version"]:
            module.update_available = best["version"]
            flagged += 1
    db.flush()
    return flagged


def download_release(item_id: str, version: str | None, directory: Kind | None,
                     kind_of_item: str = "modules") -> dict[str, Any]:  # fmt: skip
    """Find a release of a module, theme or template, download its manifest and check its checksum and signature
    (official entries with the official key). Nothing is installed."""
    states = fetch_all()
    if not any(s["configured"] for s in states.values()):
        raise Conflict("No module directory or registry is configured on this server.")
    entry = next((e for e in entries(states, kind_of_item) if e["id"] == item_id and directory in (None, e["directory"])),
                 None)  # fmt: skip
    what = {"modules": "module", "themes": "theme", "templates": "template"}[kind_of_item]
    if entry is None:
        raise NotFound(f"That {what} isn't in the directory.")
    kind: Kind = entry["directory"]
    if version:
        release = next((r for r in entry["releases"] if r["version"] == version), None)
        if release is None:
            raise NotFound("That release isn't in the directory.")
        problems = _compatible(release)
        if problems:
            raise Conflict("This release can't run on this server: " + " ".join(problems))
    else:
        release = latest_compatible(entry)
        if release is None:
            raise Conflict("No release of this module runs on this server.")
    # Release manifests come from the directory, not from the administrator: public https addresses only.
    most = MAX_TEMPLATE_BYTES if kind_of_item == "templates" else MAX_MANIFEST_BYTES
    raw = _download(release["manifest_url"], max_bytes=most, allow_private=False)
    digest = hashlib.sha256(raw).hexdigest()
    if digest != release["manifest_sha256"]:
        raise Conflict(
            f"The manifest's checksum doesn't match the directory (got {digest[:12]}…); nothing was installed."
        )
    key = official_key() if entry.get("official") and kind == "registry" else public_key(kind)
    signature = release.get("manifest_signature")
    signed = bool(key is not None and signature)
    if signed and not verify_signature(key, raw, str(signature)):
        raise Conflict("The manifest's signature doesn't match the directory's key; nothing was installed.")
    if entry.get("official") and kind == "registry" and not signed:
        raise Conflict("An official release must carry a valid signature; nothing was installed.")
    try:
        data = json.loads(raw)
    except ValueError as exc:
        raise ValidationFailed({"manifest": ["the release manifest isn't JSON"]}) from exc
    if (
        not isinstance(data, dict)
        or str(data.get("id")) != entry["id"]
        or str(data.get("version")) != release["version"]
    ):
        raise ValidationFailed({"manifest": [f"the manifest isn't {entry['id']} {release['version']}"]})
    return {
        "states": states,
        "entry": entry,
        "kind": kind,
        "release": release,
        "data": data,
        "digest": digest,
        "signature_checked": signed,
    }


def _release(module_id: str, version: str | None, directory: Kind | None) -> dict[str, Any]:
    """A module release, downloaded and checked like any (checksum, signature, identity, compatibility)."""
    found = download_release(module_id, version, directory, "modules")
    entry, release, data = found["entry"], found["release"], found["data"]
    manifest = mf.validate(data)
    if manifest.id != entry["id"] or manifest.version != release["version"]:
        raise ValidationFailed({"manifest": [f"the manifest is {manifest.id} {manifest.version}, not "
                                             f"{entry['id']} {release['version']}"]})  # fmt: skip
    problems = mf.compatibility(manifest)
    if problems:
        raise Conflict("This release can't run on this server: " + " ".join(problems))
    return {**found, "manifest": manifest}


def preview(module_id: str, version: str | None = None, directory: Kind | None = None) -> dict[str, Any]:
    """What a release asks for (permissions, capabilities, events, warnings) before an administrator installs it.
    The manifest is downloaded and checked exactly as for an install; nothing is registered."""
    found = _release(module_id, version, directory)
    report = svc.report(found["data"])
    return {**report, "id": module_id, "version": found["release"]["version"], "directory": found["kind"],
            "official": bool(found["entry"]["official"]), "manifest_sha256": found["digest"],
            "signature_checked": found["signature_checked"]}  # fmt: skip


def install(db: Session, user: User, module_id: str, version: str | None = None,
            directory: Kind | None = None) -> tuple[Module, str]:  # fmt: skip
    """Install (or move to) one release, chosen by an administrator. Returns the module and installed|updated."""
    found = _release(module_id, version, directory)
    states, entry, kind, release = found["states"], found["entry"], found["kind"], found["release"]
    data, manifest, digest = found["data"], found["manifest"], found["digest"]
    module = db.get(Module, manifest.id)
    if module is None:
        module = svc.register(db, user, data, manifest_url=release["manifest_url"], source="registry")
        action = "installed"
    else:
        if mf.parse_version(manifest.version) == mf.parse_version(module.version):
            raise Conflict(f"Version {module.version} is already installed.")
        module = svc.update(db, user, module, data, source="registry")
        module.manifest_url = release["manifest_url"]
        action = "updated"
    module.official = bool(entry["official"])  # official directory and verified signature
    module.update_available = None
    db.flush()
    audit.record(db, "module.registry_install", actor=user, target_type="module",
                 details={"module": module.id, "version": manifest.version, "action": action, "directory": kind,
                          "registry": states[kind]["url"], "verified": states[kind].get("verified", False),
                          "sha256": digest})  # fmt: skip
    return module, action


def check() -> dict[str, int]:
    """The scheduled directory refresh: flags updates of installed modules, installs nothing."""
    from sonara.db.session import session_scope

    if not any(configured_url(kind) for kind in KINDS):
        return {"disabled": 1}
    states = fetch_all(force=True)
    failed = sum(1 for s in states.values() if s["configured"] and s["error"])
    with session_scope() as db:
        return {"modules": len(entries(states)), "themes": len(entries(states, "themes")),
                "templates": len(entries(states, "templates")), "updates": flag_updates(db, states), "failed": failed}  # fmt: skip


# --- themes and templates from the registry ----------------------------------------------------------------------


def _listed(entry: dict[str, Any], installed_version: str | None = None) -> dict[str, Any]:
    releases = _sorted(entry["releases"])
    best = latest_compatible(entry)
    update = (best["version"] if best and installed_version
              and mf.parse_version(best["version"]) > mf.parse_version(installed_version) else None)  # fmt: skip
    return {**{k: v for k, v in entry.items() if k != "releases"},
            "releases": [{**r, "problems": _compatible(r)} for r in releases], "latest": releases[0]["version"],
            "latest_compatible": best["version"] if best else None, "compatible": best is not None,
            "installed_version": installed_version, "update_available": update}  # fmt: skip


def catalog(db: Session, states: dict[Kind, dict[str, Any]], user: User | None = None) -> dict[str, Any]:
    """Themes and templates in the registry, with what is installed here: themes for everybody, and of the templates
    those that stay connected to what they made (``user``'s presets and collections of Sonara Visualizer)."""
    from sonara.models import Theme
    from sonara.services.visualizer import packages

    installed = {t.id: t.version for t in db.scalars(select(Theme))}
    made = {i.package: i.version for i in packages.installed(db, user)} if user is not None else {}
    return {
        "configured": any(s["configured"] for s in states.values()),
        "server_version": __version__,
        "themes": [_listed(e, installed.get(e["id"])) for e in entries(states, "themes")],
        "templates": [_listed(e, made.get(e["id"])) for e in entries(states, "templates")],
    }


def install_theme(db: Session, user: User, theme_id: str, version: str | None = None) -> tuple[Any, str]:
    from sonara.services import themes

    found = download_release(theme_id, version, None, "themes")
    theme, action = themes.install(db, user, found["data"], source="registry", official=bool(found["entry"]["official"]),
                                   manifest_url=found["release"]["manifest_url"])  # fmt: skip
    audit.record(db, "theme.registry_install", actor=user, target_type="theme",
                 details={"theme": theme.id, "version": theme.version, "action": action, "sha256": found["digest"],
                          "official": theme.official})  # fmt: skip
    return theme, action


def preview_theme(db: Session, theme_id: str, version: str | None = None) -> dict[str, Any]:
    """What installing a theme release would bring: its parts, contrast checks and required modules (with what
    the registry offers for each)."""
    from sonara.services import themes

    found = download_release(theme_id, version, None, "themes")
    manifest = themes.validate(found["data"])
    listed = {e["id"]: e for e in entries(found["states"], "modules")}
    requirements = []
    for req in manifest.requires:
        module = db.get(Module, req.id)
        entry = listed.get(req.id)
        best = latest_compatible(entry) if entry else None
        state = ("missing" if module is None else "outdated" if req.minimum_version and
                 mf.parse_version(module.version) < mf.parse_version(req.minimum_version) else
                 "enabled" if module.status == "enabled" else "installed")  # fmt: skip
        requirements.append({"id": req.id, "minimum_version": req.minimum_version, "status": state,
                             "installed_version": module.version if module else None,
                             "in_registry": entry is not None, "name": entry["name"] if entry else (module.name if module else None),
                             "registry_version": best["version"] if best else None,
                             "official": bool(entry and entry.get("official"))})  # fmt: skip
    return {"id": manifest.id, "name": manifest.name, "version": manifest.version,
            "official": bool(found["entry"]["official"]), "manifest_sha256": found["digest"],
            "components": manifest.components.model_dump(mode="json"),
            "contrast": themes.report({m: c.model_dump(exclude_none=True) for m, c in manifest.modes.items()}),
            "requires": requirements, "suggests": [s.model_dump(mode="json") for s in manifest.suggests]}  # fmt: skip


def install_requirements(
    db: Session, user: User, theme_id: str, version: str | None = None
) -> list[dict[str, Any]]:
    """Register (or update) from the registry the modules a theme release requires and doesn't find here.
    Nothing is granted or enabled: each module waits for its permissions to be reviewed."""
    preview = preview_theme(db, theme_id, version)
    out = []
    for req in preview["requires"]:
        if req["status"] in ("enabled", "installed"):
            out.append({"id": req["id"], "action": "already_installed", "status": req["status"]})
            continue
        if not req["in_registry"]:
            out.append({"id": req["id"], "action": "not_in_registry", "status": req["status"]})
            continue
        module, action = install(db, user, req["id"])
        out.append({"id": module.id, "action": action, "status": module.status, "version": module.version,
                    "needs_review": [p.permission for p in svc.permissions(db, module.id) if p.status == "requested"]})  # fmt: skip
    return out


def template(template_id: str, version: str | None = None) -> tuple[Any, dict[str, Any]]:
    """A template release, downloaded, checked and validated (not applied)."""
    from sonara.services import templates

    found = download_release(template_id, version, None, "templates")
    return templates.validate(found["data"]), found
