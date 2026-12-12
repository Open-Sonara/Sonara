"""The S3 adapter (boto3): Amazon S3 and every S3-compatible service (R2, B2, Wasabi, MinIO, Garage, Google Cloud
Storage's XML API, others), with each flavor's quirks from :mod:`sonara.services.storage.flavors`.

* Uploads above :data:`MULTIPART_THRESHOLD` use multipart (16 MiB parts); a failed multipart upload is aborted.
* Integrity: with ``checksum_sha256`` the SHA-256 is sent (``ChecksumAlgorithm=SHA256``) and the provider checks
  it; with only ``content_md5`` a single-part upload carries ``Content-MD5``; otherwise the caller verifies by
  reading back (``objects.verify``). **A multipart ETag is never a checksum**, and neither is a composite checksum.
* Archive classes (GLACIER, DEEP_ARCHIVE…) need :meth:`S3Adapter.restore` before reading; ``head()`` parses the
  ``x-amz-restore`` header.
* Errors are mapped to :mod:`base` errors with messages built from the error code only (never the provider's raw
  text, which can echo request details).
"""

from __future__ import annotations

import base64
import builtins
import contextlib
import email.utils
import hashlib
import io
import logging
import re
import tempfile
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from contextvars import ContextVar
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import quote

from sonara.core.timeutil import utcnow
from sonara.services.storage.base import (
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
    ReadStream,
    RestoreState,
    StorageAdapter,
    StorageError,
    TestReport,
    TestStep,
    Usage,
    validate_key,
)
from sonara.services.storage.flavors import Flavor

logger = logging.getLogger("sonara.storage.s3")

MiB = 1024 * 1024
MULTIPART_THRESHOLD = 64 * MiB
PART_SIZE = 16 * MiB
MIN_PART_SIZE = 5 * MiB
MAX_COPY_OBJECT = 5 * 1024 * MiB  # CopyObject's limit; larger copies use the managed (multipart) copy
CHUNK = 256 * 1024
CORS_RULE_ID = "sonara-direct-streaming"

# fetch(url, headers) -> (status, body): GET a presigned URL after re-validating its address (registry supplies it).
PresignFetcher = Callable[[str, dict[str, str]], tuple[int, bytes]]

_NOT_FOUND = {"NoSuchKey", "404", "NotFound", "NoSuchVersion"}
_DENIED = {"AccessDenied", "403", "InvalidAccessKeyId", "SignatureDoesNotMatch", "AllAccessDisabled",
           "AccountProblem", "InvalidToken", "ExpiredToken", "InvalidSecurity", "Forbidden"}  # fmt: skip
_TRANSIENT = {"InternalError", "ServiceUnavailable", "SlowDown", "Throttling", "ThrottlingException",
              "RequestTimeout", "RequestTimeTooSkewed", "500", "502", "503", "504", "TooManyRequests"}  # fmt: skip
_PRECONDITION = {"PreconditionFailed", "412", "ConditionalRequestConflict"}
_BAD_DIGEST = {"BadDigest", "InvalidDigest", "XAmzContentSHA256Mismatch", "XAmzContentChecksumMismatch",
               "InvalidChecksum"}  # fmt: skip
# Phase 40 (Sonara Vault): per-object Object Lock retention for the writes made inside ``object_retention(...)``
_write_retention: ContextVar[tuple[str, datetime] | None] = ContextVar("s3_write_retention", default=None)
# Answers that mean "this provider doesn't offer it through the S3 API" (Garage, R2, MEGA S4 answer 501 or similar)
_UNSUPPORTED = {"NotImplemented", "501", "UnsupportedOperation", "MethodNotAllowed", "XNotImplemented"}
_RESTORE_RE = re.compile(r'ongoing-request="(?P<ongoing>true|false)"(?:,\s*expiry-date="(?P<expiry>[^"]+)")?')


@contextlib.contextmanager
def object_retention(mode: str, until: datetime) -> Iterator[None]:
    """Writes made inside this block set S3 Object Lock retention on the new object version (``ObjectLockMode``
    ``GOVERNANCE`` or ``COMPLIANCE``, ``ObjectLockRetainUntilDate``). Only for buckets with Object Lock enabled
    (Sonara Vault checks that first; a bucket without it refuses such writes)."""
    if mode not in ("GOVERNANCE", "COMPLIANCE"):
        raise ValueError("Object Lock mode is GOVERNANCE or COMPLIANCE")
    token = _write_retention.set((mode, until))
    try:
        yield
    finally:
        _write_retention.reset(token)


def _b64(digest: bytes) -> str:
    return base64.b64encode(digest).decode("ascii")


def _etag(value: object) -> str | None:
    return str(value).strip('"') if value else None


def _aware(value: object) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=UTC)
    return utcnow()


