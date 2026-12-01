"""Phase 34, without a database: atomic reservations under concurrency (threads), fail closed vs fail open, budgets,
stream leases and their expiry, bounded proxied transfers with browser range patterns, the small-read cache, periods,
quality hints and the redaction of temporary links in logs. Redis is fakeredis with Lua (lupa)."""

from __future__ import annotations

import asyncio
import logging
import threading
import time
import uuid
from collections.abc import Iterator
from datetime import date
from typing import Any

import pytest
import redis

from sonara.core.logging import RedactionFilter, redact_text
from sonara.core.redis import get_redis
from sonara.services.library.streaming import lower_quality
from sonara.services.storage import proxy, quota, streams
from sonara.services.storage.base import ReadStream
from sonara.services.storage.proxy import Pump

# --- helpers --------------------------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def _seed_without_db(monkeypatch: pytest.MonkeyPatch) -> None:
    """Counters missing from Redis start at zero here (the real seed reads their Postgres mirror)."""

    def seed(db: Any, counter: quota.Counter) -> None:
        quota._script("seed", quota._SEED)(keys=[counter.key, quota.REGISTRY_KEY], args=[0, 0, 0, 3600])

    monkeypatch.setattr(quota, "seed", seed)


def key(limit: int | None = 1000, *, requests: int | None = None, rpm: int | None = None,
        allowance: uuid.UUID | None = None) -> quota.QuotaKey:  # fmt: skip
    counter = quota.Counter(allowance_id=allowance or uuid.uuid4(), subject="*", period_start=date(2026, 12, 1),
                            period_end=date(2027, 1, 1), byte_limit=limit, request_limit=requests, rpm_limit=rpm)  # fmt: skip
    return quota.QuotaKey((counter,))


def used(k: quota.QuotaKey) -> int:
    return int(get_redis().hget(k.counters[0].key, "used") or 0)


class BrokenRedis:
    """A client whose every call fails, like a Redis that went away."""

    def __getattr__(self, name: str) -> Any:
        def fail(*args: Any, **kwargs: Any) -> Any:
            raise redis.ConnectionError("Redis is down")

        return fail

    def register_script(self, source: str) -> Any:
        def run(*args: Any, **kwargs: Any) -> Any:
            raise redis.ConnectionError("Redis is down")

        return run


# --- reservations ---------------------------------------------------------------------------------------------------


