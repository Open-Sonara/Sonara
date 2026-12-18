"""Phase 43: sizes by what takes the space (``services/storage/sizes.py``), artwork sizes, and the library's daily
totals (``services/library/snapshots.py``)."""

from __future__ import annotations

import uuid
from dataclasses import asdict
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.core.timeutil import utcnow
from sonara.db.session import session_scope
from sonara.models import (
    Artwork,
    AudioFile,
    LibraryScan,
    LibrarySnapshot,
    MediaAssetLocation,
    StorageCategoryDay,
    StorageLocation,
)
from sonara.services.library import artwork as artwork_service
from sonara.services.library import browse, scanner, snapshots
from sonara.services.library.catalog import RETIRED_PATH_PREFIX
from sonara.services.storage import sizes
from sonara.services.storage.sizes import Size
from tests.audio import make_mp3, png_bytes
from tests.helpers import ApiClient, complete_setup
from tests.storage_helpers import s3_client, s3_location

pytestmark = pytest.mark.integration
API = "/api/v1"


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


@pytest.fixture
def folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The server's own folders, fresh for this test."""
    settings = get_settings()
    for name in ("cache_dir", "backup_dir", "downloads_dir", "quarantine_dir", "artwork_dir"):
        (tmp_path / name).mkdir()
        monkeypatch.setattr(settings, name, tmp_path / name)
    monkeypatch.setattr(settings, "data_dir", tmp_path)
    return tmp_path


def _scan(admin: ApiClient, db: Session, folder: Path, name: str = "Main") -> str:
    r = admin.post(f"{API}/library/roots", json={"name": name, "path": str(folder)})
    assert r.status_code == 201, r.text
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()
    return str(r.json()["id"])


def _by_category(found: list[Size]) -> dict[str, Any]:
    return {s["category"]: s for s in map(asdict, found) if s["location_id"] is None}


def test_every_byte_is_in_one_category(
    admin: ApiClient, db: Session, music_dir: Path, folders: Path, moto_s3: str
) -> None:
    for i in range(4):
        make_mp3(
            music_dir / f"{i}.mp3", title=f"Song {i}", album=f"Album {i}", seconds=i + 1, picture=png_bytes()
        )
    _scan(admin, db, music_dir)
    files = list(db.scalars(select(AudioFile).order_by(AudioFile.relative_path)))
    size = {f.relative_path: int(f.size_bytes or 0) for f in files}
    # in the library; in the recycle bin; gone; a replaced original whose file was removed
    files[1].status, files[2].status = "trashed", "missing"
    files[3].status, files[3].relative_path = "retired", f"{RETIRED_PATH_PREFIX}x"
    made = s3_location(admin, moto_s3)
    location_id = uuid.UUID(made["location"]["id"])
    for role, state, key, n in (("replica", "present", "a", 700), ("backup", "present", "b", 60),
                                ("replica", "deleted", "c", 5000)):  # fmt: skip
        db.add(MediaAssetLocation(asset_type="audio", asset_id=uuid.uuid4(), location_id=location_id, object_key=key,
                                  role=role, state=state, size_bytes=n))  # fmt: skip
    db.add(MediaAssetLocation(asset_type="audio", asset_id=uuid.uuid4(), location_id=location_id, object_key="d",
                              role="secondary", state="present", size_bytes=None))  # fmt: skip
    db.commit()

    counted = sizes.counted(db)
    # the library folder is a storage location too, so "here" is everything that isn't on the new one
    here = {s["category"]: s for s in map(asdict, counted) if s["location_id"] != location_id}
    assert (here["audio"]["bytes"], here["audio"]["objects"]) == (size["0.mp3"], 1)
    assert (here["audio_held"]["bytes"], here["audio_held"]["objects"]) == (size["1.mp3"], 1)
    assert here["artwork"]["bytes"] and here["artwork"]["unsized"] == 0
    assert here["video"]["bytes"] == 0 and here["video"]["basis"] == "counted"
    remote = {s.category: (s.bytes, s.objects, s.unsized) for s in counted if s.location_id == location_id}
    assert remote == {"replica": (700, 2, 1), "quality_backup": (60, 1, 0)}

    total = sizes.totals(counted)
    assert total["logical_bytes"] == size["0.mp3"] == browse.library_stats(db).size_bytes
    assert total["physical_bytes"] == sum(s.bytes or 0 for s in counted)
    assert (total["unsized"], total["unmeasured"]) == (1, [])


