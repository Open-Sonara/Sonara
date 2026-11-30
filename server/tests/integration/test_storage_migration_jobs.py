"""Sonara Storage migrations: local → S3, S3 → S3 (server-side copy) and S3 → local keep track and file ids,
playlists, likes and history; failures never delete the source or change the reference; delete_source; pause,
resume, cancel and rollback; estimates."""

from __future__ import annotations

import hashlib
import shutil
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    AuditLog,
    Favorite,
    LibraryRoot,
    ListeningEvent,
    MediaAssetLocation,
    Notification,
    PlaylistEntry,
    StorageJobItem,
    StorageLocation,
    StorageMigrationJob,
    Track,
    User,
)
from sonara.services import activity
from sonara.services.storage import media, objects
from sonara.services.storage.jobs import common, migration
from sonara.services.storage.s3 import S3Adapter
from tests.helpers import complete_setup
from tests.integration.storage_jobs_helpers import (
    API,
    files,
    items,
    library,
    location,
    migrate,
    replicate,
    track_of,
)
from tests.storage_helpers import create_local_location, create_s3_provider, s3_client, s3_location

pytestmark = pytest.mark.integration

SONGS = [{"file": "a.mp3", "title": "Alpha", "artist": "Arc"}, {"file": "b.mp3", "title": "Bravo", "artist": "Arc"},
         {"file": "c.mp3", "title": "Charlie", "artist": "Cove"}]  # fmt: skip


@pytest.fixture
def admin(client: TestClient) -> Any:
    return complete_setup(client)


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(common, "RETRY_BASE_S", 0.0)  # retries without the pause between attempts


def _keys(endpoint: str, bucket: str) -> dict[str, bytes]:
    client = s3_client(endpoint)
    listed = client.list_objects_v2(Bucket=bucket).get("Contents", [])
    return {o["Key"]: client.get_object(Bucket=bucket, Key=o["Key"])["Body"].read() for o in listed}


def _user_id(admin: Any) -> uuid.UUID:
    me = admin.get("/api/v1/auth/me").json()
    return uuid.UUID(me.get("user", me)["id"])


def test_local_to_s3_keeps_identity_playlists_likes_and_history(
    admin: Any, moto_s3: str, db: Session, music_dir: Path, tmp_path: Path
) -> None:
    root = library(admin, db, music_dir / "lib", SONGS)
    before = {a.id: (a.track_id, (Path(root.path) / a.relative_path).read_bytes()) for a in files(db, root)}
    first = files(db, root)[0]
    track = track_of(db, first)
    user_id = _user_id(admin)
    playlist = admin.post("/api/v1/playlists", json={"name": "Road"}).json()
    r = admin.post(f"/api/v1/playlists/{playlist['id']}/tracks", json={"track_ids": [str(track.id)]})
    assert r.status_code in (200, 201), r.text
    db.add_all([Favorite(user_id=user_id, entity_type="track", entity_id=track.id),
                ListeningEvent(user_id=user_id, track_id=track.id, client_event_id="e1", started_at=utcnow(),
                               played_ms=1000, counted=True)])  # fmt: skip
    db.commit()
    made = s3_location(admin, moto_s3, prefix="moved")
    tracks_before = db.scalar(select(func.count()).select_from(Track))

    job = migrate(admin, db, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                              "destination_location_id": made["location"]["id"], "name": "To the cloud"})  # fmt: skip
    assert job["state"] == "completed", job
    assert (job["items_total"], job["items_done"], job["items_failed"]) == (3, 3, 0)
    assert job["bytes_done"] == job["bytes_total"] > 0
    assert job["estimate"]["destination"]["ok"] and job["estimate"]["items"] == 3
    assert {s["track"]["title"] for s in job["estimate"]["sample"]} == {"Alpha", "Bravo", "Charlie"}

    db.expire_all()
    moved = list(db.scalars(select(AudioFile).where(AudioFile.id.in_(before))))
    new_root = db.get(LibraryRoot, moved[0].library_root_id)
    assert new_root is not None and media.is_remote_root(new_root) and new_root.managed
    assert str(new_root.storage_location_id) == made["location"]["id"]
    assert location(db, made["location"]["id"]).purpose == "library"
    stored = _keys(moto_s3, made["bucket"])
    for audio in moved:
        assert audio.library_root_id == new_root.id and audio.track_id == before[audio.id][0]  # same ids
        assert stored[f"moved/{audio.relative_path}"] == before[audio.id][1]
        assert audio.content_hash == hashlib.sha256(before[audio.id][1]).digest()
        with media.local_file(db, audio, purpose="read") as path:  # streams from the new location
            assert path.read_bytes() == before[audio.id][1]
        old = db.scalar(select(MediaAssetLocation).where(MediaAssetLocation.asset_id == audio.id))
        assert old is not None and old.role == "secondary" and old.state == "present"
        assert old.location_id == root.storage_location_id
        assert (Path(root.path) / old.object_key).is_file()  # the original stays (delete_source was off)
    assert db.scalar(select(func.count()).select_from(Track)) == tracks_before
    assert (
        db.scalar(select(func.count()).select_from(PlaylistEntry).where(PlaylistEntry.track_id == track.id))
        == 1
    )
    assert db.scalar(select(func.count()).select_from(Favorite).where(Favorite.entity_id == track.id)) == 1
    assert (
        db.scalar(select(func.count()).select_from(ListeningEvent).where(ListeningEvent.track_id == track.id))
        == 1
    )
    assert admin.get(f"/api/v1/playlists/{playlist['id']}").status_code == 200
    done = items(admin, "migrations", job["id"])
    assert {i["state"] for i in done} == {"done"} and all(
        i["dest"]["id"] == made["location"]["id"] for i in done
    )
    assert db.scalar(select(Notification).where(Notification.title == "Migration finished")) is not None
    # a later scan of the old library doesn't index the originals as new files
    from sonara.services.library import scanner

    scan, _ = scanner.request_scan(db, root_id=root.id, kind="full", trigger="manual", requested_by=None)
    db.commit()
    scanner.run_scan(scan.id)
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(AudioFile)) == 3


