"""The storage adapter interface: capabilities, object metadata, read streams, errors and key validation.

Every adapter (local, S3, a module's) implements :class:`StorageAdapter`. Callers never construct adapters
themselves: :func:`sonara.services.storage.registry.adapter_for` builds one for a location and wraps it in the
instrumentation layer (circuit breaker, usage counters, rate limits).
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import time
import uuid
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from datetime import datetime
from enum import StrEnum
from pathlib import Path
from typing import Any

from sonara.core.errors import SonaraError

logger = logging.getLogger("sonara.storage")


class Capability(StrEnum):
    LIST = "list"
    HEAD = "head"
    READ = "read"
    RANGE_READ = "range_read"
    WRITE = "write"
    MULTIPART_UPLOAD = "multipart_upload"
    SERVER_SIDE_COPY = "server_side_copy"
    DELETE = "delete"
    CHECKSUM_SHA256 = "checksum_sha256"  # the provider validates and stores x-amz-checksum-sha256
    CONTENT_MD5 = "content_md5"  # the provider validates Content-MD5 on single-part PUT
    PRESIGNED_URLS = "presigned_urls"
    CORS_CONFIG = "cors_config"
    VERSIONING = "versioning"
    STORAGE_CLASSES = "storage_classes"
    ARCHIVE_RESTORE = "archive_restore"
    USAGE_REPORT = "usage_report"
    EVENT_NOTIFICATIONS = "event_notifications"
    CONDITIONAL_WRITE = "conditional_write"  # If-None-Match: *


ALL_CAPABILITIES = tuple(c.value for c in Capability)
BASIC_CAPABILITIES = frozenset(
    {
        Capability.LIST,
        Capability.HEAD,
        Capability.READ,
        Capability.RANGE_READ,
        Capability.WRITE,
        Capability.DELETE,
    }
)
WRITE_CAPABILITIES = frozenset(
    {
        Capability.WRITE,
        Capability.MULTIPART_UPLOAD,
        Capability.SERVER_SIDE_COPY,
        Capability.DELETE,
        Capability.CHECKSUM_SHA256,
        Capability.CONTENT_MD5,
        Capability.CONDITIONAL_WRITE,
    }
)


# --- errors -----------------------------------------------------------------------------------------------------


class StorageError(SonaraError):
    """Base of every storage error. Messages are safe to show: never a credential, never a signed URL."""

    status_code, code = 502, "storage_error"
    transient = False  # only transient errors count towards opening the circuit breaker

    def __init__(
        self, message: str, *, location_id: uuid.UUID | None = None, details: dict[str, Any] | None = None
    ):
        super().__init__(message, details=details)
        self.location_id = location_id


class ObjectNotFound(StorageError):
    status_code, code = 404, "storage_object_not_found"


class AccessDenied(StorageError):
    """The provider refused the credentials or the request (wrong key, missing permission, no such bucket)."""

    status_code, code = 502, "storage_access_denied"


class ProviderUnavailable(StorageError):
    """Transient: network error, timeout, 5xx or throttling after retries, or the circuit breaker is open."""

    status_code, code = 503, "storage_unavailable"
    transient = True


class ObjectArchived(StorageError):
    """The object is in an archive storage class and must be restored before it can be read."""

    status_code, code = 409, "storage_object_archived"


class QuotaExceeded(StorageError):
    status_code, code = 409, "storage_quota_exceeded"


class ReadOnlyLocation(StorageError):
    status_code, code = 409, "storage_read_only"


class PreconditionFailed(StorageError):
    """A conditional write found an existing object (If-None-Match), or another precondition didn't hold."""

    status_code, code = 412, "storage_precondition_failed"


class ChecksumMismatch(StorageError):
    """Bytes written or copied don't match the expected SHA-256 (or size): nothing that depends on them proceeds."""

    status_code, code = 502, "storage_checksum_mismatch"


class NotSupported(StorageError):
    status_code, code = 409, "not_supported"


class InvalidKey(StorageError):
    status_code, code = 422, "storage_invalid_key"


class EndpointNotAllowed(StorageError):
    """The endpoint address may not be contacted (scheme, private network, loopback, unresolvable)."""

    status_code, code = 422, "storage_endpoint_not_allowed"


