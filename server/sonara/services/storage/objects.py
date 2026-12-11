"""Location-level object helpers: verified uploads, downloads to a file, verified copies between locations, and
audited deletes. Jobs, backups, artwork and the media layer build on these instead of calling adapters directly.

Integrity order (contract §4, §9), used by :func:`verify`:

1. ``provider_checksum``: the provider returned a full-object SHA-256 and it matches ours;
2. ``content_md5``: the provider validated ``Content-MD5`` on a single-part upload;
3. ``sha256``: the object was read back and hashed (``storage.verify_by_readback``, on by default), or a local
   write hashed what it wrote;
4. ``size``: only the size matched (only when nothing better is possible, or a person chose it).

**An S3 ETag is never used as a checksum.** Nothing deletes a source before its copy is verified, and nothing here
deletes a library's primary file unless the caller explicitly says so (``allow_primary=True``).
"""

from __future__ import annotations

import contextlib
import hashlib
import logging
import os
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, LibraryRoot, MediaAssetLocation, StorageLocation, User
from sonara.services import audit
from sonara.services.storage import config, registry
from sonara.services.storage.base import (
    Capability,
    ChecksumMismatch,
    ObjectInfo,
    QuotaExceeded,
    ReadOnlyLocation,
    StorageAdapter,
    validate_key,
)

logger = logging.getLogger("sonara.storage.objects")

CHUNK = 1024 * 1024
VerifyMethod = Literal["sha256", "provider_checksum", "content_md5", "size"]


@dataclass(frozen=True)
class CopyResult:
    info: ObjectInfo
    sha256: bytes | None
    method: VerifyMethod


def sha256_file(path: Path) -> bytes:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(CHUNK), b""):
            digest.update(chunk)
    return digest.digest()


def readback_sha256(adapter: StorageAdapter, key: str) -> tuple[bytes, int]:
    """Read an object back and hash it (verification when the provider can't check a SHA-256 itself)."""
    digest = hashlib.sha256()
    size = 0
    stream = adapter.open(key)
    try:
        for chunk in stream:
            digest.update(chunk)
            size += len(chunk)
    finally:
        stream.close()
    return digest.digest(), size


def verify(
    adapter: StorageAdapter,
    key: str,
    *,
    size: int,
    sha256: bytes | None,
    info: ObjectInfo,
    readback: bool = True,
    mode: Literal["checksum", "size"] = "checksum",
    uploaded: bool = True,
) -> VerifyMethod:
    """Verify that ``key`` holds ``size`` bytes with SHA-256 ``sha256``; raises :class:`ChecksumMismatch`.

    ``uploaded`` is False after a server-side copy (no Content-MD5 was checked then)."""
    if info.size != size:
        raise ChecksumMismatch(
            f"The object has {info.size} bytes; {size} were expected.", location_id=adapter.location_id
        )
    if mode == "size" or sha256 is None:
        return "size"
    if info.checksum_sha256 is not None:
        if info.checksum_sha256 != sha256:
            raise ChecksumMismatch("The object's SHA-256 doesn't match.", location_id=adapter.location_id)
        return "sha256" if adapter.kind == "local" else "provider_checksum"
    inner = getattr(adapter, "inner", adapter)
    single_part = size <= int(getattr(inner, "multipart_threshold", 0) or 0)
    if (uploaded and single_part and adapter.supports(Capability.CONTENT_MD5)
            and not adapter.supports(Capability.CHECKSUM_SHA256)):  # fmt: skip
        return "content_md5"
    if readback:
        actual, actual_size = readback_sha256(adapter, key)
        if actual != sha256 or actual_size != size:
            raise ChecksumMismatch(
                "Reading the object back gave a different SHA-256.", location_id=adapter.location_id
            )
        return "sha256"
    return "size"


# --- quota --------------------------------------------------------------------------------------------------------


def _quota_flag(location_id: uuid.UUID) -> str:
    return f"storage:quota:{location_id}"


def quota_status(db: Session, location: StorageLocation, used: int) -> bool:
    """Record whether ``location`` is over its quota at ``used`` bytes; emits ``storage.quota_exceeded`` (and
    notifies administrators) once per crossing. Returns True when over."""
    if not location.quota_bytes:
        return False
    over = used >= location.quota_bytes
    try:
        r = get_redis()
        if not over:
            r.delete(_quota_flag(location.id))
            return False
        first = bool(r.set(_quota_flag(location.id), "1", nx=True))
    except Exception:
        first = over
    if first:
        from sonara.services import hooks, notifications

        hooks.emit(db, "storage.quota_exceeded", {"location": {"id": str(location.id), "name": location.name},
                                                  "used_bytes": int(used), "quota_bytes": int(location.quota_bytes)})  # fmt: skip
        notifications.notify_permission(
            db, "storage.manage", "system", f"Storage location “{location.name}” is full",
            "It reached its quota. New files aren't placed there until you raise the quota or free space.",
            data={"location_id": str(location.id)}, group_key=f"storage-quota:{location.id}")  # fmt: skip
    return over


