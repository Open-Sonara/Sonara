"""The local adapter: a folder on the server, including SMB/CIFS and NFS shares mounted into the container.

Keys are joined onto the base path with ``core.paths.safe_join`` (no traversal, no symlink escapes). Writes are
atomic (a temporary file in the same folder, fsync, then rename). Network mounts (flavors ``smb`` and ``nfs``) run
every filesystem call in a worker thread with a timeout, so a hung share raises :class:`ProviderUnavailable`
instead of blocking a worker forever.
"""

from __future__ import annotations

import bisect
import contextlib
import hashlib
import os
import shutil
import uuid
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from concurrent.futures import TimeoutError as FutureTimeout
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, BinaryIO, TypeVar

from sonara.core.errors import PathNotAllowed
from sonara.core.paths import is_within, safe_join
from sonara.services.storage.base import (
    TEST_PREFIX,
    Capability,
    ChecksumMismatch,
    InvalidKey,
    ListPage,
    NotSupported,
    ObjectInfo,
    ObjectNotFound,
    PreconditionFailed,
    ProviderUnavailable,
    ReadStream,
    StorageAdapter,
    Usage,
    validate_key,
)

T = TypeVar("T")
CHUNK = 256 * 1024
TEMP_MARK = ".sonara-tmp-"
NETWORK_FLAVORS = frozenset({"smb", "nfs"})
NETWORK_TIMEOUT_S = 10.0
_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="storage-fs")


def _utc(ts: float) -> datetime:
    return datetime.fromtimestamp(int(ts), UTC)


def _fsync_dir(path: Path) -> None:
    if os.name != "posix":
        return
    with contextlib.suppress(OSError):
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