# --- keys -------------------------------------------------------------------------------------------------------

MAX_KEY_BYTES = 1024


def validate_key(key: str, *, prefix: str = "") -> str:
    """Check an object key (relative to a location's prefix or base path) and return it.

    Keys are relative POSIX paths: no leading ``/``, no backslashes, no empty, ``.`` or ``..`` segments, no control
    characters, and at most 1024 bytes of UTF-8 together with the prefix. Local adapters additionally resolve
    them with ``core.paths.safe_join``.
    """
    if not isinstance(key, str) or not key:
        raise InvalidKey("The object key is empty.")
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in key):
        raise InvalidKey("The object key contains control characters.")
    if key.startswith("/") or "\\" in key or (len(key) > 1 and key[1] == ":"):
        raise InvalidKey("The object key must be a relative path.")
    if any(part in ("", ".", "..") for part in key.split("/")):
        raise InvalidKey("The object key may not contain empty, '.' or '..' segments.")
    if len((prefix + key).encode("utf-8")) > MAX_KEY_BYTES:
        raise InvalidKey("The object key is longer than 1024 bytes.")
    return key


def normalize_prefix(prefix: str | None) -> str:
    """A location prefix: no leading ``/``, ends with ``/`` when not empty, and each segment a valid key part."""
    value = (prefix or "").strip().strip("/")
    if not value:
        return ""
    validate_key(value)
    return value + "/"


# --- metadata ---------------------------------------------------------------------------------------------------


@dataclass(frozen=True)
class RestoreState:
    in_progress: bool
    expires_at: datetime | None = None


@dataclass(frozen=True)
class ObjectInfo:
    key: str  # relative to the location prefix/base (never includes the prefix)
    size: int
    last_modified: datetime  # UTC
    etag: str | None = None  # opaque; NEVER a checksum (multipart ETags aren't content hashes)
    version: str | None = None
    checksum_sha256: bytes | None = None  # only when the provider returned a full-object SHA-256
    storage_class: str | None = None
    archived: bool = False  # needs restore before reading
    restore: RestoreState | None = None


@dataclass(frozen=True)
class ListPage:
    objects: list[ObjectInfo]
    cursor: str | None
    prefixes: list[str] = field(
        default_factory=list
    )  # with a delimiter: the "folders" (relative, ending in "/")


@dataclass(frozen=True)
class Usage:
    used_bytes: int
    object_count: int | None = None
    free_bytes: int | None = None  # local locations: free space on the filesystem
    total_bytes: int | None = None


class ReadStream:
    """An open object (or byte range of one): iterate it for chunks of bytes, then close it.

    ``end`` in :meth:`StorageAdapter.open` is inclusive; ``content_range`` is the ``Content-Range`` value for a
    ranged read (``bytes 0-99/1234``) and None for a whole object."""

    def __init__(
        self,
        chunks: Iterator[bytes],
        *,
        content_length: int,
        content_range: str | None = None,
        total_size: int | None = None,
        etag: str | None = None,
        last_modified: datetime | None = None,
        content_type: str | None = None,
        close: Callable[[], None] | None = None,
    ) -> None:
        self._chunks = chunks
        self.content_length = content_length
        self.content_range = content_range
        self.total_size = total_size
        self.etag = etag
        self.last_modified = last_modified
        self.content_type = content_type
        self._close = close
        self.closed = False

    def __iter__(self) -> Iterator[bytes]:
        return self._chunks

    def read_all(self) -> bytes:
        try:
            return b"".join(self)
        finally:
            self.close()

    def close(self) -> None:
        if not self.closed:
            self.closed = True
            if self._close is not None:
                self._close()

    def __enter__(self) -> ReadStream:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()


# --- connection tests -------------------------------------------------------------------------------------------


@dataclass
class TestStep:
    __test__ = False  # not a pytest class

    key: str
    label: str
    ok: bool = False
    skipped: bool = False
    detail: str | None = None
    duration_ms: int | None = None

    def to_dict(self) -> dict[str, Any]:
        return {"key": self.key, "label": self.label, "ok": self.ok, "skipped": self.skipped,
                "detail": self.detail, "duration_ms": self.duration_ms}  # fmt: skip


