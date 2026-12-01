"""Phase 34 (spec §50.21.1, §50.21.12): library-wide replication and the background transfer manager.

Music videos in replication and migration (verified first, originals kept), files found by scans following
on-import rules, failed copies replaced and identical content skipped, rule runs past their cap, estimates with cost
and duration, the shared bandwidth bucket, jobs per kind, transfer windows, pauses while remote streams are active,
pauses by people, remote scans honouring restrictions, and cache-on-play waiting for a counted play."""

from __future__ import annotations

import sys
import time
import types
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.redis import get_redis
from sonara.core.timeutil import utcnow
from sonara.models import (
    LibraryScan,
    MediaAssetLocation,
    Notification,
    StorageJobItem,
    StorageLocation,
    StorageReplicationJob,
    VideoFile,
)
from sonara.services.library import scanner
from sonara.services.storage import background, registry
from sonara.services.storage.base import ReadStream
from sonara.services.storage.jobs import common, migration, replication, tiering
from sonara.services.videos import media as video_media
from sonara.services.videos import service as videos
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup
from tests.integration.storage_jobs_helpers import API, files, library, replicate
from tests.storage_helpers import create_local_location, test_and_enable

pytestmark = pytest.mark.integration

SONGS = [
    {"file": "a.mp3", "title": "Alpha"},
    {"file": "b.mp3", "title": "Bravo"},
    {"file": "c.mp3", "title": "Charlie"},
]


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(common, "RETRY_BASE_S", 0.0)
    background.invalidate()


@pytest.fixture
def disk(admin: ApiClient, music_base: Path) -> dict[str, Any]:
    """A second local folder, tested and enabled: the destination of the jobs here."""
    folder = music_base / f"dest-{uuid.uuid4().hex[:8]}"
    folder.mkdir()
    made = create_local_location(admin, str(folder), name=f"Disk {uuid.uuid4().hex[:6]}")
    test_and_enable(admin, made["id"])
    return {"id": made["id"], "path": folder}


def settings(admin: ApiClient, **values: Any) -> dict[str, Any]:
    """``PUT /settings/storage_background`` (merged into the current values)."""
    current = admin.get("/api/v1/settings/storage_background").json()
    r = admin.put("/api/v1/settings/storage_background", json={**current, **values})
    assert r.status_code == 200, r.text
    background.invalidate()
    return dict(r.json())


def start_replication(admin: ApiClient, body: dict[str, Any]) -> uuid.UUID:
    r = admin.post(f"{API}/replications", json=body)
    assert r.status_code == 201, r.text
    job_id = uuid.UUID(r.json()["id"])
    replication.estimate(job_id)
    assert admin.post(f"{API}/replications/{job_id}/start").status_code == 200
    return job_id


def job(db: Session, job_id: uuid.UUID) -> StorageReplicationJob:
    db.expire_all()
    found = db.get(StorageReplicationJob, job_id)
    assert found is not None
    return found


def _clock(delta_h: int) -> str:
    return (utcnow() + timedelta(hours=delta_h)).strftime("%H:00")


# --- music videos -------------------------------------------------------------------------------------------------


