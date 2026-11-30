"""Sonara Storage replication (replicas never create tracks; preferred copy; deleting a copy), integrity checks (ok,
mismatch, missing; event and notification), tiering rules and archive restores."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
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
    MediaAssetLocation,
    Notification,
    StorageIntegrityCheck,
    StorageMigrationJob,
    Track,
    UserTrackStatistics,
)
from sonara.services.storage import media, registry
from sonara.services.storage.base import Capability, ObjectInfo, RestoreState
from sonara.services.storage.jobs import common, integrity, migration, restore, tiering
from tests.helpers import complete_setup
from tests.integration.storage_jobs_helpers import API, files, library, location, replicate
from tests.storage_helpers import create_s3_provider, s3_client, s3_location

pytestmark = pytest.mark.integration

SONGS = [{"file": "a.mp3", "title": "Alpha"}, {"file": "b.mp3", "title": "Bravo"}]


@pytest.fixture
def admin(client: TestClient) -> Any:
    return complete_setup(client)


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(common, "RETRY_BASE_S", 0.0)


def _two_providers(admin: Any, endpoint: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """Two buckets on two providers (moto plays both)."""
    return (s3_location(admin, endpoint, provider=create_s3_provider(admin, endpoint, name="Provider A")),
            s3_location(admin, endpoint, provider=create_s3_provider(admin, endpoint, name="Provider B")))  # fmt: skip


def test_replicas_never_create_tracks_and_copies_can_be_managed(
    admin: Any, moto_s3: str, db: Session, music_dir: Path
) -> None:
    root = library(admin, db, music_dir / "lib", SONGS)
    first_bucket, second_bucket = _two_providers(admin, moto_s3)
    counts = (
        db.scalar(select(func.count()).select_from(Track)),
        db.scalar(select(func.count()).select_from(AudioFile)),
    )
    job = replicate(admin, db, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                                "destination_location_id": first_bucket["location"]["id"], "role": "replica"})  # fmt: skip
    assert job["state"] == "completed" and job["items_done"] == 2 and job["role"] == "replica"
    job = replicate(admin, db, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                                "destination_location_id": second_bucket["location"]["id"], "role": "backup"})  # fmt: skip
    assert job["state"] == "completed"
    assert (db.scalar(select(func.count()).select_from(Track)),
            db.scalar(select(func.count()).select_from(AudioFile))) == counts  # fmt: skip
    audio = files(db, root)[0]
    copies = list(db.scalars(select(MediaAssetLocation).where(MediaAssetLocation.asset_id == audio.id)
                             .order_by(MediaAssetLocation.role.desc())))  # fmt: skip
    assert [c.role for c in copies] == ["replica", "backup"] and all(c.checksum_sha256 for c in copies)
    data = (Path(root.path) / audio.relative_path).read_bytes()
    client = s3_client(moto_s3)
    assert client.get_object(Bucket=first_bucket["bucket"], Key=audio.relative_path)["Body"].read() == data
    # an already copied file isn't copied again
    again = replicate(admin, db, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                                  "destination_location_id": first_bucket["location"]["id"]})  # fmt: skip
    assert again["items_total"] == 0 and again["estimate"]["already_there"] == 2

    replica, backup = copies
    replica_id = replica.id
    r = admin.patch(f"{API}/copies/{replica.id}", json={"preferred_for_streaming": True})
    assert r.status_code == 200, r.text
    detail = r.json()
    assert detail["primary"]["role"] == "primary" and detail["availability"] == "available"
    assert {c["id"]: c["preferred"] for c in detail["copies"]} == {
        str(replica.id): True,
        str(backup.id): False,
    }
    admin.patch(f"{API}/copies/{backup.id}", json={"preferred_for_streaming": True})
    db.expire_all()
    assert [c.preferred_for_streaming for c in (db.get(MediaAssetLocation, replica.id),
                                                db.get(MediaAssetLocation, backup.id))] == [False, True]  # type: ignore[union-attr]  # fmt: skip
    assert media.copies(db, audio, purpose="stream")[0].copy_id == backup.id  # preferred first

    assert admin.delete(f"{API}/copies/{replica.id}").status_code == 422  # needs confirm=true
    r = admin.delete(f"{API}/copies/{replica.id}", params={"confirm": "true"})
    assert r.status_code == 204
    db.expire_all()
    assert db.get(MediaAssetLocation, replica_id) is None
    assert "Contents" not in client.list_objects_v2(Bucket=first_bucket["bucket"], Prefix=audio.relative_path)
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "storage.object.delete"))
    assert entry is not None and entry.details["key"] == audio.relative_path
    assert admin.delete(f"{API}/copies/{uuid.uuid4()}", params={"confirm": "true"}).status_code == 404
    # a row that names a library's primary file is never deleted through the copies API
    fake = MediaAssetLocation(asset_type="audio", asset_id=audio.id, location_id=root.storage_location_id,
                              object_key=audio.relative_path, role="secondary", state="present")  # fmt: skip
    db.add(fake)
    db.commit()
    assert admin.delete(f"{API}/copies/{fake.id}", params={"confirm": "true"}).status_code == 409
    assert (Path(root.path) / audio.relative_path).is_file()


def test_integrity_ok_mismatch_missing_with_event_and_notification(
    admin: Any, moto_s3: str, db: Session, music_dir: Path
) -> None:
    root = library(admin, db, music_dir / "lib", SONGS)
    made = s3_location(admin, moto_s3)
    replicate(admin, db, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                          "destination_location_id": made["location"]["id"]})  # fmt: skip
    r = admin.post(f"{API}/integrity/verify", json={"location_id": made["location"]["id"]})
    assert r.status_code == 200 and r.json() == {"queued": 2}
    assert integrity.run_verify(location_id=made["location"]["id"]) == {"ok": 2}
    a, b = files(db, root)
    client = s3_client(moto_s3)
    original = client.get_object(Bucket=made["bucket"], Key=a.relative_path)["Body"].read()
    client.put_object(Bucket=made["bucket"], Key=a.relative_path, Body=bytes(reversed(original)))  # same size
    client.delete_object(Bucket=made["bucket"], Key=b.relative_path)
    assert integrity.run_verify(selection={"kind": "library_roots", "ids": [str(root.id)], "filters": None,
                                           "all_files": False}) == {"ok": 2, "mismatch": 1, "missing": 1}  # fmt: skip
    db.expire_all()
    rows = {c.asset_id: c for c in db.scalars(select(MediaAssetLocation))}
    assert rows[a.id].verify_ok is False and rows[a.id].state == "present"
    assert rows[b.id].verify_ok is False and rows[b.id].state == "missing"
    assert media.copies(db, a, purpose="read")[-1].copy_id == rows[a.id].id  # a failed copy is tried last
    assert len(files(db, root)) == 2 and (Path(root.path) / b.relative_path).is_file()  # nothing deleted
    checks = admin.get(f"{API}/integrity", params={"result": "mismatch"}).json()["items"]
    assert len(checks) == 1 and checks[0]["track"]["title"] == "Alpha" and checks[0]["method"] == "sha256"
    summary = admin.get(f"{API}/integrity/summary").json()
    assert summary["checked_7d"] == 6 and summary["failed_7d"] == 2 and summary["last_checked_at"]
    assert db.scalar(select(func.count()).select_from(Notification).where(
        Notification.title == "A stored file failed its integrity check")) >= 1  # fmt: skip
    section = next(s for s in admin.get("/api/v1/me/activity").json()["sections"] if s["key"] == "storage")
    assert section["attention"] == 2


def test_integrity_event_is_emitted(admin: Any, moto_s3: str, db: Session, music_dir: Path,
                                    monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.services import hooks

    sent: list[tuple[str, dict[str, Any]]] = []
    real = hooks.emit

    def capture(db_: Session, event: str, payload: dict[str, Any], **kw: Any) -> int:
        sent.append((event, payload))
        return real(db_, event, payload, **kw)

    monkeypatch.setattr(hooks, "emit", capture)
    root = library(admin, db, music_dir / "lib", SONGS[:1])
    made = s3_location(admin, moto_s3)
    replicate(admin, db, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                          "destination_location_id": made["location"]["id"]})  # fmt: skip
    audio = files(db, root)[0]
    s3_client(moto_s3).delete_object(Bucket=made["bucket"], Key=audio.relative_path)
    integrity.run_verify(location_id=made["location"]["id"])
    failed = [p for e, p in sent if e == "storage.integrity_failed"]
    assert failed == [{"asset_type": "audio", "asset_id": str(audio.id), "track_id": str(audio.track_id),
                       "location": {"id": made["location"]["id"], "name": made["location"]["name"]},
                       "result": "missing", "detail": "The object isn't there."}]  # fmt: skip
    completed = [p for e, p in sent if e == "storage.replication_completed"]
    assert completed and completed[0]["items_done"] == 1


def test_daily_sample(admin: Any, moto_s3: str, db: Session, music_dir: Path) -> None:
    root = library(admin, db, music_dir / "lib", SONGS)
    assert integrity.daily_sample() == {}  # local-only: nothing to sample
    made = s3_location(admin, moto_s3)
    replicate(admin, db, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                          "destination_location_id": made["location"]["id"]})  # fmt: skip
    assert integrity.daily_sample() == {"ok": 2}
    db.expire_all()
    assert db.scalar(select(func.count()).select_from(StorageIntegrityCheck)) == 2


def test_tiering_moves_files_not_played_lately(
    admin: Any, moto_s3: str, db: Session, music_dir: Path
) -> None:
    root = library(admin, db, music_dir / "lib", SONGS)
    cold = s3_location(admin, moto_s3, tier="cold")
    recent, old = files(db, root)
    me = admin.get("/api/v1/auth/me").json()
    user_id = uuid.UUID(me.get("user", me)["id"])
    db.add_all([UserTrackStatistics(user_id=user_id, track_id=recent.track_id, play_count=3, last_played_at=utcnow()),
                UserTrackStatistics(user_id=user_id, track_id=old.track_id, play_count=1,
                                    last_played_at=utcnow() - timedelta(days=90))])  # fmt: skip
    db.commit()
    r = admin.post(f"{API}/rules", json={
        "name": "Cold storage", "action": "migrate", "content_type": "audio", "schedule": "daily",
        "location_id": cold["location"]["id"],
        "conditions": {"all": [{"field": "last_played_at", "op": "not_in_last", "value": 30 * 86400}]}})  # fmt: skip
    assert r.status_code == 201, r.text
    assert tiering.run_due() == 1
    assert tiering.run_due() == 0  # ran today already
    job = db.scalar(select(StorageMigrationJob))
    assert job is not None and job.trigger == "rule" and job.state == "running" and not job.delete_source
    assert job.items_total == 1 and job.estimate["sample"][0]["track"]["title"] == "Bravo"  # type: ignore[index]
    assert migration.run(job.id) == "completed"
    db.expire_all()
    moved = db.get(AudioFile, old.id)
    assert moved is not None and str(moved.library_root.storage_location_id) == cold["location"]["id"]
    assert moved.track_id == old.track_id
    assert db.get(AudioFile, recent.id).library_root_id == root.id  # type: ignore[union-attr]


def test_restore_states_from_the_provider(admin: Any, moto_s3: str, db: Session, music_dir: Path,
                                          monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    root = library(admin, db, music_dir / "lib", SONGS[:1])
    made = s3_location(admin, moto_s3)
    replicate(admin, db, {"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                          "destination_location_id": made["location"]["id"]})  # fmt: skip
    copy = db.scalar(select(MediaAssetLocation))
    assert copy is not None
    copy.state = "archived"
    db.commit()
    track_id = files(db, root)[0].track_id
    r = admin.post(f"{API}/copies/{copy.id}/restore", json={"days": 3})
    assert (
        r.status_code == 409 and r.json()["error"]["code"] == "not_supported"
    )  # minio declares no archive restore

    adapter_type = type(registry.adapter_for(db, location(db, made["location"]["id"])).inner)
    expires = datetime(2030, 1, 2, tzinfo=UTC)
    states = iter([RestoreState(in_progress=True), RestoreState(in_progress=False, expires_at=expires)])

    def head(self: Any, key: str) -> ObjectInfo:
        state = next(states)
        return ObjectInfo(key=key, size=1, last_modified=utcnow(), storage_class="GLACIER",
                          archived=state.in_progress, restore=state)  # fmt: skip

    monkeypatch.setattr(adapter_type, "head", head)
    monkeypatch.setattr(
        adapter_type, "restore", lambda self, key, days, tier=None: RestoreState(in_progress=True)
    )
    monkeypatch.setattr(registry, "capabilities_for", lambda db, loc, provider=None: frozenset(Capability))
    r = admin.post(f"/api/v1/tracks/{track_id}/storage/restore", json={"days": 3})
    assert r.status_code == 200, r.text
    copies = r.json()["copies"]
    assert copies[0]["state"] == "restoring" and copies[0]["restore"] == {
        "in_progress": True,
        "expires_at": None,
    }
    assert restore.poll(db) == 0  # still restoring (in_progress)
    assert restore.poll(db) == 1  # done: readable until the provider's expiry
    db.commit()
    db.expire_all()
    copy = db.get(MediaAssetLocation, copy.id)
    assert copy is not None and copy.state == "present" and copy.restore_expires_at == expires
    copy.restore_expires_at = utcnow() - timedelta(minutes=1)
    db.commit()
    assert restore.poll(db) == 1
    db.commit()
    db.refresh(copy)
    assert copy.state == "archived" and copy.restore_expires_at is None
    assert admin.post(f"/api/v1/tracks/{uuid.uuid4()}/storage/restore", json={"days": 3}).status_code == 404