@dataclass
class TestReport:
    """The result of a connection test (contract §6). ``capabilities`` holds what the probes detected."""

    __test__ = False

    ok: bool = False
    latency_ms: int | None = None
    steps: list[TestStep] = field(default_factory=list)
    capabilities: dict[str, bool] = field(default_factory=dict)
    problems: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {"ok": self.ok, "latency_ms": self.latency_ms, "steps": [s.to_dict() for s in self.steps],
                "capabilities": dict(self.capabilities), "problems": list(self.problems),
                "warnings": list(self.warnings)}  # fmt: skip

    def step(self, key: str, label: str) -> _StepTimer:
        return _StepTimer(self, TestStep(key, label))

    def skip(self, key: str, label: str, detail: str) -> None:
        self.steps.append(TestStep(key, label, ok=True, skipped=True, detail=detail))

    def finish(self) -> TestReport:
        self.ok = not self.problems and all(s.ok for s in self.steps)
        return self


class _StepTimer:
    """``with report.step("list", "List objects") as step:`` times a step; a StorageError fails it safely."""

    def __init__(self, report: TestReport, step: TestStep) -> None:
        self.report, self.step = report, step
        self._start = 0.0

    def __enter__(self) -> TestStep:
        self._start = time.monotonic()
        return self.step

    def __exit__(self, exc_type: type[BaseException] | None, exc: BaseException | None, tb: object) -> bool:
        self.step.duration_ms = int((time.monotonic() - self._start) * 1000)
        if exc is None:
            self.step.ok = True
        elif isinstance(exc, StorageError):
            self.step.ok = False
            self.step.detail = exc.message
            self.report.problems.append(f"{self.step.label}: {exc.message}")
        else:
            logger.warning(
                "storage test step failed unexpectedly", extra={"step": self.step.key}, exc_info=exc
            )
            self.step.ok = False
            self.step.detail = "Unexpected error."
            self.report.problems.append(f"{self.step.label}: unexpected error ({type(exc).__name__}).")
        self.report.steps.append(self.step)
        return exc is not None and isinstance(exc, Exception)


TEST_PREFIX = ".sonara-test/"
TEST_OBJECT_BYTES = 64 * 1024


# --- the adapter interface --------------------------------------------------------------------------------------


