"""Sonara Storage (Phase 31): libraries on remote storage locations: creating them, full and incremental scans of a
bucket (tags from ranged reads, sidecars and folder artwork from the listing), missing objects, outages, paging,
known copies, single-object updates, and read-only remote libraries."""

from __future__ import annotations

import shutil
import subprocess
import uuid
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mutagen.flac import FLAC
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import (
    AudioFile,
    LibraryRoot,
    LibraryScan,
    MediaAssetLocation,
    StorageLocation,
    Track,
    TrackLyrics,
)
from sonara.services.library import scanner
from sonara.services.storage import media, usage
from sonara.services.storage.base import ReadOnlyLocation
from tests.audio import make_flac, make_mp3, png_bytes
from tests.helpers import complete_setup
from tests.storage_helpers import (
    create_s3_location,
    create_s3_provider,
    make_bucket,
    s3_client,
    s3_location,
    test_and_enable,
)
from tests.vault_automation_helpers import recent_database_point

pytestmark = pytest.mark.integration
ROOTS = "/api/v1/library/roots"
LRC = "[00:01.00]First line\n[00:05.00]Second line\n"


@pytest.fixture
def admin(client: TestClient) -> Any:
    return complete_setup(client)


def cloud_location(admin: Any, endpoint: str, *, prefix: str = "music", **fields: Any) -> dict[str, Any]:
    provider = create_s3_provider(admin, endpoint, max_attempts=1, connect_timeout_s=1, read_timeout_s=3)
    made = s3_location(admin, endpoint, prefix=prefix, provider=provider, requests_per_second=1000, **fields)
    made["client"] = s3_client(endpoint)
    made["prefix"] = f"{prefix}/" if prefix else ""
    return made


@pytest.fixture
def cloud(admin: Any, moto_s3: str) -> dict[str, Any]:
    return cloud_location(admin, moto_s3)


def add_root(admin: Any, location_id: str, *, expect: int = 201, **body: Any) -> dict[str, Any]:
    r = admin.post(ROOTS, json={"name": f"Cloud {uuid.uuid4().hex[:6]}", "storage_location_id": location_id,
                                "enabled": False, **body})  # fmt: skip
    assert r.status_code == expect, r.text
    return dict(r.json())


def put(cloud: dict[str, Any], key: str, data: bytes) -> None:
    cloud["client"].put_object(Bucket=cloud["bucket"], Key=f"{cloud['prefix']}{key}", Body=data)


def delete(cloud: dict[str, Any], key: str) -> None:
    cloud["client"].delete_object(Bucket=cloud["bucket"], Key=f"{cloud['prefix']}{key}")


def keys(cloud: dict[str, Any]) -> set[str]:
    out: set[str] = set()
    for page in cloud["client"].get_paginator("list_objects_v2").paginate(Bucket=cloud["bucket"]):
        out |= {o["Key"] for o in page.get("Contents") or []}
    return out


def flac_file(path: Path, *, title: str, artist: str, album: str, seconds: int = 20) -> Path:
    """A real FLAC made with FFmpeg (tags written with mutagen), or a header-only one without FFmpeg."""
    if shutil.which("ffmpeg") is None:
        return make_flac(path, tags={"title": title, "artist": artist, "album": album}, seconds=seconds)
    path.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"anoisesrc=d={seconds}:c=pink:a=0.2",  # noqa: S603, S607
                    "-ac", "2", str(path)], check=True, timeout=120)  # fmt: skip
    tags = FLAC(path)
    tags["title"], tags["artist"], tags["album"] = [title], [artist], [album]
    tags.save()
    return path


def scan(db: Session, root_id: str, kind: str = "incremental") -> tuple[str, LibraryScan]:
    scan_row, _ = scanner.request_scan(
        db, root_id=uuid.UUID(root_id), kind=kind, trigger="manual", enqueue=False
    )
    db.commit()
    outcome = scanner.run_scan(scan_row.id, "test-worker")
    db.expire_all()
    found = db.get(LibraryScan, scan_row.id)
    assert found is not None
    return outcome, found


def files(db: Session, root_id: str) -> dict[str, AudioFile]:
    db.expire_all()
    rows = db.scalars(select(AudioFile).where(AudioFile.library_root_id == uuid.UUID(root_id)))
    return {a.relative_path: a for a in rows}


