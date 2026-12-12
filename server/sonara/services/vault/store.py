"""Where a Vault repository's bytes live: one interface (:class:`VaultStore`) over three stores.

* :class:`LocalStore` — a folder (the built-in destination ``<SONARA_BACKUP_DIR>/vault/repo/``, or a repository a
  person copied to disk for the command-line recovery). Atomic writes (a temporary file in the same folder, fsync,
  then a hard link or rename).
* :class:`LocationStore` — a repository under ``<location prefix>/<destination prefix>/`` on a Sonara Storage
  location, through ``services.storage`` (its circuit breaker, rate limits, quotas and usage accounting). Uploads run
  as ``backups`` background transfers and downloads as ``restores`` ones; before each object the store asks the
  background transfer manager and, for locations not on this server, the cost and budget restrictions whether
  background work may run now (:class:`TransferBlocked`, the Quality ``transfer_paused`` pattern). Uploads are
  checked by size and the provider's full-object SHA-256 when it returns one; Vault never reads an object back on
  upload (verification runs on its own schedule).
* :class:`S3Store` — an S3 bucket without any database rows (``S3Store.from_url``), for the command-line recovery.

Names are repository-relative (``sonara-vault.json``, ``objects/ab/<hex>``, ``points/<id>.json``…) and validated like
Storage keys. Writes of content objects use ``if_none_match`` so an existing object is never overwritten.
Error messages never contain credentials, URLs or absolute paths.
"""

from __future__ import annotations

import contextlib
import hashlib
import os
import uuid
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any, BinaryIO

from sonara.core.errors import PathNotAllowed
from sonara.core.paths import safe_join

if TYPE_CHECKING:
    from sqlalchemy.orm import Session

    from sonara.models import StorageLocation, VaultDestination
    from sonara.services.storage.base import StorageAdapter

CHUNK = 1024 * 1024
MAX_SMALL_BYTES = 64 * 1024 * 1024  # get_bytes: manifests, catalogs, key files, deletion records
_TEMP_MARK = ".vault-partial-"
_BLOCK_CHECK_S = 5.0

__all__ = [
    "IntegrityError",
    "LocalStore",
    "LocationStore",
    "ObjectExists",
    "ObjectMissing",
    "QuotaReached",
    "S3Store",
    "StoreCapabilities",
    "StoreError",
    "StoreUnavailable",
    "StoredObject",
    "TransferBlocked",
    "VaultStore",
    "open_store",
    "validate_name",
]


# --- errors -------------------------------------------------------------------------------------------------------


class StoreError(Exception):
    """A destination couldn't do what was asked. The message is safe to show (no paths, URLs or credentials)."""


class ObjectMissing(StoreError):
    """The object isn't there."""


class ObjectExists(StoreError):
    """``if_none_match`` and an object with this name already exists (never overwritten)."""


class StoreUnavailable(StoreError):
    """The destination doesn't answer now (network, provider outage, circuit open, busy): wait and try again."""


class TransferBlocked(StoreError):
    """Background transfers may not run now (a pause, a transfer window, a cost or budget restriction): wait.
    ``reason`` is the person-readable reason."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class QuotaReached(StoreError):
    """The location's quota has no room for this object."""


class IntegrityError(StoreError):
    """What was written or read doesn't have the expected size or SHA-256."""


# --- types --------------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class StoredObject:
    name: str
    size: int
    sha256: bytes | None = None  # the stored bytes' full-object SHA-256 when known (never an ETag)
    version_id: str | None = None
    modified_at: datetime | None = None
    # the provider-enforced retention (S3 Object Lock) this write set, when the destination sets one (Phase 40, BP)
    retain_until: datetime | None = None


@dataclass(frozen=True)
class StoreCapabilities:
    local: bool  # on this server's filesystem (a local or mounted folder)
    versioning: bool  # the provider keeps object versions (declared or detected)
    provider_sha256: bool  # the provider checks and returns full-object SHA-256 checksums
    conditional_write: bool  # writes can refuse to replace an existing object

    def to_dict(self) -> dict[str, bool]:
        return {"local": self.local, "versioning": self.versioning, "provider_sha256": self.provider_sha256,
                "conditional_write": self.conditional_write}  # fmt: skip


