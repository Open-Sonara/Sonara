from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, DownloadJob, ImportBatch
from sonara.providers.acquisition import youtube
from sonara.providers.acquisition.base import AcquisitionError, CollectionInfo, ProgressSink, SourceRef
from sonara.services import acquisition
from sonara.services.acquisition import admin_any_source as real_admin_any_source
from sonara.services.imports import service as import_service
from tests.helpers import ApiClient
from tests.integration.fakes import CHANNEL, PLAYLIST, V1, V2, V3, FakeProvider, grant, run_jobs

pytestmark = pytest.mark.integration


def test_unauthorized_source_is_refused(setup: dict[str, Any], fake: FakeProvider) -> None:
    fake.add(V1, "Artist - Song")
    r = setup["admin"].post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}"})
    assert r.status_code == 403
    assert r.json()["error"]["details"]["reason"] == "not_authorized"
    bad = setup["admin"].post("/api/v1/downloads", json={"url": "https://example.com/x.mp3"})
    assert bad.status_code == 422


def test_administrators_download_from_any_source_unless_turned_off(
    app: Any, setup: dict[str, Any], fake: FakeProvider, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.helpers import login

    monkeypatch.setattr(acquisition, "admin_any_source", real_admin_any_source)
    admin: ApiClient = setup["admin"]
    fake.add(V1, "Nova Lines - Neon Rain", uploader="Nova Lines")
    fake.add(V2, "Kestrel - Low Tide", uploader="Kestrel")
    cfg = admin.get("/api/v1/settings/acquisition").json()
    assert cfg["admins_any_source"] is True
    # Nothing is authorized, yet an administrator's own request goes through, all the way.
    r = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}"})
    assert r.status_code == 201, r.text
    assert run_jobs(db) == ["completed"]
    assert admin.get("/api/v1/acquisition/sources").json()["items"] == []  # nothing was added to the list
    # Library managers request downloads but can't authorize sources: they still need them authorized.
    made = admin.post("/api/v1/users", json={"username": "asker", "password": "asker-password-1",
                                             "roles": ["library_manager"]})  # fmt: skip
    assert made.status_code == 201, made.text
    with TestClient(app, base_url="http://testserver") as c:
        asker = login(c, "asker", "asker-password-1")
        refused = asker.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V2}"})
        assert refused.status_code == 403 and refused.json()["error"]["details"]["reason"] == "not_authorized"
    # Turned off, the list applies to administrators too.
    assert (
        admin.put("/api/v1/settings/acquisition", json={**cfg, "admins_any_source": False}).status_code == 200
    )
    off = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V2}"})
    assert off.status_code == 403 and off.json()["error"]["details"]["reason"] == "not_authorized"


def test_full_pipeline_organizes_and_catalogs(setup: dict[str, Any], fake: FakeProvider, db: Session,
                                              dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = setup["admin"]
    fake.add(V1, "Nova Lines - Neon Rain (Official Video)", uploader="NovaLinesVEVO")
    grant(admin, "video", f"https://www.youtube.com/watch?v={V1}")
    pl = admin.post("/api/v1/playlists", json={"name": "Downloads"}).json()
    r = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}", "playlist_id": pl["id"]})
    assert r.status_code == 201, r.text
    job = r.json()
    assert job["state"] == "queued"  # admins hold acquisition.approve
    assert ("acquisition.run", {"job_id": job["id"]}) in dispatched

    assert run_jobs(db) == ["completed"]
    done = admin.get(f"/api/v1/downloads/{job['id']}").json()
    assert done["state"] == "completed"
    assert (done["artist"], done["title"]) == ("Nova Lines", "Neon Rain")
    target = setup["managed"] / "Nova Lines" / "Singles" / "Neon Rain.mp3"
    assert target.is_file(), "file is organized with the library template"
    track = admin.get(f"/api/v1/tracks/{done['result_track_id']}").json()
    assert track["title"] == "Neon Rain"
    assert [a["name"] for a in track["artists"]] == ["Nova Lines"]
    entries = admin.get(f"/api/v1/playlists/{pl['id']}/entries").json()["items"]
    assert [e["track"]["title"] for e in entries] == ["Neon Rain"]
    db.expire_all()
    audio = db.scalar(select(AudioFile).where(AudioFile.source_key == f"youtube:video:{V1}"))
    assert audio is not None
    assert audio.acquired_at is not None
    assert not any((Path(str(target.parent.parent.parent)).parent / "downloads").glob("**/*"))

    # The same item is never acquired twice.
    again = admin.post("/api/v1/downloads", json={"url": f"https://www.youtube.com/watch?v={V1}"}).json()
    assert again["state"] == "skipped"
    assert again["message"] == "Already in your library."
    assert fake.acquired == [V1]


