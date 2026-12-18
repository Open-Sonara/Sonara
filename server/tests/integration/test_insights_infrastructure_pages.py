"""Phase 43, Insights' pages about storage, traffic, costs, downloads, automation and the server, through the API. Expected numbers
are worked out by hand. Days are real ones (UTC), because budgets, billing periods and disks are about now."""

from __future__ import annotations

import calendar
import json
import logging
import uuid
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    DownloadJob,
    ImportBatch,
    ImportEntry,
    MediaAssetLocation,
    Permission,
    QualityUpgradeCandidate,
    Role,
    ScheduledTask,
    StorageBilledCharge,
    User,
)
from sonara.services.insights.infrastructure.pages import bandwidth, server, storage
from sonara.services.settings import put_group
from sonara.services.storage import capacity
from tests import insights_helpers as h
from tests.helpers import ApiClient, complete_setup, login
from tests.infrastructure_helpers import (
    MB,
    SECRET,
    location,
    metric,
    provider,
    run_of,
    sent,
    size,
    step,
    usage,
    workflow,
)

pytestmark = pytest.mark.integration

URL = "/api/v1/insights"
# of the server; one's own devices are in test_insights_devices.py
PAGES = ("storage", "bandwidth", "costs", "optimization", "acquisition", "automation", "server")
GB = 10**9
MINE = {
    "storage",
    "storage_days",
    "traffic",
    "costs",
    "acquisition",
    "flow",
    "flow_steps",
    "server",
    "devices",
    "device_traffic",
}


def ago(days: int) -> date:
    return utcnow().date() - timedelta(days=days)


def at(days: int, hour: int = 0) -> datetime:
    return datetime.combine(ago(days), time(hour), UTC)


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture
def someone(app: Any, admin: ApiClient, db: Session) -> Any:
    """``someone("ana", role="user")`` or ``someone("ben", holds=["storage.manage"])``: signed in, with the account."""

    def make(name: str, *, role: str = "user", holds: list[str] | None = None) -> tuple[ApiClient, User]:
        if holds is not None:
            role = f"only-{name}"
            wanted = [db.get(Permission, code) for code in ("library.stream", *holds)]
            db.add(Role(code=role, name=role, permissions=wanted))
            db.commit()
        user = h.make_user(db, name, role=role)
        return login(TestClient(app), name, h.PASSWORD), user

    return make


def get(api: ApiClient, page: str, status: int = 200, **asked: Any) -> dict[str, Any]:
    response = api.get(f"{URL}/{page}", params={k.rstrip("_"): v for k, v in asked.items()})
    assert response.status_code == status, response.text
    body: dict[str, Any] = response.json()
    return body


def data(page: dict[str, Any], section: str) -> Any:
    assert page[section]["status"] == "ok", page[section]
    return page[section]["data"]


def totals(answer: dict[str, Any]) -> dict[str, Any]:
    return {k: v["value"] for k, v in answer["totals"].items()}


def values(answer: dict[str, Any], metric: str) -> dict[str, Any]:
    return {
        " ".join(k["label"] for k in r["keys"].values()): r["values"][metric]["value"] for r in answer["rows"]
    }


# --- storage ----------------------------------------------------------------------------------------------------------


def test_storage_by_kind_or_by_place_and_how_it_grew(admin: ApiClient, db: Session) -> None:
    disk = location(db, provider(db, "This disk", kind="local", flavor="local"), "Music")
    cloud = location(db, provider(db, "Cloud", flavor="r2"), "Copies")
    for days, audio in ((3, 60 * MB), (0, 100 * MB)):
        size(db, ago(days), "audio", audio, at=disk, files=10)
        size(db, ago(days), "replica", 40 * MB, at=cloud, files=4)
    page = get(admin, "storage", period="last_7")
    now = data(page, "now")
    assert now["measured_on"] == ago(0).isoformat()
    # the same 140 MB each time; the library is 100 of them
    for way in ("by_category", "by_backend", "by_provider", "by_location"):
        assert totals(now[way]) == {"bytes": 140 * MB, "library_bytes": 100 * MB, "files": 14}, way
    assert values(now["by_category"], "bytes") == {"Music": 100 * MB, "Other copies": 40 * MB}
    assert values(now["by_location"], "bytes") == {"Music": 100 * MB, "Copies": 40 * MB}
    growth = data(page, "growth")
    assert totals(growth["total"])["growth_bytes"] == 40 * MB
    assert values(growth["by_category"], "growth_bytes") == {"Music": 40 * MB, "Other copies": 0}
    over_time = [r["values"]["bytes"]["value"] for r in growth["over_time"]["rows"]]
    assert over_time == [100 * MB, None, None, 140 * MB]  # nothing is made up between two measured days
    parts = data(page, "database")
    assert parts["bytes"] == sum(p["bytes"] for p in parts["parts"]) > 0
    assert [p["key"] for p in parts["parts"]] == ["lyrics", "history", "metadata", "other"]
    assert SECRET not in json.dumps(page)