def test_s3_to_s3_uses_server_side_copy_and_s3_to_local(
    admin: Any, moto_s3: str, db: Session, music_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = library(admin, db, music_dir / "lib", SONGS[:2])
    provider = create_s3_provider(admin, moto_s3)
    hot = s3_location(admin, moto_s3, provider=provider, prefix="hot")
    cold = s3_location(admin, moto_s3, provider=provider, prefix="cold")
    contents = {a.id: (Path(root.path) / a.relative_path).read_bytes() for a in files(db, root)}
    job = migrate(admin, db, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                              "destination_location_id": hot["location"]["id"], "delete_source": True})  # fmt: skip
    assert job["state"] == "completed"
    assert not list(Path(root.path).glob("*.mp3"))  # deleted after verification
    assert db.scalar(select(func.count()).select_from(MediaAssetLocation)) == 0  # no original left to record

    server_side: list[str] = []
    real_copy = S3Adapter.copy

    def spy(self: S3Adapter, src_key: str, dest_key: str, *, src: Any = None) -> Any:
        server_side.append(dest_key)
        return real_copy(self, src_key, dest_key, src=src)

    monkeypatch.setattr(S3Adapter, "copy", spy)
    job = migrate(admin, db, {"selection": {"kind": "locations", "ids": [hot["location"]["id"]]},
                              "destination_location_id": cold["location"]["id"]})  # fmt: skip
    assert job["state"] == "completed" and len(server_side) == 2
    cold_keys = _keys(moto_s3, cold["bucket"])
    for audio_id, data in contents.items():
        audio = db.get(AudioFile, audio_id)
        assert audio is not None and cold_keys[f"cold/{audio.relative_path}"] == data

    folder = music_dir / "back-home"
    folder.mkdir()
    home = create_local_location(admin, str(folder))
    admin.post(f"{API}/locations/{home['id']}/test")
    assert admin.post(f"{API}/locations/{home['id']}/enable").status_code == 200
    job = migrate(admin, db, {"selection": {"kind": "tracks", "ids": [str(db.get(AudioFile, a).track_id)  # type: ignore[union-attr]
                                                                      for a in contents]},
                              "destination_location_id": home["id"]})  # fmt: skip
    assert job["state"] == "completed", job
    db.expire_all()
    for audio_id, data in contents.items():
        audio = db.get(AudioFile, audio_id)
        assert audio is not None
        assert (
            audio.library_root.path == str(folder.resolve())
            and (folder / audio.relative_path).read_bytes() == data
        )
        with media.local_file(db, audio, purpose="read") as path:
            assert path == folder.resolve() / audio.relative_path