def test_duplicate_requests_share_the_active_job(setup: dict[str, Any], fake: FakeProvider) -> None:
    fake.add(V1, "A - B")
    grant(setup["admin"], "video", f"https://youtu.be/{V1}")
    first = setup["admin"].post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}"}).json()
    second = (
        setup["admin"]
        .post("/api/v1/downloads", json={"url": f"https://music.youtube.com/watch?v={V1}"})
        .json()
    )
    assert first["id"] == second["id"]


def test_channel_grant_is_checked_after_resolving(
    setup: dict[str, Any], fake: FakeProvider, db: Session
) -> None:
    admin: ApiClient = setup["admin"]
    grant(admin, "channel", f"https://www.youtube.com/channel/{CHANNEL}")
    fake.add(V1, "Good - Song")  # on the granted channel
    fake.add(V2, "Other - Song", channel_id="UC" + "y" * 22)
    admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}"})
    j2 = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V2}"}).json()
    assert sorted(run_jobs(db)) == ["completed", "failed"]
    failed = admin.get(f"/api/v1/downloads/{j2['id']}").json()
    assert failed["failure_kind"] == "policy"
    assert "not authorized" in failed["message"]


def test_unavailable_vs_transient_failures(setup: dict[str, Any], fake: FakeProvider, db: Session) -> None:
    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    fake.add(V1, "A - Private")
    fake.errors[V1] = AcquisitionError("Unavailable: Private video", "unavailable")
    fake.add(V2, "A - Flaky")
    fake.errors[V2] = AcquisitionError("Temporary problem: timed out", "transient")
    j1 = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}"}).json()
    j2 = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V2}"}).json()
    assert sorted(run_jobs(db)) == ["failed", "retrying"]
    unavailable = admin.get(f"/api/v1/downloads/{j1['id']}").json()
    assert (unavailable["state"], unavailable["failure_kind"]) == ("failed", "unavailable")
    flaky = admin.get(f"/api/v1/downloads/{j2['id']}").json()
    assert (flaky["state"], flaky["attempts"]) == ("queued", 1)
    assert flaky["next_attempt_at"] is not None
    # Not due yet: a worker picking it up again leaves it alone.
    assert acquisition.run(uuid.UUID(j2["id"])) == "skipped"
    job = db.get(DownloadJob, uuid.UUID(j2["id"]))
    assert job is not None
    for _ in range(3):
        job.next_attempt_at = utcnow() - timedelta(seconds=1)
        db.commit()
        acquisition.run(job.id)
        db.refresh(job)
    assert (job.state, job.failure_kind, job.attempts) == ("failed", "transient", 4)
    retried = admin.post(f"/api/v1/downloads/{j2['id']}/retry").json()
    assert (retried["state"], retried["attempts"]) == ("queued", 0)


def test_policy_limits_and_cancellation(setup: dict[str, Any], fake: FakeProvider, db: Session) -> None:
    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    fake.add(V1, "A - Too Long", duration_s=4 * 3600)
    fake.add(V2, "A - Cancel Me")
    j1 = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}"}).json()
    j2 = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V2}"}).json()

    def cancel_midway(ref: SourceRef, progress: ProgressSink) -> None:
        admin.post(f"/api/v1/downloads/{j2['id']}/cancel")

    fake.on_acquire = cancel_midway
    run_jobs(db)
    assert admin.get(f"/api/v1/downloads/{j1['id']}").json()["failure_kind"] == "policy"
    cancelled = admin.get(f"/api/v1/downloads/{j2['id']}").json()
    assert cancelled["state"] == "cancelled"
    assert not list(setup["managed"].rglob("*.mp3"))


def test_disk_space_and_concurrency_guards(setup: dict[str, Any], fake: FakeProvider, db: Session) -> None:
    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    fake.add(V1, "A - Song")
    cfg = admin.get("/api/v1/settings/acquisition").json()
    admin.put("/api/v1/settings/acquisition", json={**cfg, "min_free_space_gb": 10_000})
    job = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}"}).json()
    assert run_jobs(db) == ["deferred"]
    waiting = admin.get(f"/api/v1/downloads/{job['id']}").json()
    assert (waiting["state"], waiting["failure_kind"], waiting["attempts"]) == ("queued", "disk_full", 0)
    assert "disk space" in waiting["message"]

    admin.put("/api/v1/settings/acquisition", json={**cfg, "min_free_space_gb": 0})
    row = db.get(DownloadJob, uuid.UUID(job["id"]))
    assert row is not None
    row.next_attempt_at = None
    blocker = DownloadJob(job_key="busy", state="downloading", provider="youtube", source_kind="video",
                          source_id=V3, source_url=f"https://www.youtube.com/watch?v={V3}", heartbeat_at=utcnow())  # fmt: skip
    db.add(blocker)
    background = admin.get("/api/v1/settings/background").json()
    admin.put("/api/v1/settings/background", json={**background, "download_concurrency": 1})
    db.commit()
    assert acquisition.run(row.id) == "deferred"