def test_copies_made_on_purpose_and_duplicates(admin: ApiClient, db: Session) -> None:
    here, there, vault = (location(db, provider(db, n), n) for n in ("One", "Two", "Three"))
    track = h.song(db, "Alpha", artist="A", file=True)
    file_id = db.scalar(select(AudioFile.id).where(AudioFile.track_id == track.id))
    for place, role, known in (
        (here, "replica", 5 * MB),
        (there, "secondary", None),
        (vault, "backup", 9 * MB),
    ):
        db.add(MediaAssetLocation(asset_type="audio", asset_id=file_id, location_id=place.id,
                                  object_key=f"{SECRET}/{role}", role=role, state="present", size_bytes=known))  # fmt: skip
    db.commit()
    copies = data(get(admin, "storage"), "copies")
    # a backup of something isn't a copy of it; a size nobody said isn't 0
    assert copies["replicated"] == {"files": 1, "copies": 2, "bytes": 5 * MB, "copies_without_size": 1}
    assert copies["duplicates"] == {"groups": 0, "files": 0, "bytes": 0}


def test_before_the_first_measurement(admin: ApiClient) -> None:
    page = get(admin, "storage")
    assert (page["now"]["status"], page["now"]["data"]) == ("empty", None)
    assert page["now"]["message"] == storage.NOT_MEASURED and page["growth"]["status"] == "empty"