def check_quota(db: Session, location: StorageLocation, size: int) -> None:
    """Refuse an upload of ``size`` bytes that would exceed the location's quota."""
    if location.quota_bytes and (location.used_bytes or 0) + size > location.quota_bytes:
        quota_status(db, location, (location.used_bytes or 0) + size)
        raise QuotaExceeded(f"The location “{location.name}” doesn't have room for this file (quota reached).",
                            location_id=location.id)  # fmt: skip


def add_used(db: Session, location: StorageLocation, delta: int) -> None:
    """Count ``delta`` bytes (one object more, or fewer when negative) against a location's usage, for callers that
    write or delete through the adapter themselves (Sonara Vault's stores)."""
    _add_used(db, location, delta)


def _add_used(db: Session, location: StorageLocation, delta: int) -> None:
    if location.used_bytes is None or not delta:
        return
    db.execute(update(StorageLocation).where(StorageLocation.id == location.id)
               .values(used_bytes=StorageLocation.used_bytes + delta, object_count=StorageLocation.object_count + (1 if delta > 0 else -1)))  # fmt: skip
    db.expire(location, ["used_bytes", "object_count"])


# --- operations ---------------------------------------------------------------------------------------------------


def put_file(
    db: Session,
    location: StorageLocation,
    key: str,
    path: Path,
    *,
    content_type: str | None = None,
    sha256: bytes | None = None,
    storage_class: str | None = None,
    if_none_match: bool = False,
    foreground: bool = False,
    adapter: StorageAdapter | None = None,
    readback: bool | None = None,
) -> CopyResult:
    """Upload a local file to a location and verify it. Respects read-only locations and quotas. ``readback``: read
    the object back to check its SHA-256 when the provider can't (None: the ``verify_by_readback`` setting; Sonara
    Vault passes False and verifies on its own schedule)."""
    validate_key(key)
    if location.mode == "read_only":
        raise ReadOnlyLocation(f"The location “{location.name}” is read-only.", location_id=location.id)
    size = path.stat().st_size
    check_quota(db, location, size)
    digest = sha256 or sha256_file(path)
    adapter = adapter or registry.adapter_for(db, location, foreground=foreground)
    info = adapter.write_file(key, path, content_type=content_type, sha256=digest, storage_class=storage_class,
                              if_none_match=if_none_match)  # fmt: skip
    if readback is None:
        readback = config.settings(db).verify_by_readback
    try:
        method = verify(adapter, key, size=size, sha256=digest, info=info, readback=readback)
    except ChecksumMismatch:
        with contextlib.suppress(Exception):
            adapter.delete(key)  # never leave a bad copy behind under the expected key
        raise
    _add_used(db, location, size)
    return CopyResult(info=info, sha256=digest, method=method)


def get_to_file(
    db: Session,
    location: StorageLocation,
    key: str,
    target: Path,
    *,
    max_bytes: int | None = None,
    foreground: bool = False,
    adapter: StorageAdapter | None = None,
) -> tuple[ObjectInfo, bytes]:
    """Download an object to ``target`` (atomically: a temporary file in the same folder, then rename). Returns the
    object's details and the SHA-256 of what arrived."""
    adapter = adapter or registry.adapter_for(db, location, foreground=foreground)
    info = adapter.head(key)
    if max_bytes is not None and info.size > max_bytes:
        raise QuotaExceeded(f"The object is larger than {max_bytes} bytes.", location_id=location.id)
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(f".{target.name[:100]}.{uuid.uuid4().hex}.partial")
    digest = hashlib.sha256()
    size = 0
    try:
        stream = adapter.open(key)
        try:
            with temp.open("wb") as out:
                for chunk in stream:
                    out.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
                out.flush()
                os.fsync(out.fileno())
        finally:
            stream.close()
        if size != info.size:
            raise ChecksumMismatch(
                f"{size} bytes arrived; the object has {info.size}.", location_id=location.id
            )
        if info.checksum_sha256 is not None and info.checksum_sha256 != digest.digest():
            raise ChecksumMismatch(
                "The downloaded file's SHA-256 doesn't match the provider's.", location_id=location.id
            )
        os.replace(temp, target)
    finally:
        temp.unlink(missing_ok=True)
    return info, digest.digest()


