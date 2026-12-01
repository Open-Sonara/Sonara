"""Proxied streaming (contract §11): a remote object sent through the API, with HTTP range support.

* :func:`respond` opens the object **before** answering, so a provider error (unavailable, archived, gone) raises
  there and the caller can try the next copy; once the headers are out, nothing can fail over any more.
* ``Range`` is passed through to ``adapter.open(start, end)``: ``206`` with ``Content-Range``, ``416`` for ranges
  outside the object, ``If-Range`` against the object's ETag or Last-Modified, ``HEAD`` without a body. Several
  ranges are coalesced into one span (allowed by RFC 9110; audio and video elements ask for one).
* The body is read by a thread of its own and handed over through a bounded queue (:data:`QUEUE_CHUNKS` chunks of
  at most the adapter's chunk size), so memory per stream stays bounded however slow the client is. The thread
  holds no database session (the instrumented adapter needs none).
* The provider stream is closed when the response ends, when the client disconnects, or when the client stops
  reading for :data:`STALL_TIMEOUT_S`. A provider error mid-stream ends the response early; the client resumes with
  a ``Range`` request (connection recovery is range support).
* ``on_done`` (Phase 34 metering) is called once with the bytes that reached the client, however the response ends.
"""

from __future__ import annotations

import asyncio
import contextlib
import email.utils
import logging
import threading
import time
from collections import OrderedDict
from collections.abc import AsyncIterator, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import anyio
from starlette.requests import Request
from starlette.responses import Response, StreamingResponse
from starlette.types import Receive, Scope, Send

from sonara.services.storage.base import (
    ObjectArchived,
    PreconditionFailed,
    ReadStream,
    StorageAdapter,
    StorageError,
)

logger = logging.getLogger("sonara.storage.proxy")

QUEUE_CHUNKS = 8  # chunks read ahead of the client, at most (S3 chunks are 256 KiB: 2 MiB per stream)
STALL_TIMEOUT_S = 60.0  # a client that stops reading this long releases the provider connection
_POLL_S = 0.25


@dataclass(frozen=True)
class ByteRange:
    start: int
    end: int  # inclusive

    @property
    def length(self) -> int:
        return self.end - self.start + 1


class RangeNotSatisfiable(Exception):
    """No requested range starts inside the object."""


def _digits(value: str) -> int | None:
    return int(value) if value.isascii() and value.isdigit() else None


def parse_range(header: str | None, size: int) -> ByteRange | None:
    """The span to send for a ``Range`` header, or None for the whole object (no header, another unit, or a
    malformed value, which RFC 9110 lets a server ignore). Raises :class:`RangeNotSatisfiable` when no range starts
    inside the object."""
    if not header:
        return None
    unit, sep, spec = header.partition("=")
    if not sep or unit.strip().lower() != "bytes":
        return None
    spans: list[tuple[int, int]] = []
    for raw in spec.split(","):
        part = raw.strip()
        if not part:
            continue
        first, dash, last = part.partition("-")
        first, last = first.strip(), last.strip()
        if not dash:
            return None
        if not first:  # suffix: the last N bytes
            count = _digits(last)
            if count is None:
                return None
            if count == 0 or size == 0:
                continue
            spans.append((max(0, size - count), size - 1))
            continue
        start = _digits(first)
        if start is None:
            return None
        if last:
            end = _digits(last)
            if end is None or end < start:
                return None
        else:
            end = size - 1
        if start >= size:
            continue
        spans.append((start, min(end, size - 1)))
    if not spans:
        raise RangeNotSatisfiable
    return ByteRange(min(s for s, _ in spans), max(e for _, e in spans))


def quote_etag(etag: str) -> str:
    return etag if etag.startswith(('"', "W/")) else f'"{etag}"'


def if_range_matches(header: str, etag: str | None, last_modified: datetime | None) -> bool:
    """Whether an ``If-Range`` value still describes the object (strong ETag comparison, or the exact date)."""
    value = header.strip()
    if value.startswith("W/"):
        return False
    if value.startswith('"'):
        return etag is not None and value == quote_etag(etag)
    try:
        when = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return False
    return last_modified is not None and int(when.timestamp()) == int(last_modified.timestamp())


def http_date(value: datetime) -> str:
    aware = value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    return email.utils.format_datetime(aware.astimezone(UTC), usegmt=True)


# --- the reader thread and the bounded queue --------------------------------------------------------------------

_END = object()


