"""Building adapters for locations: the kind registry, capabilities, cached S3 clients, and the instrumentation
layer every adapter is wrapped in.

* :func:`adapter_for` is what code uses: the location's adapter wrapped in :class:`InstrumentedAdapter` (circuit
  breaker, usage counters, health, and for background callers rate and concurrency limits).
* :func:`raw_adapter` builds the bare adapter (connection tests and health probes, which record results
  themselves).
* :func:`register_kind` adds a provider kind (``local`` and ``s3`` are built in; the ops builder registers
  ``module``). A factory receives a :class:`BuildContext` and returns a :class:`StorageAdapter`.
* S3 clients are cached per provider, credential and provider version for at most :data:`CLIENT_TTL_S`; the
  endpoint is re-validated whenever one is created (boto3 resolves DNS itself, so a changed address is caught
  within five minutes).
"""

from __future__ import annotations

import hashlib
import logging
import os
import random
import threading
import time
import uuid
from collections.abc import Callable, Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import ColumnElement, or_, select
from sqlalchemy.orm import Session

from sonara import __version__
from sonara.core.redis import get_redis
from sonara.models import StorageCapability, StorageLocation, StorageProvider
from sonara.services.storage import background, config, credentials, endpoints, flavors, health, usage
from sonara.services.storage.base import (
    ALL_CAPABILITIES,
    BASIC_CAPABILITIES,
    Capability,
    EndpointNotAllowed,
    ListPage,
    ObjectInfo,
    ReadStream,
    RestoreState,
    StorageAdapter,
    StorageError,
    TestReport,
    Usage,
)
from sonara.services.storage.credentials import ResolvedCredential

logger = logging.getLogger("sonara.storage.registry")

CLIENT_TTL_S = 300.0
CONCURRENCY_SLOT_TTL_S = 600
WAIT_FOR_SLOT_S = 60.0
WAIT_FOR_RATE_S = 30.0


@dataclass
class BuildContext:
    """Everything a factory needs to build an adapter. ``credential()`` resolves the credential lazily (env and file
    values are read then); ``cacheable`` is False for unsaved specs (``POST /storage/test``)."""

    db: Session
    location: StorageLocation
    provider: StorageProvider
    capabilities: frozenset[Capability]
    credential: Callable[[], ResolvedCredential | None]
    credential_id: uuid.UUID | None = None
    cacheable: bool = True
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def read_only(self) -> bool:
        return self.location.mode == "read_only"


AdapterFactory = Callable[[BuildContext], StorageAdapter]
_FACTORIES: dict[str, AdapterFactory] = {}


def register_kind(kind: str, factory: AdapterFactory) -> None:
    """Register how adapters of provider kind ``kind`` are built (the ops builder registers ``module``)."""
    _FACTORIES[kind] = factory


def has_kind(kind: str) -> bool:
    return kind in _FACTORIES


def factory_for(kind: str) -> AdapterFactory:
    factory = _FACTORIES.get(kind)
    if factory is None:
        raise StorageError(f"Storage providers of kind {kind!r} aren't available on this server.")
    return factory


# --- capabilities -----------------------------------------------------------------------------------------------


def declared(provider: StorageProvider) -> frozenset[Capability]:
    spec = flavors.get(provider.kind, provider.flavor)
    return spec.capabilities if spec is not None else BASIC_CAPABILITIES


def capabilities_for(
    db: Session, location: StorageLocation, provider: StorageProvider | None = None
) -> frozenset[Capability]:
    """Declared capabilities of the flavor, changed by detected rows, then by overrides (provider-wide rows first,
    then the location's own)."""
    provider = provider or db.get(StorageProvider, location.provider_id)
    if provider is None:
        return BASIC_CAPABILITIES
    caps = set(declared(provider))
    if provider.id is None:
        return frozenset(caps)
    conditions: list[ColumnElement[bool]] = [StorageCapability.location_id.is_(None)]
    if location.id is not None:
        conditions.append(StorageCapability.location_id == location.id)
    rows = list(db.scalars(select(StorageCapability).where(StorageCapability.provider_id == provider.id,
                                                           or_(*conditions))))  # fmt: skip
    order = {"declared": 0, "detected": 1, "override": 2}
    rows.sort(key=lambda r: (r.location_id is not None, order.get(r.source, 0)))
    for row in rows:
        if row.capability not in ALL_CAPABILITIES:
            continue
        cap = Capability(row.capability)
        if row.supported:
            caps.add(cap)
        else:
            caps.discard(cap)
    return frozenset(caps)


