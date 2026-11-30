"""Sonara Storage: the circuit breaker, health probes and their events, and usage counters."""

from __future__ import annotations

import json
import time
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.redis import get_redis
from sonara.models import StorageHealthRecord, StorageLocation, StorageUsageRecord
from sonara.services import hooks
from sonara.services.storage import health, registry, usage
from sonara.services.storage.base import ObjectNotFound, ProviderUnavailable
from tests.helpers import complete_setup
from tests.storage_helpers import closed_endpoint, create_s3_provider, s3_location

pytestmark = pytest.mark.integration
API = "/api/v1/storage"


@pytest.fixture
def admin(client: TestClient) -> Any:
    return complete_setup(client)


@pytest.fixture
def events(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    seen: list[tuple[str, dict[str, Any]]] = []
    real = hooks.emit

    def capture(db: Session, event_type: str, payload: dict[str, Any], **kw: Any) -> int:
        seen.append((event_type, payload))
        return real(db, event_type, payload, **kw)

    monkeypatch.setattr(hooks, "emit", capture)
    return seen


def _fast_provider(admin: Any, endpoint: str) -> dict[str, Any]:
    return create_s3_provider(admin, endpoint, max_attempts=1, connect_timeout_s=1, read_timeout_s=2)


def _location(db: Session, location_id: str) -> StorageLocation:
    db.expire_all()
    location = db.get(StorageLocation, uuid.UUID(location_id))
    assert location is not None
    return location


def _point(admin: Any, provider_id: str, endpoint: str) -> None:
    assert admin.patch(f"{API}/providers/{provider_id}", json={"endpoint_url": endpoint}).status_code == 200


def test_circuit_opens_fails_fast_and_recovers_with_one_event_each(
    admin: Any, moto_s3: str, db: Session, events: list[tuple[str, dict[str, Any]]]
) -> None:
    made = s3_location(admin, moto_s3, provider=_fast_provider(admin, moto_s3))
    location_id, provider_id = made["location"]["id"], made["provider"]["id"]
    _point(admin, provider_id, closed_endpoint())
    adapter = registry.adapter_for(db, _location(db, location_id))
    for _ in range(3):  # failure_threshold
        with pytest.raises(ProviderUnavailable):
            adapter.head("x.mp3")
    assert health.is_open(location_id)
    calls = {"n": 0}
    real_head = adapter.inner.head

    def counting(key: str) -> Any:
        calls["n"] += 1
        return real_head(key)

    adapter.inner.head = counting  # type: ignore[method-assign]
    started = time.monotonic()
    for _ in range(20):
        with pytest.raises(ProviderUnavailable, match="unavailable right now"):
            adapter.head("x.mp3")
    assert calls["n"] == 0 and time.monotonic() - started < 1.0  # failing fast: the provider isn't contacted
    unavailable = [p for t, p in events if t == "storage.provider_unavailable"]
    assert len(unavailable) == 1 and unavailable[0]["location"]["id"] == location_id
    assert unavailable[0]["location"]["kind"] == "s3" and unavailable[0]["error"]
    location = _location(db, location_id)
    assert location.health_status == "unavailable" and location.unavailable_since is not None
    assert admin.get(f"{API}/locations/{location_id}").json()["health"]["status"] == "unavailable"
    assert any("is unavailable" in n["title"] for n in admin.get("/api/v1/notifications").json()["items"])

    # half-open: when the open time is over, one trial goes through; a failure re-opens for twice as long
    key = f"storage:cb:{location_id}:open"
    state = json.loads(str(get_redis().get(key)))
    get_redis().set(key, json.dumps({**state, "until": time.time() - 1}))
    adapter = registry.adapter_for(db, _location(db, location_id))
    with pytest.raises(ProviderUnavailable):
        adapter.head("x.mp3")  # the trial, against the closed port
    state = json.loads(str(get_redis().get(key)))
    assert state["level"] == 1 and state["until"] - time.time() > 50  # 2 x circuit_base_s (30)
    assert len([t for t, _ in events if t == "storage.provider_unavailable"]) == 1

    # the provider is back: the next trial closes the circuit, once
    _point(admin, provider_id, moto_s3)
    get_redis().set(key, json.dumps({**state, "until": time.time() - 1}))
    adapter = registry.adapter_for(db, _location(db, location_id))
    with pytest.raises(ObjectNotFound):  # a 404 is an answer: the provider is reachable
        adapter.head("x.mp3")
    assert not health.is_open(location_id)
    adapter.list("")
    recovered = [p for t, p in events if t == "storage.provider_recovered"]
    assert len(recovered) == 1 and recovered[0]["unavailable_for_s"] >= 0
    location = _location(db, location_id)
    assert location.health_status == "healthy" and location.unavailable_since is None
    kinds = [r.error_kind for r in db.scalars(select(StorageHealthRecord).where(
        StorageHealthRecord.location_id == location.id).order_by(StorageHealthRecord.checked_at))]  # fmt: skip
    assert "circuit_open" in kinds


def test_not_found_never_opens_the_circuit(admin: Any, moto_s3: str, db: Session) -> None:
    made = s3_location(admin, moto_s3)
    adapter = registry.adapter_for(db, _location(db, made["location"]["id"]))
    for _ in range(10):
        with pytest.raises(ObjectNotFound):
            adapter.head("missing.mp3")
    assert not health.is_open(made["location"]["id"])


def test_probes(admin: Any, moto_s3: str, db: Session, events: list[tuple[str, dict[str, Any]]]) -> None:
    made = s3_location(admin, moto_s3, provider=_fast_provider(admin, moto_s3))
    location_id = made["location"]["id"]
    location = _location(db, location_id)
    location.next_probe_at = None
    db.commit()
    assert health.probe_due() == 1
    location = _location(db, location_id)
    assert location.health_status == "healthy" and location.next_probe_at is not None
    assert health.probe_due() == 0  # not due again yet
    _point(admin, made["provider"]["id"], closed_endpoint())
    for attempt in range(3):
        location = _location(db, location_id)
        location.next_probe_at = None
        db.commit()
        assert health.probe_due() == 1
        location = _location(db, location_id)
        assert location.health_status == ("degraded" if attempt < 2 else "unavailable")
    assert len([t for t, _ in events if t == "storage.provider_unavailable"]) == 1
    records = list(
        db.scalars(select(StorageHealthRecord).where(StorageHealthRecord.location_id == location.id))
    )
    assert sum(1 for r in records if not r.ok) >= 3
    # pruning keeps 30 days
    old = records[0]
    old.checked_at = old.checked_at.replace(year=old.checked_at.year - 1)
    db.commit()
    assert health.prune(db) == 1


def test_usage_counters_count_and_flush(admin: Any, moto_s3: str, db: Session) -> None:
    made = s3_location(admin, moto_s3)
    location = _location(db, made["location"]["id"])
    adapter = registry.adapter_for(db, location)
    adapter.write_stream("a.mp3", [b"x" * 1000], size=1000)
    adapter.list("")
    adapter.head("a.mp3")
    assert adapter.read_range("a.mp3", 0, 99) == b"x" * 100
    with adapter.open("a.mp3") as stream:
        assert len(b"".join(stream)) == 1000
    live = usage.pending(location.id)
    assert live["uploaded_bytes"] == 1000 and live["downloaded_bytes"] == 1100
    assert live["requests_class_a"] >= 2 and live["requests_class_b"] >= 3
    assert usage.flush(db) == 1
    db.commit()
    row = db.scalar(select(StorageUsageRecord).where(StorageUsageRecord.location_id == location.id))
    assert row is not None and row.uploaded_bytes == 1000 and row.downloaded_bytes == 1100
    assert usage.pending(location.id) == {}
    adapter.read_range("a.mp3", 0, 9)
    usage.count(location.id, cache_hits=2, cache_misses=1)
    assert usage.flush(db) == 1
    db.commit()
    db.refresh(row)
    assert row.downloaded_bytes == 1110 and row.cache_hits == 2 and row.cache_misses == 1
    assert usage.flush(db) == 0
