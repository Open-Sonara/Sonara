"""Phase 34 metering: transfer accounting per dimension and delivery (exact vs estimated), ``purpose``, billing periods,
provider pricing profiles and location overrides, budgets and alerts (events once per crossing, the emergency
suspension), the enforcement capability matrix, billed charges, Cloud Usage and report periods and dimensions.
Against moto's S3 server; nothing contacts the internet."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    LibraryRoot,
    LibraryScan,
    MediaAssetLocation,
    StorageBudgetState,
    StorageLocation,
    StorageUsageRecord,
    Track,
    TransferUsageRecord,
    User,
)
from sonara.services.library import scanner
from sonara.services.storage import budgets, costs, media, metering, objects, usage
from sonara.services.storage.costs import GB
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import make_user
from tests.storage_helpers import create_s3_location, create_s3_provider, make_bucket, s3_client, s3_location

pytestmark = pytest.mark.integration
API = "/api/v1"
PRICES = {
    "currency": "USD",
    "per_gb_month": 0.02,
    "per_gb_egress": 0.1,
    "per_1k_write": 5.0,
    "per_1k_read": 0.4,
}


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture(autouse=True)
def _fresh_remote_flag() -> Any:
    media.invalidate_remote_flag()
    yield
    media.invalidate_remote_flag()


@pytest.fixture
def emitted(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, dict[str, Any]]]:
    from sonara.services import hooks

    seen: list[tuple[str, dict[str, Any]]] = []
    real = hooks.emit
    monkeypatch.setattr(hooks, "emit", lambda db, t, p, **kw: seen.append((t, p)) or real(db, t, p, **kw))
    return seen


def _scan_library(admin: ApiClient, music_dir: Path, db: Session) -> dict[str, str]:
    make_mp3(music_dir / "a.mp3", title="Alpha", artist="One", album="First", seconds=3)
    make_mp3(music_dir / "b.mp3", title="Bravo", artist="Two", album="First", seconds=3)
    r = admin.post(f"{API}/library/roots", json={"name": "Main", "path": str(music_dir)})
    assert r.status_code == 201, r.text
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()
    return {t.title: str(t.id) for t in db.scalars(select(Track))}


def _audio(db: Session, track_id: str) -> AudioFile:
    db.expire_all()
    track = db.get(Track, uuid.UUID(track_id))
    assert track is not None and track.primary_audio_file_id is not None
    audio = db.get(AudioFile, track.primary_audio_file_id)
    assert audio is not None
    return audio


@pytest.fixture
def cloud(admin: ApiClient, moto_s3: str, db: Session, music_dir: Path) -> dict[str, Any]:
    """A local library of two tracks, an enabled S3 location as a library root, and Alpha moved to it."""
    tracks = _scan_library(admin, music_dir, db)
    made = s3_location(admin, moto_s3, prefix="lib")
    location = db.get(StorageLocation, uuid.UUID(made["location"]["id"]))
    assert location is not None
    location.purpose = "library"
    root = LibraryRoot(
        name="Cloud", path=media.remote_root_path(location.id), storage_location_id=location.id
    )
    db.add(root)
    db.commit()
    audio = _audio(db, tracks["Alpha"])
    body = (Path(audio.library_root.path) / audio.relative_path).read_bytes()
    client = s3_client(moto_s3)
    client.put_object(Bucket=made["bucket"], Key="lib/music/a.mp3", Body=body)
    head = client.head_object(Bucket=made["bucket"], Key="lib/music/a.mp3")
    audio.library_root_id, audio.relative_path, audio.size_bytes = root.id, "music/a.mp3", len(body)
    audio.object_etag, audio.mtime = head["ETag"].strip('"'), head["LastModified"].replace(microsecond=0)
    db.commit()
    media.invalidate_remote_flag()
    return {**made, "tracks": tracks, "body": body, "location_id": location.id}


def _transfers(db: Session) -> list[TransferUsageRecord]:
    metering.flush(db)
    db.commit()
    return list(db.scalars(select(TransferUsageRecord)))


def _admin_id(admin: ApiClient) -> uuid.UUID:
    return uuid.UUID(admin.get(f"{API}/auth/me").json()["user"]["id"])


# --- transfer accounting ------------------------------------------------------------------------------------------


def test_proxied_stream_counts_exact_bytes_per_user_device_and_purpose(admin: ApiClient, db: Session,
                                                                         cloud: dict[str, Any]) -> None:  # fmt: skip
    device = uuid.uuid4()
    r = admin.get(f"{API}/tracks/{cloud['tracks']['Alpha']}/stream",
                  params={"purpose": "prefetch", "device_id": str(device)})  # fmt: skip
    assert r.status_code == 200 and r.content == cloud["body"]
    (row,) = [t for t in _transfers(db) if t.delivery == "proxied"]
    assert (
        row.location_id == cloud["location_id"]
        and row.user_id == _admin_id(admin)
        and row.device_id == device
    )
    assert row.traffic_class == "prefetch" and row.media_type == "audio" and row.day == utcnow().date()
    assert row.exact_bytes == len(cloud["body"]) and row.estimated_bytes == 0 and row.requests == 1
    # a range counts what was sent; the same dimensions add up in one row
    r = admin.get(f"{API}/tracks/{cloud['tracks']['Alpha']}/stream", headers={"Range": "bytes=0-99"},
                  params={"purpose": "prefetch", "device_id": str(device)})  # fmt: skip
    assert r.status_code == 206
    db.expire_all()
    (row,) = [t for t in _transfers(db) if t.delivery == "proxied"]
    assert row.exact_bytes == len(cloud["body"]) + 100 and row.requests == 2
    assert (
        admin.get(f"{API}/tracks/{cloud['tracks']['Alpha']}/stream", params={"purpose": "bulk"}).status_code
        == 422
    )


def test_direct_links_are_counted_as_estimates(admin: ApiClient, db: Session, cloud: dict[str, Any]) -> None:
    r = admin.patch(f"{API}/storage/locations/{cloud['location_id']}", json={"streaming_mode": "direct"})
    assert r.status_code == 200, r.text
    r = admin.get(f"{API}/tracks/{cloud['tracks']['Alpha']}/stream", headers={"Range": "bytes=100-"},
                  params={"purpose": "offline"}, follow_redirects=False)  # fmt: skip
    assert r.status_code == 307
    (row,) = _transfers(db)
    assert row.delivery == "direct" and row.traffic_class == "offline"
    assert row.estimated_bytes == len(cloud["body"]) - 100 and row.exact_bytes == 0 and row.presigns == 1
    # Sonara's own provider counters never include those bytes
    assert usage.pending(cloud["location_id"]).get("downloaded_bytes", 0) == 0


def test_local_and_cached_deliveries_on_a_hybrid_server(
    admin: ApiClient, db: Session, cloud: dict[str, Any]
) -> None:
    r = admin.get(f"{API}/tracks/{cloud['tracks']['Bravo']}/stream")
    assert r.status_code == 200
    (row,) = _transfers(db)
    bravo = _audio(db, cloud["tracks"]["Bravo"])
    assert (
        row.delivery == "local" and row.exact_bytes == len(r.content) and row.traffic_class == "interactive"
    )
    assert row.location_id == bravo.library_root.storage_location_id
    head = admin.client.head(
        f"{API}/tracks/{cloud['tracks']['Bravo']}/stream"
    )  # HEAD sends no body: not counted
    assert head.status_code == 200
    assert sum(t.requests for t in _transfers(db)) == 1


def test_a_local_only_server_is_metered_unless_that_is_off(
    admin: ApiClient, db: Session, music_dir: Path
) -> None:
    """Phase 43 (II1): servers without cloud storage have traffic to show too."""
    from sonara.core.redis import get_redis

    tracks = _scan_library(admin, music_dir, db)
    media.invalidate_remote_flag()
    settings = admin.get(f"{API}/settings").json()["insights"]
    assert (
        admin.put(f"{API}/settings/insights", json=settings | {"meter_local_streams": False}).status_code
        == 200
    )
    assert admin.get(f"{API}/tracks/{tracks['Alpha']}/stream").status_code == 200
    assert _transfers(db) == []
    assert not get_redis().keys("storage:transfer:*")

    assert admin.put(f"{API}/settings/insights", json=settings).status_code == 200
    r = admin.get(f"{API}/tracks/{tracks['Alpha']}/stream", headers={"Range": "bytes=0-99"})
    assert r.status_code == 206
    (row,) = _transfers(db)
    assert (row.delivery, row.traffic_class, row.media_type) == ("local", "interactive", "audio")
    assert (row.exact_bytes, row.requests, row.estimated_bytes, row.presigns) == (100, 1, 0, 0)
    assert row.user_id == db.scalars(select(User.id)).one()


def test_stream_info_carries_the_purpose(admin: ApiClient, cloud: dict[str, Any]) -> None:
    info = admin.get(
        f"{API}/tracks/{cloud['tracks']['Alpha']}/stream-info", params={"purpose": "offline"}
    ).json()
    assert "purpose=offline" in info["url"]
    plain = admin.get(f"{API}/tracks/{cloud['tracks']['Alpha']}/stream-info").json()
    assert "purpose" not in plain["url"]


def test_record_transfer_and_flush(admin: ApiClient, db: Session, moto_s3: str) -> None:
    made = s3_location(admin, moto_s3)
    location_id = uuid.UUID(made["location"]["id"])
    user = db.scalars(select(User.id)).one()
    for _ in range(2):
        metering.record_transfer(location_id=location_id, user_id=user, media_type="video", traffic_class="sync",
                                 delivery="gateway", exact_bytes=1000, requests=1, network="remote")  # fmt: skip
    metering.record_transfer(
        location_id=location_id, traffic_class="nonsense", delivery="proxied", exact_bytes=5
    )
    metering.record_transfer(
        location_id=None, user_id=uuid.uuid4(), traffic_class="interactive", delivery="local", exact_bytes=7
    )
    today = utcnow().date()
    live = metering.rows(db, today, today)  # before the flush: from Redis
    assert sum(r["exact_bytes"] for r in live) == 2007
    rows = _transfers(db)
    gateway = next(r for r in rows if r.delivery == "gateway")
    assert gateway.exact_bytes == 2000 and gateway.requests == 2 and gateway.network == "remote"
    assert gateway.user_id == user and gateway.media_type == "video" and gateway.traffic_class == "sync"
    local = next(r for r in rows if r.delivery == "local")
    assert local.location_id is None and local.user_id is None  # an account deleted meanwhile isn't kept
    assert not any(r.traffic_class == "nonsense" for r in rows)
    assert (
        sum(r["exact_bytes"] for r in metering.rows(db, today, today)) == 2007
    )  # flushed rows, nothing twice


def test_estimates_never_trip_the_daily_download_limit_unless_asked(
    admin: ApiClient, db: Session, moto_s3: str, emitted: list[tuple[str, dict[str, Any]]]
) -> None:
    made = s3_location(admin, moto_s3, thresholds={"daily_egress_gb_limit": 1, "restrict_background": True})
    location = db.get(StorageLocation, uuid.UUID(made["location"]["id"]))
    assert location is not None
    metering.record_transfer(location_id=location.id, traffic_class="interactive", delivery="direct",
                             estimated_bytes=2 * GB, presigns=1)  # fmt: skip
    result = costs.check_location(db, location)
    assert not result["over_egress"] and not location.background_restricted
    location.thresholds = {"daily_egress_gb_limit": 1, "restrict_background": True, "count_estimated": True}
    result = costs.check_location(db, location)
    db.commit()
    assert result["over_egress"] and location.background_restricted
    (event,) = [p for t, p in emitted if t == "storage.bandwidth_threshold_reached"]
    assert event["scope"] == "location" and event["period"] == "day" and event["used_bytes"] == 2 * GB
    assert costs.background_allowed(db, location) is False


# --- pricing profiles and billing periods -------------------------------------------------------------------------


def test_provider_profile_and_location_override(admin: ApiClient, db: Session, moto_s3: str) -> None:
    provider = create_s3_provider(admin, moto_s3, pricing={**PRICES, "free_egress_gb": 1})
    assert provider["pricing"]["per_gb_egress"] == 0.1 and provider["pricing"]["free_egress_gb"] == 1
    shared = create_s3_location(admin, provider["id"], make_bucket(moto_s3))
    override = create_s3_location(admin, provider["id"], make_bucket(moto_s3), pricing={"per_gb_egress": 0.5})
    assert shared["effective_pricing"]["per_gb_egress"] == 0.1 and shared["pricing"] == {}
    assert override["effective_pricing"]["per_gb_egress"] == 0.5
    today = utcnow().date()
    for loc in (shared, override):
        db.add(StorageUsageRecord(location_id=uuid.UUID(loc["id"]), day=today, downloaded_bytes=3 * GB))
    db.commit()
    report = admin.get(f"{API}/storage/usage", params={"period": "day"}).json()
    items = {i["location"]["id"]: i for i in report["locations"]}
    assert items[shared["id"]]["month_to_date_estimate"] == pytest.approx(0.2)  # 3 GB, 1 free, at 0.1
    assert items[override["id"]]["month_to_date_estimate"] == pytest.approx(1.5)  # its own price, no free GB
    assert (
        items[shared["id"]]["pricing_source"] == "provider"
        and items[override["id"]]["pricing_source"] == "location"
    )
    # the provider's profile can be changed; null clears it
    r = admin.patch(f"{API}/storage/providers/{provider['id']}", json={"pricing": {"currency": "EUR"}})
    assert r.status_code == 200 and r.json()["pricing"] == {"currency": "EUR"}
    r = admin.patch(f"{API}/storage/providers/{provider['id']}",
                    json={"pricing": {"egress_tiers": [{"up_to": None, "price": 1}, {"up_to": 5, "price": 1}]}})  # fmt: skip
    assert r.status_code == 422


def test_existing_location_prices_keep_working(admin: ApiClient, db: Session, moto_s3: str) -> None:
    """Locations priced before profiles existed: the old keys, no provider profile, the same estimate."""
    legacy = {"currency": "EUR", "per_gb_egress": 0.01, "per_1k_class_a": 0.005, "per_1k_class_b": 0.0004}
    made = s3_location(admin, moto_s3, pricing=legacy)
    assert made["provider"]["pricing"] == {} and made["location"]["pricing"] == legacy
    today = utcnow().date()
    db.add(StorageUsageRecord(location_id=uuid.UUID(made["location"]["id"]), day=today, downloaded_bytes=2 * GB,
                              requests_class_a=1000, requests_list=400, requests_class_b=1000))  # fmt: skip
    db.commit()
    location = db.get(StorageLocation, uuid.UUID(made["location"]["id"]))
    assert location is not None
    # list requests are part of class A and keep its price
    assert costs.month_to_date(db, location) == pytest.approx(0.02 + 0.005 + 0.0004, rel=1e-6)


def test_billing_cycle_day(admin: ApiClient, db: Session, moto_s3: str) -> None:
    today = utcnow().date()
    r = admin.put(f"{API}/settings/storage_budget", json={"billing_cycle_day": 31})
    assert r.status_code == 200, r.text
    assert metering.billing_period(db) == metering.period_containing(31, today)
    provider = create_s3_provider(admin, moto_s3, pricing={"billing_cycle_day": 10})
    assert metering.billing_period(db, provider_id=uuid.UUID(provider["id"]), today=date(2027, 3, 9)) == (
        date(2027, 2, 10), date(2027, 3, 10))  # fmt: skip
    periods = admin.get(
        f"{API}/storage/billing-periods", params={"provider_id": provider["id"], "count": 3}
    ).json()
    assert len(periods["items"]) == 3 and all(p["start"].endswith("-10") for p in periods["items"])
    assert admin.put(f"{API}/settings/storage_budget", json={"billing_cycle_day": 0}).status_code == 422


# --- budgets and alerts -------------------------------------------------------------------------------------------


def _priced_location(admin: ApiClient, db: Session, moto_s3: str, *, egress_gb: float) -> dict[str, Any]:
    made = s3_location(admin, moto_s3, provider=create_s3_provider(admin, moto_s3, pricing=PRICES))
    db.add(StorageUsageRecord(location_id=uuid.UUID(made["location"]["id"]), day=utcnow().date(),
                              downloaded_bytes=int(egress_gb * GB)))  # fmt: skip
    db.commit()
    media.invalidate_remote_flag()
    return made


def test_budget_thresholds_notify_once_and_the_emergency_suspension(
    admin: ApiClient, db: Session, moto_s3: str, emitted: list[tuple[str, dict[str, Any]]]
) -> None:
    made = _priced_location(admin, db, moto_s3, egress_gb=10)  # 1.00 USD of egress
    r = admin.put(f"{API}/settings/storage_budget", json={"currency": "usd", "monthly_allowance": 1.0,
                                                          "emergency_suspend_percent": 100})  # fmt: skip
    assert (
        r.status_code == 200
        and r.json()["warning_percents"] == [50, 75, 90, 100]
        and r.json()["currency"] == "USD"
    )
    overview = admin.post(f"{API}/storage/budget/check").json()
    events = [p for t, p in emitted if t == "storage.budget_threshold_reached"]
    assert sorted(e["percent"] for e in events) == [50, 75, 90, 100]
    assert all(e["scope"] == "installation" and e["currency"] == "USD" for e in events)
    assert overview["suspended"] and "not a spending cap" in overview["notice"]
    (state,) = [s for s in overview["states"] if s["scope"] == "installation"]
    assert state["estimated_cost"] == pytest.approx(1.0) and state["measurement"] == "estimated"
    db.expire_all()
    location = db.get(StorageLocation, uuid.UUID(made["location"]["id"]))
    assert location is not None
    assert costs.suspended(db) and costs.suspended(db, provider_id=location.provider_id)
    assert not costs.background_allowed(db, location)
    notes = admin.get(f"{API}/notifications").json()["items"]
    assert any("suspended" in n["title"] for n in notes) and any(
        "estimated allowance" in n["title"] for n in notes
    )
    emitted.clear()
    admin.post(f"{API}/storage/budget/check")
    assert not [t for t, _ in emitted if t == "storage.budget_threshold_reached"]  # once per crossing
    # a higher allowance lifts the suspension
    admin.put(f"{API}/settings/storage_budget", json={"currency": "USD", "monthly_allowance": 10.0,
                                                      "emergency_suspend_percent": 100})  # fmt: skip
    assert not admin.post(f"{API}/storage/budget/check").json()["suspended"]
    db.expire_all()
    assert not costs.suspended(db) and costs.background_allowed(db, location)


def test_provider_allowance_and_billing_period_reset(
    admin: ApiClient, db: Session, moto_s3: str, emitted: list[tuple[str, dict[str, Any]]]
) -> None:
    made = _priced_location(admin, db, moto_s3, egress_gb=5)
    provider_id = made["provider"]["id"]
    admin.put(f"{API}/settings/storage_budget", json={"provider_allowances": {provider_id: 1.0}})
    budgets.evaluate(db)
    db.commit()
    events = [p for t, p in emitted if t == "storage.budget_threshold_reached"]
    assert [e["percent"] for e in events] == [50] and events[0]["scope_id"] == provider_id
    # a period that moved on: the reset event, and flags cleared
    state = db.scalar(
        select(StorageBudgetState).where(StorageBudgetState.provider_id == uuid.UUID(provider_id))
    )
    assert state is not None
    state.period_start, state.suspended = state.period_start - timedelta(days=40), True
    db.commit()
    emitted.clear()
    budgets.evaluate(db)
    db.commit()
    (reset,) = [p for t, p in emitted if t == "storage.billing_period_reset"]
    assert reset["provider_id"] == provider_id and reset["period_start"] == metering.billing_period(
        db, provider_id=uuid.UUID(provider_id))[0].isoformat()  # fmt: skip
    db.expire_all()
    assert not costs.suspended(db, provider_id=uuid.UUID(provider_id))


def test_transfer_request_and_cache_alerts(
    admin: ApiClient, db: Session, moto_s3: str, emitted: list[tuple[str, dict[str, Any]]]
) -> None:
    made = s3_location(admin, moto_s3)
    location_id = uuid.UUID(made["location"]["id"])
    user = uuid.uuid4()
    db.add(StorageUsageRecord(location_id=location_id, day=utcnow().date(), downloaded_bytes=GB,
                              requests_class_a=600, requests_class_b=500, cache_hits=10, cache_misses=190))  # fmt: skip
    db.commit()
    metering.record_transfer(location_id=location_id, user_id=user, traffic_class="interactive", delivery="proxied",
                             exact_bytes=GB)  # fmt: skip
    metering.record_transfer(location_id=location_id, user_id=user, traffic_class="interactive", delivery="direct",
                             estimated_bytes=GB, presigns=1)  # fmt: skip
    r = admin.put(f"{API}/settings/storage_budget", json={
        "transfer_alerts": [{"scope": "location", "scope_id": str(location_id), "period": "day", "limit_gb": 1},
                            {"scope": "user", "period": "month", "limit_gb": 4, "count_estimated": True}],
        "request_alerts": [{"scope": "installation", "period": "billing", "limit": 2000}],
        "cache_hit_rate_floor": 50, "cache_hit_rate_min_lookups": 100})  # fmt: skip
    assert r.status_code == 200, r.text
    budgets.evaluate(db)
    db.commit()
    bandwidth = [p for t, p in emitted if t == "storage.bandwidth_threshold_reached"]
    location_events = sorted(p["percent"] for p in bandwidth if p["scope"] == "location")
    assert location_events == [50, 75, 90, 100]
    user_events = [p for p in bandwidth if p["scope"] == "user"]
    assert [p["percent"] for p in user_events] == [50] and user_events[0]["scope_id"] == str(user)
    assert user_events[0]["used_bytes"] == 2 * GB  # exact + estimated
    requests = [p for t, p in emitted if t == "storage.request_threshold_reached"]
    assert [p["percent"] for p in requests] == [50] and requests[0]["requests"] == 1100
    (cache_event,) = [p for t, p in emitted if t == "storage.cache_hit_rate_low"]
    assert cache_event["rate"] == pytest.approx(5.0) and cache_event["threshold"] == 50
    emitted.clear()
    budgets.evaluate(db)
    assert not emitted  # each crossing once
    bad = admin.put(
        f"{API}/settings/storage_budget", json={"transfer_alerts": [{"scope": "provider", "limit_gb": 1}]}
    )
    assert bad.status_code == 422


def test_background_and_replication_allowances(admin: ApiClient, db: Session, moto_s3: str) -> None:
    made = s3_location(admin, moto_s3)
    location = db.get(StorageLocation, uuid.UUID(made["location"]["id"]))
    assert location is not None
    db.add(StorageUsageRecord(location_id=location.id, day=utcnow().date(), requests_background=50))
    db.add(MediaAssetLocation(asset_type="audio", asset_id=uuid.uuid4(), location_id=location.id, object_key="x",
                              size_bytes=2 * GB, role="replica", state="present"))  # fmt: skip
    db.commit()
    admin.put(f"{API}/settings/storage_budget", json={"max_replication_storage_gb": 1})
    budgets.evaluate(db)
    db.commit()
    assert costs.background_allowed(db, location) and not costs.background_allowed(
        db, location, purpose="replication"
    )
    admin.put(f"{API}/settings/storage_budget", json={"max_background_requests": 50})
    budgets.evaluate(db)
    db.commit()
    reason = costs.background_block_reason(db, location)
    assert reason is not None and "request allowance" in reason and not costs.suspended(db)
    admin.put(f"{API}/settings/storage_budget", json={})  # switched off: every flag is lifted
    budgets.evaluate(db)
    db.commit()
    assert costs.background_allowed(db, location, purpose="replication")


def test_early_deletions_are_counted(admin: ApiClient, db: Session, moto_s3: str) -> None:
    made = s3_location(admin, moto_s3, pricing={"per_gb_month": 1.0, "minimum_storage_days": 30})
    location = db.get(StorageLocation, uuid.UUID(made["location"]["id"]))
    assert location is not None
    s3_client(moto_s3).put_object(Bucket=made["bucket"], Key="copies/a.bin", Body=b"x" * 1000)
    db.add(MediaAssetLocation(asset_type="audio", asset_id=uuid.uuid4(), location_id=location.id,
                              object_key="copies/a.bin", size_bytes=1000, role="replica", state="present"))  # fmt: skip
    db.commit()
    objects.delete(db, location, "copies/a.bin", actor=None, reason="test")
    assert usage.pending(location.id)["early_delete_byte_days"] == 1000 * 30


# --- enforcement capabilities -------------------------------------------------------------------------------------


def test_capability_matrix(admin: ApiClient, db: Session, moto_s3: str) -> None:
    made = s3_location(admin, moto_s3, streaming_mode="direct")
    caps = made["location"]["enforcement"]
    assert caps["direct"]["enforcement"] == "estimated" and caps["direct"]["revocable"] is False
    assert caps["direct"]["available"] and caps["direct"]["active"] and caps["effective"] == "estimated"
    assert "CORS" in caps["direct"]["note"] and "until it expires" in caps["direct"]["note"]
    assert caps["proxied"]["enforcement"] == "strict" and caps["proxied"]["uses_server_bandwidth"]
    assert caps["gateway"] is None
    location = db.get(StorageLocation, uuid.UUID(made["location"]["id"]))
    assert location is not None
    location.options = {
        "gateway": {"url": "https://gw.example", "credential_id": None}
    }  # address, no secret yet
    location.streaming_mode = "gateway"
    assert metering.capabilities(db, location)["gateway"] is None  # not set up: no gateway entry
    location.options = {"gateway": {"url": "https://gw.example", "credential_id": str(uuid.uuid4())}}
    with_gateway = metering.capabilities(db, location)
    assert with_gateway["gateway"]["enforcement"] == "strict" and with_gateway["effective"] == "strict"
    db.rollback()
    matrix = admin.get(f"{API}/storage/enforcement").json()
    entry = next(i for i in matrix["items"] if i["location"]["id"] == made["location"]["id"])
    assert entry["effective"] == "estimated" and matrix["notes"]
    local = next(i for i in matrix["items"] if i["location"]["kind"] == "local") if any(
        i["location"]["kind"] == "local" for i in matrix["items"]) else None  # fmt: skip
    if local is not None:
        assert local["effective"] == "strict" and not local["capabilities"]["direct"]["available"]
    flavors = admin.get(f"{API}/storage/flavors").json()["items"]
    minio = next(f for f in flavors if f["flavor"] == "minio")
    assert minio["enforcement"]["direct"]["enforcement"] == "estimated"
    disk = next(f for f in flavors if f["kind"] == "local")
    assert not disk["enforcement"]["direct"]["available"]


# --- Cloud Usage, billed charges, reports -------------------------------------------------------------------------


def test_cloud_usage_sections_and_billed_charges(admin: ApiClient, db: Session, moto_s3: str) -> None:
    made = _priced_location(admin, db, moto_s3, egress_gb=10)
    location_id = uuid.UUID(made["location"]["id"])
    user_id = _admin_id(admin)
    metering.record_transfer(location_id=location_id, user_id=user_id, traffic_class="interactive",
                             delivery="proxied", exact_bytes=3000, requests=1)  # fmt: skip
    metering.record_transfer(location_id=location_id, user_id=user_id, media_type="video",
                             traffic_class="interactive", delivery="direct", estimated_bytes=5000, presigns=1)  # fmt: skip
    metering.record_transfer(location_id=location_id, traffic_class="interactive", delivery="cached",
                             exact_bytes=700, requests=1)  # fmt: skip
    presets = admin.get(f"{API}/storage/pricing-presets").json()
    assert presets["items"] and "check your provider's current prices" in presets["notice"]
    today = utcnow().date()
    r = admin.post(f"{API}/storage/billed-charges", json={"provider_id": made["provider"]["id"],
                                                          "period_start": today.isoformat(), "amount": "1.25",
                                                          "currency": "usd", "note": "November invoice"})  # fmt: skip
    assert r.status_code == 201, r.text
    charge = r.json()
    assert charge["amount"] == 1.25 and charge["currency"] == "USD" and charge["measurement"] == "billed"
    report = admin.get(f"{API}/storage/usage", params={"period": "week"}).json()
    assert report["period"]["kind"] == "week" and report["days"] == 7
    transfer = report["transfer"]
    assert transfer["totals"]["exact_bytes"] == 3700 and transfer["totals"]["estimated_bytes"] == 5000
    users = {u["keys"]["user"]: u for u in transfer["by_user"]}
    assert users[str(user_id)]["labels"]["user"] and users[str(user_id)]["measurement"] == "mixed"
    media_types = {m["keys"]["media_type"]: m for m in transfer["by_media_type"]}
    assert (
        media_types["video"]["estimated_bytes"] == 5000 and media_types["video"]["measurement"] == "estimated"
    )
    assert {d["keys"]["delivery"] for d in transfer["by_delivery"]} == {"proxied", "direct", "cached"}
    assert report["cache"]["served_bytes"] == 700 and report["operations"]["signed_links"] == 1
    provider = next(p for p in report["providers"] if p["id"] == made["provider"]["id"])
    assert provider["billed_current_period"] == 1.25 and provider["estimated_to_date"] == pytest.approx(
        1.0 + 5000 / GB * 0.1 + 0.0004, rel=1e-3
    )
    assert provider["comparison"][0]["billed"] == 1.25 and provider["comparison"][0]["estimated"] is not None
    assert report["allowances"] == {"available": True, "items": [], "note": report["allowances"]["note"]}
    assert report["active_streams"] == {"available": True, "total": 0, "remote": 0}
    assert report["abnormal"] == {"available": True, "items": []}
    assert any(e["location_id"] == str(location_id) for e in report["enforcement"])
    assert set(report["measurements"]) == {"exact", "estimated", "reported", "billed"}
    custom = admin.get(f"{API}/storage/usage", params={"period": "custom", "start": (today - timedelta(days=2)).isoformat(),
                                                       "end": today.isoformat()}).json()  # fmt: skip
    assert custom["days"] == 3 and len(custom["transfer"]["daily"]) == 3
    assert admin.get(f"{API}/storage/usage", params={"period": "custom"}).status_code == 422
    assert admin.delete(f"{API}/storage/billed-charges/{charge['id']}").status_code == 204
    assert admin.get(f"{API}/storage/billed-charges").json()["items"] == []


def test_report_periods_and_dimensions(admin: ApiClient, db: Session, moto_s3: str) -> None:
    made = s3_location(admin, moto_s3)
    user_id = _admin_id(admin)
    metering.record_transfer(location_id=uuid.UUID(made["location"]["id"]), user_id=user_id,
                             traffic_class="offline", delivery="proxied", exact_bytes=1234, requests=1)  # fmt: skip
    today = utcnow().date()
    r = admin.post(f"{API}/storage/reports", json={"period": "custom", "start": (today - timedelta(days=6)).isoformat(),
                                                   "end": today.isoformat(),
                                                   "dimensions": ["user", "traffic_class"]})  # fmt: skip
    assert r.status_code == 201, r.text
    made_report = r.json()
    assert (
        made_report["dimensions"] == ["user", "traffic_class"] and made_report["period"]["kind"] == "custom"
    )
    data = admin.get(made_report["url"]).json()
    assert data["period"]["start"] == (today - timedelta(days=6)).isoformat() and data["dimensions"]
    assert data["transfers"][0]["keys"] == {"user": str(user_id), "traffic_class": "offline"}
    csv = admin.get(made_report["transfers_csv_url"])
    assert csv.status_code == 200
    lines = csv.text.splitlines()
    assert lines[0].startswith("user,traffic_class,exact_bytes,estimated_bytes") and "1234" in lines[1]
    assert admin.post(f"{API}/storage/reports", json={"dimensions": ["colour"]}).status_code == 422


def test_new_endpoints_need_storage_manage(admin: ApiClient, client: TestClient) -> None:
    user, _ = make_user(admin, client, "listener")
    for path in (
        "/storage/enforcement",
        "/storage/budget",
        "/storage/billed-charges",
        "/storage/pricing-presets",
        "/storage/billing-periods",
        "/settings/storage_budget",
    ):
        assert user.get(f"{API}{path}").status_code == 403, path
    assert user.post(f"{API}/storage/budget/check").status_code == 403


# --- Phase 43: prices with a date, the bill, formulas -------------------------------------------------------------


def test_changing_prices_keeps_past_estimates(admin: ApiClient, db: Session, moto_s3: str) -> None:
    provider = create_s3_provider(admin, moto_s3, pricing={"currency": "USD", "per_gb_egress": 0.1})
    place = create_s3_location(admin, provider["id"], make_bucket(moto_s3))
    today = utcnow().date()
    for n in range(3):
        db.add(StorageUsageRecord(location_id=uuid.UUID(place["id"]), day=today - timedelta(days=n),
                                  downloaded_bytes=GB))  # fmt: skip
    db.commit()

    def daily() -> list[float]:
        report = admin.get(f"{API}/storage/usage", params={"days": 3}).json()
        (item,) = [i for i in report["locations"] if i["location"]["id"] == place["id"]]
        return [d["estimated_cost"] for d in item["days"]]

    def save(**prices: Any) -> dict[str, Any]:
        r = admin.patch(
            f"{API}/storage/providers/{provider['id']}", json={"pricing": {"currency": "USD", **prices}}
        )
        assert r.status_code == 200, r.text
        return dict(r.json()["pricing"])

    assert daily() == pytest.approx([0.1, 0.1, 0.1])
    saved = save(per_gb_egress=0.5)
    assert saved["valid_from"] == today.isoformat() and saved["history"] == [
        {"currency": "USD", "per_gb_egress": 0.1}
    ]
    assert daily() == pytest.approx([0.1, 0.1, 0.5])
    # what the API gave can be sent back unchanged
    assert (
        admin.patch(f"{API}/storage/providers/{provider['id']}", json={"pricing": saved}).json()["pricing"]
        == saved
    )
    save(per_gb_egress=0.5, valid_from=(today - timedelta(days=1)).isoformat())
    assert daily() == pytest.approx([0.1, 0.5, 0.5])
    assert save(per_gb_egress=0.2, valid_from=None) == {"currency": "USD", "per_gb_egress": 0.2}
    assert daily() == pytest.approx([0.2, 0.2, 0.2])


def test_fixed_fee_minimum_unit_and_formula(admin: ApiClient, db: Session, moto_s3: str) -> None:
    provider = create_s3_provider(admin, moto_s3, pricing={
        "currency": "EUR", "unit": "gb", "formula": " 2 * download_gb ", "fixed_monthly": 0.0})  # fmt: skip
    assert provider["pricing"]["formula"] == "2 * download_gb"
    place = create_s3_location(admin, provider["id"], make_bucket(moto_s3))
    assert place["effective_pricing"]["unit"] == "gb"
    db.add(
        StorageUsageRecord(
            location_id=uuid.UUID(place["id"]), day=utcnow().date(), downloaded_bytes=3 * 10**9
        )
    )
    db.commit()
    report = admin.get(f"{API}/storage/usage", params={"period": "day"}).json()
    (item,) = [i for i in report["locations"] if i["location"]["id"] == place["id"]]
    assert item["totals"]["estimated_cost"] == pytest.approx(6.0) and item["breakdown"][
        "formula"
    ] == pytest.approx(6.0)
    (account,) = [p for p in report["providers"] if p["id"] == provider["id"]]
    assert account["estimated_in_range"] == pytest.approx(6.0) and account["breakdown"][
        "formula"
    ] == pytest.approx(6.0)
    help_ = admin.get(f"{API}/storage/pricing-presets").json()["formula"]
    assert "stored_gb" in {v["key"] for v in help_["variables"]} and help_["max_length"] == 500


@pytest.mark.parametrize(
    ("pricing", "field", "message"),
    [
        ({"formula": "2 * downloads"}, "pricing.formula", "Character 5: downloads isn't known."),
        ({"formula": "__import__('os')"}, "pricing.formula", "Character 12: ' can't be used"),
        ({"unit": "tb"}, "pricing.unit", ""),
        ({"minimum_monthly": -1}, "pricing.minimum_monthly", ""),
        ({"per_gb_month": 1, "valid_from": "2099-01-01"}, "pricing.valid_from", "Prices can't begin in the future."),
        ({"per_gb_month": 1, "valid_from": "2026-02-30"}, "pricing.valid_from", "Enter a date like 2026-03-01."),
        ({"per_gb_month": 1, "history": [{"per_gb_month": 2}]}, "pricing.valid_from", "Say since when"),
        ({"per_gb_month": 1, "valid_from": "2026-03-01", "history": [{"per_gb_month": 2, "valid_from": "2026-03-01"}]},
         "pricing.history", "List earlier prices"),
    ],
)  # fmt: skip
def test_what_is_wrong_with_prices_is_said(admin: ApiClient, moto_s3: str, pricing: dict[str, Any], field: str,
                                           message: str) -> None:  # fmt: skip
    provider = create_s3_provider(admin, moto_s3)
    r = admin.patch(f"{API}/storage/providers/{provider['id']}", json={"pricing": pricing})
    assert r.status_code == 422, r.text
    fields = r.json()["error"]["details"]["fields"]
    assert any(message in text for text in fields.get(field, [])), fields


def test_a_location_has_no_bill_of_its_own(admin: ApiClient, moto_s3: str) -> None:
    provider = create_s3_provider(admin, moto_s3)
    place = create_s3_location(admin, provider["id"], make_bucket(moto_s3))
    for key, value in (("unit", "gb"), ("formula", "1"), ("fixed_monthly", 1), ("minimum_monthly", 1)):
        assert (
            admin.patch(f"{API}/storage/locations/{place['id']}", json={"pricing": {key: value}}).status_code
            == 422
        )


def test_transfers_are_added_up_in_the_database(admin: ApiClient, db: Session) -> None:
    today = utcnow().date()
    db.add(TransferUsageRecord(day=today - timedelta(days=5), media_type="audio", traffic_class="interactive",
                               delivery="local", network="local", exact_bytes=100, requests=2))  # fmt: skip
    db.add(TransferUsageRecord(day=today, media_type="audio", traffic_class="interactive", delivery="local",
                               exact_bytes=10, requests=1))  # fmt: skip
    db.commit()
    metering.record_transfer(location_id=None, user_id=None, device_id=None, media_type="audio",
                             traffic_class="interactive", delivery="local", exact_bytes=7, requests=1)  # fmt: skip
    found = metering.grouped(db, today - timedelta(days=6), today, ("delivery", "network"))
    assert sorted((r["network"] or "", r["exact_bytes"], r["requests"]) for r in found) == [
        ("", 17, 2),
        ("local", 100, 2),
    ]
    only = metering.grouped(db, today - timedelta(days=6), today, (), where=TransferUsageRecord.network == "local",
                            keep=lambda r: r["network"] == "local")  # fmt: skip
    assert only == [{"exact_bytes": 100, "estimated_bytes": 0, "requests": 2, "presigns": 0}]