def test_folders_are_added_up_once(folders: Path, db: Session) -> None:
    def put(relative: str, n: int) -> None:
        path = folders / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * n)

    put("cache_dir/transcode/ab/one.opus", 100)
    put("cache_dir/video/two.mp4", 20)
    put("cache_dir/storage/three", 7)
    put("downloads_dir/.sonara-tmp/job/part", 400)
    put("downloads_dir/finished.mp3", 9000)  # not Sonara's work in progress
    put("backup_dir/sonara.dump", 50)
    put("backup_dir/vault/objects/x", 8000)  # the Vault counts its own objects
    put("quarantine_dir/broken.mp3", 11)
    found = _by_category(sizes.walked(sizes.folders(db)))
    assert {k: (v["bytes"], v["objects"]) for k, v in found.items()} == {
        "audio_held": (11, 1), "media_cache": (7, 1), "transcode_cache": (120, 2), "staging": (400, 1),
        "backup": (50, 1), "export": (0, 0)}  # fmt: skip
    assert {v["basis"] for v in found.values()} == {"walked"}
    nested = sizes.walked({"staging": [folders / "cache_dir", folders / "cache_dir" / "transcode"]})
    assert nested[0].bytes == 127  # a folder inside another one isn't counted twice


def test_what_could_not_be_measured_is_unknown_not_zero(
    folders: Path, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    (folders / "cache_dir" / "video").mkdir()
    out_of_time = _by_category(sizes.walked(sizes.folders(db), budget_s=-1))
    assert out_of_time["transcode_cache"]["bytes"] is None and out_of_time["export"]["bytes"] == 0

    def refuse(*_: Any) -> Any:
        raise PermissionError("no")

    with monkeypatch.context() as patch:
        patch.setattr(sizes.os, "scandir", refuse)
        unreadable = _by_category(sizes.walked(sizes.folders(db)))
    assert unreadable["transcode_cache"]["bytes"] is None

    merged = sizes.merge(
        [Size("audio_held", None, 5, 1, "counted"), Size("audio_held", None, None, None, "walked")]
    )
    assert merged == [Size("audio_held", None, None, None, "walked")]  # a sum that misses a part isn't a size
    total = sizes.totals([*merged, Size("audio", None, 10, 1, "counted")])
    assert total == {"logical_bytes": 10, "physical_bytes": 10, "unmeasured": ["audio_held"], "unsized": 0}


def test_the_daily_record(admin: ApiClient, db: Session, music_dir: Path, folders: Path) -> None:
    make_mp3(music_dir / "a.mp3", title="A", seconds=2)
    _scan(admin, db, music_dir)
    today = utcnow().date()
    assert sizes.latest(db) is None and sizes.history(db, today, today) == []
    sizes.record()
    sizes.record()  # measured again the same day: replaced
    db.expire_all()
    latest = sizes.latest(db)
    assert latest is not None and latest["day"] == today and latest["measured_at"]
    assert latest["logical_bytes"] == browse.library_stats(db).size_bytes and latest["unmeasured"] == []
    names = [row["category"] for row in latest["categories"]]
    assert len(names) == len(set(names)) and {"audio", "video", "artwork", "database", "backup"} <= set(names)
    assert set(names) <= set(sizes.CATEGORIES)
    database = next(row for row in latest["categories"] if row["category"] == "database")
    assert database["bytes"] > 0 and database["basis"] == "reported" and database["objects"] is None

    db.execute(update(StorageCategoryDay).values(day=today - timedelta(days=3)))
    db.commit()
    sizes.record()
    history = sizes.history(db, today - timedelta(days=10), today)
    assert [row["day"] for row in history] == [
        today - timedelta(days=3),
        today,
    ]  # days not measured are missing
    assert history[0]["logical_bytes"] == history[1]["logical_bytes"] == latest["logical_bytes"]
    assert sizes.latest(db, on=today - timedelta(days=1))["day"] == today - timedelta(days=3)  # type: ignore[index]
    only = sizes.days(db, today, today, categories=["audio"])
    assert [row["category"] for row in only] == ["audio"]


def test_artwork_sizes_are_recorded_and_filled_in(
    admin: ApiClient, db: Session, folders: Path, moto_s3: str
) -> None:
    stored = artwork_service.store_image(db, png_bytes(), source="user")
    db.commit()
    expected = sum((folders / "artwork_dir" / f).stat().st_size for f in artwork_service.files(stored))
    assert stored.size_bytes == expected > 0

    # images from before Phase 43: here, gone from the folder, and on a storage location
    gone = artwork_service.store_image(db, png_bytes(color=(1, 2, 3)), source="user")
    remote = artwork_service.store_image(db, png_bytes(color=(3, 2, 1)), source="user")
    made = s3_location(admin, moto_s3)
    location = db.get(StorageLocation, uuid.UUID(made["location"]["id"]))
    assert location is not None
    client, prefix = s3_client(moto_s3), location.prefix.strip("/")
    for name in artwork_service.files(remote):
        body = (folders / "artwork_dir" / name).read_bytes()
        key = "/".join(p for p in (prefix, "artwork", name) if p)
        client.put_object(Bucket=made["bucket"], Key=key, Body=body)
    remote_size = remote.size_bytes
    remote.storage_location_id = location.id
    for name in artwork_service.files(gone):
        (folders / "artwork_dir" / name).unlink()
    db.execute(update(Artwork).values(size_bytes=None))
    db.commit()
    assert sizes.backfill_artwork() == 3
    db.expire_all()
    assert (stored.size_bytes, gone.size_bytes, remote.size_bytes) == (expected, 0, remote_size)
    assert sizes.backfill_artwork() == 0


def test_library_snapshots(admin: ApiClient, db: Session, music_dir: Path) -> None:
    make_mp3(music_dir / "one" / "a.mp3", title="A", artist="X", album="First", seconds=2)
    make_mp3(music_dir / "one" / "b.mp3", title="B", artist="X", album="First", seconds=3)
    make_mp3(music_dir / "two" / "c.mp3", title="C", artist="Y", album="Second", seconds=4)
    one = uuid.UUID(_scan(admin, db, music_dir / "one", "One"))
    two = uuid.UUID(_scan(admin, db, music_dir / "two", "Two"))
    today = utcnow().date()
    with session_scope() as writing:
        assert snapshots.take(writing) == 3
    whole, first, second = (snapshots.latest(db, root_id=r) for r in (None, one, two))
    assert whole is not None and first is not None and second is not None
    stats = browse.library_stats(db)
    assert whole.data["totals"] == {"tracks": 3, "albums": 2, "artists": 2, "duration_ms": stats.duration_ms,
                                    "size_bytes": stats.size_bytes, "missing_files": 0, "unreadable_files": 0}  # fmt: skip
    assert [s.data["totals"]["tracks"] for s in (first, second)] == [2, 1]
    assert whole.data["files"]["count"] == 3 and whole.data["files"]["bytes"] == stats.size_bytes
    assert [(c["codec"], c["count"]) for c in whole.data["files"]["codecs"]] == [("mp3", 3)]
    assert (
        second.data["files"]["duration_ms"]
        == whole.data["files"]["duration_ms"] - first.data["files"]["duration_ms"]
    )

    # another part of the same day's snapshot (the health numbers) is written beside them and survives a new count
    with session_scope() as writing:
        snapshots.store(writing, {"health": {"missing_artwork": 1}})
    with session_scope() as writing:
        snapshots.take(writing)
    db.expire_all()
    (row,) = snapshots.history(db, today, today)
    assert row.data["health"] == {"missing_artwork": 1} and row.data["totals"]["tracks"] == 3
    assert snapshots.latest(db, section="nothing") is None
    assert len(list(db.scalars(select(LibrarySnapshot)))) == 3