def test_when_storage_is_full(admin: ApiClient, db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(capacity, "_disk", lambda _path, _flavor: None)
    at_cloud = provider(db)

    def place(name: str, used: int, sizes: dict[int, int]) -> None:
        found = location(db, at_cloud, name, quota_bytes=1000 * MB, used_bytes=used * MB)
        for days, stored in sizes.items():
            usage(db, ago(days), found, stored_bytes=stored * MB)

    place("Grows", 800, {d: 800 - 10 * d for d in range(14)})  # 10 MB a day, 200 left: 20 days
    place("Shrinks", 500, {d: 500 + d for d in range(14)})
    place("Slow", 1, dict.fromkeys(range(14), 1) | {0: 2})  # decades
    place("New", 100, {d: 100 - d for d in range(13)})  # a day too few
    place("Full", 1000, {})
    rooms = {r["names"][0]: r for r in data(get(admin, "storage"), "capacity")}
    assert list(rooms) == ["Full", "Grows", "Shrinks", "New", "Slow"]  # the fullest first
    grows = rooms["Grows"]
    assert (grows["growth_per_day"], grows["full_on"], grows["note"]) == (
        10 * MB,
        (ago(0) + timedelta(days=20)).isoformat(),
        None,
    )
    assert (grows["free_bytes"], grows["percent"], grows["near"], grows["measured_days"]) == (
        200 * MB,
        80.0,
        True,
        14,
    )
    notes = {
        name: (room["full_on"], room["note"], room["near"]) for name, room in rooms.items() if name != "Grows"
    }
    assert notes == {
        "Full": (None, "full", True), "Shrinks": (None, "not_growing", False), "Slow": (None, "far", False),
        "New": (None, "too_few_days", False),
    }  # fmt: skip
    assert rooms["New"]["growth_per_day"] is None and rooms["Shrinks"]["growth_per_day"] == -1 * MB


def test_folders_on_the_same_disk_fill_up_together(
    admin: ApiClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    own = provider(db, "This disk", kind="local", flavor="local")
    music, videos = location(db, own, "Music"), location(db, own, "Videos")
    nas = location(db, own, "Attic")
    nas.base_path = f"/{SECRET}/attic"
    db.commit()

    def disk(path: str, _flavor: str) -> tuple[int, int, int] | None:
        return (2, 500 * MB, 490 * MB) if path.endswith("attic") else (1, 1000 * MB, 300 * MB)

    monkeypatch.setattr(capacity, "_disk", disk)
    for days in range(20):
        size(db, ago(days), "audio", (100 - 2 * days) * MB, at=music)
        size(db, ago(days), "database", (50 - days) * MB)  # in the server's own folder
        if days < 16:  # joined later: its first size isn't growth
            size(db, ago(days), "video", 400 * MB, at=videos)
    rooms = data(get(admin, "storage"), "capacity")
    assert [r["names"] for r in rooms] == [["Music", "Videos", "This server's own folders"], ["Attic"]]
    shared, attic = rooms
    # 2 + 1 MB a day and 300 MB free, everything on the disk counted as used
    assert (shared["kind"], shared["used_bytes"], shared["growth_per_day"], shared["measured_days"]) == (
        "disk",
        700 * MB,
        3 * MB,
        16,
    )
    assert shared["full_on"] == (ago(0) + timedelta(days=100)).isoformat() and not shared["near"]
    assert (attic["percent"], attic["note"], attic["measured_days"]) == (2.0, "too_few_days", 0)
    assert SECRET not in json.dumps(rooms)


# --- bandwidth --------------------------------------------------------------------------------------------------------


def test_bandwidth_says_what_it_cannot_see(admin: ApiClient, db: Session) -> None:
    cloud, ana = location(db, provider(db)), h.make_user(db, "ana")
    phone = h.make_device(db, ana, f"{SECRET} phone", "mobile")
    sent(db, ago(1), user=ana, device=phone.id, exact=6 * MB, requests=3, network="local", delivery="local")
    sent(db, ago(1), at=cloud, delivery="direct", estimated=2 * MB, links=1)
    sent(db, ago(0), at=cloud, delivery="transcoded", exact=2 * MB, requests=1, network=None)
    metric(db, ago(1), "playback_start", "web", "stream", "local", n=4, ms=2000)
    metric(db, ago(1), "playback_stall", "web", "stream", "local", n=1, ms=900)
    metric(db, ago(1), "transcode", "opus", "made", "cache", n=2, ms=3000)
    metric(db, ago(1), "range_request", "audio", "local", "range", n=9)
    page = get(admin, "bandwidth", period="last_7", compare="previous")
    traffic = data(page, "traffic")
    assert totals(traffic["total"]) == {
        "bytes": 10 * MB,
        "counted_bytes": 8 * MB,
        "estimated_bytes": 2 * MB,
        "requests": 4,
        "links": 1,
    }
    assert totals(traffic["shares"])["converted_share"] == 20.0
    assert page["comparison"]["to"] == ago(7).isoformat()
    by = data(page, "breakdown")
    assert values(by["by_delivery"], "bytes") == {
        "From this server's folders": 6 * MB, "Straight from a provider": 2 * MB, "Converted by this server": 2 * MB,
    }  # fmt: skip
    assert values(data(page, "people")["by_person"], "bytes")["ana"] == 6 * MB
    playback = totals(data(page, "playback")["total"])
    assert (playback["starts"], playback["start_time"], playback["stalls_per_100"], playback["errors"]) == (
        4,
        500,
        25.0,
        0,
    )
    assert totals(data(page, "conversions")["total"])["transcodes"] == 2
    assert totals(data(page, "requests")["total"]) == {"stream_requests": 9, "range_requests": 9}
    assert page["cache"]["status"] == "empty"
    limits = {limit["code"]: limit["percent"] for limit in data(page, "limits")}
    assert limits["direct_links"] == 20.0 and limits["network_unknown"] == 20.0 and limits["cdn"] is None
    assert "not_counted" not in limits and "diagnostics_off" not in limits
    assert SECRET not in json.dumps(page)


def test_what_is_turned_off_is_said(admin: ApiClient, db: Session) -> None:
    put_group(db, "insights", {"meter_local_streams": False, "diagnostics": False})
    db.commit()
    page = get(admin, "bandwidth")
    assert page["traffic"] == {
        "status": "empty",
        "message": "Nothing was recorded in this period.",
        "as_of": None,
        "data": None,
    }
    codes = [limit["code"] for limit in data(page, "limits")]
    assert [c for c in codes if c != "cdn"] == ["not_counted", "diagnostics_off", "external_apps"]


# --- costs ------------------------------------------------------------------------------------------------------------


def _month() -> tuple[date, int]:
    today = ago(0)
    return today.replace(day=1), calendar.monthrange(today.year, today.month)[1]


def test_estimated_projected_and_billed_are_kept_apart(admin: ApiClient, db: Session) -> None:
    first, days_in_month = _month()
    euro = provider(db, "Euro cloud", pricing={"currency": "EUR", "per_1k_class_a": 10})
    dollar = provider(db, "Dollar cloud", pricing={"currency": "USD", "per_1k_class_a": 20})
    a, b = location(db, euro, "A"), location(db, dollar, "B")
    usage(db, ago(0), a, requests_class_a=100)  # 100 / 1,000 * 10 = 1.00 EUR
    usage(db, ago(0), b, requests_class_a=300)  # 6.00 USD
    db.add(StorageBilledCharge(provider_id=euro.id, period_start=first, period_end=first + timedelta(days=days_in_month),
                               amount=Decimal("3.50"), currency="EUR", note=f"{SECRET} invoice"))  # fmt: skip
    db.commit()
    page = get(admin, "costs", period="last_7")
    blocks = data(page, "estimates")["currencies"]
    assert [(b["currency"], totals(b["total"])["cost"], b["total"]["currency"]) for b in blocks] == [
        ("EUR", 1.0, "EUR"),
        ("USD", 6.0, "USD"),
    ]
    # an estimate, and one for a single day of the seven: the others were never counted
    assert all(b["total"]["columns"][0]["basis"] == "estimated" for b in blocks)
    assert (blocks[0]["total"]["basis"], blocks[0]["total"]["coverage"][0]["known"]) == ("incomplete", 1)
    assert values(blocks[0]["by_category"], "cost") == {"Write requests": 1.0}
    accounts = {a["name"]: a for a in data(page, "accounts")}
    found = accounts["Euro cloud"]
    assert (found["currency"], found["estimated"], found["billed"], found["prices"]) == (
        "EUR",
        1.0,
        3.5,
        "manual",
    )
    assert found["projected"] == pytest.approx(1.0 / ago(0).day * days_in_month, abs=1e-4)
    assert found["billing_period"] == {
        "start": first.isoformat(),
        "end": (first + timedelta(days=days_in_month - 1)).isoformat(),
    }
    assert found["earlier"][0]["billed"] == 3.5 and found["earlier"][0]["estimated"] == 1.0
    assert accounts["Dollar cloud"]["billed"] is None
    assert totals(data(page, "usage")["total"])["write_requests"] == 400
    assert page["limits"]["status"] == "empty" and SECRET not in json.dumps(page)


def test_without_prices_there_is_no_cost(admin: ApiClient, db: Session) -> None:
    usage(db, ago(0), location(db, provider(db)), requests_class_a=100)
    page = get(admin, "costs")
    assert page["estimates"]["status"] == "empty" and "No prices are set" in page["estimates"]["message"]
    assert data(page, "accounts")[0]["estimated"] is None
    assert totals(data(page, "usage")["total"])["write_requests"] == 100


def test_limits_are_the_ones_of_storage(admin: ApiClient, db: Session) -> None:
    from sonara.services.storage import budgets

    cloud = provider(db, "Cloud", pricing={"currency": "EUR", "per_1k_class_a": 10})
    place = location(db, cloud, "Bucket", thresholds={"monthly_cost_warning": 2, "daily_egress_gb_limit": 1})
    usage(db, ago(0), place, requests_class_a=100, requests_class_b=50, downloaded_bytes=512 * 1024**2, requests_background=40,
          cache_hits=90, cache_misses=30)  # fmt: skip
    put_group(db, "storage_budget", {
        "monthly_allowance": 4, "currency": "EUR", "max_background_requests": 100, "cache_hit_rate_floor": 50,
        "transfer_alerts": [{"scope": "installation", "period": "day", "limit_gb": 2}, {"scope": "user", "period": "month", "limit_gb": 5}],
        "request_alerts": [{"scope": "provider", "scope_id": str(cloud.id), "period": "day", "limit": 1000}],
    })  # fmt: skip
    db.commit()
    budgets.evaluate(db)
    db.commit()
    found = data(get(admin, "costs"), "limits")
    shown = {
        (i["kind"], i["scope"]): (i["name"], i["limit"], i["used"], i["percent"], i["basis"])
        for i in found["items"]
    }
    gib = 1024**3
    assert shown == {
        ("budget", "installation"): (None, 4, 1.0, 25.0, "estimated"),
        ("background_requests", "installation"): (None, 100, 40, 40.0, "measured"),
        ("monthly_cost", "location"): ("Bucket", 2, 1.0, 50.0, "estimated"),
        ("daily_downloads", "location"): ("Bucket", gib, gib / 2, 50.0, "measured"),
        ("transfer", "installation"): (None, 2 * gib, gib / 2, 25.0, "measured"),
        ("transfer", "person"): (None, 5 * gib, None, None, "measured"),  # nobody's own number
        ("requests", "provider"): ("Cloud", 1000, 150, 15.0, "measured"),
        ("cache_hit_rate", "installation"): (None, 50, 75.0, 150.0, "measured"),
    }
    assert found["warns_at"] == [50, 75, 90, 100] and found["suspends_at"] is None


def test_a_new_budget_is_shown_before_storage_checked_it(admin: ApiClient, db: Session) -> None:
    from sonara.services.storage import budgets

    cloud = provider(db, "Cloud", pricing={"currency": "EUR", "per_1k_class_a": 10})
    usage(db, ago(0), location(db, cloud, "Bucket"), requests_class_a=100)
    put_group(db, "storage_budget", {"monthly_allowance": 4, "currency": "EUR",
                                     "provider_allowances": {str(cloud.id): 2, str(uuid.uuid4()): 9}})  # fmt: skip
    db.commit()

    def shown() -> list[tuple[Any, ...]]:
        items = data(get(admin, "costs"), "limits")["items"]
        return [(i["scope"], i["name"], i["limit"], i["used"], i["percent"], i["currency"]) for i in items]

    # the other provider is gone; what is used isn't known yet, which isn't 0
    assert shown() == [
        ("installation", None, 4, None, None, "EUR"),
        ("provider", "Cloud", 2, None, None, "EUR"),
    ]
    budgets.evaluate(db)
    db.commit()
    assert shown() == [
        ("installation", None, 4, 1.0, 25.0, "EUR"),
        ("provider", "Cloud", 2, 1.0, 50.0, "EUR"),
    ]


def test_the_costs_page_and_storages_usage_page_agree(admin: ApiClient, db: Session) -> None:
    cloud = provider(db, "Cloud", pricing={"currency": "EUR", "per_gb_month": 0.02, "per_gb_egress": 0.09, "per_1k_class_a": 5,
                                           "fixed_monthly": 3})  # fmt: skip
    for name, stored in (("One", 50), ("Two", 7)):
        place = location(db, cloud, name)
        usage(db, ago(3), place, stored_bytes=stored * GB, downloaded_bytes=4 * GB, requests_class_a=700)
        usage(db, ago(1), place, downloaded_bytes=3 * GB)
        sent(db, ago(2), at=place, delivery="gateway", exact=GB, requests=9)
        sent(db, ago(2), at=place, delivery="direct", estimated=2 * GB, links=4)
    days = {"start": ago(3).isoformat(), "end": ago(0).isoformat()}
    response = admin.get("/api/v1/storage/usage", params={"period": "custom", **days})
    assert response.status_code == 200, response.text
    usage_page = response.json()
    asked = {"from_": days["start"], "to": days["end"]}
    costs_page, bandwidth_page = get(admin, "costs", **asked), get(admin, "bandwidth", **asked)
    [block] = data(costs_page, "estimates")["currencies"]
    theirs = {i["location"]["name"]: i["totals"] for i in usage_page["locations"]}
    assert values(block["by_location"], "cost") == {
        name: pytest.approx(theirs[name]["estimated_cost"], abs=1e-4) for name in ("One", "Two")
    }
    assert totals(data(costs_page, "usage")["total"])["downloaded_bytes"] == 14 * GB
    [account] = [a for a in data(costs_page, "accounts") if a["name"] == "Cloud"]
    [shown] = [p for p in usage_page["providers"] if p["name"] == "Cloud"]
    assert (account["estimated"], account["projected"]) == (shown["estimated_to_date"], shown["projected"])
    sent_there, total = usage_page["transfer"]["totals"], totals(data(bandwidth_page, "traffic")["total"])
    assert (total["counted_bytes"], total["estimated_bytes"], total["links"]) == (2 * GB, 4 * GB, 8)
    assert (sent_there["exact_bytes"], sent_there["estimated_bytes"], sent_there["presigns"]) == (2 * GB, 4 * GB, 8)  # fmt: skip


def test_a_limit_that_is_reached_is_told_to_open_pages(
    admin: ApiClient, someone: Any, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    """From the count to the event: Storage notices, Insights tells whoever may see its numbers, and nobody else."""
    from sonara.services.storage import budgets

    _keeper, keeper = someone("ben", holds=["storage.manage"])
    _listener, listener = someone("ana")
    boss = db.scalar(select(User.id).where(User.username == "admin"))
    cloud = provider(db, f"{SECRET} cloud", pricing={"currency": "EUR", "per_1k_class_a": 10})
    usage(db, ago(0), location(db, cloud), requests_class_a=100)  # 1.00 of 1.00 EUR
    put_group(db, "storage_budget", {"monthly_allowance": 1, "currency": "EUR"})
    db.commit()
    with h.recorded_events(monkeypatch) as seen:
        budgets.evaluate(db)
        db.commit()
    told = [(set(ids), p) for ids, name, p in seen.realtime if name == "insights.threshold_reached"]
    assert told and all(ids == {keeper.id, boss} and listener.id not in ids for ids, _payload in told)
    assert {p["source"] for _ids, p in told} == {"budget"} and max(p["percent"] for _ids, p in told) == 100
    assert SECRET not in json.dumps([p for _ids, p in told], default=str)
    with h.recorded_events(monkeypatch) as again:
        budgets.evaluate(db)
        db.commit()
    assert [n for _ids, n, _p in again.realtime if n == "insights.threshold_reached"] == []


# --- acquisition ------------------------------------------------------------------------------------------------------


def test_downloads_of_everybody_and_ones_own(admin: ApiClient, someone: Any, db: Session) -> None:
    ana_api, ana = someone("ana", role="library_manager")
    _ben_api, ben = someone("ben")
    heard, unheard = h.song(db, "Heard", artist="A"), h.song(db, "Unheard", artist="B")
    h.listen(db, ben, h.Listen(heard, at(1, 12)))
    db.execute(text("INSERT INTO user_track_statistics (user_id, track_id, play_count) VALUES (:u, :t, 1) ON CONFLICT DO NOTHING"),
               {"u": ben.id, "t": heard.id})  # fmt: skip
    db.commit()
    step(db, ago(2), "requested", user=ana)
    step(db, ago(2), "completed", user=ana, track_id=heard.id, seconds=30, bytes=4 * MB)
    step(db, ago(1), "completed", user=ben, track_id=unheard.id, seconds=10, bytes=2 * MB)
    step(db, ago(1), "failed", user=ben, failure_kind="unavailable")
    step(db, ago(1), "skipped", user=ben)
    step(db, ago(40), "completed", user=ben, basis="backfilled", bytes=7 * MB)
    db.add_all([
        DownloadJob(job_key=f"k{n}", state=state, provider="youtube", source_kind="video", source_id=SECRET, source_url=f"https://{SECRET}",
                    title=SECRET, requested_by_id=who.id)
        for n, (state, who) in enumerate((("queued", ana), ("downloading", ben), ("awaiting_approval", ben), ("completed", ben)))
    ])  # fmt: skip
    db.commit()

    page = get(admin, "acquisition", period="last_7")
    assert page["scope"] == "everyone"
    downloads = data(page, "downloads")
    # 2 arrived, 1 failed: 66.7 %. What came in before recording isn't in the rate.
    assert totals(downloads["total"]) == {
        "requested": 1,
        "completed": 2,
        "failed": 1,
        "skipped": 1,
        "cancelled": 0,
        "success_rate": 66.7,
    }
    assert totals(downloads["details"]) == {"average_time": 20_000, "received_bytes": 6 * MB, "retries": 0}
    assert data(page, "pending") == {
        "queued": 1,
        "running": 1,
        "awaiting_approval": 1,
        "paused": 0,
        "waiting_to_retry": 0,
    }
    assert data(page, "unplayed") == {"tracks": 2, "never_played": 1, "percent": 50.0}
    assert data(page, "earlier")["files"] == 1 and data(page, "earlier")["bytes"] == 7 * MB
    assert data(page, "failures")["by_reason"]["rows"][0]["values"]["failed"]["value"] == 1

    mine = get(ana_api, "acquisition", period="last_7")
    assert mine["scope"] == "own"
    assert totals(data(mine, "downloads")["total"])["completed"] == 1
    assert data(mine, "pending")["queued"] == 1 and data(mine, "pending")["running"] == 0
    # somebody else's play isn't hers to know
    assert data(mine, "unplayed") == {"tracks": 1, "never_played": 1, "percent": 100.0}
    assert mine["earlier"]["status"] == mine["failures"]["status"] == mine["upgrades"]["status"] == "empty"
    assert str(ben.id) not in json.dumps(mine) and SECRET not in json.dumps([page, mine])


def test_matching_is_judged_by_people_only(admin: ApiClient, someone: Any, db: Session) -> None:
    ana_api, ana = someone("ana", role="library_manager")
    _ben_api, ben = someone("ben")
    right, other = h.song(db, "Right", artist="A"), h.song(db, "Other", artist="B")
    batch = ImportBatch(owner_id=ana.id, source_type="csv", name=SECRET, state="ready")
    theirs = ImportBatch(owner_id=ben.id, source_type="csv", name=SECRET, state="ready")
    db.add_all([batch, theirs])
    db.flush()
    suggestion = [{"track_id": str(right.id), "score": 80, "factors": {}}]

    def entry(
        of: ImportBatch, n: int, status: str, chosen: Any, *, by: User | None = ana, found: Any = suggestion
    ) -> ImportEntry:
        return ImportEntry(batch_id=of.id, position=n, title=SECRET, status=status, track_id=chosen, candidates=found,
                           decision="user" if by else "auto", reviewed_by_id=by.id if by else None)  # fmt: skip

    rows = [entry(batch, n, "matched", right.id) for n in range(15)]
    rows += [entry(batch, 15 + n, "matched", other.id) for n in range(2)]
    rows += [entry(batch, 17 + n, "rejected", None) for n in range(2)]
    rows += [entry(batch, 50, "matched", right.id, by=None)]  # nobody looked at it
    rows += [
        entry(batch, 51, "skipped", None),
        entry(batch, 52, "matched", other.id, found=[]),
    ]  # nothing was suggested
    db.add_all(rows)
    db.commit()
    few = data(get(ana_api, "acquisition"), "matching")
    assert few == {
        "reviewed": 19,
        "suggestion_taken": 15,
        "other_track_chosen": 2,
        "refused": 2,
        "accuracy": None,
        "needed": 20,
    }
    db.add(entry(theirs, 0, "matched", right.id, by=ben))
    db.commit()
    assert data(get(ana_api, "acquisition"), "matching")["reviewed"] == 19
    everybody = data(get(admin, "acquisition"), "matching")
    assert (everybody["reviewed"], everybody["accuracy"]) == (20, 80.0)  # 16 of 20


def test_quality_upgrades(admin: ApiClient, db: Session) -> None:
    track = h.song(db, "Alpha", artist="A")
    for n, state in enumerate(("promoted", "promoted", "promoted", "rejected", "review", "expired")):
        db.add(
            QualityUpgradeCandidate(
                track_id=track.id, source="provider", source_key=f"k{n}", state=state, title=SECRET
            )
        )
    db.commit()
    step(db, ago(1), "completed", origin_kind="quality_upgrade")
    step(db, ago(1), "completed")
    found = data(get(admin, "acquisition"), "upgrades")
    assert totals(found["downloads"])["completed"] == 1
    assert {k: found[k] for k in ("taken", "refused", "failed", "open", "decided", "success_rate")} == {
        "taken": 3, "refused": 1, "failed": 0, "open": 1, "decided": 4, "success_rate": 75.0,
    }  # fmt: skip


# --- automation -------------------------------------------------------------------------------------------------------


def test_automation_of_everybody_and_ones_own(admin: ApiClient, someone: Any, db: Session) -> None:
    ana_api, ana = someone("ana")
    _ben_api, ben = someone("ben")
    mine, theirs = workflow(db, ana, "Weekly mix"), workflow(db, ben, "Their plan")
    run_of(
        db,
        mine,
        at(1, 9),
        steps=(("action.notify", "completed", None), ("action.download", "failed", "not_found")),
        state="failed",
    )
    run_of(db, mine, at(1, 10), steps=(("action.notify", "completed", None),))
    run_of(db, theirs, at(1, 11), steps=(("action.notify", "completed", None),))
    db.add_all([
        DownloadJob(job_key=f"k{n}", state=state, provider="youtube", source_kind="video", source_id=SECRET, source_url=f"https://{SECRET}",
                    bytes_done=size, origin={"kind": "flow", "workflow_id": str(of.id)} if of else None)
        for n, (state, size, of) in enumerate((("completed", 5 * MB, mine), ("failed", MB, mine), ("completed", 9 * MB, theirs), ("completed", MB, None)))
    ])  # fmt: skip
    db.commit()

    page = get(ana_api, "automation", period="last_7")
    assert page["scope"] == "own"
    runs = totals(data(page, "runs")["total"])
    assert (runs["runs"], runs["completed"], runs["failures"], runs["success_rate"]) == (2, 1, 1, 50.0)
    assert values(data(page, "workflows")["most_runs"], "runs") == {"Weekly mix": 2}
    assert values(data(page, "workflows")["most_failures"], "failures") == {"Weekly mix": 1}
    steps = data(page, "steps")
    assert steps["by_step"] is None
    assert [(s["node"], s["steps"], s["failed"], s["failure_rate"]) for s in steps["failing"]] == [
        ("action.download", 1, 1, 100.0), ("action.notify", 2, 0, 0.0),
    ]  # fmt: skip
    recent = data(page, "recent")
    assert [(r["workflow"], r["state"], r["started_by"]) for r in recent] == [
        ("Weekly mix", "completed", "schedule"), ("Weekly mix", "failed", "schedule"),
    ]  # fmt: skip
    effects = data(page, "effects")
    assert (effects["downloads"], effects["downloads_completed"], effects["downloaded_bytes"]) == (
        2,
        1,
        6 * MB,
    )

    everybody = get(admin, "automation", period="last_7")
    assert everybody["scope"] == "everyone" and totals(data(everybody, "runs")["total"])["runs"] == 3
    assert data(everybody, "effects")["downloads"] == 3 and data(everybody, "steps")["failing"] is None
    assert totals(data(everybody, "steps")["by_step"])["failed_steps"] == 1
    # what started a run can be a song, what an error says can hold a path: neither is shown
    assert SECRET not in json.dumps([page, everybody])
    assert "Their plan" not in json.dumps(page) and str(theirs.id) not in json.dumps(page)


# --- the server -------------------------------------------------------------------------------------------------------


def test_the_server(admin: ApiClient, db: Session) -> None:
    metric(db, ago(1), "streams", "all", n=10, ms=15, top=4)
    metric(db, ago(1), "task", "storage.usage_flush", "succeeded", n=3, ms=600)
    metric(db, ago(1), "task", "storage.usage_flush", "failed")
    metric(db, ago(1), "queue_depth", "default", n=10, ms=40, top=12)
    db.add(ScheduledTask(task_name="library.scan", interval_seconds=60, next_run_at=at(0), last_status="failed",
                         last_error=f"/{SECRET}/music is gone", last_run_at=at(1, 5)))  # fmt: skip
    db.commit()
    page = get(admin, "server", period="last_7")
    assert [(p["key"], p["status"]) for p in data(page, "health")][:2] == [
        ("database", "ok"),
        ("redis", "ok"),
    ]
    streams = data(page, "streams")
    assert totals(streams["total"]) == {"streams_average": 1.5, "streams_peak": 4} and streams["now"] == {
        "streams": 0,
        "remote": 0,
    }
    tasks = data(page, "tasks")
    assert totals(tasks["total"])["task_success_rate"] == 75.0
    assert values(tasks["by_task"], "task_failures") == {"Storage · usage flush": 1}
    assert [t["label"] for t in tasks["failing_now"]] == ["Library · scan"]
    queues = data(page, "queues")
    assert values(queues["by_queue"], "queue_peak") == {"Default": 12} and queues["now"][0] == {
        "queue": "interactive", "label": "Interactive", "waiting": 0,
    }  # fmt: skip
    assert [c["key"] for c in data(page, "caches")] == ["conversions", "remote"]
    assert page["conversions"]["status"] == "empty" and SECRET not in json.dumps(page)


# --- what every page has ----------------------------------------------------------------------------------------------


def test_a_section_that_fails_takes_nothing_with_it(
    admin: ApiClient,
    someone: Any,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    other, _user = someone("cleo", role="admin")
    metric(db, ago(1), "streams", "all", n=2, ms=2, top=1)

    def broken(_ctx: Any) -> Any:
        db.execute(text("SELECT 1 FROM hush_table"))
        raise AssertionError

    real = server._health
    monkeypatch.setattr(server, "_health", lambda ctx: ctx.db.execute(text("SELECT 1 FROM hush_table")))
    with caplog.at_level(logging.WARNING, logger="sonara.insights.infrastructure"):
        page = get(admin, "server")
    assert page["health"] == {
        "status": "unavailable", "message": "This couldn't be read just now. Try again in a few minutes.", "as_of": None, "data": None,
    }  # fmt: skip
    assert totals(data(page, "streams")["total"])["streams_peak"] == 1  # counted after the one that failed
    record = next(r for r in caplog.records if r.name == "sonara.insights.infrastructure")
    assert record.section == "health" and record.error == "ProgrammingError" and SECRET not in caplog.text  # type: ignore[attr-defined]

    monkeypatch.setattr(server, "_health", real)
    before = get(admin, "server")["health"]
    monkeypatch.setattr(server, "_health", broken)
    again = get(admin, "server")["health"]
    assert (
        again["status"] == "stale" and again["data"] == before["data"] and again["as_of"] == before["as_of"]
    )
    assert "last time it worked" in again["message"]
    # kept for who saw it and what they asked, not for anybody else
    assert get(admin, "server", period="last_7")["health"]["status"] == "unavailable"
    assert get(other, "server")["health"]["status"] == "unavailable"


def test_a_section_that_takes_too_long_says_so(
    admin: ApiClient, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    put_group(db, "insights", {"query_timeout_s": 1})
    db.commit()
    monkeypatch.setattr(
        bandwidth, "_requests", lambda page: page.ctx.db.execute(text("SELECT pg_sleep(3)")).all()
    )
    page = get(admin, "bandwidth")
    assert page["requests"]["status"] == "unavailable" and "shorter period" in page["requests"]["message"]
    assert page["limits"]["status"] == "ok"


def test_a_part_that_needs_another_permission(someone: Any, db: Session) -> None:
    api, _user = someone("ben", holds=["storage.manage"])
    sent(db, ago(1), exact=MB)
    metric(db, ago(1), "playback_start", "web", "stream", "local")
    page = get(api, "bandwidth")
    assert totals(data(page, "traffic")["total"])["bytes"] == MB
    for section in ("playback", "conversions", "requests"):
        assert page[section]["status"] == "not_allowed" and page[section]["data"] is None


def test_who_may_open_them(admin: ApiClient, someone: Any) -> None:
    ana, _user = someone("ana")  # a listener may use Flow, nothing else here
    assert {p for p in PAGES if ana.get(f"{URL}/{p}").status_code == 200} == {"automation"}
    manager, _user = someone("mia", role="library_manager")
    allowed = {p for p in PAGES if manager.get(f"{URL}/{p}").status_code == 200}
    assert {"acquisition", "automation", "server"} <= allowed and not allowed & {
        "storage",
        "bandwidth",
        "costs",
    }
    token = admin.post("/api/v1/me/api-keys", json={"name": "k", "scopes": ["statistics:read"]}).json()[
        "token"
    ]
    for page in PAGES:
        response = admin.client.get(f"{URL}/{page}", headers={"Authorization": f"Bearer {token}"}, cookies={})
        assert response.status_code == 403, page


def test_periods_like_in_the_address(admin: ApiClient) -> None:
    page = get(admin, "server", period="last_90")
    assert (page["period"]["days"], page["comparison"]) == (90, None)
    page = get(admin, "server", period="month:2026-03", compare="previous")
    assert (page["period"]["from"], page["comparison"]["from"]) == ("2026-03-01", "2026-02-01")
    page = get(admin, "server", from_="2026-03-01", to="2026-03-10")
    assert page["period"]["days"] == 10
    for wrong in ({"period": "nonsense"}, {"from_": "2026-03-01"}, {"from_": "2026-03-10", "to": "2026-03-01"},
                  {"period": "last_7", "from_": "2026-03-01", "to": "2026-03-02"}, {"period": "lifetime", "compare": "previous"}):  # fmt: skip
        error = get(admin, "server", 422, **wrong)["error"]
        assert error["code"] == "validation_error", wrong


def test_a_page_is_one_question(admin: ApiClient, db: Session) -> None:
    put_group(db, "insights", {"query_rate_per_minute": 10})
    db.commit()
    for days in range(10):
        get(admin, "server", from_=ago(days + 1).isoformat(), to=ago(0).isoformat())
    assert admin.get(f"{URL}/server").status_code == 429


def test_nothing_anywhere_is_an_answer_too(admin: ApiClient) -> None:
    """A new server: every page answers, and nothing is claimed to be 0 that isn't known."""
    for page in PAGES:
        body = get(admin, page)
        sections = {k: v for k, v in body.items() if isinstance(v, dict) and "status" in v}
        assert sections and {s["status"] for s in sections.values()} <= {"ok", "empty"}, page
        assert all(s["message"] for s in sections.values() if s["status"] == "empty")


def test_every_ready_made_widget_can_be_answered(admin: ApiClient, someone: Any, db: Session) -> None:
    """Those of these areas, on a new server: each is an answer, and a listener gets the ones about themselves."""
    from sonara.services.insights import widgets
    from sonara.services.insights.query.context import Context

    ours = [p for p in widgets.all_presets() if p.query["dataset"] in MINE]
    assert {p.query["dataset"] for p in ours} == MINE
    for item in ours:
        response = admin.post(f"{URL}/query", json={**item.query, "period": {"preset": "last_30"}})
        assert response.status_code == 200, (item.key, response.text)
    _api, ana = someone("ana")
    offered = {p.query["dataset"] for p in widgets.available(Context(db, ana))} & MINE
    assert offered == {"devices", "device_traffic", "flow"}