def capability_map(
    db: Session, location: StorageLocation, provider: StorageProvider | None = None
) -> dict[str, bool]:
    caps = capabilities_for(db, location, provider)
    return {name: Capability(name) in caps for name in ALL_CAPABILITIES}


# --- building -----------------------------------------------------------------------------------------------------


def raw_adapter(
    db: Session,
    location: StorageLocation,
    *,
    provider: StorageProvider | None = None,
    credential: ResolvedCredential | None = None,
    cacheable: bool = True,
) -> StorageAdapter:
    """The location's adapter without instrumentation. ``credential`` overrides the provider's active one (testing a
    pending credential, or an unsaved spec)."""
    provider = provider or db.get(StorageProvider, location.provider_id)
    if provider is None:
        raise StorageError("The storage provider of this location no longer exists.")
    if credential is not None:
        cred_id = credential.id

        def resolver() -> ResolvedCredential | None:
            return credential
    else:
        active = credentials.active(db, provider)
        cred_id = active.id if active else None

        def resolver() -> ResolvedCredential | None:
            return credentials.resolve(active)

    ctx = BuildContext(db=db, location=location, provider=provider,
                       capabilities=capabilities_for(db, location, provider), credential=resolver,
                       credential_id=cred_id, cacheable=cacheable and provider.id is not None)  # fmt: skip
    return factory_for(provider.kind)(ctx)


def adapter_for(db: Session, location: StorageLocation, *, foreground: bool = False) -> InstrumentedAdapter:
    """The adapter code should use. ``foreground=True`` for playback (skips rate and concurrency limits, never the
    circuit breaker). Background adapters also apply the background transfer manager's limits (``background``)."""
    inner = raw_adapter(db, location)
    return InstrumentedAdapter(inner, location_id=location.id, requests_per_second=location.requests_per_second,
                               max_concurrency=location.max_concurrency, foreground=foreground,
                               policy=health.policy(db),
                               transfer_limits=None if foreground else background.limits(db))  # fmt: skip


# --- built-in kinds -----------------------------------------------------------------------------------------------


def _local_factory(ctx: BuildContext) -> StorageAdapter:
    from sonara.services.storage.local import LocalAdapter

    if not ctx.location.base_path:
        raise StorageError("This location has no folder.", location_id=ctx.location.id)
    return LocalAdapter(ctx.location.base_path, flavor=ctx.provider.flavor, capabilities=ctx.capabilities,
                        read_only=ctx.read_only, location_id=ctx.location.id, provider_id=ctx.provider.id)  # fmt: skip


_clients: dict[tuple[Any, ...], tuple[float, Any]] = {}
_clients_lock = threading.Lock()


def forget(provider_id: uuid.UUID | None = None) -> None:
    """Drop cached clients (all, or one provider's): after a credential rotation, a provider change or deletion."""
    with _clients_lock:
        for key in [k for k in _clients if provider_id is None or k[0] == provider_id]:
            _clients.pop(key, None)


def ca_path(provider: StorageProvider) -> str | None:
    """A provider's own CA certificate as a 0600 file under ``config/storage-ca`` (boto3 needs a path)."""
    pem = (provider.ca_certificate or "").strip()
    if not pem:
        return None
    digest = hashlib.sha256(pem.encode("utf-8")).hexdigest()
    directory = config.ca_dir()
    directory.mkdir(parents=True, exist_ok=True)
    name = f"{provider.id}.pem" if provider.id else f"test-{digest[:16]}.pem"
    path = directory / name
    try:
        current = path.read_text(encoding="utf-8").strip()
    except OSError:
        current = None
    if current != pem:
        temp = path.with_name(f".{name}.{uuid.uuid4().hex}")
        fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(pem + "\n")
        os.replace(temp, path)
    return str(path)


