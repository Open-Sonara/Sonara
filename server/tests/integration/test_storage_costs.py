"""Sonara Storage: usage reports, estimated costs, thresholds with background restrictions, and storage reports."""

from __future__ import annotations

import uuid
from csv import reader as csv_reader
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    LibraryRoot,
    Notification,
    StorageLocation,
    StorageProvider,
    StorageUsageRecord,
)
from sonara.services.settings import StorageBudgetSettings
from sonara.services.storage import budgets, costs, media, usage
from sonara.services.storage.costs import GB
from tests.helpers import complete_setup
from tests.integration.flow_action_helpers import make_user
from tests.module_storage import (
    PASSWORD,
    FakeStorageModule,
    module_location,
)

pytestmark = pytest.mark.integration
API = "/api/v1/storage"
PRICING = {"currency": "EUR", "per_gb_month": 0.006, "per_gb_egress": 0.01, "per_gb_ingress": 0.0,
           "per_1k_class_a": 0.005, "per_1k_class_b": 0.0004, "minimum_storage_days": 90}  # fmt: skip


@pytest.fixture
def admin(client: TestClient) -> Any:
    return complete_setup(client)


# --- the estimate -------------------------------------------------------------------------------------------------


def test_estimate_math() -> None:
    values = {
        "downloaded_bytes": 2 * GB,
        "uploaded_bytes": GB,
        "requests_class_a": 5000,
        "requests_class_b": 20000,
    }
    # 30 GB stored for a day of November (30 days): 30 * 0.006 / 30 = 0.006; egress 0.02; class A 0.025; B 0.008
    assert costs.day_cost(PRICING, date(2026, 11, 15), values, 30 * GB) == pytest.approx(0.059)
    # February 2027 has 28 days
    assert costs.day_cost({"per_gb_month": 2.8}, date(2027, 2, 1), {}, GB) == pytest.approx(0.1)
    assert costs.day_cost({}, date(2026, 11, 15), values, GB) is None
    assert costs.day_cost({"currency": "USD"}, date(2026, 11, 15), values, GB) is None
    assert costs.projected(0.3, date(2026, 11, 10)) == pytest.approx(0.9)
    assert costs.projected(None, date(2026, 11, 10)) is None
    assert costs.hit_ratio(3, 1) == 0.75 and costs.hit_ratio(0, 0) is None


def _local_location(admin: Any, music_dir: Path, **fields: Any) -> dict[str, Any]:
    folder = music_dir.parent / f"loc-{uuid.uuid4().hex[:6]}"
    folder.mkdir()
    provider = next(p["id"] for p in admin.get(f"{API}/providers").json()["items"] if p["builtin"])
    r = admin.post(f"{API}/locations", json={"provider_id": provider, "name": f"Priced {folder.name}",
                                             "base_path": str(folder), **fields})  # fmt: skip
    assert r.status_code == 201, r.text
    return dict(r.json())


def _record(db: Session, location_id: str, day: date, **values: int) -> None:
    db.add(StorageUsageRecord(location_id=uuid.UUID(location_id), day=day, **values))
    db.commit()


