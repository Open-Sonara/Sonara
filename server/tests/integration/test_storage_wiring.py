"""Sonara Storage routing for other content: artwork on a remote location still serves, backups upload to a
location (without the secret key by default) and come back, archived duplicates go to and return from a location,
and the activity summary describes storage jobs."""

from __future__ import annotations

import gzip
import io
import shutil
import tarfile
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.models import (
    Artwork,
    DuplicateBackup,
    DuplicateGroup,
    StorageReplicationJob,
)
from sonara.services import backup
from sonara.services.library import artwork, duplicates
from sonara.services.storage import routing
from sonara.services.storage.jobs import archive, common
from tests.audio import png_bytes
from tests.helpers import complete_setup
from tests.integration.storage_jobs_helpers import API, files, library, location, track_of
from tests.storage_helpers import s3_client, s3_location

pytestmark = pytest.mark.integration


@pytest.fixture
def admin(client: TestClient) -> Any:
    return complete_setup(client)


@pytest.fixture(autouse=True)
def _fast(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(common, "RETRY_BASE_S", 0.0)


def _place(admin: Any, content_type: str, location_id: str) -> None:
    r = admin.post(f"{API}/rules", json={"name": f"Place {content_type}", "action": "place",
                                          "content_type": content_type, "location_id": location_id})  # fmt: skip
    assert r.status_code == 201, r.text
    routing.invalidate()


def _objects(endpoint: str, bucket: str) -> dict[str, bytes]:
    client = s3_client(endpoint)
    listed = client.list_objects_v2(Bucket=bucket).get("Contents", [])
    return {o["Key"]: client.get_object(Bucket=bucket, Key=o["Key"])["Body"].read() for o in listed}


def test_artwork_on_a_remote_location_still_serves(
    admin: Any, moto_s3: str, db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    made = s3_location(admin, moto_s3, prefix="art")
    local_art = artwork.store_image(db, png_bytes((10, 200, 30)), source="user")
    db.commit()
    assert local_art.storage_location_id is None and not [
        d for d in dispatched if d[0] == "storage.artwork_offload"
    ]
    _place(admin, "album_artwork", made["location"]["id"])
    art = artwork.store_image(db, png_bytes((200, 10, 30), size=600), source="user")
    db.commit()
    offloads = [kw for name, kw in dispatched if name == "storage.artwork_offload"]
    assert offloads == [{"artwork_id": str(art.id), "content_type": "album_artwork"}]
    original = (artwork.artwork_dir() / art.storage_path).read_bytes()
    assert artwork.offload(art.id) == "uploaded"
    db.expire_all()
    art = db.get(Artwork, art.id)
    assert art is not None and str(art.storage_location_id) == made["location"]["id"]
    stored = _objects(moto_s3, made["bucket"])
    assert stored[f"art/artwork/{art.storage_path}"] == original
    assert len(stored) == 1 + len(art.thumbnail_sizes)
    assert not (artwork.artwork_dir() / art.storage_path).exists()  # only the read cache keeps it locally

    r = admin.get(f"/api/v1/artwork/{art.id}")
    assert r.status_code == 200 and r.content == original
    assert "immutable" in r.headers["cache-control"]
    shutil.rmtree(artwork.artwork_cache_dir())  # a cache: fetched again from the location
    r = admin.get(f"/api/v1/artwork/{art.id}", params={"size": 128})
    assert r.status_code == 200 and r.headers["content-type"] == "image/webp"
    assert r.content == stored[f"art/artwork/{artwork.thumbnail_relative_path(art.storage_path, 128)}"]
    assert admin.get(f"/api/v1/artwork/{local_art.id}").status_code == 200  # local artwork as before


def _members(data: bytes) -> list[str]:
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as archive_file:
        return archive_file.getnames()


def test_backups_upload_without_the_secret_key_and_come_back(
    admin: Any, moto_s3: str, db: Session, vault_dir: Path, dispatched: list[tuple[str, dict[str, Any]]],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    """Since Phase 40 a ``backups`` routing rule gives Essential Protection a Sonara Vault destination on the
    location (``sonara-vault/`` under its prefix); the secret key stays off an unencrypted remote destination unless
    the Storage setting allows it."""
    from sonara.models import VaultDestination, VaultRecoveryPoint
    from sonara.services.vault import bootstrap, engine_legacy
    from tests.vault_helpers import run_jobs_inline

    made = s3_location(admin, moto_s3, prefix="backups-here")
    _place(admin, "backups", made["location"]["id"])
    settings = get_settings()
    monkeypatch.setattr(settings, "secret_key", None)  # a key file (the environment's key is never stored)
    key_file = settings.resolved_config_dir / "secret.key"
    key_file.parent.mkdir(parents=True, exist_ok=True)
    existed = key_file.exists()
    if not existed:
        key_file.write_text("test-key-material-for-storage-wiring", encoding="utf-8")
    key_bytes = key_file.read_bytes()
    try:
        bootstrap.ensure(db)
        db.commit()
        policy = engine_legacy.essential_policy(db)
        assert policy is not None and "secret_key" in policy.categories
        [destination] = [db.get(VaultDestination, d) for d in policy.destination_ids]
        assert destination is not None and destination.kind == "location"
        assert str(destination.storage_location_id) == made["location"]["id"]

        job, _ = engine_legacy.start_backup(db, actor_id=None)
        db.commit()
        assert run_jobs_inline(dispatched)[-1] == "completed"
        db.expire_all()
        point = db.get(VaultRecoveryPoint, job.id)
        assert point is not None and point.status == "complete", point.error
        assert point.coverage["categories"]["secret_key"] == {
            "state": "excluded", "reason": "remote_unencrypted",
            "note": "Not stored on an unencrypted remote destination (Storage settings don't allow it).",
        }  # fmt: skip
        stored = _objects(moto_s3, made["bucket"])
        assert stored and all(k.startswith("backups-here/sonara-vault/") for k in stored)
        assert not any(key_bytes in data for data in stored.values())

        listed = admin.get("/api/v1/admin/backups").json()["items"]
        assert listed[0]["id"] == str(point.id) and listed[0]["file_present"] is True
        download = admin.get(f"/api/v1/admin/backups/{point.id}/download")
        assert download.status_code == 200 and download.content in stored.values()
        assert "config/secret.key" not in _members(download.content)
        assert _members(download.content)[0] == "manifest.json"
        path = engine_legacy.fetch_database(db, point.id)  # what `sonara restore --backup-id` reads
        assert path.read_bytes() == download.content and backup.inspect(path).manifest["format_version"] == 2
        path.unlink()

        # with the setting on, the key goes too, as an object of its own
        current = admin.get("/api/v1/settings/storage").json()
        r = admin.put("/api/v1/settings/storage", json={**current, "remote_backups_include_secret_key": True})
        assert r.status_code == 200, r.text
        from sonara.services.storage import config

        config.invalidate()
        second, _ = engine_legacy.start_backup(db, actor_id=None)
        db.commit()
        assert run_jobs_inline(dispatched)[-1] == "completed"
        db.expire_all()
        point = db.get(VaultRecoveryPoint, second.id)
        assert point is not None and point.coverage["categories"]["secret_key"]["state"] == "complete"
        assert any(data == key_bytes for data in _objects(moto_s3, made["bucket"]).values())
    finally:
        if not existed:
            key_file.unlink()
    assert gzip.decompress(download.content)  # a real archive


def test_archived_duplicates_go_to_the_location_and_come_back(
    admin: Any, moto_s3: str, db: Session, music_dir: Path
) -> None:
    root = library(admin, db, music_dir / "lib", [{"file": "keep.mp3", "title": "Keep"},
                                                  {"file": "dupe.mp3", "title": "Dupe"}])  # fmt: skip
    made = s3_location(admin, moto_s3)
    _place(admin, "archived", made["location"]["id"])
    keep, dupe = sorted(files(db, root), key=lambda a: a.relative_path, reverse=True)
    data = (Path(root.path) / dupe.relative_path).read_bytes()
    group = DuplicateGroup(kind="identical", tier=2, confidence=1.0, signature="x" * 64)
    db.add(group)
    db.flush()
    base = get_settings().resolved_quarantine_dir / "duplicates"
    local_before = set(base.rglob("*.mp3"))
    saved = duplicates._back_up(db, dupe, root, base, group=group, kept=track_of(db, keep), user=None)
    db.delete(dupe)
    db.commit()
    assert str(saved.storage_location_id) == made["location"]["id"] and saved.backup_path == saved.object_key
    assert saved.object_key is not None and saved.object_key.startswith("archived/duplicates/")
    assert _objects(moto_s3, made["bucket"]) == {saved.object_key: data}
    assert set(base.rglob("*.mp3")) == local_before  # the local copy went to the location
    restored = duplicates.restore(db, None, db.get(DuplicateBackup, saved.id))  # type: ignore[arg-type]
    db.commit()
    assert (
        restored.status == "restored" and (Path(root.path) / str(restored.restored_path)).read_bytes() == data
    )
    assert _objects(moto_s3, made["bucket"]) == {}  # deleted there once it was back (audited)

    # without a rule (or when the upload fails) the file stays in its local folder
    source = music_dir / "loose.mp3"
    source.write_bytes(b"x" * 10)
    routing.invalidate()
    assert archive.offload(db, source, key_parts=["compilations", "loose.mp3"]) is not None
    other = music_dir / "other.mp3"
    other.write_bytes(b"y" * 10)
    admin.delete(f"{API}/rules/{admin.get(f'{API}/rules').json()['items'][0]['id']}")
    routing.invalidate()
    assert archive.offload(db, other, key_parts=["x"]) is None and other.exists()


def test_activity_describes_replication(admin: Any, moto_s3: str, db: Session, music_dir: Path) -> None:
    root = library(admin, db, music_dir / "lib", [{"file": "a.mp3"}])
    made = s3_location(admin, moto_s3)
    r = admin.post(f"{API}/replications", json={"selection": {"kind": "library_roots", "ids": [str(root.id)]},
                                                 "destination_location_id": made["location"]["id"]})  # fmt: skip
    job_id = uuid.UUID(r.json()["id"])
    from sonara.services.storage.jobs import replication

    replication.estimate(job_id)
    admin.post(f"{API}/replications/{job_id}/start")
    section = next(s for s in admin.get("/api/v1/me/activity").json()["sections"] if s["key"] == "storage")
    assert section["running"] == 0 and section["queued"] == 1  # waiting for a worker
    job = db.get(StorageReplicationJob, job_id)
    assert job is not None
    job.worker_id, job.started_at = "w", datetime.now().astimezone()
    db.commit()
    section = next(s for s in admin.get("/api/v1/me/activity").json()["sections"] if s["key"] == "storage")
    assert section["running"] == 1 and section["current"] == f"Copying 1 file to {made['location']['name']}"
    assert section["progress"] == 0.0
    assert location(db, made["location"]["id"]).name == made["location"]["name"]