def _s3_client(ctx: BuildContext, flavor: flavors.Flavor) -> Any:
    import boto3
    from botocore import UNSIGNED
    from botocore.config import Config

    provider = ctx.provider
    key = (provider.id, ctx.credential_id, provider.updated_at.isoformat() if provider.updated_at else None)
    if ctx.cacheable:
        with _clients_lock:
            cached = _clients.get(key)
            if cached is not None and time.monotonic() - cached[0] < CLIENT_TTL_S:
                return cached[1]
    endpoint = endpoints.endpoint_for(provider, flavor)
    allow_private = endpoints.private_allowed(ctx.db, provider.allow_private_network)
    if endpoint:
        endpoint = endpoints.validate(endpoint, allow_private=allow_private)
    elif flavor.requires_endpoint or flavor.endpoint_url:
        raise EndpointNotAllowed("Enter the provider's endpoint.", location_id=ctx.location.id)
    region = provider.region or flavor.region or "us-east-1"
    if not flavors.valid_region(region):
        raise EndpointNotAllowed("The region isn't valid.", location_id=ctx.location.id)
    options = {**flavor.options, **(provider.options or {})}
    resolved = ctx.credential()
    anonymous = resolved is None or resolved.kind == "none"
    checksum_mode = options.get("checksum_mode") if options.get("checksum_mode") in ("when_supported", "when_required") \
        else "when_required"  # fmt: skip
    addressing = provider.addressing_style if provider.addressing_style != "auto" else flavor.addressing_style
    s3_config: dict[str, Any] = {"addressing_style": addressing}
    if "payload_signing" in options:
        s3_config["payload_signing_enabled"] = bool(options["payload_signing"])
    client_config = Config(
        signature_version=UNSIGNED if anonymous else "s3v4",
        s3=s3_config,
        retries={"max_attempts": int(provider.max_attempts or 3), "mode": "standard"},
        connect_timeout=int(provider.connect_timeout_s or 5),
        read_timeout=int(provider.read_timeout_s or 30),
        request_checksum_calculation=checksum_mode,
        response_checksum_validation=checksum_mode,
        user_agent_extra=f"Sonara/{__version__}",
        ignore_configured_endpoint_urls=True,
        max_pool_connections=max(10, int(ctx.location.max_concurrency or 4) * 2),
    )
    session = boto3.session.Session()
    client = session.client(
        "s3",
        endpoint_url=endpoint,
        region_name=region,
        aws_access_key_id=None if anonymous or resolved is None else resolved.access_key,
        aws_secret_access_key=None if anonymous or resolved is None else resolved.secret,
        aws_session_token=None if anonymous or resolved is None else resolved.session_token,
        config=client_config,
        verify=ca_path(provider) or True,
    )
    if ctx.cacheable:
        with _clients_lock:
            _clients[key] = (time.monotonic(), client)
        if ctx.credential_id is not None:
            try:
                credentials.mark_used(ctx.db, ctx.credential_id)
            except Exception:
                logger.debug("credential use not recorded", exc_info=True)
    return client


def _s3_factory(ctx: BuildContext) -> StorageAdapter:
    from sonara.services.storage.s3 import S3Adapter

    flavor = flavors.get("s3", ctx.provider.flavor) or flavors.require("s3", "generic")
    if not ctx.location.bucket:
        raise StorageError("This location has no bucket.", location_id=ctx.location.id)
    client = _s3_client(ctx, flavor)
    allow_private = endpoints.private_allowed(ctx.db, ctx.provider.allow_private_network)
    return S3Adapter(
        client,
        bucket=ctx.location.bucket,
        prefix=ctx.location.prefix or "",
        flavor=flavor,
        capabilities=ctx.capabilities,
        read_only=ctx.read_only,
        storage_class=ctx.location.storage_class,
        location_id=ctx.location.id,
        provider_id=ctx.provider.id,
        options={**flavor.options, **(ctx.provider.options or {})},
        fetch=endpoints.fetcher(allow_private=allow_private, verify=ca_path(ctx.provider) or True),
        staging_dir=config.staging_dir(),
    )