def test_concurrent_reservations_never_pass_a_strict_limit() -> None:
    k = key(1000)
    results: list[quota.Reservation | None] = []
    lock = threading.Lock()
    start = threading.Barrier(40)

    def worker() -> None:
        start.wait()
        got = quota.reserve(None, key=k, nbytes=100, strict=True)
        with lock:
            results.append(got)

    threads = [threading.Thread(target=worker) for _ in range(40)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    granted = [r for r in results if r is not None]
    assert len(granted) == 10  # exactly what fits, however the threads interleave
    assert used(k) == 1000


def test_commit_gives_back_what_was_not_used_and_refund_everything() -> None:
    k = key(1000)
    first = quota.reserve(None, key=k, nbytes=600, strict=True)
    assert first is not None and used(k) == 600
    assert quota.reserve(None, key=k, nbytes=600, strict=True) is None  # all or nothing
    quota.commit(first, 250)
    assert used(k) == 250
    quota.commit(first, 0)  # settled once
    assert used(k) == 250
    second = quota.reserve(None, key=k, nbytes=700, strict=True)
    assert second is not None
    quota.refund(second)
    assert used(k) == 250


def test_partial_reservations_grant_what_is_left() -> None:
    k = key(1000)
    assert quota.reserve(None, key=k, nbytes=900, strict=True) is not None
    partial = quota.try_reserve(None, k, 500, strict=True, minimum=1)
    assert isinstance(partial, quota.Reservation) and partial.reserved == 100
    assert isinstance(quota.try_reserve(None, k, 10, strict=True, minimum=1), quota.Refusal)


def test_estimates_are_recorded_past_the_limit() -> None:
    k = key(1000)
    result = quota.try_reserve(None, k, 5000, strict=False, record=True, requests=1)
    assert isinstance(result, quota.Reservation) and result.reserved == 5000
    assert used(k) == 5000


def test_requests_per_period_and_per_minute() -> None:
    k = key(None, requests=3)
    for _ in range(3):
        assert isinstance(quota.try_reserve(None, k, 0, strict=True, requests=1), quota.Reservation)
    refused = quota.try_reserve(None, k, 0, strict=True, requests=1)
    assert isinstance(refused, quota.Refusal) and refused.reason == "requests"
    per_minute = key(None, rpm=2)
    for _ in range(2):
        assert isinstance(quota.try_reserve(None, per_minute, 0, strict=True, requests=1), quota.Reservation)
    refused = quota.try_reserve(None, per_minute, 0, strict=True, requests=1)
    assert isinstance(refused, quota.Refusal) and refused.reason == "rate"


def test_several_counters_are_reserved_together_or_not_at_all() -> None:
    small, large = key(100), key(10_000)
    both = quota.QuotaKey(small.counters + large.counters)
    assert quota.reserve(None, key=both, nbytes=80, strict=True) is not None
    assert (
        quota.reserve(None, key=both, nbytes=80, strict=True) is None
    )  # the small one refuses: neither moves
    assert used(small) == 80 and used(large) == 80


def test_strict_fails_closed_and_estimated_fails_open(monkeypatch: pytest.MonkeyPatch) -> None:
    broken = BrokenRedis()
    monkeypatch.setattr(quota, "get_redis", lambda: broken)
    quota._scripts.clear()
    refused = quota.try_reserve(None, key(1000), 10, strict=True)
    assert isinstance(refused, quota.Refusal) and refused.reason == "unavailable"
    assert quota.reserve(None, key=key(1000), nbytes=10, strict=True) is None
    allowed = quota.try_reserve(None, key(1000), 10, strict=False)
    assert isinstance(allowed, quota.Reservation) and allowed.unchecked
    quota._scripts.clear()


def test_a_counter_redis_lost_is_seeded_again(monkeypatch: pytest.MonkeyPatch) -> None:
    k = key(1000)
    stored = {"used": 700}

    def seed(db: Any, counter: quota.Counter) -> None:  # the Postgres mirror says 700 were used
        quota._script("seed", quota._SEED)(keys=[counter.key, quota.REGISTRY_KEY],
                                           args=[stored["used"], 0, 0, 3600])  # fmt: skip

    monkeypatch.setattr(quota, "seed", seed)
    assert quota.reserve(None, key=k, nbytes=200, strict=True) is not None
    assert used(k) == 900  # seeded with the mirror's 700 first
    get_redis().delete(k.counters[0].key)  # Redis restarted without its data
    assert quota.reserve(None, key=k, nbytes=301, strict=True) is None  # seeded again: 700 + 301 > 1000
    assert used(k) == 700
    assert quota.reserve(None, key=k, nbytes=300, strict=True) is not None


def test_a_budget_reserves_in_steps_and_stops_exactly_at_the_limit() -> None:
    k = key(3 * 1024 * 1024)
    budget = quota.Budget(k, step=1024 * 1024)
    assert budget.take(256 * 1024) == 256 * 1024
    assert used(k) == 1024 * 1024  # one step reserved, not a call per chunk
    sent = 256 * 1024
    while True:
        got = budget.take(256 * 1024)
        sent += got
        if got < 256 * 1024:
            break
    assert sent == 3 * 1024 * 1024
    budget.finish()
    assert used(k) == 3 * 1024 * 1024
    other = quota.Budget(key(10 * 1024 * 1024), step=4 * 1024 * 1024)
    other.take(1000)
    other.finish()  # gives back the unused part of the step
    assert used(other.key) == 1000


# --- stream leases --------------------------------------------------------------------------------------------------


def test_a_device_holds_one_lease_and_limits_count_devices() -> None:
    user = uuid.uuid4()
    limits = [(f"user:{user}", 2)]
    first = streams.open_stream(user_id=user, device_id=uuid.uuid4(), session_id=None, track_id=uuid.uuid4(),
                                network="remote", delivery="proxied", limits=limits)  # fmt: skip
    device = uuid.uuid4()
    second = streams.open_stream(user_id=user, device_id=device, session_id=None, track_id=uuid.uuid4(),
                                 network="local", delivery="local", limits=limits)  # fmt: skip
    # the same device again (another range request, the next track): the same lease
    again = streams.open_stream(user_id=user, device_id=device, session_id=None, track_id=uuid.uuid4(),
                                network="local", delivery="local", limits=limits)  # fmt: skip
    assert again == second and first != second
    with pytest.raises(streams.StreamLimit) as caught:
        streams.open_stream(user_id=user, device_id=uuid.uuid4(), session_id=None, track_id=None, network="local",
                            delivery="local", limits=limits)  # fmt: skip
    assert caught.value.limit == 2 and caught.value.active == 2
    assert streams.active_for_user(user) == 2
    assert streams.active_streams() == 2 and streams.active_streams(remote_only=True) == 1
    streams.close_stream(first)
    assert streams.active_for_user(user) == 1


def test_leases_expire_without_heartbeats(monkeypatch: pytest.MonkeyPatch) -> None:
    user = uuid.uuid4()
    now = [time.time()]
    monkeypatch.setattr(streams.time, "time", lambda: now[0])
    sid = streams.open_stream(user_id=user, device_id=uuid.uuid4(), session_id=None, track_id=None, network="local",
                              delivery="local", limits=[(f"user:{user}", 1)], ttl_s=30)  # fmt: skip
    now[0] += 20
    assert streams.heartbeat(sid, ttl_s=30)
    now[0] += 20
    assert streams.active_for_user(user) == 1  # the heartbeat kept it
    now[0] += 31
    assert streams.active_for_user(user) == 0
    streams.open_stream(user_id=user, device_id=uuid.uuid4(), session_id=None, track_id=None, network="local",
                        delivery="local", limits=[(f"user:{user}", 1)], ttl_s=30)  # fmt: skip  # room again


def test_playback_reports_refresh_and_end_leases() -> None:
    user, track = uuid.uuid4(), uuid.uuid4()
    streams.open_stream(user_id=user, device_id=uuid.uuid4(), session_id=None, track_id=track, network="local",
                        delivery="local")  # fmt: skip
    assert streams.touch(user, track) == 1
    assert streams.touch(user, uuid.uuid4()) == 0  # another track: not this lease
    assert streams.touch(user, track, final=True) == 1
    assert streams.active_for_user(user) == 0


def test_concurrent_lease_opens_respect_the_limit() -> None:
    user = uuid.uuid4()
    errors, opened = [], []
    start = threading.Barrier(12)

    def worker() -> None:
        start.wait()
        try:
            opened.append(streams.open_stream(user_id=user, device_id=uuid.uuid4(), session_id=None, track_id=None,
                                              network="local", delivery="local", limits=[(f"user:{user}", 3)]))  # fmt: skip
        except streams.StreamLimit as exc:
            errors.append(exc)

    threads = [threading.Thread(target=worker) for _ in range(12)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(opened) == 3 and len(errors) == 9


# --- bounded proxied transfer ---------------------------------------------------------------------------------------


class Object:
    """A fake adapter over one object: records every provider request."""

    location_id = uuid.uuid4()

    def __init__(self, size: int = 1_000_000, chunk: int = 64 * 1024) -> None:
        self.data = bytes(i % 251 for i in range(size))
        self.chunk = chunk
        self.opened: list[tuple[int, int]] = []
        self.ranges: list[tuple[int, int]] = []
        self.lock = threading.Lock()

    def open(self, key: str, start: int | None = None, end: int | None = None) -> ReadStream:
        first, last = start or 0, len(self.data) - 1 if end is None else end
        self.opened.append((first, last))
        body = self.data[first : last + 1]

        def chunks() -> Iterator[bytes]:
            for i in range(0, len(body), self.chunk):
                yield body[i : i + self.chunk]

        return ReadStream(chunks(), content_length=len(body), total_size=len(self.data),
                          content_range=f"bytes {first}-{last}/{len(self.data)}" if start is not None else None)  # fmt: skip

    def read_range(self, key: str, start: int, end: int) -> bytes:
        with self.lock:
            self.ranges.append((start, end))
        time.sleep(0.05)
        return self.data[start : end + 1]

    def head(self, key: str) -> Any:
        raise AssertionError("not needed")


class Request:
    def __init__(self, range_header: str | None = None, method: str = "GET") -> None:
        self.method = method
        self.headers = {"range": range_header} if range_header else {}


def body_of(response: Any) -> bytes:
    if isinstance(response, proxy.ProxiedResponse):

        async def collect() -> bytes:
            return b"".join([c async for c in response.pump.chunks()])

        return asyncio.run(collect())
    return bytes(response.body)


def respond(obj: Object, header: str | None, **kwargs: Any) -> Any:
    return proxy.respond(obj, "k", Request(header), size=len(obj.data), etag="abc", last_modified=None,  # type: ignore[arg-type]
                         media_type="audio/flac", **kwargs)  # fmt: skip


@pytest.mark.parametrize(
    ("browser", "headers"),
    [
        ("chrome", ["bytes=0-", "bytes=524288-"]),  # starts open-ended, seeks open-ended
        ("firefox", ["bytes=0-", "bytes=900000-"]),
        (
            "safari",
            ["bytes=0-1", "bytes=0-999999", "bytes=65536-131071"],
        ),  # a two-byte probe, then explicit ranges
    ],
)
def test_browser_range_patterns_stay_correct_with_every_bound(browser: str, headers: list[str]) -> None:
    obj = Object()
    proxy.forget_chunks()
    for header in headers:
        start = int(header.split("=")[1].split("-")[0])
        plain = respond(obj, header)
        bounded = respond(obj, header, open_range_cap=256 * 1024, min_read=64 * 1024)
        assert plain.status_code == bounded.status_code == 206
        data = body_of(bounded)
        assert data == obj.data[start : start + len(data)]  # the right bytes, from the asked offset
        first, last = (
            int(v) for v in bounded.headers["content-range"].split(" ")[1].split("/")[0].split("-")
        )
        assert first == start and last - first + 1 == len(data)
        if header.endswith("-"):
            assert len(data) == min(256 * 1024, len(obj.data) - start)  # an open-ended range is capped
            assert len(body_of(plain)) == len(obj.data) - start  # and isn't without the cap (as before)
        else:
            assert last == min(int(header.split("-")[1]), len(obj.data) - 1)  # explicit ranges are kept


def test_the_safari_probe_reads_one_minimum_block_and_serves_the_next_small_read_from_it() -> None:
    obj = Object()
    proxy.forget_chunks()
    probe = respond(obj, "bytes=0-1", min_read=64 * 1024)
    assert probe.status_code == 206 and body_of(probe) == obj.data[:2]
    again = respond(obj, "bytes=100-4095", min_read=64 * 1024)
    assert body_of(again) == obj.data[100:4096]
    assert obj.ranges == [(0, 64 * 1024 - 1)]  # one provider request for both


def test_identical_small_reads_at_the_same_time_share_one_provider_request() -> None:
    obj = Object()
    proxy.forget_chunks()
    results: list[bytes] = []
    start = threading.Barrier(8)

    def worker() -> None:
        start.wait()
        results.append(body_of(respond(obj, "bytes=1000-1999", min_read=128 * 1024)))

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(obj.ranges) == 1 and all(r == obj.data[1000:2000] for r in results)


class Budget:
    """A StreamBudget stand-in over a real quota.Budget."""

    def __init__(self, k: quota.QuotaKey) -> None:
        self.budget = quota.Budget(k, step=64 * 1024)
        self.opened = self.closed = False

    def open(self) -> None:
        self.opened = True

    def take(self, n: int) -> int:
        return self.budget.take(n)

    def close(self) -> None:
        self.closed = True
        self.budget.finish()

    async def pace(self, sent: int, started: float) -> None:
        return None


def test_a_range_is_shortened_to_what_the_allowance_has_left() -> None:
    obj = Object()
    k = key(300_000)
    quota.reserve(None, key=k, nbytes=100_000, strict=True)
    budget = Budget(k)
    response = respond(obj, "bytes=0-", budget=budget)
    assert response.headers["content-range"] == f"bytes 0-199999/{len(obj.data)}"
    assert obj.opened[-1] == (0, 199_999)  # the provider is asked for no more than that
    assert len(body_of(response)) == 200_000
    budget.close()
    assert used(k) == 300_000
    with pytest.raises(quota.PlaybackDenied) as refused:
        respond(obj, "bytes=200000-", budget=Budget(k))
    assert refused.value.code == "quota_exhausted" and refused.value.status_code == 403


def test_a_full_response_stops_exactly_where_the_allowance_runs_out() -> None:
    obj = Object(size=500_000)
    k = key(150_000)
    budget = Budget(k)
    pump = Pump(obj.open("k"), budget=budget)

    async def collect() -> bytes:
        return b"".join([c async for c in pump.chunks()])

    data = asyncio.run(collect())
    budget.close()
    assert data == obj.data[:150_000] and pump.cut_short
    assert used(k) == 150_000


# --- small helpers --------------------------------------------------------------------------------------------------


def test_periods() -> None:
    day = date(2026, 12, 2)  # a Wednesday
    assert quota.period_bounds("day", today=day) == (day, date(2026, 12, 3))
    assert quota.period_bounds("week", today=day) == (date(2026, 11, 30), date(2026, 12, 7))
    assert quota.period_bounds("month", today=date(2027, 2, 14)) == (date(2027, 2, 1), date(2027, 3, 1))
    # without metering's billing periods (34b), the billing period is the calendar month
    assert quota.period_bounds("billing", today=day) == (date(2026, 12, 1), date(2027, 1, 1))


def test_billing_periods_come_from_metering_when_it_is_there(monkeypatch: pytest.MonkeyPatch) -> None:
    import importlib
    import types

    fake = types.ModuleType("sonara.services.storage.metering")
    fake.billing_period = lambda db, provider_id=None, today=None: (date(2026, 11, 15), date(2026, 12, 15))  # type: ignore[attr-defined]
    real = importlib.import_module
    monkeypatch.setattr(quota.importlib, "import_module",
                        lambda name: fake if name == "sonara.services.storage.metering" else real(name))  # fmt: skip
    assert quota.period_bounds("billing", today=date(2026, 12, 2), db=object()) == (date(2026, 11, 15),  # type: ignore[arg-type]
                                                                                   date(2026, 12, 15))  # fmt: skip


def test_quality_hints_only_ever_lower_the_quality() -> None:
    assert lower_quality(None, "data_saver") == "data_saver"
    assert lower_quality("original", "standard") == "standard"
    assert lower_quality("data_saver", "standard") == "data_saver"
    assert lower_quality("high", None) == "high"


SIGNED = (
    "https://bucket.s3.example.com/a.flac?X-Amz-Algorithm=AWS4-HMAC-SHA256&X-Amz-Credential=AKIAEXAMPLE%2F20261201"
    "&X-Amz-Date=20261201T000000Z&X-Amz-Expires=300&X-Amz-Security-Token=FwoGZXIvYXdzEXAMPLE"
    "&X-Amz-SignedHeaders=host&X-Amz-Signature=0123456789abcdef"
)


def test_temporary_links_are_redacted_in_logs(caplog: pytest.LogCaptureFixture) -> None:
    text = redact_text(f"redirecting to {SIGNED}")
    for secret in ("AKIAEXAMPLE", "FwoGZXIvYXdzEXAMPLE", "0123456789abcdef"):
        assert secret not in text
    assert "X-Amz-Expires=300" in text and "a.flac" in text  # what isn't secret stays readable
    others = redact_text("https://storage.googleapis.com/b/o?X-Goog-Credential=svc%40p&X-Goog-Signature=f00d "
                         "https://acct.blob.core.windows.net/c/b?sv=2024&sig=c2VjcmV0 "
                         "https://d1.cloudfront.net/a?Policy=eyJ&Signature=abc~def&Key-Pair-Id=K2 "
                         "https://f001.backblazeb2.com/file/b/a?Authorization=4_002abc")  # fmt: skip
    for secret in ("svc%40p", "f00d", "c2VjcmV0", "eyJ", "abc~def", "K2", "4_002abc"):
        assert secret not in others
    logger = logging.getLogger("sonara.test.redaction")
    record = logger.makeRecord(logger.name, logging.INFO, __file__, 1, "link %s", (SIGNED,), None)
    RedactionFilter().filter(record)
    assert "0123456789abcdef" not in record.getMessage()