def downloaded(location_id: str) -> int:
    return usage.pending(location_id).get("downloaded_bytes", 0)


# --- creating remote libraries ------------------------------------------------------------------------------------


def test_remote_library_creation(admin: Any, moto_s3: str, db: Session, music_dir: Path) -> None:
    made = cloud_location(admin, moto_s3)
    root = add_root(admin, made["location"]["id"], name="Cloud music", managed=True)
    assert root["path"] == f"storage://{made['location']['id']}"
    assert root["storage"]["remote"] is True and root["storage"]["kind"] == "s3"
    assert root["managed"] is True and root["read_only"] is False
    assert root["health"]["exists"] and root["health"]["readable"]
    location = admin.get(f"/api/v1/storage/locations/{made['location']['id']}").json()
    assert location["purpose"] == "library" and location["library_root"]["id"] == root["id"]
    # a location holds one library; folder locations are added by their folder; both places at once are refused
    add_root(admin, made["location"]["id"], expect=409)
    builtin = next(p for p in admin.get("/api/v1/storage/providers").json()["items"] if p["builtin"])
    folder = admin.post("/api/v1/storage/locations", json={"provider_id": builtin["id"], "name": "Folder",
                                                           "base_path": str(music_dir)}).json()  # fmt: skip
    add_root(admin, folder["id"], expect=422)
    r = admin.post(
        ROOTS, json={"name": "x", "path": str(music_dir), "storage_location_id": made["location"]["id"]}
    )
    assert r.status_code == 422
    # a disabled location can't hold a library yet
    disabled = s3_location(admin, moto_s3, enable=False)
    assert "enable the location first" in str(add_root(admin, disabled["location"]["id"], expect=422))
    # a read-only location makes a read-only library, which can't be managed
    ro = s3_location(admin, moto_s3, mode="read_only")
    add_root(admin, ro["location"]["id"], managed=True, expect=422)
    ro_root = add_root(admin, ro["location"]["id"])
    assert ro_root["read_only"] is True
    # changing and deleting keep working; deleting never touches the objects and the location stays (general)
    put(made, "a.txt", b"keep me")
    r = admin.patch(f"{ROOTS}/{root['id']}", json={"name": "Renamed"})
    assert r.status_code == 200 and r.json()["name"] == "Renamed"
    recent_database_point()  # Sonara Vault: removing a library root needs a recent database point
    assert admin.delete(f"{ROOTS}/{root['id']}").status_code == 204
    assert "music/a.txt" in keys(made)
    location = admin.get(f"/api/v1/storage/locations/{made['location']['id']}").json()
    assert location["purpose"] == "general" and location["library_root"] is None
    # an unused general location can hold a library again
    assert add_root(admin, made["location"]["id"])["storage"]["location_id"] == made["location"]["id"]


def test_the_wizards_library_location_on_r2_becomes_a_library(admin: Any, moto_s3: str, db: Session,
                                                              music_dir: Path) -> None:  # fmt: skip
    """Settings > Storage > Add a storage location with "Music library": the remote location is made with purpose
    library (switched off), tested and enabled, then added as a library. Folders on this server still go through
    Settings > Library folders."""
    provider = create_s3_provider(admin, moto_s3)
    location = create_s3_location(
        admin, provider["id"], make_bucket(moto_s3), purpose="library", mode="read_only"
    )
    assert (
        location["purpose"] == "library" and location["library_root"] is None and location["enabled"] is False
    )
    test_and_enable(admin, location["id"])
    root = add_root(admin, location["id"], name="Music on R2")
    assert root["read_only"] is True and root["storage"]["location_id"] == location["id"]
    builtin = next(p for p in admin.get("/api/v1/storage/providers").json()["items"] if p["builtin"])
    r = admin.post("/api/v1/storage/locations", json={"provider_id": builtin["id"], "name": "Folder library",
                                                      "base_path": str(music_dir), "purpose": "library"})  # fmt: skip
    assert (
        r.status_code == 422
        and "Settings > Library folders" in r.json()["error"]["details"]["fields"]["purpose"][0]
    )
    # an unused general location may become a library location; one that stores copies may not
    general = create_s3_location(admin, provider["id"], make_bucket(moto_s3))
    r = admin.patch(f"/api/v1/storage/locations/{general['id']}", json={"purpose": "library"})
    assert r.status_code == 200 and r.json()["purpose"] == "library"
    busy = create_s3_location(admin, provider["id"], make_bucket(moto_s3))
    audio = AudioFile(library_root_id=uuid.UUID(root["id"]), relative_path="y.mp3", size_bytes=3, mtime=utcnow(),
                      codec="mp3", container="mp3")  # fmt: skip
    db.add(audio)
    db.flush()
    db.add(MediaAssetLocation(asset_type="audio", asset_id=audio.id, location_id=uuid.UUID(busy["id"]),
                              object_key="y.mp3", role="replica", state="present"))  # fmt: skip
    db.commit()
    r = admin.patch(f"/api/v1/storage/locations/{busy['id']}", json={"purpose": "library"})
    assert r.status_code == 409 and r.json()["error"]["details"]["references"]["copies"] == 1


