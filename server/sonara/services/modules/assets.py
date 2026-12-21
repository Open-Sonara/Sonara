"""Files of modules: what custom components are made of (Phase 26, ``ui:custom_code``), and presets for the Visualizer
(Phase 44, ``visualizer:extend``; they are read once, by ``services/visualizer/extensions.py``, and never served).

A module that shows its own interface code lists every file in its manifest (``assets.files``: path and SHA-256).
When the module is enabled with ``ui:custom_code`` granted (and again after an update, a reload or a new grant),
Sonara downloads the files once, from ``assets.base_url`` (https, public addresses) or from the module itself
(``GET /sonara/v1/assets/<path>``, signed like every request), checks each checksum and stores them. A registry
release's manifest is signed, so what an administrator approves is exactly what runs.

Sonara serves the files itself at ``/api/v1/modules/<id>/ui-assets/<token>/<path>`` with a policy that turns any
page into a sandbox: an opaque origin (no cookies, storage or access to Sonara's pages), scripts only from those
files, and no network access at all (``connect-src 'none'``, no forms, no frames, no navigation). The module never
learns who loads what. The token in the address (a keyed hash of the module, its version and the day) keeps the
files private to people signed in to this server; the web app gets fresh addresses from ``GET /modules/extensions``.
"""

from __future__ import annotations

import hashlib
import hmac
import time
from typing import Any

import httpx
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.core.crypto import derive_key
from sonara.core.errors import NotFound
from sonara.models import Module, ModuleAsset
from sonara.services.modules import client
from sonara.services.modules import manifest as mf
from sonara.services.modules.service import granted

# The policy every component file is served with (the sandbox; see the module docstring).
POLICY = ("sandbox allow-scripts; default-src 'none'; script-src 'self' 'unsafe-inline' 'wasm-unsafe-eval'; "
          "style-src 'self' 'unsafe-inline'; img-src 'self' data: blob:; font-src 'self' data:; media-src 'none'; "
          "connect-src 'none'; frame-src 'none'; worker-src 'none'; manifest-src 'none'; object-src 'none'; "
          "form-action 'none'; base-uri 'none'; frame-ancestors 'self'")  # fmt: skip
HEADERS = {"Content-Security-Policy": POLICY, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
           # scripts and fonts are fetched with CORS from the sandbox's opaque origin ("null")
           "Access-Control-Allow-Origin": "*", "Cross-Origin-Resource-Policy": "cross-origin",
           "Cache-Control": "private, max-age=86400"}  # fmt: skip
DAY = 86400


class AssetError(Exception):
    pass


def wanted(db: Session, module: Module) -> dict[str, str]:
    """The files that should be here, path → SHA-256: all of them with ui:custom_code, only the presets of
    ``visualizer_extensions`` with visualizer:extend alone. Nothing for a module that declares no files."""
    manifest = module.manifest or {}
    files = {f["path"]: f["sha256"] for f in (manifest.get("assets") or {}).get("files") or []}
    allowed = granted(db, module.id) if files else frozenset()
    if "ui:custom_code" in allowed:
        return files
    if mf.VISUALIZER_PERMISSION not in allowed:
        return {}
    presets = {p for e in manifest.get("visualizer_extensions") or [] for p in e.get("files") or []}
    return {path: digest for path, digest in files.items() if path in presets}


def _type(path: str) -> str:
    return mf.ASSET_TYPES["." + path.rsplit(".", 1)[-1].lower()]


def _download(db: Session, module: Module, base_url: str | None, path: str) -> bytes:
    if base_url:
        try:
            _, response = outbound.fetch(
                base_url + path, max_bytes=mf.MAX_ASSET_BYTES, allow_http=False, timeout=20.0
            )
        except (outbound.UnsafeDestination, httpx.HTTPError) as exc:
            raise AssetError(f"{path}: {exc}") from exc
        if response.status_code != 200:
            raise AssetError(f"{path}: HTTP {response.status_code}")
        return response.content
    try:
        return client.get_file(db, module, "/assets/" + path, max_bytes=mf.MAX_ASSET_BYTES)
    except client.ModuleCallError as exc:
        raise AssetError(f"{path}: {exc.message}") from exc