@pytest.fixture
def video_folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, db: Session) -> Path:
    folder = tmp_path / "videos"
    folder.mkdir()
    monkeypatch.setattr(get_settings(), "videos_dir", folder)
    monkeypatch.setattr(video_media, "ffprobe", lambda: None)
    monkeypatch.setattr(video_media, "ffmpeg", lambda: None)
    (folder / "Band - Song (Official Video).mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes(4000))
    (folder / "Band - Other (Live).mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes(6000))
    assert videos.scan(db)["added"] == 2
    db.commit()
    return folder


def test_videos_replicate_and_move_verified_without_losing_originals(
    admin: ApiClient, db: Session, disk: dict[str, Any], video_folder: Path, music_base: Path
) -> None:
    done = replicate(admin, db, {"selection": {"kind": "all", "ids": [], "media": ["video"]},
                                 "destination_location_id": disk["id"]})  # fmt: skip
    assert done["state"] == "completed" and done["items_done"] == 2, done
    assert done["selection"]["media"] == ["video"] and done["estimate"]["media"] == {"audio": 0, "video": 2,
                                                                                    "variant": 0}  # fmt: skip
    rows = list(db.scalars(select(MediaAssetLocation).where(MediaAssetLocation.asset_type == "video")))
    assert len(rows) == 2 and all(r.verify_ok and r.checksum_sha256 for r in rows)
    for row in rows:
        video = db.get(VideoFile, row.asset_id)
        assert video is not None and video.storage_location_id is None  # still in the videos folder
        assert (disk["path"] / row.object_key).read_bytes() == (
            video_folder / video.relative_path
        ).read_bytes()
    items = admin.get(f"{API}/replications/{done['id']}/items").json()["items"]
    assert {i["asset_type"] for i in items} == {"video"} and all(i["video"]["title"] for i in items)
    # copying again finds them there
    again = replicate(admin, db, {"selection": {"kind": "all", "ids": [], "media": ["video"]},
                                  "destination_location_id": disk["id"]}, run=False)  # fmt: skip
    assert again["items_total"] == 0 and again["estimate"]["already_there"] == 2

    # moving a video out of the videos folder needs "delete the old copies" (a copy left there would come back)
    r = admin.post(f"{API}/migrations", json={"selection": {"kind": "all", "ids": [], "media": ["video"]},
                                              "destination_location_id": disk["id"]})  # fmt: skip
    kept = uuid.UUID(r.json()["id"])
    migration.estimate(kept)
    admin.post(f"{API}/migrations/{kept}/start")
    migration.run(kept)
    skipped = admin.get(f"{API}/migrations/{kept}/items").json()["items"]
    assert {i["state"] for i in skipped} == {"skipped"} and "videos folder" in skipped[0]["error"]
    assert len(list(video_folder.iterdir())) == 2

    r = admin.post(f"{API}/migrations", json={"selection": {"kind": "all", "ids": [], "media": ["video"]},
                                              "destination_location_id": disk["id"], "delete_source": True})  # fmt: skip
    moved = uuid.UUID(r.json()["id"])
    migration.estimate(moved)
    admin.post(f"{API}/migrations/{moved}/start")
    assert migration.run(moved) == "completed"
    db.expire_all()
    on_disk = list(db.scalars(select(VideoFile)))
    assert all(v.storage_location_id == uuid.UUID(disk["id"]) for v in on_disk)
    assert (
        list(video_folder.iterdir()) == []
    )  # deleted only because the job said so, after the copy was verified
    for video in on_disk:
        assert (disk["path"] / video.relative_path).is_file()  # the verified replica became the file

    # between two locations the original stays as a secondary copy, and a rollback puts it back
    other = music_base / f"other-{uuid.uuid4().hex[:6]}"
    other.mkdir()
    second = create_local_location(admin, str(other), name="Other disk")
    test_and_enable(admin, second["id"])
    r = admin.post(f"{API}/migrations", json={"selection": {"kind": "locations", "ids": [disk["id"]], "media": ["video"]},
                                              "destination_location_id": second["id"]})  # fmt: skip
    across = uuid.UUID(r.json()["id"])
    migration.estimate(across)
    admin.post(f"{API}/migrations/{across}/start")
    assert migration.run(across) == "completed"
    db.expire_all()
    assert all(v.storage_location_id == uuid.UUID(second["id"]) for v in db.scalars(select(VideoFile)))
    old = list(db.scalars(select(MediaAssetLocation).where(MediaAssetLocation.asset_type == "video",
                                                           MediaAssetLocation.location_id == uuid.UUID(disk["id"]),
                                                           MediaAssetLocation.state == "present")))  # fmt: skip
    assert len(old) == 2 and all(r.role == "secondary" for r in old)
    assert admin.post(f"{API}/migrations/{across}/rollback").status_code == 200
    migration.run_rollback(across)
    db.expire_all()
    assert all(v.storage_location_id == uuid.UUID(disk["id"]) for v in db.scalars(select(VideoFile)))
    assert all((disk["path"] / v.relative_path).is_file() for v in db.scalars(select(VideoFile)))


def test_video_rules_replicate_new_videos(admin: ApiClient, db: Session, disk: dict[str, Any],
                                          video_folder: Path) -> None:  # fmt: skip
    r = admin.post(f"{API}/rules", json={"name": "Videos too", "action": "replicate", "content_type": "video",
                                         "location_id": disk["id"], "schedule": "on_import"})  # fmt: skip
    assert r.status_code == 201, r.text
    bad = admin.post(f"{API}/rules", json={"name": "No", "action": "replicate", "content_type": "video",
                                           "location_id": disk["id"], "schedule": "daily",
                                           "conditions": {"field": "lossless", "op": "eq", "value": True}})  # fmt: skip
    assert bad.status_code == 422
    preview = admin.post(f"{API}/rules/preview", json={"rule_id": r.json()["id"]}).json()
    assert preview["matches"] == 2 and preview["sample"][0]["from"]["name"] == "Videos folder"
    (video_folder / "Band - New (Official Video).mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + bytes(100))
    assert videos.scan(db)["added"] == 1
    db.commit()
    open_job = db.scalar(select(StorageReplicationJob).where(StorageReplicationJob.trigger == "on_import"))
    assert open_job is not None and open_job.items_total == 1 and open_job.selection["media"] == ["video"]
    item = db.scalar(select(StorageJobItem).where(StorageJobItem.replication_job_id == open_job.id))
    assert item is not None and item.asset_type == "video" and item.source_location_id is None


# --- scans, verified copies, identical content --------------------------------------------------------------------


def test_scanned_files_follow_on_import_rules(admin: ApiClient, db: Session, music_dir: Path,
                                              disk: dict[str, Any]) -> None:  # fmt: skip
    root = library(admin, db, music_dir / "lib", SONGS[:1])
    r = admin.post(f"{API}/rules", json={"name": "Copy new music", "action": "replicate", "content_type": "audio",
                                         "location_id": disk["id"], "schedule": "on_import"})  # fmt: skip
    assert r.status_code == 201, r.text
    make_mp3(music_dir / "lib" / "new.mp3", title="New one")
    scan_row, _ = scanner.request_scan(
        db, root_id=root.id, kind="incremental", trigger="manual", enqueue=False
    )
    db.commit()
    assert scanner.run_scan(scan_row.id) == "completed"
    db.expire_all()
    new = next(a for a in files(db, root) if a.relative_path == "new.mp3")
    open_job = db.scalar(select(StorageReplicationJob).where(StorageReplicationJob.trigger == "on_import"))
    assert open_job is not None and open_job.items_total == 1  # only the new file, not the one already there
    item = db.scalar(select(StorageJobItem).where(StorageJobItem.replication_job_id == open_job.id))
    assert item is not None and item.asset_id == new.id


def test_failed_copies_are_replaced_and_identical_content_is_skipped(
    admin: ApiClient, db: Session, music_dir: Path, disk: dict[str, Any]
) -> None:
    root = library(admin, db, music_dir / "lib", SONGS[:2])
    selection = {"kind": "library_roots", "ids": [str(root.id)]}
    assert (
        replicate(admin, db, {"selection": selection, "destination_location_id": disk["id"]})["items_done"]
        == 2
    )
    a, _b = files(db, root)
    copy = db.scalar(select(MediaAssetLocation).where(MediaAssetLocation.asset_id == a.id))
    assert copy is not None
    old_key = copy.object_key
    copy.verify_ok = False  # an integrity check failed
    db.commit()
    again = replicate(admin, db, {"selection": selection, "destination_location_id": disk["id"]})
    assert again["items_done"] == 1 and again["estimate"]["already_there"] == 1, again
    db.expire_all()
    copy = db.scalar(select(MediaAssetLocation).where(MediaAssetLocation.asset_id == a.id))
    assert copy is not None and copy.verify_ok is True and copy.object_key != old_key
    assert (disk["path"] / copy.object_key).is_file() and not (disk["path"] / old_key).exists()
    assert (Path(root.path) / a.relative_path).is_file()  # the original is never touched

    # a file with the same content as one that's there already (verified) isn't copied again
    (Path(root.path) / "a-again.mp3").write_bytes((Path(root.path) / a.relative_path).read_bytes())
    scan_row, _ = scanner.request_scan(
        db, root_id=root.id, kind="incremental", trigger="manual", enqueue=False
    )
    db.commit()
    scanner.run_scan(scan_row.id)
    db.expire_all()
    twin = next(f for f in files(db, root) if f.relative_path == "a-again.mp3")
    original = next(f for f in files(db, root) if f.relative_path == a.relative_path)
    digest = b"\x01" * 32
    original.content_hash = twin.content_hash = digest
    db.commit()
    third = replicate(admin, db, {"selection": selection, "destination_location_id": disk["id"]}, run=False)
    assert third["items_total"] == 0 and third["estimate"]["identical"] == 1, third["estimate"]


# --- rule runs past the cap ---------------------------------------------------------------------------------------


def test_rule_runs_continue_past_the_cap(admin: ApiClient, db: Session, music_dir: Path, disk: dict[str, Any],
                                         monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    monkeypatch.setattr(tiering, "MAX_RULE_ITEMS", 1)
    library(admin, db, music_dir / "lib", SONGS)
    r = admin.post(f"{API}/rules", json={"name": "Everything", "action": "replicate", "content_type": "audio",
                                         "location_id": disk["id"], "schedule": "weekly"})  # fmt: skip
    assert r.status_code == 201, r.text
    assert tiering.run_due() == 1
    seen: list[uuid.UUID] = []
    for _ in range(5):
        db.expire_all()
        running = db.scalar(select(StorageReplicationJob).where(StorageReplicationJob.state == "running",
                                                                StorageReplicationJob.id.not_in(seen or [uuid.uuid4()])))  # fmt: skip
        if running is None:
            break
        seen.append(running.id)
        assert running.items_total == 1
        replication.run(running.id)
    assert len(seen) == 3  # three batches in one go, not one batch a week
    db.expire_all()
    jobs = list(db.scalars(select(StorageReplicationJob).order_by(StorageReplicationJob.created_at)))
    assert [j.estimate["more"] for j in jobs] == [True, True, False]
    assert db.scalar(select(func.count()).select_from(MediaAssetLocation)) == 3


# --- estimates ----------------------------------------------------------------------------------------------------


def test_estimates_include_cost_and_duration(admin: ApiClient, db: Session, music_dir: Path,
                                             disk: dict[str, Any]) -> None:  # fmt: skip
    root = library(admin, db, music_dir / "lib", SONGS[:2])
    r = admin.patch(f"{API}/locations/{disk['id']}", json={"pricing": {
        "currency": "EUR", "per_gb_month": 0.02, "per_gb_ingress": 0.01, "per_1k_class_a": 0.005,
        "per_1k_class_b": 0.0004, "minimum_storage_days": 30}})  # fmt: skip
    assert r.status_code == 200, r.text
    settings(admin, enabled=True, kinds={"replication": {"mbps": 8}})
    made = admin.post(f"{API}/replications", json={"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                                                   "destination_location_id": disk["id"]}).json()  # fmt: skip
    replication.estimate(uuid.UUID(made["id"]))
    estimate = admin.get(f"{API}/replications/{made['id']}").json()["estimate"]
    total = estimate["bytes"]
    cost = estimate["cost"]
    assert cost["estimated"] is True and cost["currency"] == "EUR"
    assert (
        cost["requests_class_a"] == 2 and cost["requests_class_b"] == 4
    )  # one upload and two checks per file
    assert cost["upload"] == pytest.approx(total / 1024**3 * 0.01, abs=1e-6)
    assert cost["storage_per_month"] == pytest.approx(total / 1024**3 * 0.02, abs=1e-6)
    assert any("30 days" in n for n in cost["notes"])
    assert estimate["rate_mbps"] == 8 and estimate["duration_s"] == int(total * 8 / 8_000_000) + 1
    # without a limit there's no duration; without prices no cost
    settings(admin, enabled=False)
    admin.patch(f"{API}/locations/{disk['id']}", json={"pricing": {}})
    made = admin.post(f"{API}/replications", json={"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                                                   "destination_location_id": disk["id"]}).json()  # fmt: skip
    replication.estimate(uuid.UUID(made["id"]))
    estimate = admin.get(f"{API}/replications/{made['id']}").json()["estimate"]
    assert estimate["cost"] is None and estimate["duration_s"] is None


def test_jobs_can_wait_for_the_next_billing_period(admin: ApiClient, db: Session, music_dir: Path,
                                                   disk: dict[str, Any]) -> None:  # fmt: skip
    root = library(admin, db, music_dir / "lib", SONGS[:1])
    made = admin.post(f"{API}/replications", json={"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                                                   "destination_location_id": disk["id"],
                                                   "defer_to_next_billing_period": True}).json()  # fmt: skip
    first = (utcnow().date().replace(day=1) + timedelta(days=32)).replace(day=1)
    assert made["schedule_at"].startswith(first.isoformat())
    replication.estimate(uuid.UUID(made["id"]))
    assert job(db, uuid.UUID(made["id"])).state == "scheduled"
    r = admin.post(f"{API}/replications", json={"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                                                "destination_location_id": disk["id"], "schedule_at": utcnow().isoformat(),
                                                "defer_to_next_billing_period": True})  # fmt: skip
    assert r.status_code == 422


# --- the bandwidth bucket -----------------------------------------------------------------------------------------


def test_the_bandwidth_bucket_is_shared_and_paces_transfers(monkeypatch: pytest.MonkeyPatch) -> None:
    waits: list[float] = []
    monkeypatch.setattr(background, "_sleep", waits.append)
    lim = background.Limits(rates={"replication": 1000.0}, total=None)
    assert background.consume("replication", 500, lim) == 0  # within the one-second burst
    second = background.consume("replication", 1000, lim)  # another worker: the same bucket
    assert second == pytest.approx(0.5, abs=0.05) and waits == [second]
    assert background.consume("analysis", 10_000, lim) == 0  # another kind without its own limit
    total = background.Limits(rates={}, total=2000.0)
    background.consume("analysis", 2000, total)
    assert background.consume("scanning", 2000, total) == pytest.approx(1.0, abs=0.05)  # the total is shared
    assert background.consume(None, 10_000, total) == 0  # not background work

    # adapters pace streams chunk by chunk inside background.transfer(kind)
    class Inner:
        kind, capabilities, provider_id, read_only = "s3", frozenset(), None, False

        def open(self, key: str, *, start: int = 0, end: int | None = None) -> ReadStream:
            return ReadStream(iter([b"x" * 1500, b"x" * 1500]), content_length=3000, total_size=3000)

    waits.clear()
    get_redis().delete("storage:bg:bucket:replication")
    adapter = registry.InstrumentedAdapter(Inner(), location_id=None,  # type: ignore[arg-type]
                                           transfer_limits=background.Limits(rates={"replication": 1000.0}))  # fmt: skip
    with background.transfer("replication"):
        stream = adapter.open("key")
    assert b"".join(stream) == b"x" * 3000
    stream.close()
    # 3000 bytes at 1000/s with one second free: the last chunk waits until two seconds from now (the clock doesn't
    # move while the sleeps are recorded)
    assert len(waits) == 2 and waits[-1] == pytest.approx(2.0, abs=0.1)
    foreground = registry.InstrumentedAdapter(Inner(), location_id=None, foreground=True,  # type: ignore[arg-type]
                                              transfer_limits=background.Limits(rates={"replication": 1.0}))  # fmt: skip
    waits.clear()
    with background.transfer("replication"):
        assert b"".join(foreground.open("key")) == b"x" * 3000
    assert waits == []  # playback is never limited


def test_hard_limits_give_up_with_background_busy(monkeypatch: pytest.MonkeyPatch) -> None:
    class Inner:
        kind, capabilities, provider_id, read_only = "s3", frozenset(), None, False

        def head(self, key: str) -> Any:
            return None

    location_id = uuid.uuid4()
    monkeypatch.setattr(background, "HARD_WAIT_S", 0.0)
    monkeypatch.setattr(registry, "_sleep", lambda s: None)
    # another worker holds the only slot (taken a second ago, so it ranks first whatever the clock's resolution)
    get_redis().zadd(f"storage:conc:{location_id}", {"someone": time.time() - 1})
    soft = registry.InstrumentedAdapter(Inner(), location_id=location_id, max_concurrency=1)  # type: ignore[arg-type]
    monkeypatch.setattr(registry, "WAIT_FOR_SLOT_S", 0.0)
    monkeypatch.setattr(registry.health, "check", lambda location_id: None)
    with background.transfer("replication"):
        soft.head("k")  # the manager is off: after the wait it goes ahead, as before
        hard = registry.InstrumentedAdapter(Inner(), location_id=location_id, max_concurrency=1,  # type: ignore[arg-type]
                                            transfer_limits=background.Limits())  # fmt: skip
        with pytest.raises(background.BackgroundBusy):
            hard.head("k")
    hard.head("k")  # outside background work it isn't hard


# --- jobs per kind, windows, remote streams, pauses ---------------------------------------------------------------


def test_max_jobs_per_kind_is_enforced_when_claiming(admin: ApiClient, db: Session, music_dir: Path,
                                                     disk: dict[str, Any], dispatched: list[Any]) -> None:  # fmt: skip
    root = library(admin, db, music_dir / "lib", SONGS[:2])
    settings(admin, enabled=True, kinds={"replication": {"max_jobs": 1}})
    a, b = files(db, root)
    first = start_replication(admin, {"selection": {"kind": "tracks", "ids": [str(a.track_id)]},
                                      "destination_location_id": disk["id"]})  # fmt: skip
    second = start_replication(admin, {"selection": {"kind": "tracks", "ids": [str(b.track_id)]},
                                       "destination_location_id": disk["id"]})  # fmt: skip
    assert common.claim(db, common.REPLICATION, first, "worker-a")  # another worker holds the first job
    db.commit()
    assert replication.run(second, "worker-b") == "waiting"
    waiting = job(db, second)
    assert waiting.state == "running" and waiting.worker_id is None
    assert waiting.error is not None and waiting.error.startswith(background.WAIT_PREFIX)
    assert "at most 1" in waiting.error
    status = admin.get(f"{API}/background").json()
    assert status["waiting_jobs"] == 1
    dispatched.clear()
    assert replication.run(first, "worker-a") == "completed"
    assert ("storage.replication_run", {"job_id": str(second)}) in dispatched  # woken when the slot freed
    assert replication.run(second, "worker-b") == "completed"
    assert job(db, second).error is None


def test_transfer_windows_pause_and_resume_jobs(admin: ApiClient, db: Session, music_dir: Path,
                                                disk: dict[str, Any]) -> None:  # fmt: skip
    root = library(admin, db, music_dir / "lib", SONGS[:2])
    settings(admin, enabled=True, kinds={"replication": {"window_start": _clock(2), "window_end": _clock(3)}})
    job_id = start_replication(admin, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                                       "destination_location_id": disk["id"]})  # fmt: skip
    assert replication.run(job_id) == "paused"
    paused = job(db, job_id)
    assert paused.state == "paused" and paused.items_done == 0
    assert paused.error == f"Waiting: Library replication runs between {_clock(2)} and {_clock(3)} (UTC)."
    assert db.scalar(select(func.count()).select_from(Notification).where(
        Notification.title == "Storage replication paused")) == 0  # an expected wait: nobody is notified  # fmt: skip
    kinds = {k["kind"]: k for k in admin.get(f"{API}/background").json()["kinds"]}
    assert kinds["replication"]["blocked"] == paused.error and kinds["replication"]["in_window"] is False
    assert background.resume_waiting(db) == 0
    settings(
        admin, enabled=True, kinds={"replication": {"window_start": _clock(-1), "window_end": _clock(1)}}
    )
    assert background.resume_waiting(db) == 1
    db.commit()
    assert job(db, job_id).state == "running"
    assert replication.run(job_id) == "completed"
    # windows past midnight
    limits = background.TransferLimits(window_start="22:00", window_end="06:00")
    day = utcnow().replace(hour=23, minute=30)
    assert background.in_window(limits, day, "UTC") and not background.in_window(
        limits, day.replace(hour=12), "UTC"
    )
    assert admin.put("/api/v1/settings/storage_background", json={
        "enabled": True, "kinds": {"replication": {"window_start": "22:00"}}}).status_code == 422  # fmt: skip


@pytest.fixture
def streams(monkeypatch: pytest.MonkeyPatch) -> dict[str, int]:
    """A stand-in for the active streams registry (enforcement's ``services/storage/streams.py``)."""
    state = {"remote": 0}
    module = types.ModuleType("sonara.services.storage.streams")
    module.active_streams = lambda *, remote_only=False: state["remote"]  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "sonara.services.storage.streams", module)
    return state


def test_jobs_wait_while_remote_streams_are_active(admin: ApiClient, db: Session, music_dir: Path,
                                                   disk: dict[str, Any], streams: dict[str, int]) -> None:  # fmt: skip
    root = library(admin, db, music_dir / "lib", SONGS[:2])
    settings(admin, enabled=True, kinds={"replication": {"pause_during_remote_streams": True}})
    streams["remote"] = 2
    job_id = start_replication(admin, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                                       "destination_location_id": disk["id"]})  # fmt: skip
    assert replication.run(job_id) == "paused"
    assert "streams from outside the home network" in (job(db, job_id).error or "")
    assert admin.get(f"{API}/background").json()["remote_streams"] == 2
    assert background.resume_waiting(db) == 0
    streams["remote"] = 0
    assert background.resume_waiting(db) == 1
    db.commit()
    assert replication.run(job_id) == "completed"


def test_pauses_by_people_hold_jobs_and_scans_until_resumed(
    admin: ApiClient, db: Session, music_dir: Path, disk: dict[str, Any]
) -> None:
    root = library(admin, db, music_dir / "lib", SONGS[:1])
    r = admin.post(f"{API}/background/pause", json={"kinds": ["replication"], "until_next_billing_period": True,
                                                    "reason": "Monthly budget"})  # fmt: skip
    assert r.status_code == 200, r.text
    pause = r.json()["pauses"][0]
    assert pause["kind"] == "replication" and pause["reason"] == "Monthly budget" and pause["until"]
    job_id = start_replication(admin, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                                       "destination_location_id": disk["id"]})  # fmt: skip
    assert replication.run(job_id) == "paused"
    assert "paused until" in (job(db, job_id).error or "") and "Monthly budget" in (
        job(db, job_id).error or ""
    )
    # pauses work with the manager switched off; other kinds aren't held
    assert background.blocked_reason(db, "analysis") is None
    r = admin.post(f"{API}/background/resume", json={"kinds": ["replication"]})
    assert r.status_code == 200 and r.json() == {"resumed": 1}
    db.commit()
    assert replication.run(job_id) == "completed"
    assert admin.post(f"{API}/background/pause", json={"until": utcnow().isoformat(),
                                                       "until_next_billing_period": True}).status_code == 422  # fmt: skip


def test_remote_scans_honour_background_restrictions(admin: ApiClient, db: Session, moto_s3: str) -> None:
    from tests.storage_helpers import s3_location

    made = s3_location(admin, moto_s3, prefix="music", requests_per_second=1000)
    r = admin.post("/api/v1/library/roots", json={"name": "Cloud", "storage_location_id": made["location"]["id"],
                                                  "enabled": False})  # fmt: skip
    assert r.status_code == 201, r.text
    root_id = uuid.UUID(r.json()["id"])
    location = db.get(StorageLocation, uuid.UUID(made["location"]["id"]))
    assert location is not None
    location.background_restricted, location.restricted_reason = True, "Background work is paused: costs."
    db.commit()
    scan_row, _ = scanner.request_scan(db, root_id=root_id, kind="full", trigger="manual", enqueue=False)
    db.commit()
    assert scanner.run_scan(scan_row.id) == "completed"
    db.expire_all()
    row = db.get(LibraryScan, scan_row.id)
    assert row is not None and row.errors == 1 and "waits" in row.error_samples[0]["error"]
    assert row.files_seen == 0 and row.files_missing == 0  # nothing was read, nothing marked missing
    location = db.get(StorageLocation, uuid.UUID(made["location"]["id"]))
    assert location is not None
    location.background_restricted = False
    db.commit()
    background.pause(db, ["scanning"], until=None, reason="maintenance")
    db.commit()
    scan_row, _ = scanner.request_scan(db, root_id=root_id, kind="full", trigger="manual", enqueue=False)
    db.commit()
    scanner.run_scan(scan_row.id)
    db.expire_all()
    row = db.get(LibraryScan, scan_row.id)
    assert row is not None and "maintenance" in row.error_samples[0]["error"]
    background.resume(db, None)
    db.commit()
    scan_row, _ = scanner.request_scan(db, root_id=root_id, kind="full", trigger="manual", enqueue=False)
    db.commit()
    scanner.run_scan(scan_row.id)
    db.expire_all()
    row = db.get(LibraryScan, scan_row.id)
    assert row is not None and row.errors == 0


def test_settings_are_off_by_default_and_validated(admin: ApiClient, db: Session) -> None:
    current = admin.get("/api/v1/settings/storage_background").json()
    assert current == {"enabled": False, "timezone": "UTC", "total_mbps": None, "kinds": {}}
    assert background.limits(db) is None and background.blocked_reason(db, "replication") is None
    for bad in (
        {"timezone": "Mars/Base"},
        {"kinds": {"replication": {"mbps": 0}}},
        {"kinds": {"replication": {"window_start": "25:00", "window_end": "06:00"}}},
        {"kinds": {"nope": {}}},
    ):
        assert admin.put("/api/v1/settings/storage_background", json={**current, **bad}).status_code == 422, (
            bad
        )
    status = admin.get(f"{API}/background").json()
    assert status["enabled"] is False and status["remote_streams"] is None and status["waiting_jobs"] == 0
    assert {k["kind"] for k in status["kinds"]} == set(background.KINDS)
    assert {k["kind"]: k["options"] for k in status["kinds"]}["metadata"] == ["mbps"]