def test_general_location_with_copies_cant_hold_a_library(admin: Any, moto_s3: str, db: Session) -> None:
    made = cloud_location(admin, moto_s3)
    root = add_root(admin, made["location"]["id"])
    other = cloud_location(admin, moto_s3)
    audio = AudioFile(library_root_id=uuid.UUID(root["id"]), relative_path="x.mp3", size_bytes=3, mtime=utcnow(),
                      codec="mp3", container="mp3")  # fmt: skip
    db.add(audio)
    db.flush()
    db.add(MediaAssetLocation(asset_type="audio", asset_id=audio.id, location_id=uuid.UUID(other["location"]["id"]),
                              object_key="x.mp3", role="replica", state="present"))  # fmt: skip
    db.commit()
    assert (
        add_root(admin, other["location"]["id"], expect=409)["error"]["details"]["references"]["copies"] == 1
    )


# --- scanning -----------------------------------------------------------------------------------------------------


def build_bucket(cloud: dict[str, Any], tmp: Path) -> int:
    """Two albums: an MP3 with an embedded cover and a sidecar, a FLAC with a folder cover; plus things that aren't
    music. Returns the bytes of audio uploaded."""
    mp3 = make_mp3(tmp / "01.mp3", title="Give Life Back", artist="Daft Punk", album="RAM", seconds=240,
                   picture=png_bytes((30, 160, 90)))  # fmt: skip
    flac = flac_file(tmp / "02.flac", title="Glósóli", artist="Sigur Rós", album="Takk")
    put(cloud, "Daft Punk/RAM/01 Give Life Back.mp3", mp3.read_bytes())
    put(cloud, "Daft Punk/RAM/01 Give Life Back.lrc", LRC.encode())
    put(cloud, "Sigur Rós/Takk/02 Glósóli.flac", flac.read_bytes())
    put(cloud, "Sigur Rós/Takk/cover.png", png_bytes((10, 10, 120)))
    put(cloud, "notes.txt", b"not music")
    put(cloud, "Extras/skip.mp3", mp3.read_bytes())  # excluded below
    return mp3.stat().st_size + flac.stat().st_size


def test_full_scan_of_a_bucket(cloud: dict[str, Any], admin: Any, db: Session, tmp_path: Path) -> None:
    audio_bytes = build_bucket(cloud, tmp_path)
    root = add_root(admin, cloud["location"]["id"], excluded_patterns=["Extras/**"])
    before = downloaded(cloud["location"]["id"])
    outcome, row = scan(db, root["id"], "full")
    assert outcome == "completed", row.message
    assert (row.files_added, row.files_missing, row.errors) == (2, 0, 0), row.error_samples
    found = files(db, root["id"])
    assert set(found) == {"Daft Punk/RAM/01 Give Life Back.mp3", "Sigur Rós/Takk/02 Glósóli.flac"}
    mp3 = found["Daft Punk/RAM/01 Give Life Back.mp3"]
    flac = found["Sigur Rós/Takk/02 Glósóli.flac"]
    for audio in (mp3, flac):
        assert audio.status == "present" and audio.object_etag and audio.track_id
        assert audio.artwork_id is not None
    assert mp3.codec == "mp3" and mp3.duration_ms and mp3.duration_ms > 200_000
    assert flac.codec == "flac" and flac.lossless
    track = db.get(Track, mp3.track_id)
    assert (
        track is not None and track.title == "Give Life Back" and track.album and track.album.title == "RAM"
    )
    assert {a.name for a in track.display_artists} == {"Daft Punk"}
    lyrics = db.get(TrackLyrics, mp3.track_id)
    assert lyrics is not None and lyrics.source == "sidecar" and "First line" in (lyrics.synced_lrc or "")
    assert mp3.artwork_id != flac.artwork_id  # embedded cover vs the folder's cover.png
    # tags came from ranged reads: a small part of the audio was downloaded (plus the cover and the sidecar)
    spent = downloaded(cloud["location"]["id"]) - before
    assert 0 < spent < audio_bytes / 5, (spent, audio_bytes)
    stats = admin.get("/api/v1/library/stats").json()
    assert stats["tracks"] == 2 and stats["albums"] == 2