class StorageAdapter(ABC):
    """One location's objects. Keys are relative to the location's prefix or base path.

    Check ``capabilities`` before using an optional operation; an unsupported one raises :class:`NotSupported`.
    """

    kind: str = ""
    capabilities: frozenset[Capability] = frozenset()
    location_id: uuid.UUID | None = None
    provider_id: uuid.UUID | None = None
    read_only: bool = False

    def supports(self, capability: Capability | str) -> bool:
        return Capability(capability) in self.capabilities

    def require(self, capability: Capability) -> None:
        if capability not in self.capabilities:
            raise NotSupported(
                f"This storage location doesn't support {capability.value.replace('_', ' ')}.",
                location_id=self.location_id,
            )

    def check_writable(self) -> None:
        if self.read_only:
            raise ReadOnlyLocation("This storage location is read-only.", location_id=self.location_id)

    @abstractmethod
    def list(
        self, prefix: str = "", *, cursor: str | None = None, limit: int = 1000, delimiter: str | None = None
    ) -> ListPage: ...

    @abstractmethod
    def head(self, key: str) -> ObjectInfo: ...

    @abstractmethod
    def open(self, key: str, *, start: int = 0, end: int | None = None) -> ReadStream: ...

    def read_range(self, key: str, start: int, end: int) -> bytes:
        """Bytes ``start``…``end`` (inclusive) of a small read (tags, the RangeReader)."""
        return self.open(key, start=start, end=end).read_all()

    @abstractmethod
    def write_file(
        self,
        key: str,
        path: Path,
        *,
        content_type: str | None = None,
        sha256: bytes | None = None,
        storage_class: str | None = None,
        if_none_match: bool = False,
    ) -> ObjectInfo: ...

    @abstractmethod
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
    ) -> ObjectInfo: ...

    @abstractmethod
    def copy(self, src_key: str, dest_key: str, *, src: StorageAdapter | None = None) -> ObjectInfo: ...

    @abstractmethod
    def delete(self, key: str, *, version: str | None = None) -> None: ...

    def presign(
        self, key: str, *, expires_s: int, filename: str | None = None, content_type: str | None = None
    ) -> str:
        raise NotSupported("This storage location can't make temporary links.", location_id=self.location_id)

    def restore(self, key: str, *, days: int, tier: str | None = None) -> RestoreState:
        raise NotSupported("This storage location has no archive storage to restore from.",
                           location_id=self.location_id)  # fmt: skip

    def usage(self) -> Usage | None:
        return None

    def local_path(self, key: str) -> Path | None:
        """The real file of ``key`` for local locations; None for remote ones."""
        return None

    def probe(self) -> None:
        """The cheapest request that proves the location answers (health checks): a one-object listing."""
        self.list("", limit=1)

    # --- connection test (contract §6, steps 3-9; the location service runs steps 1-2 first) -------------------

    def test(self) -> TestReport:
        report = TestReport()
        start = time.monotonic()
        with report.step("list", "List objects"):
            self.list("", limit=1)
            report.capabilities[Capability.LIST.value] = True
        if report.problems:
            return report.finish()
        write_steps = (("write", "Write a test object"), ("head", "Read the test object's details"),
                       ("range", "Read part of an object"), ("copy", "Copy on the server"),
                       ("delete", "Delete the test objects"))  # fmt: skip
        if self.read_only:
            for key, label in write_steps:
                report.skip(key, label, "Skipped: the location is read-only.")
            self._test_extras(report, None, None)
            report.latency_ms = int((time.monotonic() - start) * 1000)
            return report.finish()

        payload = secrets.token_bytes(TEST_OBJECT_BYTES)
        digest = hashlib.sha256(payload).digest()
        key = f"{TEST_PREFIX}{uuid.uuid4().hex}"
        copy_key = f"{key}-copy"
        written = copied = False
        try:
            with report.step("write", "Write a test object"):
                info = self.write_stream(key, [payload], size=len(payload), sha256=digest,
                                         content_type="application/octet-stream")  # fmt: skip
                written = True
                report.capabilities[Capability.WRITE.value] = True
            if not written:
                return report.finish()
            with report.step("head", "Read the test object's details") as step:
                info = self.head(key)
                report.capabilities[Capability.HEAD.value] = True
                if info.size != len(payload):
                    raise ChecksumMismatch(f"The size is {info.size} bytes; {len(payload)} were written.")
                step.detail = "Checksum returned." if info.checksum_sha256 else None
            with report.step("range", "Read part of an object"):
                part = self.read_range(key, 1000, 1999)
                if part != payload[1000:2000]:
                    raise ChecksumMismatch("Bytes 1000-1999 didn't match what was written.")
                report.capabilities[Capability.READ.value] = True
                report.capabilities[Capability.RANGE_READ.value] = True
            self._test_presign(report, key, payload)
            if self.supports(Capability.SERVER_SIDE_COPY):
                with report.step("copy", "Copy on the server") as step:
                    try:
                        self.copy(key, copy_key)
                        copied = True
                        report.capabilities[Capability.SERVER_SIDE_COPY.value] = True
                    except NotSupported:
                        report.capabilities[Capability.SERVER_SIDE_COPY.value] = False
                        step.ok, step.skipped, step.detail = True, True, "Not supported here."
            else:
                report.skip("copy", "Copy on the server", "Not supported here.")
            self._test_extras(report, key, payload)
        finally:
            if written:
                with report.step("delete", "Delete the test objects"):
                    self.delete(key)
                    if copied:
                        self.delete(copy_key)
                    report.capabilities[Capability.DELETE.value] = True
                self._cleanup_test_prefix()
        report.latency_ms = int((time.monotonic() - start) * 1000)
        return report.finish()

    def _cleanup_test_prefix(self) -> None:  # noqa: B027 - optional hook
        """After a test: remove what's left of ``.sonara-test/`` where folders exist (local adapters)."""

    def _test_presign(self, report: TestReport, key: str, payload: bytes) -> None:  # noqa: B027 - optional hook
        """Step 7, for adapters that make temporary links (S3)."""

    def _test_extras(self, report: TestReport, key: str | None, payload: bytes | None) -> None:  # noqa: B027
        """Step 10: optional probes (versioning, CORS, multipart, conditional writes)."""
