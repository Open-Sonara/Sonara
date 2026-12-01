"""Sonara Storage: verified uploads, copies between locations, audited deletes, quotas, and the periodic tasks."""

from __future__ import annotations

import hashlib
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import AuditLog, LibraryRoot, ScheduledTask, StorageLocation
from sonara.services import scheduling
from sonara.services.storage import objects, registry
from sonara.services.storage.base import ChecksumMismatch, QuotaExceeded, ReadOnlyLocation
from tests.helpers import complete_setup
from tests.storage_helpers import create_local_location, s3_client, s3_location

pytestmark = pytest.mark.integration


@pytest.fixture
def admin(client: TestClient) -> Any:
    return complete_setup(client)


def _loc(db: Session, location_id: str) -> StorageLocation:
    db.expire_all()
    location = db.get(StorageLocation, uuid.UUID(location_id))
    assert location is not None
    return location


def test_put_copy_and_delete(admin: Any, moto_s3: str, db: Session, music_dir: Path, tmp_path: Path) -> None:
    a = s3_location(admin, moto_s3)
    b = s3_location(admin, moto_s3, provider=a["provider"])
    folder = music_dir / "copies"
    folder.mkdir()
    local = create_local_location(admin, str(folder))
    source = tmp_path / "song.flac"
    source.write_bytes(b"lossless bytes" * 1000)
    digest = hashlib.sha256(source.read_bytes()).digest()

    put = objects.put_file(db, _loc(db, a["location"]["id"]), "Artist/song.flac", source)
    assert (
        put.sha256 == digest and put.method == "sha256"
    )  # moto checks no checksum: verified by reading back
    same_provider = objects.copy(db, _loc(db, a["location"]["id"]), "Artist/song.flac", _loc(db, b["location"]["id"]),
                                 "replica/song.flac")  # fmt: skip
    assert same_provider.info.size == source.stat().st_size and same_provider.sha256 == digest
    to_local = objects.copy(
        db, _loc(db, b["location"]["id"]), "replica/song.flac", _loc(db, local["id"]), "song.flac"
    )
    assert to_local.method == "sha256" and (folder / "song.flac").read_bytes() == source.read_bytes()
    back = objects.copy(
        db, _loc(db, local["id"]), "song.flac", _loc(db, a["location"]["id"]), "from-local.flac"
    )
    assert back.sha256 == digest
    target = tmp_path / "down" / "x.flac"
    info, got = objects.get_to_file(db, _loc(db, a["location"]["id"]), "from-local.flac", target)
    assert got == digest and target.read_bytes() == source.read_bytes() and info.size == source.stat().st_size

    assert db.scalar(select(LibraryRoot)) is None  # no roots: nothing is a primary
    objects.delete(db, _loc(db, b["location"]["id"]), "replica/song.flac", actor=None, reason="test")
    db.commit()
    assert "Contents" not in s3_client(moto_s3).list_objects_v2(Bucket=b["bucket"])
    entry = db.scalar(select(AuditLog).where(AuditLog.action == "storage.object.delete"))
    assert entry is not None and entry.details["key"] == "replica/song.flac"


def test_a_bad_copy_is_removed_and_reported(admin: Any, moto_s3: str, db: Session, tmp_path: Path,
                                            monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    a = s3_location(admin, moto_s3)
    source = tmp_path / "x.mp3"
    source.write_bytes(b"original")
    real = objects.readback_sha256

    def corrupted(adapter: Any, key: str) -> tuple[bytes, int]:
        _, size = real(adapter, key)
        return hashlib.sha256(b"something else").digest(), size

    monkeypatch.setattr(objects, "readback_sha256", corrupted)
    with pytest.raises(ChecksumMismatch):
        objects.put_file(db, _loc(db, a["location"]["id"]), "x.mp3", source)
    assert "Contents" not in s3_client(moto_s3).list_objects_v2(
        Bucket=a["bucket"]
    )  # never left under the key


def test_primaries_read_only_and_quota(
    admin: Any, moto_s3: str, db: Session, music_dir: Path, tmp_path: Path
) -> None:
    (music_dir / "a.mp3").write_bytes(b"x")
    root = admin.post(
        "/api/v1/library/roots", json={"name": "Lib", "path": str(music_dir), "enabled": False}
    ).json()
    location = _loc(db, root["storage"]["location_id"])
    from sonara.core.timeutil import utcnow
    from sonara.models import AudioFile

    db.add(AudioFile(library_root_id=uuid.UUID(root["id"]), relative_path="a.mp3", size_bytes=1, mtime=utcnow(),
                     codec="mp3", container="mp3"))  # fmt: skip
    db.commit()
    with pytest.raises(ReadOnlyLocation, match="primary copy"):
        objects.delete(db, location, "a.mp3", actor=None, reason="test")
    assert (music_dir / "a.mp3").exists()
    ro = s3_location(admin, moto_s3, mode="read_only")
    source = tmp_path / "x.mp3"
    source.write_bytes(b"12345")
    with pytest.raises(ReadOnlyLocation):
        objects.put_file(db, _loc(db, ro["location"]["id"]), "x.mp3", source)
    full = s3_location(admin, moto_s3, quota_bytes=10)
    loc = _loc(db, full["location"]["id"])
    loc.used_bytes, loc.object_count = 8, 1
    db.commit()
    with pytest.raises(QuotaExceeded):
        objects.put_file(db, _loc(db, full["location"]["id"]), "x.mp3", source)
    loc = _loc(db, full["location"]["id"])
    loc.used_bytes = 0
    db.commit()
    objects.put_file(db, _loc(db, full["location"]["id"]), "x.mp3", source)
    db.commit()
    assert _loc(db, full["location"]["id"]).used_bytes == 5


def test_periodic_tasks(admin: Any, moto_s3: str, db: Session) -> None:
    from sonara.worker import tasks

    made = s3_location(admin, moto_s3)
    scheduling.ensure_system_schedules(db)
    db.commit()
    adapter = registry.adapter_for(db, _loc(db, made["location"]["id"]))
    adapter.write_stream("a.mp3", [b"abc"], size=3)
    assert tasks.storage_usage_flush() == 1
    assert tasks.storage_usage_refresh() >= 1
    assert tasks.storage_multipart_cleanup() == 0
    assert tasks.storage_health_task() >= 0
    assert tasks.storage_costs()["checked"] == 0  # no location has thresholds
    assert tasks.storage_jobs_task() == {"reconciled": 0, "rules": 0, "restores": 0, "resumed": 0}
    assert tasks.storage_integrity_sample() == {}  # nothing stored on a location yet
    assert "prefetched" in tasks.storage_cache_maintain()
    assert tasks.storage_enforcement()["flushed"] == 0  # Phase 34: no allowance, nothing to copy or assess
    assert tasks.storage_variants() == {"made": 0, "failed": 0, "skipped": 0}  # Phase 34: variants are off
    db.expire_all()
    statuses = {
        t.task_name: t.last_status
        for t in db.scalars(select(ScheduledTask).where(ScheduledTask.task_name.like("storage.%")))
    }
    assert statuses == {"storage.health": "succeeded", "storage.usage_flush": "succeeded",
                        "storage.usage_refresh": "succeeded", "storage.multipart_cleanup": "succeeded",
                        "storage.costs": "succeeded", "storage.jobs": "succeeded",
                        "storage.integrity_sample": "succeeded", "storage.cache_maintain": "succeeded",
                        "storage.enforcement": "succeeded", "storage.variants": "succeeded"}  # fmt: skip
    assert _loc(db, made["location"]["id"]).used_bytes == 3