def test_incremental_scan_reads_only_what_changed(
    cloud: dict[str, Any], admin: Any, db: Session, tmp_path: Path
) -> None:
    build_bucket(cloud, tmp_path)
    root = add_root(admin, cloud["location"]["id"], excluded_patterns=["Extras/**"])
    assert scan(db, root["id"], "full")[0] == "completed"
    location_id = cloud["location"]["id"]
    # nothing changed: no object is read (only the listing)
    before = downloaded(location_id)
    outcome, row = scan(db, root["id"])
    assert outcome == "completed" and (row.files_unchanged, row.files_updated, row.files_added) == (2, 0, 0)
    assert downloaded(location_id) == before
    # a changed object (new ETag) is read again; a deleted one is marked missing (never deleted)
    changed = make_mp3(tmp_path / "new.mp3", title="Give Life Back (Remastered)", artist="Daft Punk", album="RAM",
                       seconds=240)  # fmt: skip
    put(cloud, "Daft Punk/RAM/01 Give Life Back.mp3", changed.read_bytes())
    delete(cloud, "Sigur Rós/Takk/02 Glósóli.flac")
    old_etag = files(db, root["id"])["Daft Punk/RAM/01 Give Life Back.mp3"].object_etag
    outcome, row = scan(db, root["id"])
    assert outcome == "completed" and (row.files_updated, row.files_missing) == (1, 1), row.error_samples
    found = files(db, root["id"])
    mp3 = found["Daft Punk/RAM/01 Give Life Back.mp3"]
    assert mp3.object_etag != old_etag
    track = db.get(Track, mp3.track_id)
    assert track is not None and track.title == "Give Life Back (Remastered)"
    gone = found["Sigur Rós/Takk/02 Glósóli.flac"]
    assert gone.status == "missing" and gone.missing_since is not None


def test_outage_marks_nothing_missing(admin: Any, moto_server: Any, db: Session, tmp_path: Path) -> None:
    made = cloud_location(admin, moto_server.endpoint)
    build_bucket(made, tmp_path)
    root = add_root(admin, made["location"]["id"])
    assert scan(db, root["id"], "full")[0] == "completed"
    present = {k for k, a in files(db, root["id"]).items() if a.status == "present"}
    assert len(present) == 3
    moto_server.stop()
    outcome, row = scan(db, root["id"])
    assert outcome == "failed"
    assert row.message and "couldn't be listed" in row.message and "Nothing was marked missing" in row.message
    assert {k for k, a in files(db, root["id"]).items() if a.status == "present"} == present


def test_scan_of_every_library_survives_one_outage(
    admin: Any, moto_server: Any, db: Session, tmp_path: Path, music_dir: Path
) -> None:
    made = cloud_location(admin, moto_server.endpoint)
    build_bucket(made, tmp_path)
    remote = add_root(admin, made["location"]["id"], enabled=True)
    make_mp3(music_dir / "local.mp3", title="Local", artist="Here")
    admin.post(ROOTS, json={"name": "Local", "path": str(music_dir), "enabled": True})
    moto_server.stop()
    scan_row, _ = scanner.request_scan(db, root_id=None, kind="incremental", trigger="manual", enqueue=False)
    db.commit()
    assert scanner.run_scan(scan_row.id, "test-worker") == "completed"
    db.expire_all()
    done = db.get(LibraryScan, scan_row.id)
    assert done is not None and done.files_added == 1 and done.errors == 1
    assert "couldn't be listed" in done.error_samples[0]["error"]
    assert files(db, remote["id"]) == {}