def parse_restore(header: str | None) -> RestoreState | None:
    """The ``x-amz-restore`` header: ``ongoing-request="false", expiry-date="Fri, 21 Dec 2012 00:00:00 GMT"``."""
    if not header:
        return None
    match = _RESTORE_RE.search(header)
    if match is None:
        return None
    expires: datetime | None = None
    if match.group("expiry"):
        try:
            expires = email.utils.parsedate_to_datetime(match.group("expiry"))
        except (TypeError, ValueError):
            expires = None
        if expires is not None and expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
    return RestoreState(in_progress=match.group("ongoing") == "true", expires_at=expires)


def full_object_sha256(response: dict[str, Any]) -> bytes | None:
    """The object's SHA-256 when the provider returned a full-object one. A composite multipart checksum (``…-N``,
    ``ChecksumType: COMPOSITE``, or any checksum of a multipart object whose type isn't stated as FULL_OBJECT) is
    never taken for the content's SHA-256."""
    value = response.get("ChecksumSHA256")
    checksum_type = str(response.get("ChecksumType") or "")
    multipart = "-" in str(response.get("ETag") or "").strip('"')
    if (
        not value
        or "-" in str(value)
        or checksum_type == "COMPOSITE"
        or (multipart and checksum_type != "FULL_OBJECT")
    ):
        return None
    try:
        digest = base64.b64decode(str(value), validate=True)
    except (ValueError, TypeError):
        return None
    return digest if len(digest) == 32 else None


def is_archived(flavor: Flavor, storage_class: str | None, restore: RestoreState | None) -> bool:
    if not flavor.needs_restore(storage_class):
        return False
    if restore is None or restore.in_progress:
        return True
    return restore.expires_at is not None and restore.expires_at <= utcnow()