def validate_name(name: str) -> str:
    """A repository-relative object name: a relative POSIX path without empty, ``.`` or ``..`` segments."""
    if not isinstance(name, str) or not name or len(name.encode("utf-8")) > 900:
        raise StoreError("Invalid object name.")
    if name.startswith("/") or "\\" in name or (len(name) > 1 and name[1] == ":"):
        raise StoreError("Invalid object name.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in name):
        raise StoreError("Invalid object name.")
    if any(part in ("", ".", "..") for part in name.split("/")) or _TEMP_MARK in name:
        raise StoreError("Invalid object name.")
    return name


class _ChunkReader:
    """A file-like ``read(n)`` over an iterator of chunks (for age streaming and hashing)."""

    def __init__(self, chunks: Iterator[bytes]) -> None:
        self._chunks = chunks
        self._buffer = bytearray()
        self._done = False

    def read(self, n: int = -1, /) -> bytes:
        while not self._done and (n < 0 or len(self._buffer) < n):
            try:
                self._buffer.extend(next(self._chunks))
            except StopIteration:
                self._done = True
        if n < 0 or n >= len(self._buffer):
            data = bytes(self._buffer)
            self._buffer.clear()
            return data
        data = bytes(self._buffer[:n])
        del self._buffer[:n]
        return data


# --- the interface ------------------------------------------------------------------------------------------------


class VaultStore(ABC):
    """A repository's storage. Every method may raise :class:`StoreError` subclasses."""

    label: str = ""  # safe to show and log (no paths, URLs or credentials)
    capabilities: StoreCapabilities

    @abstractmethod
    def put_file(
        self,
        name: str,
        source: Path,
        *,
        size: int | None = None,
        sha256: bytes | None = None,
        if_none_match: bool = True,
        storage_class: str | None = None,
    ) -> StoredObject:
        """Store ``source`` under ``name``. ``size``/``sha256``: of the bytes being stored (checked when given;
        providers that check SHA-256 receive it). ``if_none_match``: refuse (:class:`ObjectExists`) when the name
        exists. Returns what is stored."""

    def put_bytes(self, name: str, data: bytes, *, if_none_match: bool = True) -> StoredObject:
        """Store small data (headers, manifests, key files, deletion records)."""
        from sonara.services.vault import paths

        with paths.scratch("put") as folder:
            temp = folder / "data"
            temp.write_bytes(data)
            return self.put_file(name, temp, size=len(data), sha256=hashlib.sha256(data).digest(),
                                 if_none_match=if_none_match)  # fmt: skip

    @abstractmethod
    def open(self, name: str) -> contextlib.AbstractContextManager[Any]:
        """``with store.open(name) as fh:`` — a readable stream (``fh.read(n)``) of the stored bytes."""

    def get_to_file(self, name: str, target: Path, *, size: int | None = None) -> StoredObject:
        """Download to ``target`` atomically (``<target>.partial`` then rename); checks ``size`` when given and the
        provider's SHA-256 when it has one. Returns the object with the SHA-256 of what arrived."""
        partial = target.with_name(target.name + ".partial")
        target.parent.mkdir(parents=True, exist_ok=True)
        digest, written = hashlib.sha256(), 0
        try:
            with self.open(name) as source, open(partial, "wb") as out:
                while chunk := source.read(CHUNK):
                    out.write(chunk)
                    digest.update(chunk)
                    written += len(chunk)
                out.flush()
                os.fsync(out.fileno())
            if size is not None and written != size:
                raise IntegrityError(f"{written} bytes arrived; {size} were expected.")
            os.replace(partial, target)
        except BaseException:
            with contextlib.suppress(OSError):
                partial.unlink()
            raise
        return StoredObject(name=name, size=written, sha256=digest.digest())

    def get_bytes(self, name: str, *, max_bytes: int = MAX_SMALL_BYTES) -> bytes:
        """Read a small object whole (refuses objects larger than ``max_bytes``)."""
        with self.open(name) as source:
            data = source.read(max_bytes + 1)
        if len(data) > max_bytes:
            raise StoreError("The object is larger than expected.")
        return bytes(data)

    @abstractmethod
    def head(self, name: str) -> StoredObject | None:
        """The object's size (and SHA-256 and version when the provider gives them), or None when missing."""

    def exists(self, name: str) -> bool:
        return self.head(name) is not None

    @abstractmethod
    def list(self, prefix: str = "") -> Iterator[StoredObject]:
        """Every object whose name starts with ``prefix``, in name order, fetched page by page."""

    @abstractmethod
    def delete(self, name: str, *, version_id: str | None = None, size: int | None = None) -> None:
        """Delete an object (or one version of it). A missing object is not an error. ``size`` keeps a location's
        usage accounting right."""

    def local_path(self, name: str) -> Path | None:
        """The real file of ``name`` when the store is a local folder (read it in place), else None."""
        return None


# --- a local folder -----------------------------------------------------------------------------------------------


def _fsync_dir(path: Path) -> None:
    if os.name != "posix":
        return
    with contextlib.suppress(OSError):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def _utc(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, tz=UTC)


class LocalStore(VaultStore):
    """A repository in a folder on this server."""

    def __init__(self, root: Path, *, label: str = "Local folder", read_only: bool = False) -> None:
        self.root = Path(root)
        self.label = label
        self.read_only = read_only
        self.capabilities = StoreCapabilities(local=True, versioning=False, provider_sha256=False,
                                              conditional_write=True)  # fmt: skip

    def _path(self, name: str) -> Path:
        validate_name(name)
        try:
            return safe_join(self.root, name)
        except PathNotAllowed:
            raise StoreError("Invalid object name.") from None

    def local_path(self, name: str) -> Path | None:
        return self._path(name)

    def put_file(
        self,
        name: str,
        source: Path,
        *,
        size: int | None = None,
        sha256: bytes | None = None,
        if_none_match: bool = True,
        storage_class: str | None = None,
    ) -> StoredObject:
        if self.read_only:
            raise StoreError("This repository is read-only.")
        target = self._path(name)
        if if_none_match and target.exists():
            raise ObjectExists("An object with this name already exists.")
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
        except OSError:
            raise StoreUnavailable("The backup folder can't be written.") from None
        temp = target.with_name(f".{target.name[:120]}{_TEMP_MARK}{uuid.uuid4().hex}")
        digest, written = hashlib.sha256(), 0
        try:
            with open(source, "rb") as src, open(temp, "wb") as out:
                while chunk := src.read(CHUNK):
                    out.write(chunk)
                    digest.update(chunk)
                    written += len(chunk)
                out.flush()
                os.fsync(out.fileno())
            if size is not None and written != size:
                raise IntegrityError(f"{written} bytes were written; {size} were expected.")
            if sha256 is not None and digest.digest() != sha256:
                raise IntegrityError("The SHA-256 of the written object doesn't match.")
            self._commit(temp, target, if_none_match=if_none_match)
        except OSError as exc:
            raise StoreUnavailable("The backup folder can't be written.") from exc
        finally:
            temp.unlink(missing_ok=True)
        st = target.stat()
        return StoredObject(name=name, size=st.st_size, sha256=digest.digest(), modified_at=_utc(st.st_mtime))

    @staticmethod
    def _commit(temp: Path, target: Path, *, if_none_match: bool) -> None:
        if if_none_match:
            try:
                os.link(temp, target)  # fails when the target exists: never overwrites
            except FileExistsError:
                raise ObjectExists("An object with this name already exists.") from None
            except OSError:
                if target.exists():
                    raise ObjectExists("An object with this name already exists.") from None
                os.replace(temp, target)
        else:
            os.replace(temp, target)
        _fsync_dir(target.parent)

    @contextlib.contextmanager
    def open(self, name: str) -> Iterator[BinaryIO]:
        path = self._path(name)
        try:
            handle = open(path, "rb")  # noqa: SIM115 - closed below
        except FileNotFoundError:
            raise ObjectMissing("The object isn't there.") from None
        except OSError as exc:
            raise StoreUnavailable("The backup folder can't be read.") from exc
        try:
            yield handle
        finally:
            handle.close()

    def head(self, name: str) -> StoredObject | None:
        path = self._path(name)
        try:
            st = path.stat()
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise StoreUnavailable("The backup folder can't be read.") from exc
        if not path.is_file():
            return None
        return StoredObject(name=name, size=st.st_size, modified_at=_utc(st.st_mtime))

    def list(self, prefix: str = "") -> Iterator[StoredObject]:
        if prefix:
            validate_name(prefix.rstrip("/") or "x")
        folder, _, _ = prefix.rpartition("/")
        try:
            start = self._path(folder) if folder else Path(os.path.realpath(self.root))
        except StoreError:
            return
        if not start.is_dir():
            return
        root = Path(os.path.realpath(self.root))
        yield from self._walk(start, root, prefix)

    def _walk(self, folder: Path, root: Path, prefix: str) -> Iterator[StoredObject]:
        try:
            with os.scandir(folder) as it:
                entries = sorted(it, key=lambda e: e.name)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise StoreUnavailable("The backup folder can't be read.") from exc
        for entry in entries:
            if _TEMP_MARK in entry.name or entry.name.endswith(".partial"):
                continue
            name = Path(entry.path).relative_to(root).as_posix()
            if entry.is_dir(follow_symlinks=False):
                if name.startswith(prefix) or prefix.startswith(name + "/"):
                    yield from self._walk(Path(entry.path), root, prefix)
            elif entry.is_file(follow_symlinks=False) and name.startswith(prefix):
                st = entry.stat()
                yield StoredObject(name=name, size=st.st_size, modified_at=_utc(st.st_mtime))

    def delete(self, name: str, *, version_id: str | None = None, size: int | None = None) -> None:
        if self.read_only:
            raise StoreError("This repository is read-only.")
        try:
            self._path(name).unlink()
        except FileNotFoundError:
            return
        except OSError as exc:
            raise StoreUnavailable("The object couldn't be deleted.") from exc


# --- through a storage adapter (locations and the command line's S3) --------------------------------------------


def _translate(exc: Exception) -> StoreError:
    from sonara.services.storage import background
    from sonara.services.storage.base import (
        ChecksumMismatch,
        ObjectNotFound,
        PreconditionFailed,
        ProviderUnavailable,
        QuotaExceeded,
        StorageError,
    )

    message = getattr(exc, "message", None) or "The destination refused the request."
    if isinstance(exc, ObjectNotFound):
        return ObjectMissing("The object isn't there.")
    if isinstance(exc, PreconditionFailed):
        return ObjectExists("An object with this name already exists.")
    if isinstance(exc, QuotaExceeded):
        return QuotaReached(message)
    if isinstance(exc, ChecksumMismatch):
        return IntegrityError(message)
    if isinstance(exc, ProviderUnavailable | background.BackgroundBusy):
        return StoreUnavailable(message)
    if isinstance(exc, StorageError):
        return StoreError(message)
    return StoreError("The destination refused the request.")


class _AdapterStore(VaultStore):
    """A repository under ``prefix`` of a storage adapter."""

    def __init__(self, adapter: StorageAdapter, prefix: str, *, label: str) -> None:
        from sonara.services.storage.base import Capability, normalize_prefix

        self.adapter = adapter
        self.prefix = normalize_prefix(prefix)
        self.label = label
        caps = adapter.capabilities
        self.capabilities = StoreCapabilities(
            local=adapter.kind == "local",
            versioning=Capability.VERSIONING in caps,
            provider_sha256=Capability.CHECKSUM_SHA256 in caps or adapter.kind == "local",
            conditional_write=Capability.CONDITIONAL_WRITE in caps,
        )

    def _key(self, name: str) -> str:
        return self.prefix + validate_name(name)

    def _name(self, key: str) -> str:
        return key[len(self.prefix) :] if key.startswith(self.prefix) else key

    # hooks for locations (background transfer kind, blocks, quotas)
    def _before(self, direction: str) -> None:
        return None

    @contextlib.contextmanager
    def _transfer(self, direction: str) -> Iterator[None]:
        yield

    def _retention_for(self, if_none_match: bool) -> tuple[str, datetime] | None:
        """The Object Lock retention (mode, retain-until) a write sets, or None (only written-once objects get one)."""
        return None

    def _write(self, key: str, source: Path, sha256: bytes | None, storage_class: str | None,
               if_none_match: bool) -> Any:  # fmt: skip
        return self.adapter.write_file(key, source, sha256=sha256, storage_class=storage_class,
                                       if_none_match=if_none_match)  # fmt: skip

    def put_file(
        self,
        name: str,
        source: Path,
        *,
        size: int | None = None,
        sha256: bytes | None = None,
        if_none_match: bool = True,
        storage_class: str | None = None,
    ) -> StoredObject:
        from sonara.services.storage.base import StorageError

        key = self._key(name)
        self._before("upload")
        actual_size = source.stat().st_size
        if size is not None and actual_size != size:
            raise IntegrityError(f"The file has {actual_size} bytes; {size} were expected.")
        conditional = if_none_match and self.capabilities.conditional_write
        retention = self._retention_for(if_none_match)
        try:
            with self._transfer("upload"):
                if if_none_match and not conditional and self.head(name) is not None:
                    raise ObjectExists("An object with this name already exists.")
                with _retained(retention):
                    info = self._write(key, source, sha256, storage_class, conditional)
        except StorageError as exc:
            raise _translate(exc) from exc
        if info.size != actual_size:
            raise IntegrityError(f"The destination stored {info.size} bytes; {actual_size} were sent.")
        if sha256 is not None and info.checksum_sha256 is not None and info.checksum_sha256 != sha256:
            raise IntegrityError("The destination's SHA-256 of the object doesn't match.")
        return StoredObject(name=name, size=info.size, sha256=info.checksum_sha256 or sha256,
                            version_id=info.version, modified_at=info.last_modified,
                            retain_until=retention[1] if retention else None)  # fmt: skip

    @contextlib.contextmanager
    def open(self, name: str) -> Iterator[_ChunkReader]:
        from sonara.services.storage.base import StorageError

        key = self._key(name)
        self._before("download")
        with self._transfer("download"):
            try:
                stream = self.adapter.open(key)
            except StorageError as exc:
                raise _translate(exc) from exc
            try:
                yield _ChunkReader(_translated(iter(stream)))
            finally:
                stream.close()

    def head(self, name: str) -> StoredObject | None:
        from sonara.services.storage.base import ObjectNotFound, StorageError

        try:
            info = self.adapter.head(self._key(name))
        except ObjectNotFound:
            return None
        except StorageError as exc:
            raise _translate(exc) from exc
        return StoredObject(name=name, size=info.size, sha256=info.checksum_sha256, version_id=info.version,
                            modified_at=info.last_modified)  # fmt: skip

    def list(self, prefix: str = "") -> Iterator[StoredObject]:
        from sonara.services.storage.base import StorageError

        full = self.prefix + prefix
        cursor: str | None = None
        while True:
            try:
                # adapters list relative to their own prefix: our repository prefix is part of the key
                page = self.adapter.list(full, cursor=cursor, limit=1000)
            except StorageError as exc:
                raise _translate(exc) from exc
            for info in page.objects:
                if info.key.startswith(full):
                    yield StoredObject(name=self._name(info.key), size=info.size, sha256=info.checksum_sha256,
                                       version_id=info.version, modified_at=info.last_modified)  # fmt: skip
            if not page.cursor:
                return
            cursor = page.cursor

    def delete(self, name: str, *, version_id: str | None = None, size: int | None = None) -> None:
        from sonara.services.storage.base import ObjectNotFound, StorageError

        try:
            self.adapter.delete(self._key(name), version=version_id)
        except ObjectNotFound:
            return
        except StorageError as exc:
            raise _translate(exc) from exc
        self._deleted(size)

    def _deleted(self, size: int | None) -> None:
        return None


@contextlib.contextmanager
def _retained(retention: tuple[str, datetime] | None) -> Iterator[None]:
    if retention is None:
        yield
        return
    from sonara.services.storage.s3 import object_retention

    with object_retention(*retention):
        yield


def _translated(chunks: Iterator[bytes]) -> Iterator[bytes]:
    from sonara.services.storage.base import StorageError

    try:
        yield from chunks
    except StorageError as exc:
        raise _translate(exc) from exc


class LocationStore(_AdapterStore):
    """A repository on a Sonara Storage location (``<location prefix>/<prefix>/``)."""

    def __init__(self, db: Session, location: StorageLocation, prefix: str) -> None:
        from sonara.services.storage import registry
        from sonara.services.storage.base import StorageError

        self.db = db
        self.location = location
        self._blocked_at: tuple[float, str, str | None] | None = None
        # S3 Object Lock retention for written-once objects (mode, days), set by open_store from the destination's
        # immutable_days when its bucket has Object Lock (Phase 40, policies builder); None: no per-object retention
        self.retention: tuple[str, int] | None = None
        try:
            adapter = registry.adapter_for(db, location)
        except StorageError as exc:
            raise _translate(exc) from exc
        super().__init__(adapter, prefix, label=location.name)
        self.capabilities = StoreCapabilities(
            local=location.provider.kind == "local",
            versioning=self.capabilities.versioning,
            provider_sha256=self.capabilities.provider_sha256,
            conditional_write=self.capabilities.conditional_write,
        )

    def blocked_reason(self, direction: str = "upload") -> str | None:
        """Why background transfers to or from this location must wait now (None: go ahead). Cached 5 s."""
        import time

        from sonara.services.storage import background, costs

        kind = "backups" if direction == "upload" else "restores"
        now = time.monotonic()
        if (
            self._blocked_at is not None
            and self._blocked_at[1] == kind
            and now - self._blocked_at[0] < _BLOCK_CHECK_S
        ):
            return self._blocked_at[2]
        reason = background.blocked_reason(self.db, kind)
        if reason is not None:
            reason = reason.removeprefix(background.WAIT_PREFIX).rstrip(".")
        elif self.location.provider.kind != "local":
            reason = costs.background_block_reason(self.db, self.location)
        if self.location.mode == "read_only" and direction == "upload":
            reason = reason or "the storage location is read-only"
        self._blocked_at = (now, kind, reason)
        return reason

    def _before(self, direction: str) -> None:
        reason = self.blocked_reason(direction)
        if reason is not None:
            raise TransferBlocked(reason)

    @contextlib.contextmanager
    def _transfer(self, direction: str) -> Iterator[None]:
        from sonara.services.storage import background

        # local, SMB and NFS destinations are paced too (they compete with playback for the disk and the network)
        with background.transfer("backups" if direction == "upload" else "restores", include_local=True):
            yield

    def _retention_for(self, if_none_match: bool) -> tuple[str, datetime] | None:
        if self.retention is None or not if_none_match:
            return None
        from datetime import timedelta

        from sonara.core.timeutil import utcnow

        mode, days = self.retention
        return mode, utcnow() + timedelta(days=days)

    def _write(self, key: str, source: Path, sha256: bytes | None, storage_class: str | None,
               if_none_match: bool) -> Any:  # fmt: skip
        from sonara.services.storage import objects

        result = objects.put_file(self.db, self.location, key, source, sha256=sha256, storage_class=storage_class,
                                  if_none_match=if_none_match, adapter=self.adapter, readback=False)  # fmt: skip
        return result.info

    def _deleted(self, size: int | None) -> None:
        from sonara.services.storage import objects

        if size:
            objects.add_used(self.db, self.location, -size)


class S3Store(_AdapterStore):
    """A repository in an S3 bucket, without Sonara's database (the command-line recovery)."""

    @classmethod
    def from_url(
        cls,
        url: str,
        *,
        endpoint: str | None = None,
        region: str | None = None,
        credentials: tuple[str, str] | None = None,
        flavor: str | None = None,
    ) -> S3Store:
        """``s3://bucket/prefix``. ``endpoint`` for S3-compatible services (then the ``generic`` flavor), else AWS;
        ``credentials`` = (access key id, secret access key), None for anonymous access."""
        import boto3
        from botocore import UNSIGNED
        from botocore.config import Config

        from sonara import __version__
        from sonara.services.storage import flavors
        from sonara.services.storage.s3 import S3Adapter

        if not url.startswith("s3://"):
            raise StoreError("Give the repository as s3://bucket/prefix.")
        bucket, _, prefix = url[5:].partition("/")
        if not bucket:
            raise StoreError("Give the repository as s3://bucket/prefix.")
        chosen = flavors.require("s3", flavor or ("generic" if endpoint else "aws"))
        config = Config(
            signature_version=UNSIGNED if credentials is None else "s3v4",
            s3={"addressing_style": "path" if endpoint else "auto"},
            retries={"max_attempts": 5, "mode": "standard"},
            connect_timeout=10,
            read_timeout=60,
            request_checksum_calculation="when_required",
            response_checksum_validation="when_required",
            user_agent_extra=f"Sonara/{__version__}",
        )
        kwargs: dict[str, Any] = {"config": config, "region_name": region or chosen.region or "us-east-1"}
        if endpoint:
            kwargs["endpoint_url"] = endpoint
        if credentials is not None:
            kwargs["aws_access_key_id"], kwargs["aws_secret_access_key"] = credentials
        client = boto3.client("s3", **kwargs)
        adapter = S3Adapter(client, bucket=bucket, prefix="", flavor=chosen, capabilities=chosen.capabilities)
        return cls(adapter, prefix, label=f"s3://{bucket}")


def open_store(db: Session, destination: VaultDestination) -> VaultStore:
    """The store of a destination: the built-in folder, or its location's repository prefix."""
    from sonara.models import StorageLocation
    from sonara.services.vault import paths

    if destination.kind == "builtin":
        return LocalStore(paths.repo_dir(), label="Built-in")
    location = db.get(StorageLocation, destination.storage_location_id)
    if location is None:
        raise StoreUnavailable("The destination's storage location no longer exists.")
    store = LocationStore(db, location, destination.prefix)
    from sonara.services.vault.destinations_capabilities import write_retention

    store.retention = write_retention(destination)
    return store