def test_empty_listing_marks_nothing_missing(
    cloud: dict[str, Any], admin: Any, db: Session, tmp_path: Path
) -> None:
    build_bucket(cloud, tmp_path)
    root = add_root(admin, cloud["location"]["id"])
    assert scan(db, root["id"], "full")[0] == "completed"
    for key in list(keys(cloud)):
        cloud["client"].delete_object(Bucket=cloud["bucket"], Key=key)
    outcome, row = scan(db, root["id"])
    assert outcome == "completed" and row.files_missing == 0
    assert "listing is empty" in row.error_samples[0]["error"]
    assert all(a.status == "present" for a in files(db, root["id"]).values())


def test_paging_over_a_thousand_objects(
    cloud: dict[str, Any], admin: Any, db: Session, tmp_path: Path
) -> None:
    for i in range(1003):
        put(cloud, f"aaa/filler-{i:04d}.txt", b"x")
    mp3 = make_mp3(tmp_path / "z.mp3", title="After the fillers", artist="Pager")
    put(cloud, "zzz/one.mp3", mp3.read_bytes())
    put(cloud, "zzz/two.mp3", mp3.read_bytes())
    root = add_root(admin, cloud["location"]["id"])
    before = usage.pending(cloud["location"]["id"]).get("requests_class_a", 0)
    outcome, row = scan(db, root["id"], "full")
    assert outcome == "completed" and row.files_added == 2
    assert set(files(db, root["id"])) == {"zzz/one.mp3", "zzz/two.mp3"}
    assert (
        usage.pending(cloud["location"]["id"]).get("requests_class_a", 0) - before >= 2
    )  # two listing pages


def test_known_copies_never_become_files(
    cloud: dict[str, Any], admin: Any, db: Session, tmp_path: Path, music_dir: Path
) -> None:
    mp3 = make_mp3(music_dir / "song.mp3", title="Replicated", artist="Copy")
    local = admin.post(ROOTS, json={"name": "Local", "path": str(music_dir), "enabled": False}).json()
    assert scan(db, local["id"], "full")[0] == "completed"
    original = next(iter(files(db, local["id"]).values()))
    root = add_root(admin, cloud["location"]["id"])
    put(cloud, "replicas/song.mp3", mp3.read_bytes())
    put(cloud, "own/new.mp3", make_mp3(tmp_path / "own.mp3", title="Its own", artist="Copy").read_bytes())
    copy = MediaAssetLocation(asset_type="audio", asset_id=original.id,
                              location_id=uuid.UUID(cloud["location"]["id"]), object_key="replicas/song.mp3",
                              role="replica", state="present")  # fmt: skip
    db.add(copy)
    db.commit()
    outcome, row = scan(db, root["id"], "full")
    assert outcome == "completed" and row.files_added == 1
    assert set(files(db, root["id"])) == {"own/new.mp3"}
    db.refresh(copy)
    assert copy.last_seen_at is not None
    assert db.scalar(select(Track.id).where(Track.title == "Replicated")) is not None
    assert len(list(db.scalars(select(Track).where(Track.title == "Replicated")))) == 1