def test_usage_report_with_estimates(admin: Any, db: Session, music_dir: Path) -> None:
    location = _local_location(admin, music_dir, pricing=PRICING)
    today = utcnow().date()
    first = today.replace(day=1)
    _record(db, location["id"], first, stored_bytes=10 * GB, downloaded_bytes=GB, requests_class_b=1000,
            cache_hits=3, cache_misses=1)  # fmt: skip
    usage.count(location["id"], requests_a=1000, uploaded=GB, cache_hits=1)  # today's, not flushed yet
    r = admin.get(f"{API}/usage", params={"days": 7, "location_id": location["id"]})
    assert r.status_code == 200, r.text
    report = r.json()
    assert report["estimated"] is True and report["currency"] == "EUR" and "bill" in report["notice"]
    (item,) = report["locations"]
    assert item["location"]["id"] == location["id"] and len(item["days"]) == 7 and item["currency"] == "EUR"
    last = item["days"][-1]
    assert (
        last["day"] == today.isoformat() and last["requests_class_a"] == 1000 and last["uploaded_bytes"] == GB
    )
    days_in_month = (
        first.replace(month=first.month % 12 + 1, year=first.year + first.month // 12) - first
    ).days
    if first >= today - timedelta(days=6):  # the snapshot day is inside the window
        assert item["days"][-1]["stored_bytes"] == 10 * GB  # carried forward
    # month to date: the first day (stored, egress, class B) and every day after it with the carried-forward storage,
    # today with its class A requests; each day's estimate is rounded to a millionth, as the engine does (summing
    # unrounded days drifts past the tolerance late in a 31-day month)
    days = [10 * 0.006 / days_in_month] * today.day
    days[0] += 0.01 + 1000 / 1000 * 0.0004
    days[-1] += 1000 / 1000 * 0.005
    expected = sum(round(day, 6) for day in days)
    assert item["month_to_date_estimate"] == pytest.approx(expected, rel=1e-4)
    assert item["projected_month_estimate"] == pytest.approx(expected / today.day * days_in_month, rel=1e-4)
    assert any("90 days" in note for note in item["notes"])
    assert item["totals"]["estimated_cost"] is not None
    # all locations, with the cache hit ratio across them
    everything = admin.get(f"{API}/usage").json()
    assert len(everything["locations"]) >= 1
    assert admin.get(f"{API}/usage", params={"location_id": str(uuid.uuid4())}).status_code == 404


def test_locations_without_prices_have_no_estimate(admin: Any, music_dir: Path) -> None:
    location = _local_location(admin, music_dir)
    item = admin.get(f"{API}/usage", params={"location_id": location["id"]}).json()["locations"][0]
    assert item["month_to_date_estimate"] is None and item["totals"]["estimated_cost"] is None
    assert all(d["estimated_cost"] is None for d in item["days"])
    assert any("No prices" in note for note in item["notes"])


def _item(
    location: StorageLocation, cost: float | None, projected: float | None, currency: str | None
) -> dict[str, Any]:
    return {"location": {"id": str(location.id)}, "currency": currency, "month_to_date_estimate": cost,
            "projected_month_estimate": projected}  # fmt: skip


def test_outlook_of_a_report_against_the_allowance(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    """What a workflow gets to decide by: one currency, unknown stays unknown, and what isn't in the sum is counted."""
    provider = StorageProvider(name="Cloud", kind="s3", flavor="generic")
    db.add(provider)
    db.flush()
    cloud = [
        StorageLocation(provider_id=provider.id, name=f"Cloud {i}", bucket="b", prefix=f"{i}")
        for i in range(2)
    ]
    disk = StorageLocation(provider_id=db.scalars(select(StorageProvider.id).where(StorageProvider.kind == "local")).first(),
                           name="Disk", base_path="/srv/copies")  # fmt: skip
    db.add_all([*cloud, disk])
    db.flush()
    budget = StorageBudgetSettings(currency="EUR", monthly_allowance=10)
    monkeypatch.setattr(budgets, "settings", lambda _: budget)
    one, two = cloud

    def of(*items: dict[str, Any]) -> dict[str, Any]:
        return budgets.outlook(db, {"locations": list(items)})

    unpriced_disk = _item(disk, None, None, None)
    assert of(_item(one, 4, 8.5, "EUR"), _item(two, 1.25, 4, "EUR"), unpriced_disk) == {
        "currency": "EUR", "cost": 5.25, "projected": 12.5, "budget": 10, "projected_percent": 125.0,
        "over_budget": True, "left_out": 0}  # fmt: skip
    # a remote location without a price, and one priced in another currency, aren't in the numbers
    assert of(_item(one, 4, 8.5, "EUR"), _item(two, None, None, None))["left_out"] == 1
    assert of(_item(one, 4, 8.5, "EUR"), _item(two, 3, 5, "USD")) == {
        "currency": "EUR", "cost": 4, "projected": 8.5, "budget": 10, "projected_percent": 85.0, "over_budget": False,
        "left_out": 1}  # fmt: skip
    # all in a currency the allowance isn't in: the costs are known, how they compare isn't
    assert of(_item(one, 4, 8.5, "USD")) == {
        "currency": "USD", "cost": 4, "projected": 8.5, "budget": None, "projected_percent": None, "over_budget": None,
        "left_out": 0}  # fmt: skip
    # no projection yet, no price at all, no allowance
    early = of(_item(one, 4, None, "EUR"))
    assert (early["cost"], early["projected"], early["over_budget"]) == (4, None, None)
    nothing = of(unpriced_disk)
    assert nothing["cost"] is None and nothing["currency"] is None and nothing["over_budget"] is None
    assert nothing["left_out"] == 0
    budget = StorageBudgetSettings()
    free = of(_item(one, 4, 8.5, "EUR"), _item(two, 3, 5, "USD"))
    assert free["cost"] is None and free["left_out"] == 2, "two currencies and none chosen: no sum"
    assert of(_item(one, 4, 8.5, "EUR"))["budget"] is None


def test_usage_needs_storage_manage(admin: Any, client: TestClient) -> None:
    user, _ = make_user(admin, client, "listener")
    assert user.get(f"{API}/usage").status_code == 403
    assert user.post(f"{API}/reports").status_code == 403


# --- thresholds ---------------------------------------------------------------------------------------------------


def _notes(db: Session, location_id: str, kind: str) -> list[Notification]:
    return [n for n in db.scalars(select(Notification)) if n.data.get("location_id") == location_id
            and n.data.get("kind") == kind]  # fmt: skip


def test_cost_warning_notifies_once_and_restricts_background_work(
    admin: Any, db: Session, music_dir: Path
) -> None:
    location = _local_location(admin, music_dir, pricing=PRICING,
                               thresholds={"monthly_cost_warning": 0.05, "restrict_background": True})  # fmt: skip
    _record(db, location["id"], utcnow().date(), downloaded_bytes=10 * GB)  # 0.10 EUR of egress
    assert costs.check_all()["restricted"] == 1
    db.expire_all()
    loc = db.get(StorageLocation, uuid.UUID(location["id"]))
    assert loc is not None and loc.background_restricted and "0.10 EUR" in (loc.restricted_reason or "")
    assert not costs.background_allowed(db, loc)
    assert len(_notes(db, location["id"], "storage_costs")) >= 1
    sent = len(_notes(db, location["id"], "storage_costs"))
    costs.check_all()  # the same crossing: no second notification
    db.expire_all()
    assert len(_notes(db, location["id"], "storage_costs")) == sent
    shown = admin.get(f"{API}/locations/{location['id']}").json()
    assert shown["background_restricted"] and shown["restricted_reason"].startswith(
        "Background work is paused"
    )
    # raised above the estimate: the restriction is lifted
    r = admin.patch(f"{API}/locations/{location['id']}",
                    json={"thresholds": {"monthly_cost_warning": 100, "restrict_background": True}})  # fmt: skip
    assert r.status_code == 200
    assert costs.check_all()["lifted"] == 1
    db.expire_all()
    loc = db.get(StorageLocation, uuid.UUID(location["id"]))
    assert loc is not None and not loc.background_restricted and loc.restricted_reason is None


def test_daily_egress_limit_without_restriction_only_warns(admin: Any, db: Session, music_dir: Path) -> None:
    location = _local_location(admin, music_dir, thresholds={"daily_egress_gb_limit": 1})
    usage.count(location["id"], downloaded=2 * GB)
    result = costs.check_location(db, db.get(StorageLocation, uuid.UUID(location["id"])))  # type: ignore[arg-type]
    db.commit()
    assert result["over_egress"] and not result["restricted"]
    assert len(_notes(db, location["id"], "storage_egress")) >= 1
    # with restrict_background the same crossing pauses background work, until tomorrow (a new key, no traffic yet)
    loc = db.get(StorageLocation, uuid.UUID(location["id"]))
    assert loc is not None
    loc.thresholds = {"daily_egress_gb_limit": 1, "restrict_background": True}
    assert costs.check_location(db, loc)["changed"] == "restricted"
    assert costs.check_location(db, loc)["changed"] is None


def test_restricted_location_pauses_background_reads_not_playback(admin: Any, db: Session,
                                                                  storage_module: FakeStorageModule) -> None:  # fmt: skip
    made = module_location(admin, prefix="lib")
    loc = db.get(StorageLocation, uuid.UUID(made["location"]["id"]))
    assert loc is not None
    storage_module.put("lib/a.flac", b"remote audio")
    loc.purpose = "library"
    root = LibraryRoot(name="Remote", path=media.remote_root_path(loc.id), storage_location_id=loc.id)
    db.add(root)
    db.commit()
    audio = AudioFile(library_root_id=root.id, relative_path="a.flac", size_bytes=12, mtime=utcnow(), codec="flac",
                      container="flac")  # fmt: skip
    db.add(audio)
    loc.background_restricted, loc.restricted_reason = (
        True,
        "Background work is paused: downloads today reached 9 GB.",
    )
    db.commit()
    with pytest.raises(media.MediaUnavailable) as raised, media.local_file(db, audio, purpose="analysis"):
        pass
    assert raised.value.reason == "budget" and "downloads today" in raised.value.message
    with media.local_file(db, audio, purpose="stream") as path:  # playback is never restricted
        assert path.read_bytes() == b"remote audio"


# --- reports ------------------------------------------------------------------------------------------------------


def test_storage_report_files(
    admin: Any, db: Session, music_dir: Path, storage_module: FakeStorageModule
) -> None:
    module_location(admin, prefix="lib")
    location = _local_location(admin, music_dir, pricing=PRICING)
    _record(db, location["id"], utcnow().date(), stored_bytes=GB, downloaded_bytes=GB)
    r = admin.post(f"{API}/reports")
    assert r.status_code == 201, r.text
    made = r.json()
    assert made["url"] == f"/api/v1/storage/reports/{made['id']}" and made["csv_url"].endswith("?format=csv")
    data = admin.get(made["url"])
    assert data.status_code == 200 and data.headers["content-type"].startswith("application/json")
    assert "attachment" in data.headers["content-disposition"]
    report = data.json()
    assert report["estimated"] is True and report["id"] == made["id"]
    names = {loc["name"] for loc in report["locations"]}
    assert location["name"] in names and "Module location" in names
    assert all("health" in loc for loc in report["locations"]) and "cache" in report and "usage" in report
    assert PASSWORD not in data.text  # never a credential
    csv = admin.get(made["csv_url"])
    assert csv.status_code == 200 and csv.text.splitlines()[0].startswith(
        "location,location_id,day,stored_bytes"
    )
    assert location["name"] in csv.text
    # a name that looks like a formula stays text in a spreadsheet, and numbers stay numbers
    formula = '=HYPERLINK("http://evil.example","x")'
    db.execute(
        update(StorageLocation).where(StorageLocation.id == uuid.UUID(location["id"])).values(name=formula)
    )
    db.commit()
    named = admin.post(f"{API}/reports").json()
    rows = list(csv_reader(admin.get(named["csv_url"]).text.splitlines()))
    priced = [dict(zip(rows[0], r, strict=True)) for r in rows[1:] if r[1] == location["id"]]
    assert {r["location"] for r in priced} == {f"'{formula}"} and str(GB) in {
        r["stored_bytes"] for r in priced
    }
    # the files are where the contract says
    folder = costs.reports_dir()
    assert (folder / f"{made['id']}.json").is_file() and (folder / f"{made['id']}.csv").is_file()
    # ids are random tokens: anything else is not found, never a path
    for bad in ("..%2F..%2Fconfig%2Fsecret", "short", made["id"] + "x" * 60, "a" * 20):
        assert admin.get(f"{API}/reports/{bad}").status_code == 404
    assert admin.get(made["url"], params={"format": "exe"}).status_code == 422