def copy(
    db: Session,
    src_location: StorageLocation,
    src_key: str,
    dest_location: StorageLocation,
    dest_key: str,
    *,
    verify_mode: Literal["checksum", "size"] = "checksum",
    sha256: bytes | None = None,
    if_none_match: bool = False,
) -> CopyResult:
    """Copy an object between (or within) locations and verify the copy. Server-side when both are on the same
    provider and it supports server-side copy; otherwise streamed through Sonara with a SHA-256 computed on the
    way. The source is never touched."""
    validate_key(dest_key)
    if dest_location.mode == "read_only":
        raise ReadOnlyLocation(
            f"The location “{dest_location.name}” is read-only.", location_id=dest_location.id
        )
    src = registry.adapter_for(db, src_location)
    dest = registry.adapter_for(db, dest_location)
    src_info = src.head(src_key)
    check_quota(db, dest_location, src_info.size)
    readback = config.settings(db).verify_by_readback
    same_provider = src_location.provider_id == dest_location.provider_id and dest.supports(
        Capability.SERVER_SIDE_COPY
    )
    server_side = same_provider and src.kind != "local"
    if server_side:
        info = dest.copy(src_key, dest_key, src=src)
        digest = sha256 or src_info.checksum_sha256
        if digest is None and verify_mode == "checksum" and readback:
            digest, _ = readback_sha256(src, src_key)
    else:
        local = src.local_path(src_key)
        if local is not None and dest.kind != "local":
            digest = sha256 or sha256_file(local)
            info = dest.write_file(dest_key, local, sha256=digest, if_none_match=if_none_match)
        elif local is not None:
            digest = sha256 or sha256_file(local)
            info = dest.copy(src_key, dest_key, src=src)
        else:
            hasher = hashlib.sha256()
            stream = src.open(src_key)

            def hashed() -> Iterator[bytes]:
                for chunk in stream:
                    hasher.update(chunk)
                    yield chunk

            try:
                info = dest.write_stream(dest_key, hashed(), size=src_info.size, if_none_match=if_none_match)
            finally:
                stream.close()
            digest = hasher.digest()
            if sha256 is not None and digest != sha256:
                with contextlib.suppress(Exception):
                    dest.delete(dest_key)
                raise ChecksumMismatch(
                    "The source's SHA-256 changed while copying.", location_id=src_location.id
                )
    try:
        method = verify(dest, dest_key, size=src_info.size, sha256=digest, info=info, readback=readback,
                        mode=verify_mode, uploaded=not server_side)  # fmt: skip
    except ChecksumMismatch:
        with contextlib.suppress(Exception):
            dest.delete(dest_key)
        raise
    _add_used(db, dest_location, src_info.size)
    return CopyResult(info=info, sha256=digest, method=method)


def is_primary(db: Session, location: StorageLocation, key: str) -> bool:
    """Whether ``key`` on ``location`` is a library file's primary copy."""
    root_id = db.scalar(select(LibraryRoot.id).where(LibraryRoot.storage_location_id == location.id))
    if root_id is None:
        return False
    return db.scalar(select(AudioFile.id).where(AudioFile.library_root_id == root_id,
                                                 AudioFile.relative_path == key).limit(1)) is not None  # fmt: skip


def _count_early_deletion(db: Session, location: StorageLocation, key: str, size: int | None) -> None:
    """Count the days left of the minimum storage duration when an object goes sooner (Phase 34 cost estimates):
    bytes * days left, from the copy row or library file that recorded when it was stored. Never raises."""
    from sonara.services.storage import costs, usage

    try:
        days = costs.effective_pricing(db, location).get("minimum_storage_days")
        if not isinstance(days, int) or isinstance(days, bool) or days <= 0:
            return
        row = db.execute(select(MediaAssetLocation.created_at, MediaAssetLocation.size_bytes).where(
            MediaAssetLocation.location_id == location.id, MediaAssetLocation.object_key == key)
            .order_by(MediaAssetLocation.created_at.desc()).limit(1)).first()  # fmt: skip
        if row is None:
            root_id = db.scalar(select(LibraryRoot.id).where(LibraryRoot.storage_location_id == location.id))
            if root_id is not None:
                row = db.execute(select(AudioFile.created_at, AudioFile.size_bytes).where(
                    AudioFile.library_root_id == root_id, AudioFile.relative_path == key).limit(1)).first()  # fmt: skip
        if row is None or row[0] is None:
            return
        stored_days = max(0, (utcnow() - row[0]).days)
        left = days - stored_days
        nbytes = int(size or row[1] or 0)
        if left > 0 and nbytes > 0:
            usage.count(location.id, early_delete_byte_days=nbytes * left)
    except Exception:
        logger.debug("early deletion not counted", exc_info=True)


def delete(
    db: Session,
    location: StorageLocation,
    key: str,
    *,
    actor: User | None,
    reason: str,
    version: str | None = None,
    allow_primary: bool = False,
    ip_address: str | None = None,
    size: int | None = None,
) -> None:
    """Delete an object (audited as ``storage.object.delete``). Read-only locations are refused, and so is a library
    file's primary copy unless ``allow_primary`` (a person explicitly configured it, e.g. a migration's
    ``delete_source`` after the destination was verified)."""
    validate_key(key)
    if location.mode == "read_only":
        raise ReadOnlyLocation(f"The location “{location.name}” is read-only.", location_id=location.id)
    if not allow_primary and is_primary(db, location, key):
        raise ReadOnlyLocation(
            "This is a library file's primary copy; Sonara doesn't delete it.", location_id=location.id
        )
    registry.adapter_for(db, location).delete(key, version=version)
    _count_early_deletion(db, location, key, size)
    audit.record(db, "storage.object.delete", actor=actor, target_type="storage_location", target_id=location.id,
                 ip_address=ip_address, details={"location": location.name, "key": key, "reason": reason,
                                                 "version": version})  # fmt: skip
    if size:
        _add_used(db, location, -size)