class Pump:
    """Reads a :class:`ReadStream` on a thread of its own into a bounded queue that an async consumer drains.

    The reader holds a slot for each chunk it hands over and waits while all :data:`QUEUE_CHUNKS` are taken, so at
    most that many chunks (plus the one being read) are in memory. ``max_pending`` records the most chunks that
    were ever waiting (tests)."""

    def __init__(
        self,
        stream: ReadStream,
        *,
        depth: int = QUEUE_CHUNKS,
        stall_timeout_s: float = STALL_TIMEOUT_S,
        budget: Any = None,
    ):
        self._stream = stream
        # Phase 34: a StreamBudget (storage.enforce) the reader takes every chunk from before handing it over; the
        # stream ends when the allowance runs out (exact: a chunk is cut to what's left).
        self._budget = budget
        self.cut_short = False
        self._depth = depth
        self._slots = threading.Semaphore(depth)
        self._stop = threading.Event()
        self._closed = threading.Lock()
        self._is_closed = False
        self._stall = stall_timeout_s
        self._queue: asyncio.Queue[Any] | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self.pending = 0
        self.max_pending = 0
        self.sent = 0  # bytes handed to the client
        self.error: StorageError | None = None

    def close_stream(self) -> None:
        with self._closed:
            if self._is_closed:
                return
            self._is_closed = True
        with contextlib.suppress(Exception):
            self._stream.close()

    def _hand_over(self, item: Any) -> bool:
        assert self._loop is not None
        try:
            self._loop.call_soon_threadsafe(self._deliver, item)
        except RuntimeError:  # the event loop is gone
            return False
        return True

    def _deliver(self, item: Any) -> None:
        assert self._queue is not None
        if item is not _END and not isinstance(item, BaseException):
            self.pending += 1
            self.max_pending = max(self.max_pending, self.pending)
        self._queue.put_nowait(item)

    def _wait_for_slot(self) -> bool:
        waited = 0.0
        while not self._stop.is_set():
            if self._slots.acquire(timeout=_POLL_S):
                return not self._stop.is_set()
            waited += _POLL_S
            if waited >= self._stall:
                logger.info("proxied stream abandoned: the client stopped reading")
                return False
        return False

    def _run(self) -> None:
        try:
            for chunk in self._stream:
                if self._stop.is_set():
                    return
                if not chunk:
                    continue
                if self._budget is not None:
                    granted = self._budget.take(len(chunk))
                    if granted < len(chunk):
                        self.cut_short = True
                        if granted and self._wait_for_slot():
                            self._hand_over(bytes(chunk[:granted]))
                        logger.info("proxied stream stopped: the allowance ran out")
                        self._hand_over(_END)
                        return
                if not self._wait_for_slot() or not self._hand_over(bytes(chunk)):
                    return
            self._hand_over(_END)
        except StorageError as exc:
            self.error = exc
            self._hand_over(exc)
        except Exception as exc:
            logger.warning("proxied stream failed", exc_info=True)
            self.error = StorageError(f"The stream broke off ({type(exc).__name__}).")
            self._hand_over(self.error)
        finally:
            self.close_stream()

    def start(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._queue = asyncio.Queue()
        self._thread = threading.Thread(target=self._run, name="sonara-storage-stream", daemon=True)
        self._thread.start()

    async def chunks(self) -> AsyncIterator[bytes]:
        """The object's bytes; ends early (without raising) when the provider fails mid-stream."""
        self.start()
        assert self._queue is not None
        sent, started = 0, time.monotonic()
        try:
            while True:
                item = await self._queue.get()
                if item is _END:
                    return
                if isinstance(item, BaseException):
                    logger.info("proxied stream ended early",
                                extra={"error": getattr(item, "code", type(item).__name__)})  # fmt: skip
                    return
                self.pending -= 1
                self._slots.release()
                self.sent += len(item)
                yield item
                if self._budget is not None:  # a maximum transfer rate (Phase 34)
                    sent += len(item)
                    await self._budget.pace(sent, started)
        finally:
            self.cancel()

    def cancel(self) -> None:
        """Stop reading and close the provider stream (idempotent; safe from any thread)."""
        self._stop.set()
        for _ in range(self._depth + 1):
            self._slots.release()  # wake a reader waiting for a slot
        self.close_stream()

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)


