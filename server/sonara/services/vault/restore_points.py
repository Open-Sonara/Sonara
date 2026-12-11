"""Reading a recovery point for the Explorer and selective restore (restore builder; decisions §4, §11).

* :func:`open_point` picks a copy that can be read (a stored or verified copy on an enabled destination, this
  server's folder first), opens its store and encryption and reads the manifest (cached: manifests never change).
* :func:`catalog_file`, :func:`files_file` and :func:`config_document` download the point's catalog index, files list
  and configuration snapshot once into the manifest cache (``cache/<destination id>/``), decrypted and checked
  against the manifest's SHA-256; :func:`database_archive` fetches the database archive into a work folder.
* :func:`chain` lists the points an incremental or differential point needs for its media (oldest first): a files
  list of such a point holds only the changes since its parent.

Bulk downloads (catalogs, files lists, archives, media) decrypt with pyrage, which holds the GIL: they run in Vault
jobs, never in request threads. Manifests and configuration snapshots are small and may be read in a request.
Downloads from destinations on Storage locations go through the ``restores`` background transfer kind and the
policies' download budgets (``budgets.check_object``/``record_transfer``).
"""

from __future__ import annotations

import gzip
import hashlib
import json
import logging
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.errors import Conflict, NotFound
from sonara.models import VaultDestination, VaultPointCopy, VaultRecoveryPoint
from sonara.services.vault import crypto, keys, paths, repository
from sonara.services.vault.repository import Encryption
from sonara.services.vault.store import StoreError, TransferBlocked, VaultStore, open_store

logger = logging.getLogger("sonara.vault.restore")

READABLE_COPIES = ("stored", "verified")
READABLE_POINTS = ("complete", "partial")
MAX_CONFIG_BYTES = 64 * 1024 * 1024
MAX_CHAIN = 400

__all__ = [
    "PointSource",
    "catalog_file",
    "chain",
    "config_document",
    "database_archive",
    "fetch_object",
    "files_file",
    "get_point",
    "open_point",
    "readable_copies",
]


@dataclass
class PointSource:
    """A point opened on one destination: where to read it and its manifest. Never log ``encryption``."""

    point: VaultRecoveryPoint
    destination: VaultDestination
    store: VaultStore
    encryption: Encryption
    manifest: dict[str, Any]

    @property
    def remote(self) -> bool:
        return self.destination.kind != "builtin"

    def part(self, name: str) -> dict[str, Any] | None:
        """A part of the manifest (``database``, ``files``, ``catalog``, ``config``) when the point has it."""
        entry = self.manifest.get(name)
        if isinstance(entry, dict) and isinstance(entry.get("object"), str) and _hex(entry.get("sha256")):
            return entry
        return None


def _hex(value: Any) -> bytes | None:
    if isinstance(value, str) and len(value) == 64:
        try:
            return bytes.fromhex(value)
        except ValueError:
            return None
    return None


def get_point(db: Session, point_id: uuid.UUID) -> VaultRecoveryPoint:
    """A recovery point that can be read (complete or partial); 404 otherwise."""
    point = db.get(VaultRecoveryPoint, point_id)
    if point is None or point.status not in READABLE_POINTS:
        raise NotFound("Recovery point not found.")
    return point


def readable_copies(db: Session, point: VaultRecoveryPoint) -> list[tuple[VaultPointCopy, VaultDestination]]:
    """The point's copies that can be read: stored or verified, on an enabled destination that isn't known to be
    unavailable. This server's folder first, then healthy destinations, then by name."""
    rows = db.execute(
        select(VaultPointCopy, VaultDestination)
        .join(VaultDestination, VaultDestination.id == VaultPointCopy.destination_id)
        .where(VaultPointCopy.point_id == point.id, VaultPointCopy.state.in_(READABLE_COPIES),
               VaultDestination.enabled.is_(True))
    ).all()  # fmt: skip
    found = [(c, d) for c, d in rows if d.health != "unavailable"] or [(c, d) for c, d in rows]
    return sorted(found, key=lambda cd: (cd[1].kind != "builtin", cd[1].health != "ok", cd[1].name))


def _manifest_cache(destination: VaultDestination, point_id: uuid.UUID) -> Path:
    return paths.cache_dir(destination.id) / f"point-{point_id}.json"


def open_point(
    db: Session, point: VaultRecoveryPoint, *, destination_id: uuid.UUID | None = None
) -> PointSource:
    """The point on its first readable copy (or on ``destination_id``). Raises ``Conflict`` (reason
    ``point_unreadable``) when no copy can be read now."""
    problems: list[str] = []
    for _copy, destination in readable_copies(db, point):
        if destination_id is not None and destination.id != destination_id:
            continue
        try:
            store = open_store(db, destination)
            encryption = keys.encryption_for(db, destination, reading=True)
            cached = _manifest_cache(destination, point.id)
            manifest: dict[str, Any] | None = None
            if cached.is_file():
                try:
                    manifest = json.loads(cached.read_text(encoding="utf-8"))
                except ValueError:
                    manifest = None
            if not isinstance(manifest, dict) or manifest.get("id") != str(point.id):
                manifest = repository.read_point_manifest(store, point.id, encryption)
                cached.write_text(json.dumps(manifest), encoding="utf-8")
            return PointSource(point, destination, store, encryption, manifest)
        except (StoreError, repository.RepositoryError, crypto.CryptoError, keys.KeyUnavailable) as exc:
            logger.info("recovery point %s unreadable on a destination: %s", point.id, type(exc).__name__)
            problems.append(destination.name)
    raise Conflict(
        "No destination holding this recovery point can be read right now.",
        details={"reason": "point_unreadable", "destinations": problems[:10]},
    )


