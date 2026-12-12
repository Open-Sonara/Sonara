"""The activity button's summary (GET /me/activity): each section only for the people who may see it, the person's
own imports and syncs, counts of what runs, waits and ended in the last day."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    DownloadJob,
    ImportBatch,
    InboxRun,
    LibraryScan,
    SourceSubscription,
    SourceSyncRun,
    VaultJob,
)
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import make_user
from tests.integration.flow_helpers import create, graph, node, run

URL = "/api/v1/me/activity"


def _activity(api: ApiClient) -> dict[str, Any]:
    r = api.get(URL)
    assert r.status_code == 200, r.text
    return r.json()  # type: ignore[no-any-return]


def _sections(api: ApiClient) -> dict[str, dict[str, Any]]:
    return {s["key"]: s for s in _activity(api)["sections"]}


def _job(n: int, state: str, **values: Any) -> DownloadJob:
    return DownloadJob(job_key=f"youtube:v{n}", state=state, provider="youtube", source_kind="video",
                       source_id=f"v{n}", source_url=f"https://youtu.be/v{n}", **values)  # fmt: skip


def test_sections_follow_permissions(client: TestClient) -> None:
    admin = complete_setup(client)
    user, _ = make_user(admin, client, "lena")
    manager, _ = make_user(admin, client, "max", ["library_manager"])
    restricted, _ = make_user(admin, client, "rita", ["restricted"])

    everything = _activity(admin)
    assert [s["key"] for s in everything["sections"]] == [
        "downloads", "scans", "imports", "subscriptions", "inbox", "compilations", "automations", "backups", "storage",
    ]  # fmt: skip
    assert everything["active"] == 0 and everything["attention"] == 0
    assert all(s["running"] == s["queued"] == s["failed_recent"] == 0 for s in everything["sections"])
    assert list(_sections(user)) == ["imports", "subscriptions", "compilations", "automations"]
    assert list(_sections(manager)) == ["downloads", "scans", "imports", "subscriptions", "inbox", "compilations",
                                        "automations"]  # fmt: skip
    assert _activity(restricted) == {"active": 0, "attention": 0, "sections": []}
    with TestClient(client.app, base_url="http://testserver") as anonymous:
        assert anonymous.get(URL).status_code == 401


def test_counts_running_waiting_and_recent(client: TestClient, db: Session) -> None:
    admin = complete_setup(client)
    user, user_id = make_user(admin, client, "lena")
    manager, _ = make_user(admin, client, "max", ["library_manager"])
    admin_id = admin.get("/api/v1/auth/me").json()
    admin_id = admin_id.get("user", admin_id)["id"]
    now = utcnow()
    db.add_all([
        _job(1, "downloading", title="Midnight City", artist="M83", progress=0.4, started_at=now),
        _job(2, "queued"), _job(3, "queued"),
        _job(4, "awaiting_approval", title="Waiting"),
        _job(5, "failed", finished_at=now), _job(6, "completed", finished_at=now),
        _job(7, "completed", finished_at=now - timedelta(days=2)),  # longer ago than a day
        LibraryScan(kind="full", state="running", files_seen=120, started_at=now),
        LibraryScan(kind="incremental", state="failed", finished_at=now - timedelta(hours=1)),
        ImportBatch(owner_id=uuid.UUID(user_id), source_type="text", name="Road trip", state="matching", total=10,
                    matched=3, review=1, unmatched=1),
        ImportBatch(owner_id=uuid.UUID(admin_id), source_type="text", name="Mine", state="queued"),
        InboxRun(trigger="manual", status="running"),
        VaultJob(kind="backup", status="running", origin="manual", started_at=now),  # Sonara Vault
    ])  # fmt: skip
    subscription = SourceSubscription(owner_id=uuid.UUID(user_id), name="Daily mix", provider="youtube",
                                      source_kind="playlist", source_id="PL1", source_url="https://youtube.com/p")  # fmt: skip
    db.add(subscription)
    db.flush()
    db.add(SourceSyncRun(subscription_id=subscription.id, trigger="manual", state="running", started_at=now))
    db.commit()

    seen = _sections(manager)
    downloads = seen["downloads"]
    assert (downloads["running"], downloads["queued"], downloads["waiting"]) == (1, 2, 1)
    assert downloads["attention"] == 1  # library managers approve downloads
    assert (downloads["failed_recent"], downloads["finished_recent"]) == (1, 1)
    assert downloads["current"] == "Midnight City" and downloads["current_detail"] == "M83"
    assert downloads["progress"] == 0.4 and downloads["paused"] is False
    scans = seen["scans"]
    assert (scans["running"], scans["queued"], scans["failed_recent"]) == (1, 0, 1)
    assert scans["current"] is None and scans["items_done"] == 120  # every library
    assert scans["last_finished_at"] is not None
    assert seen["inbox"]["running"] == 1
    assert seen["imports"]["running"] == seen["imports"]["queued"] == 0  # someone else's imports

    mine = _sections(user)
    assert mine["imports"]["running"] == 1 and mine["imports"]["current"] == "Road trip"
    assert mine["imports"]["progress"] == 0.5
    assert mine["subscriptions"]["running"] == 1 and mine["subscriptions"]["current"] == "Daily mix"
    assert _activity(user)["active"] == 2

    everything = _activity(admin)
    by_key = {s["key"]: s for s in everything["sections"]}
    assert by_key["imports"]["queued"] == 1 and by_key["subscriptions"]["running"] == 0
    assert by_key["backups"]["running"] == 1
    # downloads 1 + 2, scans 1, own import 1, inbox 1, backup 1
    assert everything["active"] == 7 and everything["attention"] == 1


def test_approvals_need_attention_from_those_who_decide(
    client: TestClient, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    admin = complete_setup(client)
    user, _ = make_user(admin, client, "lena")
    manager, manager_id = make_user(admin, client, "max", ["library_manager"])
    restricted, _ = make_user(admin, client, "rita", ["restricted"])
    workflow = create(user, graph([node("t", "trigger.manual"),
                                   node("ask", "logic.approval", message="Go?", approvers="users",
                                        users=[manager_id])], [("t", "ask")]))  # fmt: skip
    ex = run(user, workflow["id"], dispatched)
    assert ex["state"] == "awaiting_approval"

    owner = _sections(user)["automations"]
    assert owner["waiting"] == 1 and owner["attention"] == 0  # lena isn't one of the approvers
    approver = _activity(manager)
    automations = {s["key"]: s for s in approver["sections"]}["automations"]
    assert automations["attention"] == 1 and automations["waiting"] == 0  # not his workflow
    assert approver["attention"] == 1 and approver["active"] == 0
    assert _sections(admin)["automations"]["attention"] == 1  # managers of automations decide every approval
    assert _activity(restricted)["sections"] == []  # no Flow pages to open