class ProxiedResponse(StreamingResponse):
    """A streaming response over a :class:`Pump` that always stops the pump, however the response ends."""

    def __init__(self, stream: ReadStream, *, status_code: int, headers: Mapping[str, str], media_type: str,
                 on_done: Callable[[int], None] | None = None, budget: Any = None):  # fmt: skip
        self.pump = Pump(stream, budget=budget)
        self.on_done = on_done
        self.budget = budget
        super().__init__(self.pump.chunks(), status_code=status_code, headers=headers, media_type=media_type)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if self.budget is not None:
            await anyio.to_thread.run_sync(self.budget.open)
        try:
            await super().__call__(scope, receive, send)
        finally:
            self.pump.cancel()
            if self.on_done is not None:
                try:
                    self.on_done(self.pump.sent)
                except Exception:
                    logger.debug("proxied bytes not recorded", exc_info=True)
            if self.budget is not None:
                await anyio.to_thread.run_sync(self.budget.close)


# --- Phase 34: small reads (a minimum provider read, served from a short-lived chunk cache) ---------------------

CHUNK_CACHE_TTL_S = 30.0
CHUNK_CACHE_ENTRIES = 64
_chunks: OrderedDict[tuple[str, int], tuple[float, bytes]] = OrderedDict()
_chunks_lock = threading.Lock()
_flights: dict[tuple[str, int], threading.Lock] = {}


def _cached_block(scope_key: str, start: int, end: int) -> bytes | None:
    """Bytes ``start..end`` from a cached block of the same object that covers them, if one is still fresh."""
    now = time.monotonic()
    with _chunks_lock:
        for (key, block_start), (at, data) in list(_chunks.items()):
            if now - at > CHUNK_CACHE_TTL_S:
                _chunks.pop((key, block_start), None)
                continue
            if key == scope_key and block_start <= start and end < block_start + len(data):
                _chunks.move_to_end((key, block_start))
                return data[start - block_start : end - block_start + 1]
    return None


def small_read(adapter: StorageAdapter, key: str, scope_key: str, span: ByteRange, *, size: int,
               min_read: int) -> bytes:  # fmt: skip
    """The bytes of a small range, read as at least ``min_read`` bytes from the provider and kept for
    :data:`CHUNK_CACHE_TTL_S` (Safari's ``bytes=0-1`` probe and players' tiny reads cost one provider request, not
    many). Identical reads at the same time share one provider request."""
    found = _cached_block(scope_key, span.start, span.end)
    if found is not None:
        return found
    flight_key = (scope_key, span.start)
    with _chunks_lock:
        flight = _flights.setdefault(flight_key, threading.Lock())
    with flight:
        found = _cached_block(scope_key, span.start, span.end)
        if found is not None:
            return found
        last = min(size - 1, max(span.end, span.start + min_read - 1))
        data = adapter.read_range(key, span.start, last)
        with _chunks_lock:
            _chunks[(scope_key, span.start)] = (time.monotonic(), data)
            while len(_chunks) > CHUNK_CACHE_ENTRIES:
                _chunks.popitem(last=False)
            _flights.pop(flight_key, None)
    return data[: span.length]


def forget_chunks() -> None:
    with _chunks_lock:
        _chunks.clear()
        _flights.clear()


def _open_ended(header: str) -> bool:
    """A single range without an end (``bytes=N-``): the client takes whatever length comes back."""
    unit, _, spec = header.partition("=")
    parts = [p.strip() for p in spec.split(",") if p.strip()]
    if unit.strip().lower() != "bytes" or len(parts) != 1:
        return False
    first, dash, last = parts[0].partition("-")
    return bool(dash and first.strip() and not last.strip())


# --- the response -----------------------------------------------------------------------------------------------