def _budget(db: Session, source: PointSource, size: int) -> None:
    """Downloads from a destination on a Storage location: the policies' download budget first."""
    if not source.remote:
        return
    from sonara.services.vault import budgets

    reason = budgets.check_object(db, policy_id=None, destination_id=source.destination.id, size=size,
                                  direction="download")  # fmt: skip
    if reason is not None:
        raise TransferBlocked(reason)


def _record(db: Session, source: PointSource, size: int) -> None:
    if not source.remote:
        return
    from sonara.services.vault import budgets

    budgets.record_transfer(
        db, policy_id=None, destination_id=source.destination.id, downloaded=size, requests=1
    )


def fetch_object(
    db: Session,
    source: PointSource,
    name: str,
    target: Path,
    *,
    plaintext_sha256: bytes | None,
    plaintext_size: int | None = None,
    stored_size: int | None = None,
) -> crypto.StreamResult:
    """Download, decrypt and verify one object of the point's destination into ``target`` (promoted only after the
    SHA-256 matched). Budgets are checked first and the transfer recorded. Workers only."""
    size = int(stored_size or plaintext_size or 0)
    _budget(db, source, size)
    target.parent.mkdir(parents=True, exist_ok=True)
    result = repository.get_object(source.store, name, target, source.encryption, plaintext_sha256=plaintext_sha256,
                                   plaintext_size=plaintext_size)  # fmt: skip
    _record(db, source, int(result.stored_size or size))
    return result


def _cached_part(db: Session, source: PointSource, part: str) -> Path | None:
    entry = source.part(part)
    if entry is None:
        return None
    name = str(entry["object"])
    sha = _hex(entry.get("sha256"))
    target = paths.cache_dir(source.destination.id) / name.replace("/", "_").removesuffix(".age")
    if target.is_file() and sha is not None and _sha256(target) == sha:
        return target
    target.unlink(missing_ok=True)
    fetch_object(db, source, name, target, plaintext_sha256=sha, stored_size=entry.get("stored_size"))
    return target


def _sha256(path: Path) -> bytes:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while chunk := handle.read(1024 * 1024):
            digest.update(chunk)
    return digest.digest()


def catalog_file(db: Session, source: PointSource) -> Path | None:
    """The point's catalog index (gzip JSON lines) in the cache, or None when the point has none."""
    return _cached_part(db, source, "catalog")


def files_file(db: Session, source: PointSource) -> Path | None:
    """The point's files list (gzip JSON lines) in the cache, or None when the point lists no files."""
    return _cached_part(db, source, "files")


def config_document(db: Session, source: PointSource) -> dict[str, Any] | None:
    """The point's configuration snapshot (JSON, plain or gzip), or None when it has none. Small: fine in a
    request."""
    entry = source.part("config")
    if entry is None:
        return None
    if int(entry.get("size") or 0) > MAX_CONFIG_BYTES:
        raise Conflict("The configuration snapshot is too large to read.")
    path = _cached_part(db, source, "config")
    if path is None:
        return None
    data = path.read_bytes()
    if data[:2] == b"\x1f\x8b":
        data = gzip.decompress(data)
    try:
        document = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Conflict("The point's configuration snapshot is unreadable.") from None
    return document if isinstance(document, dict) else None


def database_archive(db: Session, source: PointSource, folder: Path) -> Path:
    """Fetch the point's database archive into ``folder`` (decrypted, checked). Raises ``Conflict`` when the point
    has no database."""
    entry = source.part("database")
    if entry is None:
        raise Conflict("This recovery point holds no database.", details={"reason": "no_database"})
    target = folder / f"database-{source.point.id}.tar.gz"
    if target.is_file() and _sha256(target) == _hex(entry.get("sha256")):
        return target
    target.unlink(missing_ok=True)
    fetch_object(db, source, str(entry["object"]), target, plaintext_sha256=_hex(entry.get("sha256")),
                 plaintext_size=entry.get("size"), stored_size=entry.get("stored_size"))  # fmt: skip
    return target


def chain(db: Session, point: VaultRecoveryPoint) -> list[VaultRecoveryPoint]:
    """The points whose files lists make up this point's media, oldest first: the point itself for a full point,
    else its parents back to (and including) the full one it builds on (a differential point's parent is its base).
    Raises ``Conflict`` (reason ``chain_broken``) when a needed point is gone."""
    found = [point]
    current = point
    while current.kind in ("incremental", "differential") and current.parent_id is not None:
        parent = db.get(VaultRecoveryPoint, current.parent_id)
        if parent is None or parent.status not in READABLE_POINTS:
            raise Conflict("A recovery point this one builds on is gone, so its files can't be listed.",
                           details={"reason": "chain_broken"})  # fmt: skip
        found.append(parent)
        current = parent
        if len(found) > MAX_CHAIN:
            raise Conflict(
                "This recovery point's chain is too long to read.", details={"reason": "chain_broken"}
            )
    return list(reversed(found))


def file_entries(path: Path) -> Iterator[dict[str, Any]]:
    """The entries of a files list (``repository.read_jsonl``)."""
    yield from repository.read_jsonl(path)
