"""Sonara Flow acquisition actions: workflows never skip the authorized sources (even an administrator's), the daily
acquisition limit, dry runs, permissions, scopes, the queue controls and requests by search or wishlist."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

import sonara.services.flow.nodes.actions_acquisition  # noqa: F401  (registers the nodes)
from sonara.models import DownloadJob
from sonara.services import acquisition
from sonara.services.acquisition import admin_any_source as real_admin_any_source
from tests.helpers import ApiClient
from tests.integration.fakes import V1, V2, V3, FakeProvider, grant, run_jobs
from tests.integration.flow_action_helpers import FLOW, action_graph, dry_run, make_user, one_action
from tests.integration.flow_helpers import create, run, steps

pytestmark = pytest.mark.integration
QUEUE = "action.acquisition.queue"


def _jobs(db: Session) -> list[DownloadJob]:
    db.expire_all()
    return list(db.scalars(select(DownloadJob).order_by(DownloadJob.created_at)))


def test_workflows_never_skip_the_authorized_sources(setup: dict[str, Any], fake: FakeProvider, db: Session,
                                                     dispatched: list[Any], monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    monkeypatch.setattr(acquisition, "admin_any_source", real_admin_any_source)
    admin: ApiClient = setup["admin"]
    fake.add(V1, "Nova Lines - Neon Rain", uploader="Nova Lines")
    fake.add(V2, "Kestrel - Low Tide", uploader="Kestrel")
    # The administrator may skip the list for their own requests, but their workflow may not.
    step = one_action(admin, dispatched, QUEUE, url=f"https://youtu.be/{V1}")
    assert step["state"] == "failed" and step["error"]["code"] == "not_authorized", step
    assert _jobs(db) == []
    # A channel grant elsewhere lets the request in; at download time the channel doesn't match, and the job
    # (marked automatic) is refused instead of falling back to the administrator's freedom.
    grant(admin, "channel", "https://www.youtube.com/channel/" + "UC" + "z" * 22)
    step = one_action(admin, dispatched, QUEUE, url=f"https://youtu.be/{V2}", priority=3)
    assert step["state"] == "completed" and step["output"]["state"] == "queued", step
    job = _jobs(db)[0]
    assert job.automatic is True and job.priority == 3 and job.requested_by_id is not None
    assert run_jobs(db) == ["failed"]
    db.refresh(job)
    assert job.failure_kind == "policy"
    # Authorized: the workflow's request goes through, all the way.
    grant(admin, "video", f"https://www.youtube.com/watch?v={V1}")
    step = one_action(admin, dispatched, QUEUE, url=f"https://youtu.be/{V1}")
    assert step["output"]["created"] is True and step["output"]["state"] == "queued"
    assert run_jobs(db) == ["completed"]


def test_daily_acquisition_limit(setup: dict[str, Any], fake: FakeProvider, dispatched: list[Any]) -> None:
    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    for video in (V1, V2):
        fake.add(video, f"Artist - Song {video[0]}")
    wf = create(admin, action_graph(QUEUE, url="https://youtu.be/{{trigger.input.video}}"),
                options={"daily_acquisitions": 1})  # fmt: skip
    first = run(admin, wf["id"], dispatched, input={"video": V1})
    assert first["state"] == "completed", first
    second = run(admin, wf["id"], dispatched, input={"video": V2})
    act = steps(second)["act"]
    assert second["state"] == "failed" and act["error"]["code"] == "limit_reached:daily_acquisitions"


def test_dry_run_permissions_scopes_and_queue_controls(setup: dict[str, Any], fake: FakeProvider, db: Session,
                                                       client: TestClient, dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    fake.add(V1, "Artist - First")
    # A dry run says what it would do and requests nothing.
    sim = dry_run(admin, dispatched, QUEUE, url=f"https://youtu.be/{V1}")
    assert sim["state"] == "completed" and sim["simulated"] is True
    assert "Request" in sim["output"]["would"] and _jobs(db) == []
    # Someone without acquisition.request: the step fails.
    listener, _ = make_user(admin, client, "listener")
    step = one_action(listener, dispatched, QUEUE, url=f"https://youtu.be/{V1}")
    assert step["state"] == "failed" and step["error"]["code"] == "permission_missing"
    # The queue switches are system-only.
    r = admin.post(f"{FLOW}/workflows", json={"name": "Pause", "scope": "personal",
                                              "graph": action_graph("action.acquisition.pause_queue")})  # fmt: skip
    assert admin.post(f"{FLOW}/workflows/{r.json()['id']}/publish").status_code == 422
    paused = one_action(admin, dispatched, "action.acquisition.pause_queue", scope="system")
    assert paused["output"] == {"paused": True, "changed": True} and acquisition.settings(db).paused
    one_action(admin, dispatched, "action.acquisition.resume_queue", scope="system")
    db.expire_all()
    assert not acquisition.settings(db).paused
    # Cancel, retry (which marks the job automatic) and priority, by job id.
    job_id = str(acquisition.request(db, None, f"https://youtu.be/{V1}").job.id)
    db.commit()
    assert (
        one_action(admin, dispatched, "action.acquisition.cancel", job_id=job_id)["output"]["cancelled"]
        is True
    )
    retried = one_action(admin, dispatched, "action.acquisition.retry", job_id=job_id)
    assert retried["output"]["state"] == "queued"
    moved = one_action(admin, dispatched, "action.acquisition.set_priority", job_id=job_id, priority=7)
    assert moved["output"]["priority"] == 7
    job = db.get(DownloadJob, uuid.UUID(job_id))
    assert job is not None and job.automatic is True and job.priority == 7
    gone = one_action(admin, dispatched, "action.acquisition.cancel", job_id=str(uuid.uuid4()))
    assert gone["error"]["code"] == "not_found"
    # A subscription is someone's: an unknown one fails the step.
    sync = one_action(
        admin, dispatched, "action.acquisition.sync_subscription", subscription_id=str(uuid.uuid4())
    )
    assert sync["state"] == "failed" and sync["error"]["code"] == "not_found"


def test_approval_search_and_wishlist_requests(setup: dict[str, Any], fake: FakeProvider, db: Session,
                                               dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = setup["admin"]
    grant(admin, "channel", "https://www.youtube.com/channel/" + "UC" + "x" * 22)
    fake.add(V1, "Desert Lights - Mirage (Official Audio)", uploader="Desert Lights", duration_s=200)
    fake.add(
        V2, "Desert Lights - Mirage (Lyrics)", uploader="Lyrics", duration_s=201, channel_id="UC" + "y" * 22
    )
    fake.search_results["desert lights mirage"] = [V2, V1]
    fake.add(V3, "Desert Lights - Dunes (Official Audio)", uploader="Desert Lights", duration_s=200)
    fake.search_results["desert lights dunes"] = [V3]
    # An approval request always waits, even when the owner could approve it.
    asked = one_action(admin, dispatched, "action.acquisition.request_approval", mode="search", title="Mirage",
                       artist="Desert Lights")  # fmt: skip
    assert asked["output"]["state"] == "awaiting_approval", asked
    assert (
        asked["output"]["url"] == f"https://www.youtube.com/watch?v={V1}"
    )  # the authorized upload, not the first
    # A wishlist entry: searched again among authorized sources only, then followed.
    item = admin.post("/api/v1/me/wishlist", json={"title": "Dunes", "artists": ["Desert Lights"]}).json()
    got = one_action(admin, dispatched, QUEUE, mode="wishlist", wishlist_item_id=item["id"])
    assert got["state"] == "completed" and got["output"]["wishlist_item_id"] == item["id"], got
    entry = admin.get("/api/v1/me/wishlist").json()["items"][0]
    assert entry["status"] == "queued" and entry["automatic"] is True
    job = db.get(DownloadJob, uuid.UUID(got["output"]["job_id"]))
    assert job is not None and job.automatic is True
    # Nothing authorized has it: a clear failure.
    missing = one_action(admin, dispatched, QUEUE, mode="search", title="Nowhere", artist="Nobody")
    assert missing["error"]["code"] == "no_authorized_source"