def test_scan_object_adds_updates_and_removes(
    cloud: dict[str, Any], admin: Any, db: Session, tmp_path: Path, dispatched: list[Any]
) -> None:
    root = add_root(admin, cloud["location"]["id"], enabled=True)
    root_id = uuid.UUID(root["id"])
    mp3 = make_mp3(tmp_path / "a.mp3", title="Event", artist="Bucket")
    put(cloud, "Bucket/Event.mp3", mp3.read_bytes())
    put(cloud, "Bucket/Event.lrc", LRC.encode())
    assert scanner.scan_object(db, root_id, "Bucket/Event.mp3") == "added"
    db.commit()
    audio = files(db, root["id"])["Bucket/Event.mp3"]
    lyrics = db.get(TrackLyrics, audio.track_id)
    assert lyrics is not None and lyrics.source == "sidecar"
    assert scanner.scan_object(db, root_id, "Bucket/Event.mp3") == "unchanged"
    assert scanner.scan_object(db, root_id, "Bucket/readme.txt") == "ignored"
    assert scanner.scan_object(db, root_id, "../escape.mp3") == "ignored"
    # a removal is confirmed with a HEAD request before the file is marked missing
    assert scanner.scan_object(db, root_id, "Bucket/never-there.mp3") == "ignored"
    delete(cloud, "Bucket/Event.mp3")
    assert scanner.scan_object(db, root_id, "Bucket/Event.mp3") == "missing"
    db.commit()
    assert files(db, root["id"])["Bucket/Event.mp3"].status == "missing"
    # it comes back
    put(cloud, "Bucket/Event.mp3", mp3.read_bytes())
    assert scanner.scan_object(db, root_id, "Bucket/Event.mp3") == "updated"
    db.commit()
    assert files(db, root["id"])["Bucket/Event.mp3"].status == "present"
    scanner.queue_scan_object(db, root_id, "Bucket/Event.mp3")
    db.commit()
    assert ("library.scan_object", {"root_id": str(root_id), "key": "Bucket/Event.mp3"}) in dispatched
    # a disabled library ignores events
    admin.patch(f"{ROOTS}/{root_id}", json={"enabled": False})
    db.expire_all()
    assert scanner.scan_object(db, root_id, "Bucket/Event.mp3") == "ignored"


def test_scan_of_a_folder_of_a_remote_library(
    cloud: dict[str, Any], admin: Any, db: Session, tmp_path: Path
) -> None:
    build_bucket(cloud, tmp_path)
    root = add_root(admin, cloud["location"]["id"], excluded_patterns=["Extras/**"])
    r = admin.post("/api/v1/library/scan", json={"root_id": root["id"], "kind": "incremental"})
    assert r.status_code == 202
    db.expire_all()
    scan_id = uuid.UUID(r.json()["id"])
    assert scanner.run_scan(scan_id, "test-worker") == "completed"
    with pytest.raises(Exception, match="no folder"):
        scanner.normalize_sub_path(db, uuid.UUID(root["id"]), "Nowhere")
    assert scanner.normalize_sub_path(db, uuid.UUID(root["id"]), "Daft Punk/") == "Daft Punk"
    scan_row, _ = scanner.request_scan(db, root_id=uuid.UUID(root["id"]), kind="full", trigger="manual",
                                       enqueue=False, sub_path="Daft Punk")  # fmt: skip
    db.commit()
    assert scanner.run_scan(scan_row.id, "test-worker") == "completed"
    db.expire_all()
    done = db.get(LibraryScan, scan_row.id)
    assert done is not None and done.files_seen == 1 and done.files_missing == 0


def test_read_only_remote_library_is_never_written(
    admin: Any, moto_s3: str, db: Session, tmp_path: Path
) -> None:
    made = cloud_location(admin, moto_s3, mode="read_only")
    build_bucket(made, tmp_path)
    root_out = add_root(admin, made["location"]["id"], excluded_patterns=["Extras/**"])
    assert root_out["read_only"] is True
    assert scan(db, root_out["id"], "full")[0] == "completed"
    before = keys(made)
    root = db.get(LibraryRoot, uuid.UUID(root_out["id"]))
    assert root is not None
    audio = files(db, root_out["id"])["Daft Punk/RAM/01 Give Life Back.mp3"]
    assert media.write_sidecar(db, audio, ".lrc", b"[00:01.00]x") is False
    with pytest.raises(ReadOnlyLocation):
        media.store_new(db, root, "new.mp3", tmp_path / "01.mp3", move=False)
    with pytest.raises(ReadOnlyLocation):
        media.move_within(db, audio, "Elsewhere/01.mp3")
    with pytest.raises(ReadOnlyLocation):
        media.rewrite_file(db, audio, lambda path: None)
    with pytest.raises(ReadOnlyLocation):
        media.delete_primary(db, audio, reason="test")
    # deleting objects later doesn't make the scan write anything either
    assert scan(db, root_out["id"])[0] == "completed"
    assert keys(made) == before


def test_location_for_a_library_must_be_enabled_and_tested(admin: Any, moto_s3: str) -> None:
    provider = create_s3_provider(admin, moto_s3)
    location = create_s3_location(admin, provider["id"], make_bucket(moto_s3))
    add_root(admin, location["id"], expect=422)
    test_and_enable(admin, location["id"])
    assert add_root(admin, location["id"])["storage"]["remote"] is True
    assert StorageLocation is not None
