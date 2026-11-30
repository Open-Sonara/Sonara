"""Sonara Storage, proxied streaming: range parsing, If-Range, and the bounded queue between the thread reading a
provider stream and a slow client."""

from __future__ import annotations

import asyncio
import threading
import time
from collections.abc import Iterator
from datetime import UTC, datetime

import pytest

from sonara.services.storage.base import ProviderUnavailable, ReadStream
from sonara.services.storage.proxy import (
    ByteRange,
    Pump,
    RangeNotSatisfiable,
    http_date,
    if_range_matches,
    parse_range,
)


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, None),
        ("", None),
        ("bytes=0-99", ByteRange(0, 99)),
        ("bytes=100-", ByteRange(100, 999)),
        ("bytes=-100", ByteRange(900, 999)),
        ("bytes=-5000", ByteRange(0, 999)),  # a suffix longer than the object: all of it
        ("bytes=990-5000", ByteRange(990, 999)),  # clipped to the end
        ("bytes=0-9, 20-29", ByteRange(0, 29)),  # several ranges are coalesced
        ("bytes=0-9,2000-3000", ByteRange(0, 9)),  # unsatisfiable parts are dropped
        ("items=0-9", None),  # another unit: ignored
        ("bytes=9-0", None),  # malformed: ignored
        ("bytes=abc", None),
        ("bytes=1_0-20", None),  # int() would accept this; a header mustn't
        ("bytes=+5-9", None),
        ("bytes", None),
    ],
)
def test_parse_range(header: str | None, expected: ByteRange | None) -> None:
    assert parse_range(header, 1000) == expected


@pytest.mark.parametrize("header", ["bytes=1000-", "bytes=1500-1600", "bytes=-0", "bytes=1000-,2000-"])
def test_unsatisfiable_ranges(header: str) -> None:
    with pytest.raises(RangeNotSatisfiable):
        parse_range(header, 1000)


def test_empty_objects_satisfy_no_range() -> None:
    with pytest.raises(RangeNotSatisfiable):
        parse_range("bytes=0-", 0)
    with pytest.raises(RangeNotSatisfiable):
        parse_range("bytes=-10", 0)


def test_if_range() -> None:
    modified = datetime(2026, 11, 30, 12, 0, 5, tzinfo=UTC)
    assert if_range_matches('"abc"', "abc", None)
    assert if_range_matches('"abc"', '"abc"', None)
    assert not if_range_matches('"abc"', "abd", modified)
    assert not if_range_matches('W/"abc"', "abc", modified)  # weak validators never match
    assert not if_range_matches('"abc"', None, modified)
    assert if_range_matches(http_date(modified), None, modified)
    assert not if_range_matches(http_date(modified), None, datetime(2026, 11, 30, 12, 0, 6, tzinfo=UTC))
    assert not if_range_matches("not a date", "abc", modified)
    assert http_date(datetime(2026, 11, 30, 12, 0, 5)) == "Mon, 30 Nov 2026 12:00:05 GMT"  # naive means UTC


class FakeStream:
    """A provider stream of ``count`` chunks that records how many were read and whether it was closed."""

    def __init__(self, count: int, size: int = 1024, *, fail_after: int | None = None) -> None:
        self.count, self.size, self.fail_after = count, size, fail_after
        self.produced = 0
        self.closed = threading.Event()

    def chunks(self) -> Iterator[bytes]:
        for i in range(self.count):
            if self.fail_after is not None and i == self.fail_after:
                raise ProviderUnavailable("The connection dropped.")
            self.produced += 1
            yield bytes([i % 256]) * self.size

    def stream(self) -> ReadStream:
        return ReadStream(self.chunks(), content_length=self.count * self.size, close=self.closed.set)


def test_the_pump_reads_ahead_only_a_few_chunks_of_a_slow_client() -> None:
    fake = FakeStream(200)
    pump = Pump(fake.stream(), depth=4)

    async def consume() -> list[int]:
        ahead: list[int] = []
        received = 0
        async for chunk in pump.chunks():
            assert len(chunk) == 1024
            received += 1
            await asyncio.sleep(0.002)  # a slow client
            ahead.append(fake.produced - received)
        assert received == 200
        return ahead

    ahead = asyncio.run(consume())
    assert max(ahead) <= 4 + 1  # the queue's slots, plus the chunk being read
    assert pump.max_pending <= 4
    assert fake.closed.wait(2)


def test_the_pump_stops_and_closes_the_stream_when_the_client_goes_away() -> None:
    fake = FakeStream(10_000)
    pump = Pump(fake.stream(), depth=3)

    async def take_two() -> None:
        gen = pump.chunks()
        await gen.__anext__()
        await gen.__anext__()
        await gen.aclose()  # the client disconnected

    asyncio.run(take_two())
    pump.join(timeout=2)
    assert fake.closed.is_set() and fake.produced < 10


def test_a_provider_error_ends_the_stream_early_without_raising() -> None:
    fake = FakeStream(10, fail_after=3)
    pump = Pump(fake.stream())

    async def collect() -> int:
        return len([chunk async for chunk in pump.chunks()])

    assert asyncio.run(collect()) == 3
    assert isinstance(pump.error, ProviderUnavailable) and fake.closed.wait(2)


def test_an_abandoned_pump_releases_the_provider() -> None:
    fake = FakeStream(10_000)
    pump = Pump(fake.stream(), depth=2, stall_timeout_s=0.5)

    async def start_and_stall() -> None:
        gen = pump.chunks()
        await gen.__anext__()
        started = time.monotonic()
        while not fake.closed.is_set() and time.monotonic() - started < 5:
            await asyncio.sleep(0.05)  # never read again

    asyncio.run(start_and_stall())
    assert fake.closed.is_set() and fake.produced <= 4