def respond(
    adapter: StorageAdapter,
    key: str,
    request: Request,
    *,
    size: int | None,
    etag: str | None,
    last_modified: datetime | None,
    media_type: str,
    headers: Mapping[str, str] | None = None,
    on_done: Callable[[int], None] | None = None,
    budget: Any = None,
    open_range_cap: int = 0,
    min_read: int = 0,
    entity_tag: str | None = None,
) -> Response:
    """Answer ``request`` with ``key`` read through ``adapter``. ``size``, ``etag`` and ``last_modified`` are what
    the library knows (they decide ranges and ``If-Range`` without a request); the provider's own values go into
    the response. ``entity_tag`` (the media key) is the response's ETag instead of the provider's, and an
    ``If-Range`` naming it matches too. Raises :class:`StorageError` before anything is sent when the object
    can't be read.

    Phase 34 (all off by default): ``budget`` (a ``storage.enforce.StreamBudget``) bounds the transfer to what an
    allowance has left: a range is shortened to it up front, and the body stops exactly where it runs out.
    ``open_range_cap`` caps what an open-ended range (``bytes=N-``) returns (a ``206`` for less; players ask for the
    next part). ``min_read`` reads tiny ranges as at least that many bytes, kept briefly for the next request."""
    base = {"Accept-Ranges": "bytes", "Content-Disposition": "inline", **(headers or {})}
    if request.method == "HEAD" or size is None:
        info = adapter.head(key)
        if info.archived:
            raise ObjectArchived(
                "The object is in archive storage; restore it first.", location_id=adapter.location_id
            )
        size, etag, last_modified = info.size, info.etag or etag, info.last_modified or last_modified
        if request.method == "HEAD":
            out = {**base, "Content-Length": str(size)}
            if entity_tag or etag:
                out["ETag"] = quote_etag(str(entity_tag or etag))
            if last_modified:
                out["Last-Modified"] = http_date(last_modified)
            return Response(status_code=200, headers=out, media_type=media_type)

    span: ByteRange | None = None
    header = request.headers.get("range")
    if header:
        condition = request.headers.get("if-range")
        if (
            condition is None
            or if_range_matches(condition, etag, last_modified)
            or (entity_tag is not None and condition.strip() == quote_etag(entity_tag))
        ):
            try:
                span = parse_range(header, size)
            except RangeNotSatisfiable:
                return Response(status_code=416, headers={**base, "Content-Range": f"bytes */{size}"})
            if (
                span is not None
                and open_range_cap > 0
                and _open_ended(header)
                and span.length > open_range_cap
            ):
                span = ByteRange(span.start, span.start + open_range_cap - 1)
    inner = getattr(budget, "budget", None)
    if inner is not None:
        from sonara.services.storage.quota import PlaybackDenied, QuotaUnavailable

        try:
            left = inner.available()
        except QuotaUnavailable:
            raise PlaybackDenied("quota_unavailable", "Playback limits can't be checked right now. Try again shortly.",
                                 details={"enforcement": "strict"}) from None  # fmt: skip
        if left is not None:
            if left <= 0:
                raise PlaybackDenied("quota_exhausted", "The streaming allowance is used up.",
                                     details={"enforcement": "strict"})  # fmt: skip
            if span is not None and span.length > left:
                span = ByteRange(span.start, span.start + left - 1)
    if span is not None and min_read > 0 and span.length < min_read:
        scope_key = f"{adapter.location_id}|{key}|{etag or ''}|{size}"
        data = small_read(adapter, key, scope_key, span, size=size, min_read=min_read)
        if budget is not None:
            budget.open()
            try:
                data = data[: budget.take(len(data))]
            finally:
                budget.close()
        out = {**base, "Content-Length": str(len(data)),
               "Content-Range": f"bytes {span.start}-{span.start + len(data) - 1}/{size}"}  # fmt: skip
        if entity_tag or etag:
            out["ETag"] = quote_etag(str(entity_tag or etag))
        if last_modified:
            out["Last-Modified"] = http_date(last_modified)
        if on_done is not None:
            try:
                on_done(len(data))
            except Exception:
                logger.debug("proxied bytes not recorded", exc_info=True)
        return Response(content=data, status_code=206, headers=out, media_type=media_type)
    try:
        stream = adapter.open(key, start=span.start, end=span.end) if span else adapter.open(key)
    except PreconditionFailed:  # the object is shorter than the library thought
        return Response(status_code=416, headers={**base, "Content-Range": f"bytes */{size}"})
    out = {**base, "Content-Length": str(stream.content_length)}
    tag = entity_tag or stream.etag or etag
    if tag:
        out["ETag"] = quote_etag(tag)
    modified = stream.last_modified or last_modified
    if modified:
        out["Last-Modified"] = http_date(modified)
    status = 200
    if span is not None:
        status = 206
        total = stream.total_size if stream.total_size is not None else size
        out["Content-Range"] = stream.content_range or (
            f"bytes {span.start}-{span.start + stream.content_length - 1}/{total}"
        )
    return ProxiedResponse(
        stream, status_code=status, headers=out, media_type=media_type, on_done=on_done, budget=budget
    )


__all__ = [
    "QUEUE_CHUNKS",
    "ByteRange",
    "ProxiedResponse",
    "Pump",
    "RangeNotSatisfiable",
    "forget_chunks",
    "if_range_matches",
    "parse_range",
    "respond",
    "small_read",
]