def test_pause_resume_and_approval(setup: dict[str, Any], fake: FakeProvider, db: Session) -> None:
    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    fake.add(V1, "A - Song")
    # A system/subscription request (no approving user) waits for approval.
    result = acquisition.request(db, None, f"https://youtu.be/{V1}")
    db.commit()
    assert result.job.state == "awaiting_approval"
    status = admin.post("/api/v1/downloads/pause").json()
    assert status["paused"] is True
    approved = admin.post(f"/api/v1/downloads/{result.job.id}/approve").json()
    assert approved["state"] == "queued"
    assert run_jobs(db) == ["paused"]
    assert admin.post("/api/v1/downloads/resume").json()["paused"] is False
    assert run_jobs(db) == ["completed"]
    listing = admin.get("/api/v1/downloads").json()
    assert listing["counts"]["completed"] == 1
    assert admin.post("/api/v1/downloads/clear").status_code == 204
    assert admin.get("/api/v1/downloads").json()["items"] == []


def test_youtube_playlist_import_and_acquire(setup: dict[str, Any], fake: FakeProvider, db: Session) -> None:
    admin: ApiClient = setup["admin"]
    fake.add(V1, "Midnight City", uploader="M83 - Topic", artist="M83", track="Midnight City", duration_s=200)
    fake.add(V2, "Nova Lines - Afterglow", uploader="Nova Lines")
    fake.add(V3, "Kestrel - Low Tide (Official Audio)", uploader="Kestrel")
    fake.collection = CollectionInfo(ref=youtube.playlist(PLAYLIST), title="Fresh Finds", uploader="Me",
                                     entries=[fake.media[V1], fake.media[V2], fake.media[V3]])  # fmt: skip
    r = admin.post(
        "/api/v1/imports/youtube", json={"url": f"https://www.youtube.com/playlist?list={PLAYLIST}"}
    )
    assert r.status_code == 201, r.text
    batch = r.json()
    assert batch["source_type"] == "youtube"
    db.expire_all()
    for batch_id in list(db.scalars(select(ImportBatch.id).where(ImportBatch.state == "queued"))):
        import_service.run_matching(batch_id)
    info = admin.get(f"/api/v1/imports/{batch['id']}").json()
    assert (info["matched"], info["unmatched"]) == (1, 2)  # Midnight City is already in the library

    refused = admin.post(f"/api/v1/imports/{batch['id']}/acquire", json={"all_unmatched": True}).json()
    assert refused["not_authorized"] == 2
    grant(admin, "playlist", f"https://www.youtube.com/playlist?list={PLAYLIST}")
    queued = admin.post(f"/api/v1/imports/{batch['id']}/acquire", json={"all_unmatched": True}).json()
    assert queued["queued"] == 2
    applied = admin.post(f"/api/v1/imports/{batch['id']}/apply", json={}).json()
    assert run_jobs(db) == ["completed", "completed"]
    slots = admin.get(f"/api/v1/playlists/{applied['playlist']['id']}/entries").json()["items"]
    assert [s["track"]["title"] for s in slots] == ["Midnight City", "Afterglow", "Low Tide"]
    rows = admin.get(f"/api/v1/imports/{batch['id']}/entries").json()["items"]
    assert [r["decision"] for r in rows] == ["auto", "acquired", "acquired"]


def test_reconciler_requeues_stale_jobs(setup: dict[str, Any], fake: FakeProvider, db: Session,
                                        dispatched: list[Any]) -> None:  # fmt: skip
    grant(setup["admin"], "provider")
    fake.add(V1, "A - B")
    job = setup["admin"].post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}"}).json()
    row = db.get(DownloadJob, uuid.UUID(job["id"]))
    assert row is not None
    row.state, row.heartbeat_at, row.attempts = "downloading", utcnow() - timedelta(hours=1), 1
    db.commit()
    dispatched.clear()
    assert acquisition.reconcile(db) >= 1
    db.commit()
    db.refresh(row)
    assert row.state == "queued"
    assert ("acquisition.run", {"job_id": job["id"]}) in dispatched