def test_failures_never_delete_the_source_or_move_the_reference(
    admin: Any, moto_s3: str, db: Session, music_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = library(admin, db, music_dir / "lib", SONGS[:2])
    made = s3_location(admin, moto_s3)
    before = {a.id: (a.library_root_id, a.relative_path) for a in files(db, root)}

    def explode(*args: Any) -> None:
        raise RuntimeError("injected after the copy, before the switch")

    monkeypatch.setattr(migration, "_before_switch", explode)
    job = migrate(admin, db, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                              "destination_location_id": made["location"]["id"], "delete_source": True})  # fmt: skip
    assert job["state"] == "failed" and job["items_failed"] == 2
    assert all("Unexpected error" in (i["error"] or "") for i in items(admin, "migrations", job["id"]))
    db.expire_all()
    assert {a.id: (a.library_root_id, a.relative_path) for a in files(db, root)} == before
    assert len(list(Path(root.path).glob("*.mp3"))) == 2
    assert _keys(moto_s3, made["bucket"]) == {}  # the copies it made were removed
    monkeypatch.undo()
    monkeypatch.setattr(common, "RETRY_BASE_S", 0.0)

    real = objects.readback_sha256
    destination_id = uuid.UUID(made["location"]["id"])

    def corrupt(adapter: Any, key: str) -> tuple[bytes, int]:
        digest, size = real(adapter, key)
        return (b"\0" * 32, size) if adapter.location_id == destination_id else (digest, size)

    monkeypatch.setattr(objects, "readback_sha256", corrupt)
    job = migrate(admin, db, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                              "destination_location_id": made["location"]["id"], "delete_source": True})  # fmt: skip
    assert job["state"] == "failed"
    failed = items(admin, "migrations", job["id"])
    assert all(i["attempts"] == 3 and "SHA-256" in (i["error"] or "") for i in failed)
    assert {a.id: (a.library_root_id, a.relative_path) for a in files(db, root)} == before
    assert len(list(Path(root.path).glob("*.mp3"))) == 2
    assert _keys(moto_s3, made["bucket"]) == {}


def test_delete_source_only_after_verification_and_never_read_only(
    admin: Any, moto_s3: str, db: Session, music_dir: Path
) -> None:
    writable = library(admin, db, music_dir / "rw", SONGS[:1])
    read_only = library(admin, db, music_dir / "ro", SONGS[1:2], managed=False, read_only=True)
    made = s3_location(admin, moto_s3)
    job = migrate(admin, db, {"selection": {"kind": "all"}, "destination_location_id": made["location"]["id"],
                              "delete_source": True})  # fmt: skip
    assert job["state"] == "completed" and job["items_done"] == 2
    assert any("read-only" in p for p in job["estimate"]["problems"])
    assert not (Path(writable.path) / "a.mp3").exists()
    assert (Path(read_only.path) / "b.mp3").is_file()  # read-only sources are never deleted
    db.expire_all()
    kept = db.scalar(
        select(MediaAssetLocation).where(MediaAssetLocation.location_id == read_only.storage_location_id)
    )
    assert kept is not None and kept.state == "present" and kept.object_key == "b.mp3"
    deletes = list(db.scalars(select(AuditLog).where(AuditLog.action == "storage.object.delete")))
    assert [d.details["key"] for d in deletes] == ["a.mp3"]
    notes = [i["error"] for i in items(admin, "migrations", job["id"]) if i["error"]]
    assert notes == [
        f"The original was kept: “{location(db, read_only.storage_location_id).name}” is read-only."
    ]