class LocalAdapter(StorageAdapter):
    kind = "local"

    def __init__(
        self,
        base_path: Path | str,
        *,
        flavor: str = "disk",
        capabilities: frozenset[Capability] | None = None,
        read_only: bool = False,
        location_id: uuid.UUID | None = None,
        provider_id: uuid.UUID | None = None,
        timeout_s: float = NETWORK_TIMEOUT_S,
    ) -> None:
        self.base = Path(base_path)
        self.flavor = flavor
        self.read_only = read_only
        self.location_id = location_id
        self.provider_id = provider_id
        self.timeout_s = timeout_s
        caps = capabilities if capabilities is not None else frozenset(
            {Capability.LIST, Capability.HEAD, Capability.READ, Capability.RANGE_READ, Capability.WRITE,
             Capability.DELETE, Capability.SERVER_SIDE_COPY, Capability.USAGE_REPORT, Capability.CONDITIONAL_WRITE}
        )  # fmt: skip
        self.capabilities = caps - {Capability.PRESIGNED_URLS, Capability.ARCHIVE_RESTORE}

    # --- helpers ----------------------------------------------------------------------------------------------

    def _fs(self, fn: Callable[..., T], *args: Any) -> T:
        """Run a filesystem call; on network mounts, with a timeout. OSErrors become storage errors."""
        try:
            if self.flavor not in NETWORK_FLAVORS:
                return fn(*args)
            future = _POOL.submit(fn, *args)
            try:
                return future.result(timeout=self.timeout_s)
            except FutureTimeout:
                raise ProviderUnavailable(
                    f"The share didn't answer within {int(self.timeout_s)} seconds.",
                    location_id=self.location_id,
                ) from None
        except FileNotFoundError:
            raise ObjectNotFound("The file doesn't exist.", location_id=self.location_id) from None
        except (ObjectNotFound, ProviderUnavailable, PreconditionFailed, ChecksumMismatch):
            raise
        except PermissionError:
            from sonara.services.storage.base import AccessDenied

            raise AccessDenied("Sonara isn't allowed to read or write here (check PUID/PGID).",
                               location_id=self.location_id) from None  # fmt: skip
        except OSError as exc:
            raise ProviderUnavailable(f"The filesystem reported an error ({exc.strerror or 'I/O error'}).",
                                      location_id=self.location_id) from None  # fmt: skip

    def _path(self, key: str) -> Path:
        validate_key(key)
        try:
            return safe_join(self.base, key)
        except PathNotAllowed as exc:
            raise InvalidKey(exc.message, location_id=self.location_id) from None

    def _key(self, path: Path, real_base: Path) -> str:
        return path.relative_to(real_base).as_posix()

    def _info(self, key: str, st: os.stat_result) -> ObjectInfo:
        return ObjectInfo(key=key, size=st.st_size, last_modified=_utc(st.st_mtime))

    def local_path(self, key: str) -> Path | None:
        return self._path(key)

    # --- reading ----------------------------------------------------------------------------------------------

    def _walk(self, start: Path, real_base: Path) -> list[tuple[str, os.stat_result]]:
        found: list[tuple[str, os.stat_result]] = []
        for dirpath, dirnames, filenames in os.walk(start, followlinks=False):
            dirnames[:] = [d for d in dirnames if not d.startswith(TEMP_MARK)]
            for name in filenames:
                if TEMP_MARK in name:
                    continue
                path = Path(dirpath) / name
                try:
                    st = path.stat()
                except OSError:
                    continue
                if path.is_symlink() and not is_within(Path(os.path.realpath(path)), real_base):
                    continue
                if not os.path.isfile(path):
                    continue
                found.append((self._key(path, real_base), st))
        found.sort(key=lambda item: item[0])
        return found

    def _list(self, prefix: str, cursor: str | None, limit: int, delimiter: str | None) -> ListPage:
        real_base = Path(os.path.realpath(self.base))
        if not real_base.is_dir():
            raise ProviderUnavailable(
                "The folder doesn't exist or isn't mounted.", location_id=self.location_id
            )
        folder, _, name_prefix = prefix.rpartition("/")
        start = self._path(folder) if folder else real_base
        if not start.is_dir():
            return ListPage(objects=[], cursor=None)
        if delimiter == "/":
            prefixes: list[str] = []
            objects: list[ObjectInfo] = []
            with os.scandir(start) as it:
                entries = sorted(it, key=lambda e: e.name)
            for entry in entries:
                if not entry.name.startswith(name_prefix) or TEMP_MARK in entry.name:
                    continue
                key = self._key(Path(entry.path), real_base)
                if entry.is_dir(follow_symlinks=False):
                    prefixes.append(key + "/")
                elif entry.is_file(follow_symlinks=True):
                    if cursor is not None and key <= cursor:
                        continue
                    objects.append(self._info(key, entry.stat()))
            page = objects[:limit]
            more = len(objects) > limit
            return ListPage(objects=page, cursor=page[-1].key if more and page else None,
                            prefixes=prefixes if cursor is None else [])  # fmt: skip
        found = [item for item in self._walk(start, real_base) if item[0].startswith(prefix)]
        keys = [k for k, _ in found]
        index = bisect.bisect_right(keys, cursor) if cursor else 0
        chunk = found[index : index + limit]
        more = index + limit < len(found)
        return ListPage(
            objects=[self._info(k, st) for k, st in chunk], cursor=chunk[-1][0] if more and chunk else None
        )

    def list(
        self, prefix: str = "", *, cursor: str | None = None, limit: int = 1000, delimiter: str | None = None
    ) -> ListPage:
        if prefix and (
            any(ord(c) < 0x20 for c in prefix) or prefix.startswith("/") or ".." in prefix.split("/")
        ):
            raise InvalidKey("The prefix must be a relative path.", location_id=self.location_id)
        return self._fs(self._list, prefix, cursor, max(1, min(limit, 10_000)), delimiter)

    def head(self, key: str) -> ObjectInfo:
        path = self._path(key)

        def stat() -> os.stat_result:
            st = path.stat()
            if not path.is_file():
                raise ObjectNotFound("Not a file.", location_id=self.location_id)
            return st

        return self._info(key, self._fs(stat))

    def open(self, key: str, *, start: int = 0, end: int | None = None) -> ReadStream:
        path = self._path(key)

        def opener() -> BinaryIO:
            return path.open("rb")

        handle = self._fs(opener)
        try:
            st = os.fstat(handle.fileno())
            total = st.st_size
            last = total - 1 if end is None else min(end, total - 1)
            if start < 0 or (total and start > last) or (not total and start):
                raise PreconditionFailed(
                    "The requested range isn't inside the file.", location_id=self.location_id
                )
            handle.seek(start)
        except BaseException:
            handle.close()
            raise
        length = max(0, last - start + 1)
        ranged = start > 0 or end is not None

        def chunks() -> Iterator[bytes]:
            remaining = length
            while remaining > 0:
                data = self._fs(handle.read, min(CHUNK, remaining))
                if not data:
                    break
                remaining -= len(data)
                yield data

        return ReadStream(chunks(), content_length=length,
                          content_range=f"bytes {start}-{last}/{total}" if ranged and length else None,
                          total_size=total, last_modified=_utc(st.st_mtime), close=handle.close)  # fmt: skip

    def read_range(self, key: str, start: int, end: int) -> bytes:
        path = self._path(key)

        def read() -> bytes:
            with path.open("rb") as fh:
                fh.seek(start)
                return fh.read(max(0, end - start + 1))

        return self._fs(read)

    # --- writing ----------------------------------------------------------------------------------------------

    def _commit(self, temp: Path, target: Path, *, if_none_match: bool) -> None:
        if if_none_match:
            try:
                os.link(temp, target)  # fails when the target exists: never overwrites
            except FileExistsError:
                raise PreconditionFailed("An object with this key already exists.",
                                         location_id=self.location_id) from None  # fmt: skip
            except OSError:
                if target.exists():
                    raise PreconditionFailed("An object with this key already exists.",
                                             location_id=self.location_id) from None  # fmt: skip
                os.replace(temp, target)
            else:
                temp.unlink(missing_ok=True)
        else:
            os.replace(temp, target)
        _fsync_dir(target.parent)

    def _write(self, key: str, chunks: Iterable[bytes], sha256: bytes | None, size: int | None,
               if_none_match: bool) -> ObjectInfo:  # fmt: skip
        target = self._path(key)
        if if_none_match and target.exists():
            raise PreconditionFailed("An object with this key already exists.", location_id=self.location_id)
        target.parent.mkdir(parents=True, exist_ok=True)
        temp = target.with_name(f".{target.name[:120]}{TEMP_MARK}{uuid.uuid4().hex}")
        digest = hashlib.sha256()
        written = 0
        try:
            with temp.open("wb") as out:
                for chunk in chunks:
                    out.write(chunk)
                    digest.update(chunk)
                    written += len(chunk)
                out.flush()
                os.fsync(out.fileno())
            if size is not None and written != size:
                raise ChecksumMismatch(
                    f"{written} bytes arrived; {size} were expected.", location_id=self.location_id
                )
            if sha256 is not None and digest.digest() != sha256:
                raise ChecksumMismatch(
                    "The SHA-256 of the written file doesn't match.", location_id=self.location_id
                )
            self._commit(temp, target, if_none_match=if_none_match)
        finally:
            temp.unlink(missing_ok=True)
        st = target.stat()
        return ObjectInfo(
            key=key, size=st.st_size, last_modified=_utc(st.st_mtime), checksum_sha256=digest.digest()
        )

    def write_file(
        self,
        key: str,
        path: Path,
        *,
        content_type: str | None = None,
        sha256: bytes | None = None,
        storage_class: str | None = None,
        if_none_match: bool = False,
    ) -> ObjectInfo:
        self.check_writable()

        def run() -> ObjectInfo:
            with path.open("rb") as fh:
                return self._write(
                    key, iter(lambda: fh.read(CHUNK), b""), sha256, path.stat().st_size, if_none_match
                )

        return self._fs(run)

    def write_stream(
        self,
        key: str,
        chunks: Iterable[bytes],
        *,
        size: int | None,
        content_type: str | None = None,
        sha256: bytes | None = None,
        storage_class: str | None = None,
        if_none_match: bool = False,
    ) -> ObjectInfo:
        self.check_writable()
        return self._fs(self._write, key, chunks, sha256, size, if_none_match)

    def copy(self, src_key: str, dest_key: str, *, src: StorageAdapter | None = None) -> ObjectInfo:
        self.check_writable()
        source = getattr(src, "inner", src) if src is not None else self
        source_path = source.local_path(src_key) if source is not None else None
        if source_path is not None:
            target = self._path(dest_key)

            def run() -> ObjectInfo:
                target.parent.mkdir(parents=True, exist_ok=True)
                temp = target.with_name(f".{target.name[:120]}{TEMP_MARK}{uuid.uuid4().hex}")
                try:
                    shutil.copy2(source_path, temp)
                    with open(temp, "r+b") as fh:  # Windows can only fsync handles opened for writing
                        os.fsync(fh.fileno())
                    self._commit(temp, target, if_none_match=False)
                finally:
                    temp.unlink(missing_ok=True)
                st = target.stat()
                return ObjectInfo(key=dest_key, size=st.st_size, last_modified=_utc(st.st_mtime))

            return self._fs(run)
        assert src is not None
        stream = src.open(src_key)
        try:
            return self.write_stream(dest_key, stream, size=stream.content_length)
        finally:
            stream.close()

    def delete(self, key: str, *, version: str | None = None) -> None:
        self.check_writable()
        path = self._path(key)
        self._fs(path.unlink)

    def presign(self, key: str, *, expires_s: int, filename: str | None = None,
                content_type: str | None = None) -> str:  # fmt: skip
        raise NotSupported("Local folders can't make temporary links; files are streamed through Sonara.",
                           location_id=self.location_id)  # fmt: skip

    def usage(self) -> Usage:
        def run() -> Usage:
            real_base = Path(os.path.realpath(self.base))
            if not real_base.is_dir():
                raise ProviderUnavailable(
                    "The folder doesn't exist or isn't mounted.", location_id=self.location_id
                )
            used = count = 0
            for _key, st in self._walk(real_base, real_base):
                used += st.st_size
                count += 1
            disk = shutil.disk_usage(real_base)
            return Usage(used_bytes=used, object_count=count, free_bytes=disk.free, total_bytes=disk.total)

        return self._fs(run)

    def _cleanup_test_prefix(self) -> None:
        with contextlib.suppress(OSError):
            (self.base / TEST_PREFIX.rstrip("/")).rmdir()  # only when empty

    def probe(self) -> None:
        def run() -> None:
            if not os.path.isdir(self.base) or not os.access(self.base, os.R_OK | os.X_OK):
                raise ProviderUnavailable("The folder doesn't exist, isn't mounted or can't be read.",
                                          location_id=self.location_id)  # fmt: skip
            with os.scandir(self.base) as it:
                next(it, None)

        self._fs(run)