def test_status_and_permissions(app: Any, setup: dict[str, Any]) -> None:
    from tests.helpers import login

    status = setup["admin"].get("/api/v1/acquisition/status").json()
    assert status["destination"] == "Managed"
    assert status["providers"][0]["status"] == "ok"
    needs_confirm = setup["admin"].post("/api/v1/acquisition/sources", json={"scope_type": "provider"})
    assert needs_confirm.status_code == 422
    setup["admin"].post(
        "/api/v1/users", json={"username": "user1", "password": "user1-password", "roles": ["user"]}
    )
    with TestClient(app, base_url="http://testserver") as c:
        user = login(c, "user1", "user1-password")
        assert user.get("/api/v1/downloads").status_code == 403
        assert (
            user.post(
                "/api/v1/acquisition/sources", json={"scope_type": "provider", "confirm_all": True}
            ).status_code
            == 403
        )


def test_a_finished_download_starts_the_next_and_the_list_keeps_its_order(
    setup: dict[str, Any], fake: FakeProvider, db: Session, dispatched: list[Any]
) -> None:
    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    ids = []
    for video in (V1, V2, V3):
        fake.add(video, f"A - {video}")
        ids.append(admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{video}"}).json()["id"])
    # Jobs queued in one transaction (a subscription's batch) share created_at: the list must not reshuffle.
    db.execute(update(DownloadJob).values(created_at=utcnow()))
    db.commit()
    for _ in range(3):
        assert [j["id"] for j in admin.get("/api/v1/downloads").json()["items"]] == ids[::-1]

    # A finished download starts the next queued one at once instead of waiting for the reconciler.
    dispatched.clear()
    assert acquisition.run(uuid.UUID(ids[0]), "test") == "completed"
    assert ("acquisition.run", {"job_id": ids[1]}) in dispatched


def test_one_row_per_source_and_clear_all(setup: dict[str, Any], fake: FakeProvider, db: Session,
                                          dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    fake.add(V1, "A - Private")
    fake.errors[V1] = AcquisitionError("Unavailable: Private video", "unavailable")
    first = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}"}).json()
    assert run_jobs(db) == ["failed"]
    # Asking again brings the same row back instead of adding a copy.
    again = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V1}"}).json()
    assert again["id"] == first["id"] and again["state"] == "queued"
    assert [j["id"] for j in admin.get("/api/v1/downloads").json()["items"]] == [first["id"]]

    fake.add(V2, "A - Running")
    running = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{V2}"}).json()
    row = db.get(DownloadJob, uuid.UUID(running["id"]))
    assert row is not None
    row.state = "downloading"
    db.commit()
    assert admin.post("/api/v1/downloads/clear-all").status_code == 204
    left = admin.get("/api/v1/downloads").json()["items"]
    assert [(j["id"], j["state"]) for j in left] == [(running["id"], "cancelled")]  # stops at its next report
    db.execute(update(DownloadJob).values(finished_at=utcnow() - timedelta(minutes=1)))
    db.commit()
    assert admin.post("/api/v1/downloads/clear-all").status_code == 204
    assert admin.get("/api/v1/downloads").json()["items"] == []


def test_bulk_actions_on_picked_downloads_or_a_whole_tab(setup: dict[str, Any], fake: FakeProvider, db: Session,
                                                         dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    ids = []
    for video in (V1, V2, V3):
        fake.add(video, f"A - {video}")
        fake.errors[video] = AcquisitionError("Unavailable: Private video", "unavailable")
        ids.append(admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{video}"}).json()["id"])
    assert run_jobs(db) == ["failed", "failed", "failed"]

    def states() -> dict[str, str]:
        return {j["id"]: j["state"] for j in admin.get("/api/v1/downloads").json()["items"]}

    # Picked downloads: retry two of them, then cancel what's now queued.
    r = admin.post("/api/v1/downloads/bulk", json={"action": "retry", "ids": ids[:2]})
    assert r.json() == {"affected": 2}
    assert states() == {ids[0]: "queued", ids[1]: "queued", ids[2]: "failed"}
    assert admin.post("/api/v1/downloads/bulk", json={"action": "cancel", "states": ["queued"]}).json() == {
        "affected": 2
    }
    # A whole tab: remove everything failed or cancelled (the action skips nothing it can't apply to here).
    r = admin.post("/api/v1/downloads/bulk", json={"action": "remove", "states": ["failed", "cancelled"]})
    assert r.json() == {"affected": 3} and states() == {}

    bad = admin.post("/api/v1/downloads/bulk", json={"action": "remove"})
    assert bad.status_code == 422  # either ids or states