def test_pause_resume_cancel_and_rollback(
    admin: Any, moto_s3: str, db: Session, music_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = library(admin, db, music_dir / "lib", SONGS)
    made = s3_location(admin, moto_s3)
    body = {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
            "destination_location_id": made["location"]["id"]}  # fmt: skip
    calls = {"n": 0}

    def pause_during_first(db_: Session, job: StorageMigrationJob, item: StorageJobItem) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            from sonara.db.session import session_scope

            with session_scope() as other:
                found = other.get(StorageMigrationJob, job.id)
                assert found is not None and found.worker_id is not None
                common.pause(other, found, actor=None)
                assert found.state == "pausing"

    monkeypatch.setattr(migration, "_before_switch", pause_during_first)
    job = migrate(admin, db, body)
    assert job["state"] == "paused" and job["items_done"] == 1  # stopped after the item in progress
    r = admin.post(f"{API}/migrations/{job['id']}/resume")
    assert r.status_code == 200 and r.json()["state"] == "running"
    migration.run(uuid.UUID(job["id"]))
    job = admin.get(f"{API}/migrations/{job['id']}").json()
    assert job["state"] == "completed" and job["items_done"] == 3 and job["rollbackable"] == 3

    # rollback puts the files back and removes only the copies the migration made
    originals = {
        a.id: (a.relative_path, (Path(root.path) / a.relative_path).read_bytes()) for a in files(db, root)
    }
    assert originals == {}  # everything moved
    r = admin.post(f"{API}/migrations/{job['id']}/rollback")
    assert r.status_code == 200 and r.json()["state"] == "rolling_back"
    assert migration.run_rollback(uuid.UUID(job["id"])) == "rolled_back"
    db.expire_all()
    back = files(db, root)
    assert len(back) == 3 and all((Path(root.path) / a.relative_path).is_file() for a in back)
    assert _keys(moto_s3, made["bucket"]) == {}
    assert db.scalar(select(func.count()).select_from(MediaAssetLocation)) == 0
    assert {i["state"] for i in items(admin, "migrations", job["id"])} == {"rolled_back"}
    assert admin.post(f"{API}/migrations/{job['id']}/rollback").status_code == 409

    # cancel during the first item: the rest are skipped
    calls["n"] = 0

    def cancel_during_first(db_: Session, job: StorageMigrationJob, item: StorageJobItem) -> None:
        calls["n"] += 1
        if calls["n"] == 1:
            from sonara.db.session import session_scope

            with session_scope() as other:
                found = other.get(StorageMigrationJob, job.id)
                assert found is not None
                common.cancel(other, found, actor=None)

    monkeypatch.setattr(migration, "_before_switch", cancel_during_first)
    job = migrate(admin, db, body)
    assert job["state"] == "cancelled" and job["items_done"] == 1 and job["items_skipped"] == 2


def test_rollback_keeps_a_replica_the_migration_used(
    admin: Any, moto_s3: str, db: Session, music_dir: Path
) -> None:
    root = library(admin, db, music_dir / "lib", SONGS[:2])
    made = s3_location(admin, moto_s3)
    first = files(db, root)[0]
    rep = replicate(admin, db, {"selection": {"kind": "tracks", "ids": [str(first.track_id)]},
                                "destination_location_id": made["location"]["id"]})  # fmt: skip
    assert rep["state"] == "completed" and rep["items_done"] == 1
    job = migrate(admin, db, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                              "destination_location_id": made["location"]["id"]})  # fmt: skip
    assert job["state"] == "completed" and job["items_done"] == 2
    assert len(_keys(moto_s3, made["bucket"])) == 2  # the replica was used, not copied again
    assert migration.rollback(db, db.get(StorageMigrationJob, uuid.UUID(job["id"])), actor=None)  # type: ignore[arg-type]
    db.commit()
    migration.run_rollback(uuid.UUID(job["id"]))
    db.expire_all()
    remaining = _keys(moto_s3, made["bucket"])
    assert list(remaining) == [first.relative_path]  # the replica stays; the copy the migration made is gone
    replica = db.scalar(select(MediaAssetLocation).where(MediaAssetLocation.asset_id == first.id))
    assert replica is not None and replica.state == "present" and replica.role == "replica"
    assert len(files(db, root)) == 2


def test_estimates_report_quota_and_free_space(
    admin: Any, moto_s3: str, db: Session, music_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = library(admin, db, music_dir / "lib", SONGS[:2])
    made = s3_location(admin, moto_s3, quota_bytes=1000)
    job = migrate(admin, db, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                              "destination_location_id": made["location"]["id"]}, start=False)  # fmt: skip
    assert job["state"] == "ready" and job["estimate"]["destination"]["ok"] is False
    assert job["estimate"]["destination"]["quota_left"] == 1000
    assert any("quota" in p for p in job["estimate"]["problems"])
    r = admin.post(f"{API}/migrations/{job['id']}/start")
    assert r.status_code == 409 and "quota" in r.json()["error"]["message"]

    folder = music_dir / "small-disk"
    folder.mkdir()
    disk = create_local_location(admin, str(folder))
    admin.post(f"{API}/locations/{disk['id']}/test")
    admin.post(f"{API}/locations/{disk['id']}/enable")
    real = shutil.disk_usage
    monkeypatch.setattr(shutil, "disk_usage", lambda p: real(p)._replace(free=10)
                        if str(p) == str(folder.resolve()) else real(p))  # fmt: skip
    job = migrate(admin, db, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                              "destination_location_id": disk["id"]}, start=False)  # fmt: skip
    assert job["estimate"]["destination"] == {"free_bytes": 10, "quota_left": None, "ok": False}
    assert any("free" in p for p in job["estimate"]["problems"])
    # nothing to do: already there
    job = migrate(admin, db, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                              "destination_location_id": str(root.storage_location_id)}, start=False)  # fmt: skip
    assert job["estimate"]["already_there"] == 2 and job["items_total"] == 0