class S3Adapter(StorageAdapter):
    kind = "s3"

    def __init__(
        self,
        client: Any,
        *,
        bucket: str,
        prefix: str = "",
        flavor: Flavor,
        capabilities: frozenset[Capability],
        read_only: bool = False,
        storage_class: str | None = None,
        location_id: uuid.UUID | None = None,
        provider_id: uuid.UUID | None = None,
        options: dict[str, Any] | None = None,
        fetch: PresignFetcher | None = None,
        staging_dir: Path | None = None,
    ) -> None:
        self.client = client
        self.bucket = bucket
        self.prefix = prefix
        self.flavor = flavor
        self.capabilities = capabilities
        self.read_only = read_only
        self.storage_class = storage_class
        self.location_id = location_id
        self.provider_id = provider_id
        self.options = dict(options or {})
        self.fetch = fetch
        self.staging_dir = staging_dir
        self.multipart_threshold = max(MIN_PART_SIZE + 1, int(self.options.get("multipart_threshold_bytes")
                                                              or MULTIPART_THRESHOLD))  # fmt: skip
        self.part_size = max(MIN_PART_SIZE, int(self.options.get("multipart_part_bytes") or PART_SIZE))

    # --- helpers ----------------------------------------------------------------------------------------------

    def _full(self, key: str) -> str:
        return self.prefix + validate_key(key, prefix=self.prefix)

    def _rel(self, full: str) -> str:
        return full[len(self.prefix) :] if full.startswith(self.prefix) else full

    def _error(self, exc: Exception, *, what: str = "request") -> StorageError:
        """Map a botocore exception to a storage error with a safe message."""
        from botocore.exceptions import (
            BotoCoreError,
            ClientError,
            ConnectionClosedError,
            ConnectTimeoutError,
            EndpointConnectionError,
            NoCredentialsError,
            ReadTimeoutError,
            SSLError,
        )

        loc = self.location_id
        if isinstance(exc, StorageError):
            return exc
        if isinstance(exc, ClientError):
            error = exc.response.get("Error", {}) if isinstance(exc.response, dict) else {}
            code = str(error.get("Code") or "")
            status = int((exc.response.get("ResponseMetadata") or {}).get("HTTPStatusCode") or 0)
            if code in _NOT_FOUND or (status == 404 and code != "NoSuchBucket"):
                return ObjectNotFound("The object doesn't exist.", location_id=loc)
            if code == "NoSuchBucket":
                return AccessDenied("The bucket doesn't exist.", location_id=loc)
            if code == "InvalidObjectState":
                return ObjectArchived("The object is in archive storage; restore it first.", location_id=loc)
            if code in _PRECONDITION or status == 412:
                return PreconditionFailed("An object with this key already exists.", location_id=loc)
            if code in _BAD_DIGEST:
                return ChecksumMismatch(
                    "The provider rejected the upload: its checksum didn't match.", location_id=loc
                )
            if code in _DENIED or status in (401, 403):
                return AccessDenied(f"The provider refused the {what} ({code or status}). Check the credentials and "
                                    "their permissions.", location_id=loc)  # fmt: skip
            if code in ("NotImplemented", "501") or status == 501:
                return NotSupported("The provider doesn't support this.", location_id=loc)
            if code == "InvalidRange" or status == 416:
                return PreconditionFailed("The requested range isn't inside the object.", location_id=loc)
            if code in _TRANSIENT or status >= 500 or status == 429:
                return ProviderUnavailable(
                    f"The provider is having trouble ({code or status}).", location_id=loc
                )
            return StorageError(f"The provider refused the {what} ({code or status}).", location_id=loc)
        if isinstance(exc, SSLError):
            return ProviderUnavailable(
                "The provider's TLS certificate couldn't be verified.", location_id=loc
            )
        if isinstance(exc, EndpointConnectionError | ConnectTimeoutError | ConnectionClosedError):
            return ProviderUnavailable("The provider couldn't be reached.", location_id=loc)
        if isinstance(exc, ReadTimeoutError):
            return ProviderUnavailable("The provider didn't answer in time.", location_id=loc)
        if isinstance(exc, NoCredentialsError):
            return AccessDenied("No credentials are configured.", location_id=loc)
        if isinstance(exc, BotoCoreError | OSError):
            return ProviderUnavailable(f"The connection failed ({type(exc).__name__}).", location_id=loc)
        return StorageError(f"Unexpected error ({type(exc).__name__}).", location_id=loc)

    def _call(self, method: str, what: str = "request", **params: Any) -> Any:
        try:
            return getattr(self.client, method)(**params)
        except Exception as exc:
            raise self._error(exc, what=what) from None

    def _object(self, key: str, response: dict[str, Any], size: int | None = None) -> ObjectInfo:
        storage_class = response.get("StorageClass")
        restore = parse_restore(response.get("Restore"))
        return ObjectInfo(
            key=key,
            size=int(
                response.get("ContentLength", response.get("Size", size or 0)) if size is None else size
            ),
            last_modified=_aware(response.get("LastModified")),
            etag=_etag(response.get("ETag")),
            version=response.get("VersionId") or None,
            checksum_sha256=full_object_sha256(response),
            storage_class=storage_class,
            archived=is_archived(self.flavor, storage_class, restore),
            restore=restore,
        )

    # --- reading ----------------------------------------------------------------------------------------------

    def list(
        self, prefix: str = "", *, cursor: str | None = None, limit: int = 1000, delimiter: str | None = None
    ) -> ListPage:
        if prefix and (prefix.startswith("/") or any(ord(c) < 0x20 for c in prefix)):
            raise InvalidKey("The prefix must be a relative path.", location_id=self.location_id)
        params: dict[str, Any] = {"Bucket": self.bucket, "Prefix": self.prefix + prefix,
                                  "MaxKeys": max(1, min(limit, 1000))}  # fmt: skip
        if delimiter:
            params["Delimiter"] = delimiter
        if int(self.options.get("list_version") or 2) == 1:
            if cursor:
                params["Marker"] = cursor
            resp = self._call("list_objects", "listing", **params)
            contents = resp.get("Contents") or []
            truncated = bool(resp.get("IsTruncated"))
            next_cursor = (
                (resp.get("NextMarker") or (contents[-1]["Key"] if contents else None)) if truncated else None
            )
        else:
            if cursor:
                params["ContinuationToken"] = cursor
            resp = self._call("list_objects_v2", "listing", **params)
            contents = resp.get("Contents") or []
            next_cursor = resp.get("NextContinuationToken") if resp.get("IsTruncated") else None
        objects = [
            ObjectInfo(
                key=self._rel(item["Key"]),
                size=int(item.get("Size") or 0),
                last_modified=_aware(item.get("LastModified")),
                etag=_etag(item.get("ETag")),
                storage_class=item.get("StorageClass"),
                archived=self.flavor.needs_restore(item.get("StorageClass")),
            )
            for item in contents
            if item.get("Key") and not str(item["Key"]).endswith("/")
        ]
        prefixes = [self._rel(p["Prefix"]) for p in resp.get("CommonPrefixes") or [] if p.get("Prefix")]
        return ListPage(objects=objects, cursor=next_cursor, prefixes=prefixes)

    def head(self, key: str) -> ObjectInfo:
        params: dict[str, Any] = {"Bucket": self.bucket, "Key": self._full(key)}
        if self.supports(Capability.CHECKSUM_SHA256):
            params["ChecksumMode"] = "ENABLED"
        return self._object(key, self._call("head_object", "lookup", **params))

    def _get(self, key: str, start: int, end: int | None) -> dict[str, Any]:
        params: dict[str, Any] = {"Bucket": self.bucket, "Key": self._full(key)}
        if start > 0 or end is not None:
            params["Range"] = f"bytes={start}-{'' if end is None else end}"
        return dict(self._call("get_object", "download", **params))

    def open(self, key: str, *, start: int = 0, end: int | None = None) -> ReadStream:
        resp = self._get(key, start, end)
        body = resp["Body"]

        def chunks() -> Iterator[bytes]:
            try:
                yield from body.iter_chunks(CHUNK)
            except Exception as exc:
                raise self._error(exc, what="download") from None

        content_range = resp.get("ContentRange")
        total = None
        if content_range and "/" in str(content_range):
            tail = str(content_range).rsplit("/", 1)[1]
            total = int(tail) if tail.isdigit() else None
        elif not content_range:
            total = int(resp.get("ContentLength") or 0)
        return ReadStream(chunks(), content_length=int(resp.get("ContentLength") or 0), content_range=content_range,
                          total_size=total, etag=_etag(resp.get("ETag")), last_modified=_aware(resp.get("LastModified")),
                          content_type=resp.get("ContentType"), close=body.close)  # fmt: skip

    def read_range(self, key: str, start: int, end: int) -> bytes:
        resp = self._get(key, start, end)
        try:
            return bytes(resp["Body"].read())
        except Exception as exc:
            raise self._error(exc, what="download") from None
        finally:
            with contextlib.suppress(Exception):
                resp["Body"].close()

    # --- writing ----------------------------------------------------------------------------------------------

    def _put_params(self, key: str, content_type: str | None, storage_class: str | None,
                    if_none_match: bool) -> dict[str, Any]:  # fmt: skip
        params: dict[str, Any] = {"Bucket": self.bucket, "Key": self._full(key)}
        if content_type:
            params["ContentType"] = content_type
        cls = storage_class or self.storage_class
        if cls and self.supports(Capability.STORAGE_CLASSES):
            params["StorageClass"] = cls
        if if_none_match and self.supports(Capability.CONDITIONAL_WRITE):
            params["IfNoneMatch"] = "*"
        retention = _write_retention.get()
        if retention is not None:
            params["ObjectLockMode"], params["ObjectLockRetainUntilDate"] = retention
        return params

    def _refuse_existing(self, key: str) -> None:
        """Best-effort If-None-Match for providers that can't do conditional writes."""
        try:
            self.head(key)
        except ObjectNotFound:
            return
        raise PreconditionFailed("An object with this key already exists.", location_id=self.location_id)

    def _verify_written(self, key: str, size: int, sha256: bytes, response: dict[str, Any]) -> ObjectInfo:
        info = self.head(key)
        if info.size != size:
            raise ChecksumMismatch(f"The uploaded object has {info.size} bytes; {size} were sent.",
                                   location_id=self.location_id)  # fmt: skip
        if info.checksum_sha256 is not None and info.checksum_sha256 != sha256:
            raise ChecksumMismatch(
                "The provider's checksum of the upload doesn't match.", location_id=self.location_id
            )
        returned = full_object_sha256(response)
        if returned is not None and returned != sha256:
            raise ChecksumMismatch(
                "The provider's checksum of the upload doesn't match.", location_id=self.location_id
            )
        if info.checksum_sha256 is None and returned is not None:
            info = ObjectInfo(**{**info.__dict__, "checksum_sha256": returned})
        return info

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
        size = path.stat().st_size
        if sha256 is None:
            digest = hashlib.sha256()
            with path.open("rb") as fh:
                for chunk in iter(lambda: fh.read(CHUNK), b""):
                    digest.update(chunk)
            sha256 = digest.digest()
        if if_none_match and not self.supports(Capability.CONDITIONAL_WRITE):
            self._refuse_existing(key)
        params = self._put_params(key, content_type, storage_class, if_none_match)
        if size > self.multipart_threshold and self.supports(Capability.MULTIPART_UPLOAD):
            response = self._multipart(params, path, size)
        else:
            if self.supports(Capability.CHECKSUM_SHA256):
                params["ChecksumAlgorithm"] = "SHA256"
                params["ChecksumSHA256"] = _b64(sha256)
            elif (
                self.supports(Capability.CONTENT_MD5) or "ObjectLockMode" in params
            ):  # lock writes need a digest
                md5 = hashlib.md5(usedforsecurity=False)
                with path.open("rb") as fh:
                    for chunk in iter(lambda: fh.read(CHUNK), b""):
                        md5.update(chunk)
                params["ContentMD5"] = _b64(md5.digest())
            with path.open("rb") as fh:
                response = self._call("put_object", "upload", Body=fh, ContentLength=size, **params)
        return self._verify_written(key, size, sha256, dict(response))

    def _multipart(self, params: dict[str, Any], path: Path, size: int) -> dict[str, Any]:
        checksums = self.supports(Capability.CHECKSUM_SHA256)
        create = dict(params)
        create.pop("IfNoneMatch", None)
        if checksums:
            create["ChecksumAlgorithm"] = "SHA256"
        upload_id = self._call("create_multipart_upload", "upload", **create)["UploadId"]
        parts: list[dict[str, Any]] = []
        try:
            with path.open("rb") as fh:
                number = 1
                while True:
                    data = fh.read(self.part_size)
                    if not data:
                        break
                    part_params: dict[str, Any] = {"Bucket": self.bucket, "Key": params["Key"], "UploadId": upload_id,
                                                   "PartNumber": number, "Body": data}  # fmt: skip
                    if checksums:
                        part_params["ChecksumAlgorithm"] = "SHA256"
                        part_params["ChecksumSHA256"] = _b64(hashlib.sha256(data).digest())
                    resp = self._call("upload_part", "upload", **part_params)
                    part: dict[str, Any] = {"ETag": resp["ETag"], "PartNumber": number}
                    if checksums and resp.get("ChecksumSHA256"):
                        part["ChecksumSHA256"] = resp["ChecksumSHA256"]
                    parts.append(part)
                    number += 1
            complete: dict[str, Any] = {"Bucket": self.bucket, "Key": params["Key"], "UploadId": upload_id,
                                        "MultipartUpload": {"Parts": parts}}  # fmt: skip
            if "IfNoneMatch" in params:
                complete["IfNoneMatch"] = "*"
            return dict(self._call("complete_multipart_upload", "upload", **complete))
        except BaseException:
            with contextlib.suppress(Exception):
                self.client.abort_multipart_upload(Bucket=self.bucket, Key=params["Key"], UploadId=upload_id)
            raise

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
        if size is not None and size <= self.multipart_threshold:
            data = b"".join(chunks)
            if len(data) != size:
                raise ChecksumMismatch(
                    f"{len(data)} bytes arrived; {size} were expected.", location_id=self.location_id
                )
            digest = hashlib.sha256(data).digest()
            if sha256 is not None and digest != sha256:
                raise ChecksumMismatch("The SHA-256 of the data doesn't match.", location_id=self.location_id)
            if if_none_match and not self.supports(Capability.CONDITIONAL_WRITE):
                self._refuse_existing(key)
            params = self._put_params(key, content_type, storage_class, if_none_match)
            if self.supports(Capability.CHECKSUM_SHA256):
                params["ChecksumAlgorithm"] = "SHA256"
                params["ChecksumSHA256"] = _b64(digest)
            elif self.supports(Capability.CONTENT_MD5):
                params["ContentMD5"] = _b64(hashlib.md5(data, usedforsecurity=False).digest())
            response = self._call("put_object", "upload", Body=io.BytesIO(data), ContentLength=size, **params)
            return self._verify_written(key, size, digest, dict(response))
        # Larger or unknown sizes: spool to a temporary file (staging), then upload it.
        directory = self.staging_dir
        if directory is not None:
            directory.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=directory, prefix="sonara-upload-", delete=False) as tmp:
            temp_path = Path(tmp.name)
            digest_obj = hashlib.sha256()
            for chunk in chunks:
                tmp.write(chunk)
                digest_obj.update(chunk)
        try:
            if sha256 is not None and digest_obj.digest() != sha256:
                raise ChecksumMismatch("The SHA-256 of the data doesn't match.", location_id=self.location_id)
            if size is not None and temp_path.stat().st_size != size:
                raise ChecksumMismatch("The data's size doesn't match.", location_id=self.location_id)
            return self.write_file(key, temp_path, content_type=content_type, sha256=digest_obj.digest(),
                                   storage_class=storage_class, if_none_match=if_none_match)  # fmt: skip
        finally:
            temp_path.unlink(missing_ok=True)

    def _same_account(self, other: StorageAdapter) -> bool:
        return (
            isinstance(other, S3Adapter)
            and other.provider_id == self.provider_id
            and other.client is not None
        )

    def copy(self, src_key: str, dest_key: str, *, src: StorageAdapter | None = None) -> ObjectInfo:
        self.check_writable()
        source: StorageAdapter = getattr(src, "inner", src) if src is not None else self
        if self._same_account(source) and self.supports(Capability.SERVER_SIDE_COPY):
            assert isinstance(source, S3Adapter)
            src_info = source.head(src_key)
            if src_info.archived:
                raise ObjectArchived("The source object is in archive storage; restore it first.",
                                     location_id=source.location_id)  # fmt: skip
            copy_source = {"Bucket": source.bucket, "Key": source._full(src_key)}
            dest_full = self._full(dest_key)
            if src_info.size <= MAX_COPY_OBJECT:
                params: dict[str, Any] = {"Bucket": self.bucket, "Key": dest_full, "CopySource": copy_source,
                                          "MetadataDirective": "COPY"}  # fmt: skip
                if self.storage_class and self.supports(Capability.STORAGE_CLASSES):
                    params["StorageClass"] = self.storage_class
                if self.supports(Capability.CHECKSUM_SHA256):
                    params["ChecksumAlgorithm"] = "SHA256"
                self._call("copy_object", "copy", **params)
            else:
                try:
                    self.client.copy(copy_source, self.bucket, dest_full)
                except Exception as exc:
                    raise self._error(exc, what="copy") from None
            info = self.head(dest_key)
            if info.size != src_info.size:
                raise ChecksumMismatch(
                    "The copy's size doesn't match the source.", location_id=self.location_id
                )
            return info
        if src is None:
            raise NotSupported("Server-side copy isn't supported here.", location_id=self.location_id)
        stream = src.open(src_key)
        try:
            return self.write_stream(dest_key, stream, size=stream.content_length)
        finally:
            stream.close()

    def delete(self, key: str, *, version: str | None = None) -> None:
        self.check_writable()
        params: dict[str, Any] = {"Bucket": self.bucket, "Key": self._full(key)}
        if version:
            params["VersionId"] = version
        self._call("delete_object", "delete", **params)

    # --- links, archive, usage --------------------------------------------------------------------------------

    def presign(
        self, key: str, *, expires_s: int, filename: str | None = None, content_type: str | None = None
    ) -> str:
        self.require(Capability.PRESIGNED_URLS)
        params: dict[str, Any] = {"Bucket": self.bucket, "Key": self._full(key)}
        if filename:
            safe = re.sub(r"[\x00-\x1f\x7f\"\\]", "_", filename)[:200]
            params["ResponseContentDisposition"] = f"inline; filename*=UTF-8''{quote(safe)}"
        if content_type:
            params["ResponseContentType"] = content_type
        try:
            return str(self.client.generate_presigned_url("get_object", Params=params,
                                                          ExpiresIn=max(1, min(int(expires_s), 604800))))  # fmt: skip
        except Exception as exc:
            raise self._error(exc, what="link") from None

    def restore(self, key: str, *, days: int, tier: str | None = None) -> RestoreState:
        self.require(Capability.ARCHIVE_RESTORE)
        self.check_writable()
        request: dict[str, Any] = {"Days": max(1, min(int(days), 365))}
        request["GlacierJobParameters"] = {
            "Tier": tier if tier in ("Expedited", "Standard", "Bulk") else "Standard"
        }
        try:
            self.client.restore_object(Bucket=self.bucket, Key=self._full(key), RestoreRequest=request)
        except Exception as exc:
            error = self._error(exc, what="restore")
            from botocore.exceptions import ClientError

            code = exc.response.get("Error", {}).get("Code") if isinstance(exc, ClientError) else None
            if code != "RestoreAlreadyInProgress":
                raise error from None
        info = self.head(key)
        return info.restore or RestoreState(in_progress=True)

    def usage(self) -> Usage:
        used = count = 0
        cursor: str | None = None
        while True:
            page = self.list("", cursor=cursor, limit=1000)
            for obj in page.objects:
                used += obj.size
                count += 1
            cursor = page.cursor
            if not cursor:
                return Usage(used_bytes=used, object_count=count)

    def probe(self) -> None:
        self._call("list_objects_v2", "listing", Bucket=self.bucket, Prefix=self.prefix, MaxKeys=1)

    def list_buckets(self) -> builtins.list[dict[str, Any]]:
        resp = self._call("list_buckets", "bucket listing")
        return [{"name": b.get("Name"), "created_at": _aware(b["CreationDate"]) if b.get("CreationDate") else None}
                for b in resp.get("Buckets") or [] if b.get("Name")]  # fmt: skip

    def versioning_status(self) -> str | None:
        resp = self._call("get_bucket_versioning", "versioning lookup", Bucket=self.bucket)
        return resp.get("Status") or None

    def _protection_call(self, method: str, **params: Any) -> tuple[str, Any]:
        """A read-only bucket lookup for :meth:`protection_status`: (``ok``, response), (``missing``, code),
        (``not_available``, code) or (``unknown``, code)."""
        from botocore.exceptions import ClientError

        try:
            return "ok", getattr(self.client, method)(Bucket=self.bucket, **params)
        except ClientError as exc:
            error = exc.response.get("Error", {}) if isinstance(exc.response, dict) else {}
            code = str(error.get("Code") or "")
            status = int((exc.response.get("ResponseMetadata") or {}).get("HTTPStatusCode") or 0)
            if code in _UNSUPPORTED or status in (405, 501):
                return "not_available", code or str(status)
            if code in ("ObjectLockConfigurationNotFoundError", "NoSuchLifecycleConfiguration",
                        "NoSuchObjectLockConfiguration"):  # fmt: skip
                return "missing", code
            return "unknown", code or str(status)
        except Exception as exc:
            return "unknown", type(exc).__name__

    def protection_status(self) -> dict[str, Any]:
        """What the bucket offers against deletion (Phase 40, Sonara Vault), read with side-effect-free calls only
        (GetBucketVersioning, GetObjectLockConfiguration, GetBucketLifecycleConfiguration): ``versioning``
        (``enabled`` | ``suspended`` | ``disabled`` | ``not_available`` | ``unknown``), ``object_lock`` (``status``
        ``enabled`` | ``disabled`` | ``not_available`` | ``unknown``, the default rule's ``mode`` and ``default_days``)
        and ``lifecycle`` (``configured`` with ``rules`` and ``noncurrent_expiration``, ``none``, ``not_available``,
        ``unknown``); ``errors`` names the calls the provider refused or answered unexpectedly (codes only)."""
        errors: dict[str, str] = {}
        result: dict[str, Any] = {"versioning": "unknown", "object_lock": {"status": "unknown", "mode": None,
                                                                          "default_days": None},
                                  "lifecycle": {"status": "unknown", "rules": 0, "noncurrent_expiration": False}}  # fmt: skip
        outcome, value = self._protection_call("get_bucket_versioning")
        if outcome == "ok":
            status = str((value or {}).get("Status") or "")
            result["versioning"] = {"Enabled": "enabled", "Suspended": "suspended"}.get(status, "disabled")
        else:
            result["versioning"] = "not_available" if outcome == "not_available" else "unknown"
            errors["versioning"] = str(value)
        outcome, value = self._protection_call("get_object_lock_configuration")
        lock = result["object_lock"]
        if outcome == "ok":
            config = (value or {}).get("ObjectLockConfiguration") or {}
            enabled = config.get("ObjectLockEnabled") == "Enabled"
            lock["status"] = "enabled" if enabled else "disabled"
            retention = (config.get("Rule") or {}).get("DefaultRetention") or {}
            if enabled and retention.get("Mode") in ("GOVERNANCE", "COMPLIANCE"):
                lock["mode"] = retention["Mode"]
                days = retention.get("Days")
                years = retention.get("Years")
                lock["default_days"] = int(days) if days else (int(years) * 365 if years else None)
        elif outcome == "missing":
            lock["status"] = "disabled"
        else:
            lock["status"] = outcome
            errors["object_lock"] = str(value)
        outcome, value = self._protection_call("get_bucket_lifecycle_configuration")
        lifecycle = result["lifecycle"]
        if outcome == "ok":
            rules = [r for r in (value or {}).get("Rules") or [] if r.get("Status") == "Enabled"]
            lifecycle["status"] = "configured" if rules else "none"
            lifecycle["rules"] = len(rules)
            lifecycle["noncurrent_expiration"] = any(r.get("NoncurrentVersionExpiration") for r in rules)
        elif outcome == "missing":
            lifecycle["status"] = "none"
        else:
            lifecycle["status"] = outcome
            errors["lifecycle"] = str(value)
        result["errors"] = errors
        return result

    def object_lock(self, key: str) -> dict[str, Any]:
        """An object's current version's lock (Phase 40): ``mode``, ``retain_until`` (aware datetime or None),
        ``legal_hold`` and ``version_id``, read with HeadObject (``ObjectNotFound`` when it isn't there)."""
        response = self._call("head_object", "lookup", Bucket=self.bucket, Key=self._full(key))
        until = response.get("ObjectLockRetainUntilDate")
        return {"mode": response.get("ObjectLockMode"), "retain_until": _aware(until) if until else None,
                "legal_hold": response.get("ObjectLockLegalHoldStatus") == "ON",
                "version_id": response.get("VersionId") or None}  # fmt: skip

    def configure_cors(self, origins: builtins.list[str]) -> None:
        """Allow GET/HEAD (with Range) from ``origins`` for direct streaming, keeping the bucket's other rules."""
        self.require(Capability.CORS_CONFIG)
        rules: list[dict[str, Any]] = []
        try:
            current = self.client.get_bucket_cors(Bucket=self.bucket)
            rules = [r for r in current.get("CORSRules") or [] if r.get("ID") != CORS_RULE_ID]
        except Exception as exc:
            error = self._error(exc, what="CORS lookup")
            if not isinstance(error, ObjectNotFound) and "NoSuchCORSConfiguration" not in repr(exc):
                raise error from None
        rules.append({"ID": CORS_RULE_ID, "AllowedMethods": ["GET", "HEAD"], "AllowedOrigins": origins,
                      "AllowedHeaders": ["Range", "If-Range"], "MaxAgeSeconds": 3600,
                      "ExposeHeaders": ["Content-Length", "Content-Range", "Accept-Ranges", "ETag"]})  # fmt: skip
        self._call(
            "put_bucket_cors", "CORS change", Bucket=self.bucket, CORSConfiguration={"CORSRules": rules}
        )

    def abort_stale_multipart(self, *, older_than: timedelta = timedelta(days=1)) -> int:
        """Abort multipart uploads under this location's prefix that started before ``older_than`` ago."""
        if self.read_only:
            return 0
        cutoff = utcnow() - older_than
        aborted = 0
        params: dict[str, Any] = {"Bucket": self.bucket, "Prefix": self.prefix}
        while True:
            resp = self._call("list_multipart_uploads", "multipart listing", **params)
            for upload in resp.get("Uploads") or []:
                if _aware(upload.get("Initiated")) < cutoff:
                    with contextlib.suppress(Exception):
                        self.client.abort_multipart_upload(Bucket=self.bucket, Key=upload["Key"],
                                                           UploadId=upload["UploadId"])  # fmt: skip
                        aborted += 1
            if not resp.get("IsTruncated"):
                return aborted
            params["KeyMarker"] = resp.get("NextKeyMarker")
            params["UploadIdMarker"] = resp.get("NextUploadIdMarker")

    # --- connection test extras -------------------------------------------------------------------------------

    def _test_presign(self, report: TestReport, key: str, payload: bytes) -> None:
        """Step 7: fetch a presigned GET with a Range header. A failure only rules out direct streaming."""
        if self.fetch is None:
            report.skip("presign", "Fetch a temporary link", "Not checked.")
            return
        started = time.monotonic()
        step = TestStep("presign", "Fetch a temporary link", ok=True)
        try:
            url = str(self.client.generate_presigned_url(
                "get_object", Params={"Bucket": self.bucket, "Key": self._full(key)}, ExpiresIn=120))  # fmt: skip
            status, body = self.fetch(url, {"Range": "bytes=0-1023"})
            works = status == 206 and body == payload[:1024]
            if not works:
                step.detail = f"The link answered {status} instead of the requested bytes."
        except StorageError as exc:
            works, step.detail = False, exc.message
        except Exception as exc:
            works, step.detail = False, f"The link couldn't be generated ({type(exc).__name__})."
        step.duration_ms = int((time.monotonic() - started) * 1000)
        report.steps.append(step)
        report.capabilities[Capability.PRESIGNED_URLS.value] = works
        if not works:
            report.warnings.append("Temporary links don't work here: streaming stays proxied through Sonara.")

    def _optional(self, report: TestReport, capability: Capability, probe: Callable[[], bool]) -> None:
        try:
            report.capabilities[capability.value] = bool(probe())
        except StorageError:
            report.capabilities[capability.value] = False
        except Exception:
            logger.debug(
                "optional storage probe failed", extra={"capability": capability.value}, exc_info=True
            )
            report.capabilities[capability.value] = False

    def _test_extras(self, report: TestReport, key: str | None, payload: bytes | None) -> None:
        def versioning() -> bool:
            return self.versioning_status() == "Enabled"

        def cors() -> bool:
            try:
                self.client.get_bucket_cors(Bucket=self.bucket)
                return True
            except Exception as exc:
                if "NoSuchCORSConfiguration" in repr(exc):
                    return True
                raise self._error(exc) from None

        self._optional(report, Capability.VERSIONING, versioning)
        self._optional(report, Capability.CORS_CONFIG, cors)
        if key is None or payload is None:  # read-only: write capabilities aren't detected or needed
            return
        base = key.rsplit("/", 1)[0] + "/" + uuid.uuid4().hex
        cleanup: list[str] = []

        def multipart() -> bool:
            upload = self._call(
                "create_multipart_upload", "upload", Bucket=self.bucket, Key=self._full(base + "-mp")
            )
            self._call("abort_multipart_upload", "upload", Bucket=self.bucket, Key=self._full(base + "-mp"),
                       UploadId=upload["UploadId"])  # fmt: skip
            return True

        def conditional() -> bool:
            try:
                self._call("put_object", "upload", Bucket=self.bucket, Key=self._full(key), Body=payload,
                           IfNoneMatch="*")  # fmt: skip
            except PreconditionFailed:
                return True
            return False

        def bad_digest_rejected(**params: Any) -> bool:
            probe_key = base + f"-{len(cleanup)}"
            try:
                self._call("put_object", "upload", Bucket=self.bucket, Key=self._full(probe_key), Body=b"sonara",
                           **params)  # fmt: skip
            except ChecksumMismatch:
                return True
            except StorageError as exc:
                return exc.code == "storage_error"  # a 400 InvalidRequest about the checksum
            cleanup.append(probe_key)
            return False

        def sha256() -> bool:
            if not bad_digest_rejected(
                ChecksumAlgorithm="SHA256", ChecksumSHA256=_b64(hashlib.sha256(b"x").digest())
            ):
                return False
            probe_key = base + "-ck"
            digest = hashlib.sha256(b"sonara").digest()
            self._call("put_object", "upload", Bucket=self.bucket, Key=self._full(probe_key), Body=b"sonara",
                       ChecksumAlgorithm="SHA256", ChecksumSHA256=_b64(digest))  # fmt: skip
            cleanup.append(probe_key)
            head = self._call("head_object", "lookup", Bucket=self.bucket, Key=self._full(probe_key),
                              ChecksumMode="ENABLED")  # fmt: skip
            return full_object_sha256(head) == digest

        def md5() -> bool:
            return bad_digest_rejected(ContentMD5=_b64(hashlib.md5(b"x", usedforsecurity=False).digest()))

        try:
            self._optional(report, Capability.MULTIPART_UPLOAD, multipart)
            self._optional(report, Capability.CONDITIONAL_WRITE, conditional)
            self._optional(report, Capability.CHECKSUM_SHA256, sha256)
            self._optional(report, Capability.CONTENT_MD5, md5)
        finally:
            for leftover in cleanup:
                with contextlib.suppress(Exception):
                    self.client.delete_object(Bucket=self.bucket, Key=self._full(leftover))