register_kind("local", _local_factory)
register_kind("s3", _s3_factory)


# --- instrumentation ----------------------------------------------------------------------------------------------


def _sleep(seconds: float) -> None:
    time.sleep(seconds)


class InstrumentedAdapter(StorageAdapter):
    """Wraps an adapter: circuit breaker first, then (background callers) rate and concurrency limits, then the call;
    counts requests and bytes, and records success or failure for the breaker.

    Only transient errors (``ProviderUnavailable``) count as failures; ``ObjectNotFound`` and other answers prove the
    provider is reachable. Holds no database session: safe to use from a streaming thread.

    ``transfer_limits`` (the background transfer manager is on): calls made inside ``background.transfer(kind)``
    take their bytes from the kind's bandwidth bucket, and their rate and concurrency waits are hard (they don't go
    ahead after a timeout; after ``background.HARD_WAIT_S`` they raise ``BackgroundBusy``)."""

    def __init__(
        self,
        inner: StorageAdapter,
        *,
        location_id: uuid.UUID | None,
        requests_per_second: float | None = None,
        max_concurrency: int | None = None,
        foreground: bool = False,
        policy: health.Policy | None = None,
        transfer_limits: background.Limits | None = None,
    ) -> None:
        self.inner = inner
        self.kind = inner.kind
        self.capabilities = inner.capabilities
        self.location_id = location_id
        self.provider_id = inner.provider_id
        self.read_only = inner.read_only
        self.requests_per_second = requests_per_second
        self.max_concurrency = max_concurrency
        self.foreground = foreground
        self.policy = policy or health.Policy()
        self.transfer_limits = None if foreground else transfer_limits

    def __getattr__(self, name: str) -> Any:
        # adapter-specific extras (configure_cors, list_buckets, versioning_status, bucket…)
        if name == "inner":
            raise AttributeError(name)
        return getattr(self.inner, name)

    # --- limits -----------------------------------------------------------------------------------------------

    def _hard(self) -> bool:
        """Whether rate and concurrency waits are hard (the manager is on and this is background work of a kind)."""
        return (self.transfer_limits is not None and self.transfer_limits.hard
                and background.current_kind.get() is not None)  # fmt: skip

    def _busy(self, what: str) -> background.BackgroundBusy:
        return background.BackgroundBusy(f"The location's {what} limit kept this transfer waiting; it's tried again "
                                         "later.", location_id=self.location_id)  # fmt: skip

    def _paced(self) -> bool:
        """Whether this call's bytes are paced: those that cross the network, and (Phase 40) Sonara Vault's on local,
        SMB and NFS locations too (``background.transfer(kind, include_local=True)``)."""
        return self.kind != "local" or background.throttle_local.get()

    def _consume(self, kind: str | None, nbytes: int) -> None:
        if self.transfer_limits is not None and kind is not None:
            background.consume(kind, nbytes, self.transfer_limits)

    def _throttle(self) -> None:
        rps = self.requests_per_second
        if self.foreground or not rps or self.location_id is None:
            return
        window = max(1.0, 1.0 / float(rps))
        allowed = max(1, int(float(rps) * window))
        hard = self._hard()
        deadline = time.monotonic() + (background.HARD_WAIT_S if hard else WAIT_FOR_RATE_S)
        try:
            r = get_redis()
            while True:
                now = time.time()
                slot = int(now // window)
                key = f"storage:rps:{self.location_id}:{slot}"
                used = int(r.incr(key))
                if used == 1:
                    r.expire(key, int(window) + 2)
                if used <= allowed:
                    return
                if time.monotonic() > deadline:
                    if hard:
                        raise self._busy("request rate")
                    return
                _sleep(max(0.01, (slot + 1) * window - now))
        except background.BackgroundBusy:
            raise
        except Exception:
            logger.debug("storage rate limit unavailable", exc_info=True)

    def _acquire(self) -> str | None:
        if self.foreground or not self.max_concurrency or self.location_id is None:
            return None
        key = f"storage:conc:{self.location_id}"
        token = uuid.uuid4().hex
        hard = self._hard()
        deadline = time.monotonic() + (background.HARD_WAIT_S if hard else WAIT_FOR_SLOT_S)
        try:
            r = get_redis()
            while True:
                now = time.time()
                pipe = r.pipeline()
                pipe.zremrangebyscore(key, 0, now - CONCURRENCY_SLOT_TTL_S)
                pipe.zadd(key, {token: now})
                pipe.zrank(key, token)
                pipe.expire(key, CONCURRENCY_SLOT_TTL_S)
                rank = pipe.execute()[2]
                if rank is not None and int(rank) < int(self.max_concurrency):
                    return token
                r.zrem(key, token)
                if time.monotonic() > deadline:
                    if hard:
                        raise self._busy("concurrency")
                    logger.info(
                        "storage concurrency limit wait timed out",
                        extra={"location_id": str(self.location_id)},
                    )
                    return None
                _sleep(0.05 + random.random() * 0.2)  # noqa: S311 - jitter
        except background.BackgroundBusy:
            raise
        except Exception:
            logger.debug("storage concurrency limit unavailable", exc_info=True)
            return None

    def _release(self, token: str | None) -> None:
        if token is None:
            return
        try:
            get_redis().zrem(f"storage:conc:{self.location_id}", token)
        except Exception:
            logger.debug("storage concurrency slot not released", exc_info=True)

    # --- outcome ----------------------------------------------------------------------------------------------

    def _ok(self) -> None:
        if self.location_id is not None:
            health.record_success(self.location_id)

    def _failed(self, exc: StorageError) -> None:
        if self.location_id is None:
            return
        if exc.transient:
            health.record_failure(self.location_id, exc, policy=self.policy)
        else:
            health.record_success(self.location_id)  # the provider answered

    def _run(self, call: Callable[[], Any], *, a: int = 0, b: int = 0, up: int = 0, down: int = 0,
             hold: bool = False, lists: int = 0, restores: int = 0) -> Any:  # fmt: skip
        if self.location_id is not None:
            health.check(self.location_id)
        self._throttle()
        token = self._acquire()
        background = 0 if self.foreground else a + b
        try:
            result = call()
        except StorageError as exc:
            usage.count(self.location_id, requests_a=a, requests_b=b, requests_list=lists, requests_restore=restores,
                        requests_background=background)  # fmt: skip
            self._failed(exc)
            self._release(token)
            raise
        except BaseException:
            self._release(token)
            raise
        usage.count(self.location_id, requests_a=a, requests_b=b, uploaded=up, downloaded=down, requests_list=lists,
                    requests_restore=restores, requests_background=background)  # fmt: skip
        self._ok()
        if hold:
            return result, token
        self._release(token)
        return result

    # --- the interface ----------------------------------------------------------------------------------------

    def list(self, prefix: str = "", *, cursor: str | None = None, limit: int = 1000,
             delimiter: str | None = None) -> ListPage:  # fmt: skip
        page: ListPage = self._run(
            lambda: self.inner.list(prefix, cursor=cursor, limit=limit, delimiter=delimiter), a=1, lists=1
        )
        return page

    def head(self, key: str) -> ObjectInfo:
        info: ObjectInfo = self._run(lambda: self.inner.head(key), b=1)
        return info

    def open(self, key: str, *, start: int = 0, end: int | None = None) -> ReadStream:
        stream, token = self._run(lambda: self.inner.open(key, start=start, end=end), b=1, hold=True)
        counted = 0
        source: Iterator[bytes] = iter(stream)
        kind = background.current_kind.get() if self._paced() else None  # bytes that cross the network

        def chunks() -> Iterator[bytes]:
            nonlocal counted
            try:
                for chunk in source:
                    counted += len(chunk)
                    self._consume(kind, len(chunk))
                    yield chunk
            except StorageError as exc:
                self._failed(exc)
                raise

        def close() -> None:
            try:
                stream.close()
            finally:
                usage.count(self.location_id, downloaded=counted)
                self._release(token)

        return ReadStream(chunks(), content_length=stream.content_length, content_range=stream.content_range,
                          total_size=stream.total_size, etag=stream.etag, last_modified=stream.last_modified,
                          content_type=stream.content_type, close=close)  # fmt: skip

    def read_range(self, key: str, start: int, end: int) -> bytes:
        data: bytes = self._run(lambda: self.inner.read_range(key, start, end), b=1)
        usage.count(self.location_id, downloaded=len(data))
        if self._paced():
            self._consume(background.current_kind.get(), len(data))
        return data

    def _upload_requests(self, size: int) -> int:
        threshold = int(getattr(self.inner, "multipart_threshold", 0) or 0)
        part = int(getattr(self.inner, "part_size", 0) or 0)
        if threshold and part and size > threshold and self.supports(Capability.MULTIPART_UPLOAD):
            return -(-size // part) + 2
        return 1

    def write_file(self, key: str, path: Path, *, content_type: str | None = None, sha256: bytes | None = None,
                   storage_class: str | None = None, if_none_match: bool = False) -> ObjectInfo:  # fmt: skip
        size = path.stat().st_size
        if self._paced():  # an upload leaves this server: it waits for its bytes before it starts
            self._consume(background.current_kind.get(), size)
        info: ObjectInfo = self._run(
            lambda: self.inner.write_file(key, path, content_type=content_type, sha256=sha256,
                                          storage_class=storage_class, if_none_match=if_none_match),
            a=self._upload_requests(size), b=1, up=size)  # fmt: skip
        return info

    def write_stream(self, key: str, chunks: Iterable[bytes], *, size: int | None, content_type: str | None = None,
                     sha256: bytes | None = None, storage_class: str | None = None,
                     if_none_match: bool = False) -> ObjectInfo:  # fmt: skip
        sent = 0
        kind = background.current_kind.get() if self._paced() else None

        def counting() -> Iterator[bytes]:
            nonlocal sent
            for chunk in chunks:
                sent += len(chunk)
                self._consume(kind, len(chunk))
                yield chunk

        info: ObjectInfo = self._run(
            lambda: self.inner.write_stream(key, counting(), size=size, content_type=content_type, sha256=sha256,
                                            storage_class=storage_class, if_none_match=if_none_match),
            a=self._upload_requests(size or 0), b=1)  # fmt: skip
        usage.count(self.location_id, uploaded=sent)
        return info

    def copy(self, src_key: str, dest_key: str, *, src: StorageAdapter | None = None) -> ObjectInfo:
        info: ObjectInfo = self._run(lambda: self.inner.copy(src_key, dest_key, src=src), a=1, b=2)
        return info

    def delete(self, key: str, *, version: str | None = None) -> None:
        self._run(lambda: self.inner.delete(key, version=version))

    def presign(self, key: str, *, expires_s: int, filename: str | None = None,
                content_type: str | None = None) -> str:  # fmt: skip
        """A signed link (no provider request). What it transfers is never seen by Sonara: playback records an
        estimate with ``metering.record_transfer(delivery="direct")`` when it hands one out."""
        if self.location_id is not None:
            health.check(self.location_id)
        return self.inner.presign(key, expires_s=expires_s, filename=filename, content_type=content_type)

    def restore(self, key: str, *, days: int, tier: str | None = None) -> RestoreState:
        state: RestoreState = self._run(
            lambda: self.inner.restore(key, days=days, tier=tier), a=1, b=1, restores=1
        )
        return state

    def usage(self) -> Usage | None:
        result: Usage | None = self._run(self.inner.usage)
        if result is not None and result.object_count is not None and self.inner.kind != "local":
            pages = result.object_count // 1000 + 1  # a usage refresh lists every object, 1,000 a page
            usage.count(self.location_id, requests_a=pages, requests_list=pages,
                        requests_background=0 if self.foreground else pages)  # fmt: skip
        return result

    def local_path(self, key: str) -> Path | None:
        return self.inner.local_path(key)

    def probe(self) -> None:
        self._run(self.inner.probe, a=1)

    def test(self) -> TestReport:
        return self.inner.test()


# Sonara modules' storage adapters register the ``module`` kind (and their flavors) when imported.
from sonara.services.storage import module_adapter as _module_adapter  # noqa: E402, F401