def sync(db: Session, module: Module, *, force: bool = False) -> str | None:
    """Download and store the files when they should be here (removing them otherwise). Returns a warning."""
    expected = wanted(db, module)
    if not expected:
        db.execute(delete(ModuleAsset).where(ModuleAsset.module_id == module.id))
        module.assets_version, module.assets_error = None, None
        db.flush()
        return None
    spec = module.manifest["assets"]
    stored = {
        a.path: a.sha256 for a in db.scalars(select(ModuleAsset).where(ModuleAsset.module_id == module.id))
    }
    if not force and stored == expected and module.assets_version == module.version:
        return None
    files: list[ModuleAsset] = []
    total = 0
    try:
        for path, digest in expected.items():
            data = _download(db, module, spec.get("base_url"), path)
            if hashlib.sha256(data).hexdigest() != digest:
                raise AssetError(f"{path} doesn't match its checksum in the manifest")
            total += len(data)
            if total > mf.MAX_ASSETS_TOTAL:
                raise AssetError(
                    f"the files are larger than {mf.MAX_ASSETS_TOTAL // (1024 * 1024)} MB together"
                )
            files.append(ModuleAsset(module_id=module.id, path=path, sha256=digest, content_type=_type(path),
                                     size=len(data), data=data))  # fmt: skip
    except AssetError as exc:
        module.assets_error = str(exc)[:1000]
        client.record(db, module, "lifecycle", "error", f"files: {exc}")
        db.flush()
        return f"Its files couldn't be downloaded ({exc}); its custom components stay off and its presets stay as they were until a reload."
    db.execute(delete(ModuleAsset).where(ModuleAsset.module_id == module.id))
    db.add_all(files)
    module.assets_version, module.assets_error = module.version, None
    client.record(db, module, "lifecycle", "ok", f"files: {len(files)}, {total} bytes")
    db.flush()
    return None


def ready(db: Session, module: Module) -> bool:
    """Whether its custom components can be shown."""
    here = module.assets_version == module.version and not module.assets_error
    return here and "ui:custom_code" in granted(db, module.id) and bool(wanted(db, module))


# --- addresses ---------------------------------------------------------------------------------------------------


def token(module: Module, *, day: int | None = None) -> str:
    day = int(time.time() // DAY) if day is None else day
    message = f"{module.id}:{module.version}:{day}".encode()
    return hmac.new(derive_key("module-ui-assets"), message, hashlib.sha256).hexdigest()[:32]


def url(module: Module, path: str) -> str:
    return f"/api/v1/modules/{module.id}/ui-assets/{token(module)}/{path}"


def _valid(module: Module, value: str) -> bool:
    today = int(time.time() // DAY)
    return any(hmac.compare_digest(token(module, day=d), value) for d in (today, today - 1))


def serve(db: Session, module_id: str, value: str, path: str) -> tuple[bytes, str]:
    """A stored file for a valid address (yesterday's addresses still work), or NotFound."""
    module = db.get(Module, module_id)
    if module is None or module.status != "enabled" or not _valid(module, value) or not ready(db, module):
        raise NotFound("No such file.")
    asset = db.get(ModuleAsset, (module_id, path))
    if asset is None:
        raise NotFound("No such file.")
    return asset.data, asset.content_type


def status(db: Session, module: Module) -> dict[str, Any]:
    """For administrators: whether the files are here. ``allowed``: a permission that needs them was granted."""
    spec, needed = (module.manifest or {}).get("assets"), wanted(db, module)
    count = len(db.scalars(select(ModuleAsset.path).where(ModuleAsset.module_id == module.id)).all())
    return {"declared": len(needed) or (len(spec["files"]) if spec else 0), "stored": count, "version": module.assets_version,
            "error": module.assets_error, "source": (spec or {}).get("base_url") or ("module" if spec else None),
            "allowed": bool(needed)}  # fmt: skip