def test_migration_api_validation_and_activity(
    admin: Any, moto_s3: str, db: Session, music_dir: Path, client: TestClient
) -> None:
    root = library(admin, db, music_dir / "lib", SONGS[:2])
    made = s3_location(admin, moto_s3)
    bad = admin.post(f"{API}/migrations", json={"selection": {"kind": "tracks"},
                                                 "destination_location_id": made["location"]["id"]})  # fmt: skip
    assert bad.status_code == 422
    bad = admin.post(f"{API}/migrations", json={"selection": {"kind": "all", "filters": {"field": "nope", "op": "eq",
                                                                                         "value": 1}},
                                                 "destination_location_id": made["location"]["id"]})  # fmt: skip
    assert bad.status_code == 422
    disabled = s3_location(admin, moto_s3, enable=False)
    r = admin.post(f"{API}/migrations", json={"selection": {"kind": "all"},
                                               "destination_location_id": disabled["location"]["id"]})  # fmt: skip
    assert r.status_code == 409

    job = migrate(admin, db, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                              "destination_location_id": made["location"]["id"]}, run=False)  # fmt: skip
    assert job["state"] == "running"
    stored = db.get(StorageMigrationJob, uuid.UUID(job["id"]))
    assert stored is not None
    stored.worker_id, stored.heartbeat_at, stored.bytes_done = "w1", utcnow(), stored.bytes_total // 2
    db.commit()
    admin_user = db.scalar(select(User).where(User.username == "admin"))
    assert admin_user is not None
    section = next(s for s in activity.summary(db, admin_user)["sections"] if s["key"] == "storage")
    name = made["location"]["name"]
    assert section["running"] == 1 and section["current"] == f"Moving 2 files to {name}"
    assert section["progress"] == pytest.approx(0.5, abs=0.01)
    listing = admin.get(f"{API}/migrations?state=running").json()
    assert [j["id"] for j in listing["items"]] == [job["id"]]
    # a stale worker's job goes to another worker
    stored.heartbeat_at = utcnow() - timedelta(minutes=10)
    db.commit()
    assert common.reconcile(db) == 1
    db.commit()
    db.refresh(stored)
    assert stored.worker_id is None
    from tests.integration.flow_action_helpers import make_user

    user, _ = make_user(admin, client, "lena")
    assert user.get(f"{API}/migrations").status_code == 403


def test_restricted_locations_pause_jobs_until_the_limit_is_lifted(
    admin: Any, moto_s3: str, db: Session, music_dir: Path
) -> None:
    from sonara.services.storage import costs

    root = library(admin, db, music_dir / "lib", SONGS)
    made = s3_location(admin, moto_s3)
    destination = db.get(StorageLocation, uuid.UUID(made["location"]["id"]))
    assert destination is not None
    destination.background_restricted, destination.restricted_reason = True, "Over the daily download limit."
    db.commit()
    body = {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
            "destination_location_id": made["location"]["id"]}  # fmt: skip
    job = migrate(admin, db, body)
    assert job["state"] == "paused" and job["items_done"] == 0
    assert job["error"].startswith(common.RESTRICTED_PREFIX) and "daily download limit" in job["error"]
    assert files(db, root)  # nothing moved
    # the hourly check lifts the restriction (no thresholds are set any more): the job carries on by itself
    db.expire_all()
    destination = db.get(StorageLocation, destination.id)
    assert destination is not None
    assert costs.check_location(db, destination)["changed"] == "lifted"
    db.commit()
    job = admin.get(f"{API}/migrations/{job['id']}").json()
    assert job["state"] == "running" and job["error"] is None
    migration.run(uuid.UUID(job["id"]))
    assert admin.get(f"{API}/migrations/{job['id']}").json()["state"] == "completed"
