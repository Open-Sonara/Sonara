"""Phase 43: what happened to downloads is kept after the list is cleared (``services/acquisition_log.py``)."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import delete, select, text
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import AcquisitionLog, DownloadJob, Track, User
from sonara.providers.acquisition.base import AcquisitionError, ProgressSink, SourceRef
from sonara.services import acquisition, acquisition_log
from tests.helpers import ApiClient
from tests.integration.fakes import V1, V2, V3, FakeProvider, grant, run_jobs
from tests.integration.flow_action_helpers import make_user
from tests.integration.test_inbox import env, fill, start  # noqa: F401 - fixture
from tests.vault_automation_helpers import recent_database_point

pytestmark = pytest.mark.integration


def steps(db: Session, job_id: str | uuid.UUID | None = None) -> list[AcquisitionLog]:
    db.expire_all()
    stmt = select(AcquisitionLog).order_by(AcquisitionLog.at, AcquisitionLog.id)
    if job_id is not None:
        stmt = stmt.where(AcquisitionLog.job_id == uuid.UUID(str(job_id)))
    return list(db.scalars(stmt))


def ask(admin: ApiClient, video: str) -> dict[str, Any]:
    r = admin.post("/api/v1/downloads", json={"url": f"https://youtu.be/{video}"})
    assert r.status_code == 201, r.text
    return dict(r.json())


def test_a_download_from_request_to_library(setup: dict[str, Any], fake: FakeProvider, db: Session) -> None:
    admin: ApiClient = setup["admin"]
    fake.add(V1, "Nova Lines - Neon Rain", uploader="Nova Lines")
    grant(admin, "provider")
    job = ask(admin, V1)
    assert run_jobs(db) == ["completed"]
    done = admin.get(f"/api/v1/downloads/{job['id']}").json()
    log = steps(db, job["id"])
    assert [s.event for s in log] == ["requested", "started", "completed"]
    last = log[-1]
    assert str(last.track_id) == done["result_track_id"] and last.recording_key == f"t:{last.track_id}"
    assert (last.provider, last.media, last.attempt, last.origin_kind, last.basis) == (
        "youtube", "audio", 1, "person", "recorded")  # fmt: skip
    assert last.bytes and last.seconds is not None and last.quality and last.quality["codec"] == "mp3"
    assert last.requester_id == db.scalars(select(User.id)).first() and not last.automatic

    # asked for again: the library has it
    ask(admin, V1)
    assert [s.event for s in steps(db)][3:] == ["requested", "skipped"]

    # the list can be cleared; the record stays, and says nothing but codes, ids and numbers
    assert admin.post("/api/v1/downloads/clear").status_code == 204
    assert db.scalar(select(DownloadJob.id)) is None and len(steps(db)) == 5
    content = json.dumps([[str(v) for v in row] for row in db.execute(text("SELECT * FROM acquisition_log"))])
    for secret in ("Neon Rain", "Nova Lines", "youtu.be", V1, str(setup["managed"]).replace("\\", "\\\\")):
        assert secret not in content


def test_failures_retries_and_cancelling(setup: dict[str, Any], fake: FakeProvider, db: Session) -> None:
    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    fake.add(V1, "A - Private")
    fake.errors[V1] = AcquisitionError("Unavailable: Private video", "unavailable")
    fake.add(V2, "A - Flaky")
    fake.errors[V2] = AcquisitionError("Temporary problem: timed out", "transient")
    fake.add(V3, "A - Cancel Me")
    private, flaky = ask(admin, V1), ask(admin, V2)
    assert sorted(run_jobs(db)) == ["failed", "retrying"]
    # refused before anything was downloaded: it never started
    assert [(s.event, s.failure_kind) for s in steps(db, private["id"])] == [
        ("requested", None), ("failed", "unavailable")]  # fmt: skip
    assert [(s.event, s.failure_kind, s.attempt) for s in steps(db, flaky["id"])][-1] == (
        "retried",
        "transient",
        1,
    )

    # someone tries the failed one again, and this time it works
    del fake.errors[V1]
    assert admin.post(f"/api/v1/downloads/{private['id']}/retry").status_code == 200
    assert run_jobs(db)[0] == "completed"  # the other one isn't due yet
    again = steps(db, private["id"])[2:]
    assert [s.event for s in again] == ["retried", "started", "completed"]
    assert (again[0].failure_kind, again[0].attempt) == (
        "unavailable",
        None,
    )  # why it had failed, asked by hand

    # cancelled while it runs, and cancelled before it started: one step each
    running = ask(admin, V3)

    def cancel_midway(ref: SourceRef, progress: ProgressSink) -> None:
        admin.post(f"/api/v1/downloads/{running['id']}/cancel")

    fake.on_acquire = cancel_midway
    run_jobs(db)
    assert [s.event for s in steps(db, running["id"])] == ["requested", "started", "cancelled"]
    waiting = ask(admin, V3)
    assert admin.post(f"/api/v1/downloads/{waiting['id']}/cancel").status_code == 200
    assert [s.event for s in steps(db, waiting["id"])].count("cancelled") == (
        2 if waiting["id"] == running["id"] else 1
    )


def test_the_log_never_fails_a_download(
    setup: dict[str, Any], fake: FakeProvider, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin: ApiClient = setup["admin"]
    grant(admin, "provider")
    fake.add(V1, "Nova Lines - Neon Rain")
    monkeypatch.setattr(
        acquisition_log, "_values", lambda *a, **k: {"event": "no such step", "provider": "x"}
    )
    ask(admin, V1)
    assert run_jobs(db) == ["completed"] and steps(db) == []


def test_what_asked_for_it(db: Session, setup: dict[str, Any]) -> None:
    def kind(**values: Any) -> str:
        return acquisition_log.origin_kind(DownloadJob(**values))

    one = uuid.uuid4()
    assert kind() == "person"
    assert kind(automatic=True) == "automatic"
    assert kind(import_entry_id=one) == "import" and kind(subscription_entry_id=one) == "subscription"
    assert kind(origin={"kind": "collection", "automatic": True}) == "collection"
    assert kind(origin={"kind": "quality_upgrade"}) == "quality_upgrade"
    assert kind(origin={"workflow_id": "x", "workflow_name": "Secret plans"}) == "flow"
    assert kind(origin={"kind": "something new"}) == "other"


def test_reading(db: Session, setup: dict[str, Any]) -> None:
    now = utcnow()
    user = db.scalars(select(User)).first()
    assert user is not None
    db.add_all([
        AcquisitionLog(at=now, event="completed", provider="youtube", seconds=10, bytes=100, requester_id=user.id,
                       quality={"codec": "opus"}),
        AcquisitionLog(at=now, event="completed", provider="youtube", seconds=30, bytes=300, quality={"codec": "flac"}),
        AcquisitionLog(at=now, event="failed", provider="youtube", failure_kind="policy"),
        AcquisitionLog(at=now - timedelta(days=40), event="completed", provider="youtube", basis="backfilled"),
    ])  # fmt: skip
    db.commit()
    since, until = now - timedelta(days=7), now + timedelta(minutes=1)
    assert acquisition_log.stats(db, since, until) == [
        {"provider": "youtube", "event": "completed", "count": 2, "bytes": 400, "seconds": 40, "timed": 2},
        {"provider": "youtube", "event": "failed", "count": 1, "bytes": 0, "seconds": 0, "timed": 0}]  # fmt: skip
    codecs = acquisition_log.stats(db, since, until, group_by=("codec",), where={"event": "completed"})
    assert {r["codec"]: r["count"] for r in codecs} == {"opus": 1, "flac": 1}
    (mine,) = acquisition_log.stats(db, since, until, group_by=(), requester_id=user.id)
    assert (mine["count"], mine["bytes"]) == (1, 100)
    (day,) = acquisition_log.stats(db, since, until, group_by=("day",))
    assert day["day"] == now.date() and day["count"] == 3
    with pytest.raises(ValueError, match="title"):
        acquisition_log.stats(db, since, until, group_by=("title",))
    assert acquisition_log.recorded_since(db) == now.date()


def test_merged_tracks_and_deleted_accounts(
    app: Any, setup: dict[str, Any], fake: FakeProvider, db: Session, client: TestClient
) -> None:
    from sonara.services.library import duplicates

    admin: ApiClient = setup["admin"]
    _, person = make_user(admin, client, "sam", ["library_manager"])
    tracks = [Track(title=t, title_normalized=t.lower()) for t in ("Old", "New")]
    db.add_all(tracks)
    db.flush()
    db.add(AcquisitionLog(event="completed", provider="youtube", track_id=tracks[0].id,
                          recording_key=f"t:{tracks[0].id}", requester_id=uuid.UUID(person)))  # fmt: skip
    db.commit()
    new = tracks[1].id
    duplicates.merge_track_into(db, tracks[0].id, new)
    db.commit()
    (row,) = steps(db)
    assert (row.track_id, row.recording_key) == (new, f"t:{new}")
    recent_database_point()
    assert admin.delete(f"/api/v1/users/{person}").status_code == 204
    (row,) = steps(db)
    assert row.requester_id is None and row.track_id == new
    db.execute(delete(Track).where(Track.id == new))
    db.commit()
    (row,) = steps(db)
    assert row.track_id is None and row.recording_key == f"t:{new}"


def test_a_stale_download_queued_again_is_a_retry(
    setup: dict[str, Any], fake: FakeProvider, db: Session
) -> None:
    grant(setup["admin"], "provider")
    fake.add(V1, "A - B")
    job = ask(setup["admin"], V1)
    row = db.get(DownloadJob, uuid.UUID(job["id"]))
    assert row is not None
    row.state, row.heartbeat_at, row.attempts = "downloading", utcnow() - timedelta(hours=1), 1
    row.started_at = utcnow() - timedelta(hours=1)
    db.commit()
    acquisition.reconcile(db)
    db.commit()
    last = steps(db, job["id"])[-1]
    assert (last.event, last.failure_kind, last.attempt) == ("retried", "internal", 1)


def test_files_a_module_delivers(
    env: dict[str, Any],  # noqa: F811 - fixture
    db: Session,
    dispatched: list[Any],
) -> None:
    """What a module acquires comes in through the Inbox: which module, whether it got in, and how good it is."""
    admin, root = env["admin"], env["inbox"]
    fill(root)
    for name in ("Band - Album A/01.mp3", "broken.flac"):
        acquisition_log.module_delivered(db, "community.example.nas", name, (root / name).stat().st_size)
    db.commit()
    env["settle"]()
    start(admin, dispatched, "run")
    log = steps(db)
    assert len(log) == 4  # the other files weren't delivered by a module
    by_job: dict[Any, list[AcquisitionLog]] = {}
    for step in log:
        by_job.setdefault(step.job_id, []).append(step)
    outcomes = {tuple(s.event for s in group): group[-1] for group in by_job.values()}
    good, bad = outcomes[("requested", "completed")], outcomes[("requested", "failed")]
    assert {s.module_id for s in log} == {"community.example.nas"} and {s.provider for s in log} == {"module"}
    assert {s.origin_kind for s in log} == {"module"} and all(s.requester_id is None for s in log)
    assert (
        good.track_id is not None and good.quality == {**(good.quality or {}), "codec": "mp3"} and good.bytes
    )
    assert bad.failure_kind == "invalid" and bad.track_id is None
