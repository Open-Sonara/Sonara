"""Sonara Time Machine (Phase 41) foundation routes: preferences, overview, coverage, periods, statistics, timeline,
jobs and rebuilds; the switches (409 ``timemachine_disabled`` for the server or the person, preferences still
answering, the Library destination hidden), privacy (another person's job is 404), API keys (read-only with
``statistics:read``; images and shares refused) and the account hooks (a new time zone rebuilds everything, pausing
history is recorded).
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import AuditLog, TimeMachineJob, TimeMachineState, User
from sonara.services import api_keys
from tests.helpers import ApiClient, complete_setup, login
from tests.timemachine_helpers import (
    PASSWORD,
    WEST,
    Play,
    make_track,
    make_user,
    run_jobs_inline,
    seed_events,
    set_settings,
)

pytestmark = pytest.mark.integration

API = "/api/v1"
TM = f"{API}/timemachine"


def west(y: int, m: int, d: int, h: int = 12) -> datetime:
    return datetime(y, m, d, h, tzinfo=ZoneInfo(WEST))


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def people(client: TestClient, db: Session) -> dict[str, Any]:
    admin = complete_setup(client)
    owner = db.scalar(select(User).where(User.username == "admin"))
    assert owner is not None
    assert admin.put(f"{API}/me/preferences", json={"timezone": WEST}).status_code == 200
    track = make_track(db, "Song A", artist="Alpha", album="First")
    seed_events(
        db, owner, [Play(west(2025, 1, d), track) for d in (3, 4, 5)] + [Play(west(2025, 6, 1), track)]
    )
    make_user(db, "other", tz=WEST)
    other = login(TestClient(client.app, base_url="http://testserver"), "other", PASSWORD)
    return {"admin": admin, "owner": owner, "other": other, "track": track, "client": client}


def test_foundation_routes_read_raw_events_until_the_first_build_ends(
    people: dict[str, Any], db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    admin: ApiClient = people["admin"]
    track = people["track"]
    overview = admin.get(f"{TM}/overview")
    assert overview.status_code == 200, overview.text
    body = overview.json()
    assert body["tz"] == WEST and [b["name"] for b in body["blocks"]] == ["coverage", "periods", "jobs"]
    assert body["pinned"] is False
    assert admin.put(f"{API}/me/library/items", params={"key": "page:time-machine"}).status_code == 204
    assert admin.put(f"{API}/me/library/pins", params={"key": "page:time-machine"}).status_code == 204
    assert admin.get(f"{TM}/overview").json()["pinned"] is True
    # the first use queued the build; meanwhile coverage is pending (nothing counted yet: null, not zero)
    cov = admin.get(f"{TM}/coverage").json()
    assert cov["pending"] and cov["counts"] is None and (cov["first_day"], cov["last_day"]) == ("2025-01-03",
                                                                                                "2025-06-01")  # fmt: skip
    assert admin.get(f"{TM}/periods").json()["pending"] is True
    # bounded reads answer from raw events at once
    resolved = admin.get(f"{TM}/periods/resolve", params={"period": "month:2025-01,year:2025"}).json()[
        "items"
    ]
    assert [p["label"] for p in resolved] == ["January 2025", "2025"]
    stats = admin.get(f"{TM}/periods/statistics", params={"period": "month:2025-01"}).json()
    assert stats["totals"]["plays"] == 3 and stats["top"]["recordings"][0]["track"]["id"] == str(track.id)
    timeline = admin.get(f"{TM}/timeline", params={"zoom": "year", "start": "2025-01-01"}).json()
    assert len(timeline["buckets"]) == 12 and timeline["buckets"][0]["plays"] == 3
    assert admin.get(f"{TM}/periods/statistics", params={"period": "nonsense"}).status_code == 422
    jobs = admin.get(f"{TM}/jobs").json()["items"]
    assert [(j["kind"], j["status"]) for j in jobs] == [("aggregate", "queued")]
    assert run_jobs_inline(dispatched) == ["completed"]
    cov = admin.get(f"{TM}/coverage").json()
    assert not cov["pending"] and cov["counts"]["plays"] == 4 and cov["status"] == "ready"
    assert [s["name"] for s in cov["sources"]] == ["Played in Sonara"]
    assert [g["start"] for g in cov["gaps"]] == ["2025-02"] and cov["gaps"][0]["months"] == 4
    years = admin.get(f"{TM}/periods").json()["years"]
    assert [(y["year"], y["plays"]) for y in years] == [(2025, 4)]
    assert [(m["month"], m["plays"]) for m in years[0]["months"]] == [("2025-01", 3), ("2025-06", 1)]
    again = admin.get(f"{TM}/periods/statistics", params={"period": "month:2025-01"}).json()
    assert again["totals"] == stats["totals"]


def test_switches_answer_409_while_preferences_keep_working(people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]

    def destinations() -> set[str]:
        return {d["id"] for d in admin.get(f"{API}/me/library/destinations").json()["items"]}

    assert "time-machine" in destinations()
    assert admin.put(f"{TM}/preferences", json={"enabled": False}).json()["enabled"] is False
    off = admin.get(f"{TM}/overview")
    assert off.status_code == 409 and off.json()["error"]["code"] == "timemachine_disabled"
    assert off.json()["error"]["details"]["reason"] == "person"
    assert admin.get(f"{TM}/preferences").status_code == 200 and "time-machine" not in destinations()
    assert admin.post(f"{TM}/rebuild").status_code == 409
    assert admin.put(f"{TM}/preferences", json={"enabled": True, "notify_hour": 25}).status_code == 422
    assert admin.put(f"{TM}/preferences", json={"enabled": True}).json()["enabled"] is True
    set_settings(db, enabled=False)
    server_off = admin.get(f"{TM}/coverage")
    assert server_off.status_code == 409 and server_off.json()["error"]["details"]["reason"] == "server"
    assert admin.get(f"{TM}/preferences").status_code == 200 and "time-machine" not in destinations()


def test_jobs_are_private_and_can_be_cancelled(people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    other: ApiClient = people["other"]
    accepted = admin.post(f"{TM}/rebuild")
    assert accepted.status_code == 202, accepted.text
    job_id = accepted.json()["job"]["id"]
    assert admin.post(f"{TM}/rebuild").json()["job"]["id"] == job_id  # one active rebuild
    assert admin.get(f"{TM}/jobs/{job_id}").json()["status"] == "queued"
    assert other.get(f"{TM}/jobs/{job_id}").status_code == 404
    assert other.post(f"{TM}/jobs/{job_id}/cancel").status_code == 404
    assert other.get(f"{TM}/jobs").json()["items"] == []
    cancelled = admin.post(f"{TM}/jobs/{job_id}/cancel").json()
    assert cancelled["status"] == "cancelled"
    assert db.scalar(select(AuditLog.action).where(AuditLog.target_id == job_id)) == "timemachine.job.cancel"
    assert admin.get(f"{TM}/jobs", params={"kind": "nope"}).status_code == 400
    assert admin.get(f"{TM}/jobs", params={"active": True}).json()["items"] == []


def test_api_keys_read_with_statistics_scope_only(people: dict[str, Any]) -> None:
    admin: ApiClient = people["admin"]
    client: TestClient = people["client"]
    stats_key = admin.post(f"{API}/me/api-keys", json={"name": "tm", "scopes": ["statistics:read"]}).json()[
        "token"
    ]
    library_key = admin.post(f"{API}/me/api-keys", json={"name": "lib", "scopes": ["library:read"]}).json()[
        "token"
    ]
    fresh = TestClient(client.app, base_url="http://testserver")
    assert fresh.get(f"{TM}/overview", headers=bearer(stats_key)).status_code == 200
    assert fresh.get(f"{TM}/periods", headers=bearer(stats_key)).status_code == 200
    assert fresh.post(f"{TM}/rebuild", headers=bearer(stats_key)).status_code == 403  # read-only
    assert (
        fresh.put(f"{TM}/preferences", json={"enabled": False}, headers=bearer(stats_key)).status_code == 403
    )
    missing = fresh.get(f"{TM}/overview", headers=bearer(library_key))
    assert (
        missing.status_code == 403
        and missing.json()["error"]["details"]["missing_scope"] == "statistics:read"
    )
    # images and shares are never reached with keys (their routes come with their builders)
    for path in ("images/x", "shares", "shares/x/revoke", "shared-with-me"):
        assert api_keys.needed_scope("GET", f"{TM}/{path}") is None
    assert api_keys.needed_scope("GET", f"{TM}/sharesque") == "statistics:read"
    assert api_keys.needed_scope("POST", f"{TM}/mixes") is None  # writes: no scope reaches them


def test_account_changes_reach_time_machine(people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    owner: User = people["owner"]
    assert admin.get(f"{TM}/overview").status_code == 200  # first use: the state exists from here on
    db.execute(TimeMachineState.__table__.update().where(TimeMachineState.user_id == owner.id)
               .values(complete_through=datetime(2026, 1, 1).date()))  # fmt: skip
    db.commit()
    assert admin.put(f"{API}/me/preferences", json={"timezone": "Pacific/Auckland"}).status_code == 200
    db.expire_all()
    row = db.get(TimeMachineState, owner.id)
    assert row is not None and row.complete_through is None  # every month is rebuilt in the new zone
    assert db.scalar(select(TimeMachineJob.status).where(TimeMachineJob.user_id == owner.id)) == "queued"
    assert admin.patch(f"{API}/me", json={"history_enabled": False}).status_code == 200
    db.expire_all()
    row = db.get(TimeMachineState, owner.id)
    assert row is not None and len(row.pauses) == 1 and row.pauses[0]["to"] is None
    assert datetime.fromisoformat(row.pauses[0]["from"]) <= datetime.now(UTC)
    paused = admin.get(f"{TM}/coverage").json()
    assert paused["pauses"] and paused["pauses_known_from"] == "1.13.0"
