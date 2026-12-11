from __future__ import annotations

import os
import shutil
import time
import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import AudioFile, LibraryScan, Track
from sonara.services.library import scanner
from tests.audio import make_flac, make_mp3, make_wav, png_bytes
from tests.helpers import ApiClient, complete_setup, login
from tests.vault_automation_helpers import recent_database_point

pytestmark = pytest.mark.integration


def build_library(root: Path) -> None:
    cover = png_bytes((30, 160, 90))
    make_mp3(root / "Daft Punk" / "RAM" / "01.mp3", title="Give Life Back to Music", artist="Daft Punk",
             album="Random Access Memories", album_artist="Daft Punk", track="1/13", year="2013", picture=cover)  # fmt: skip
    make_mp3(root / "Daft Punk" / "RAM" / "08.mp3", title="Get Lucky (feat. Pharrell Williams)", artist="Daft Punk",
             album="Random Access Memories", album_artist="Daft Punk", track="8/13", year="2013", picture=cover)  # fmt: skip
    make_flac(root / "Sigur Rós" / "Takk" / "02 Glósóli.flac",
              tags={"title": "Glósóli", "artist": "Sigur Rós", "album": "Takk...", "tracknumber": "2", "date": "2005"})  # fmt: skip
    (root / "Sigur Rós" / "Takk" / "cover.png").write_bytes(png_bytes((10, 10, 120)))
    make_flac(root / "Compilation" / "01.flac",
              tags={"title": "Duet", "artist": ["Singer A", "Singer B"], "album": "Now 99", "compilation": "1"})  # fmt: skip
    make_wav(root / "loose" / "field-recording.wav", title="Field Recording", artist="Unknown Recorder")


def setup_library(client: TestClient, music_dir: Path) -> tuple[ApiClient, str]:
    build_library(music_dir)
    admin = complete_setup(client)
    r = admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir), "read_only": True})
    assert r.status_code == 201, r.text
    return admin, r.json()["id"]


def run_pending_scans(db: Session) -> list[str]:
    db.expire_all()
    ids = list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued")))
    return [scanner.run_scan(scan_id, "test-worker") for scan_id in ids]


def test_root_creation_queues_scan_after_commit(client: TestClient, music_dir: Path, db: Session,
                                                 dispatched: list[Any]) -> None:  # fmt: skip
    setup_library(client, music_dir)
    assert [name for name, _ in dispatched] == ["library.scan"]
    scan_id = dispatched[0][1]["scan_id"]
    scan = db.get(LibraryScan, uuid.UUID(scan_id))
    assert scan is not None
    assert scan.state == "queued"
    assert scan.trigger == "root_added"


def test_full_scan_builds_catalog(client: TestClient, music_dir: Path, db: Session) -> None:
    admin, _root_id = setup_library(client, music_dir)
    assert run_pending_scans(db) == ["completed"]

    stats = admin.get("/api/v1/library/stats").json()
    assert stats["tracks"] == 5
    assert stats["albums"] == 3
    assert stats["unreadable_files"] == 0

    scans = admin.get("/api/v1/library/scans").json()["items"]
    assert scans[0]["state"] == "completed"
    assert scans[0]["files_added"] == 5

    artists = {a["name"]: a for a in admin.get("/api/v1/artists").json()["items"]}
    assert {"Daft Punk", "Pharrell Williams", "Sigur Rós", "Singer A", "Singer B", "Various Artists",
            "Unknown Recorder"} <= set(artists)  # fmt: skip
    assert artists["Daft Punk"]["album_count"] == 1
    assert artists["Daft Punk"]["artwork_url"]

    albums = {a["title"]: a for a in admin.get("/api/v1/albums").json()["items"]}
    assert albums["Now 99"]["artist"]["name"] == "Various Artists"
    assert albums["Now 99"]["compilation"] is True
    ram = admin.get(f"/api/v1/albums/{albums['Random Access Memories']['id']}").json()
    assert [t["track_number"] for t in ram["tracks"]] == [1, 8]
    assert ram["year"] == 2013
    assert ram["artwork_colors"]["primary"].startswith("#")
    lucky = ram["tracks"][1]
    assert [a["name"] for a in lucky["artists"]] == ["Daft Punk", "Pharrell Williams"]
    assert lucky["format"]["codec"] == "mp3"
    assert lucky["format"]["playability"] == "native"

    takk = admin.get(f"/api/v1/albums/{albums['Takk...']['id']}").json()
    assert takk["artwork_url"], "folder cover.png should be used"
    assert takk["tracks"][0]["format"]["lossless"] is True


def test_artwork_endpoint_serves_thumbnails(client: TestClient, music_dir: Path, db: Session) -> None:
    admin, _ = setup_library(client, music_dir)
    run_pending_scans(db)
    album = next(a for a in admin.get("/api/v1/albums").json()["items"] if a["artwork_url"])
    full = admin.get(album["artwork_url"])
    assert full.status_code == 200
    assert full.headers["content-type"] == "image/png"
    thumb = admin.get(album["artwork_url"], params={"size": 64})
    assert thumb.headers["content-type"] == "image/webp"
    assert "immutable" in thumb.headers["cache-control"]
    assert admin.get(f"/api/v1/artwork/{uuid.uuid4()}").status_code == 404


def test_streaming_supports_ranges(client: TestClient, music_dir: Path, db: Session) -> None:
    admin, _ = setup_library(client, music_dir)
    run_pending_scans(db)
    track = next(t for t in admin.get("/api/v1/tracks").json()["items"] if t["format"]["codec"] == "mp3")
    full = admin.get(track["stream_url"])
    assert full.status_code == 200
    assert full.headers["content-type"] == "audio/mpeg"
    assert full.headers["accept-ranges"] == "bytes"
    size = int(full.headers["content-length"])
    assert size == track["format"]["size_bytes"]

    part = admin.get(track["stream_url"], headers={"Range": "bytes=100-199"})
    assert part.status_code == 206
    assert part.headers["content-range"] == f"bytes 100-199/{size}"
    assert part.content == full.content[100:200]

    bad = admin.get(track["stream_url"], headers={"Range": f"bytes={size + 10}-"})
    assert bad.status_code == 416


def test_stream_requires_permission(app: Any, music_dir: Path, db: Session) -> None:
    with TestClient(app, base_url="http://testserver") as c:
        admin, _ = setup_library(c, music_dir)
        run_pending_scans(db)
        track = admin.get("/api/v1/tracks").json()["items"][0]
        admin.post(
            "/api/v1/users",
            json={"username": "listener", "password": "listener-pass", "roles": ["restricted"]},
        )
    with TestClient(app, base_url="http://testserver") as anon:
        assert anon.get(track["stream_url"]).status_code == 401
    with TestClient(app, base_url="http://testserver") as c:
        listener = login(c, "listener", "listener-pass")
        assert listener.get(track["stream_url"], headers={"Range": "bytes=0-9"}).status_code == 206
        assert listener.post("/api/v1/library/scan", json={}).status_code == 403


def test_search(client: TestClient, music_dir: Path, db: Session) -> None:
    admin, _ = setup_library(client, music_dir)
    run_pending_scans(db)

    def titles(q: str) -> list[str]:
        return [t["title"] for t in admin.get("/api/v1/search", params={"q": q}).json()["tracks"]]

    assert "Get Lucky (feat. Pharrell Williams)" in titles("get luck")  # prefix
    assert "Glósóli" in titles("glosoli")  # accent-insensitive
    assert "Get Lucky (feat. Pharrell Williams)" in titles("pharell")  # typo + featured artist
    assert "Give Life Back to Music" in titles("random access")  # album text
    result = admin.get("/api/v1/search", params={"q": "sigur"}).json()
    assert result["artists"][0]["name"] == "Sigur Rós"
    assert admin.get("/api/v1/search", params={"q": "takk"}).json()["albums"][0]["title"] == "Takk..."
    assert admin.get("/api/v1/search", params={"q": "zzzzqqq"}).json()["tracks"] == []


def test_incremental_rescan_detects_changes(client: TestClient, music_dir: Path, db: Session) -> None:
    admin, root_id = setup_library(client, music_dir)
    run_pending_scans(db)

    # Unchanged files are skipped.
    assert admin.post("/api/v1/library/scan", json={"root_id": root_id}).status_code == 202
    run_pending_scans(db)
    latest = admin.get("/api/v1/library/scans").json()["items"][0]
    assert latest["files_unchanged"] == 5
    assert latest["files_updated"] == 0

    # Modified file is re-read; removed file is marked missing and hidden.
    target = music_dir / "Daft Punk" / "RAM" / "01.mp3"
    make_mp3(target, title="Give Life Back to Music (Remastered)", artist="Daft Punk",
             album="Random Access Memories", album_artist="Daft Punk", track="1/13", seconds=4)  # fmt: skip
    future = time.time() + 5
    os.utime(target, (future, future))
    (music_dir / "loose" / "field-recording.wav").unlink()
    admin.post("/api/v1/library/scan", json={"root_id": root_id})
    run_pending_scans(db)
    latest = admin.get("/api/v1/library/scans").json()["items"][0]
    assert latest["files_updated"] == 1
    assert latest["files_missing"] == 1
    titles = [t["title"] for t in admin.get("/api/v1/tracks").json()["items"]]
    assert "Give Life Back to Music (Remastered)" in titles
    assert "Field Recording" not in titles
    db.expire_all()
    missing = db.scalar(select(AudioFile).where(AudioFile.status == "missing"))
    assert missing is not None
    assert missing.missing_since is not None

    # The file comes back: present again.
    make_wav(music_dir / "loose" / "field-recording.wav", title="Field Recording", artist="Unknown Recorder")
    admin.post("/api/v1/library/scan", json={"root_id": root_id, "kind": "full"})
    run_pending_scans(db)
    assert "Field Recording" in [t["title"] for t in admin.get("/api/v1/tracks").json()["items"]]
    assert admin.get("/api/v1/library/stats").json()["missing_files"] == 0


def test_empty_root_is_not_treated_as_deleted(client: TestClient, music_dir: Path, db: Session) -> None:
    admin, root_id = setup_library(client, music_dir)
    run_pending_scans(db)
    stash = music_dir.parent / f"{music_dir.name}-stash"
    shutil.move(str(music_dir), str(stash))
    music_dir.mkdir()  # an empty mount point
    try:
        admin.post("/api/v1/library/scan", json={"root_id": root_id})
        run_pending_scans(db)
        latest = admin.get("/api/v1/library/scans").json()["items"][0]
        assert latest["files_missing"] == 0
        assert any("mounted" in e["error"] for e in latest["error_samples"])
        assert admin.get("/api/v1/library/stats").json()["tracks"] == 5
    finally:
        shutil.rmtree(music_dir, ignore_errors=True)
        shutil.move(str(stash), str(music_dir))


def test_unreadable_and_excluded_files(client: TestClient, music_dir: Path, db: Session) -> None:
    admin, _ = setup_library(client, music_dir)
    (music_dir / "broken.mp3").write_bytes(b"garbage" * 50)
    make_mp3(music_dir / "#recycle" / "deleted.mp3")
    run_pending_scans(db)
    stats = admin.get("/api/v1/library/stats").json()
    assert stats["tracks"] == 5
    assert stats["unreadable_files"] == 1
    scan = admin.get("/api/v1/library/scans").json()["items"][0]
    assert scan["errors"] == 1
    assert scan["error_samples"][0]["path"] == "broken.mp3"


def test_duplicate_scan_requests_share_one_job(client: TestClient, music_dir: Path, db: Session) -> None:
    admin, root_id = setup_library(client, music_dir)
    first = admin.post("/api/v1/library/scan", json={"root_id": root_id}).json()
    second = admin.post("/api/v1/library/scan", json={"root_id": root_id}).json()
    assert first["id"] == second["id"]
    cancelled = admin.post(f"/api/v1/library/scans/{first['id']}/cancel").json()
    assert cancelled["state"] == "cancelled"
    assert scanner.run_scan(uuid.UUID(first["id"])) == "skipped"


def test_reconciler_requeues_stale_scans(client: TestClient, music_dir: Path, db: Session,
                                         dispatched: list[Any]) -> None:  # fmt: skip
    setup_library(client, music_dir)
    scan = db.scalar(select(LibraryScan))
    assert scan is not None
    scan.state = "running"
    scan.heartbeat_at = utcnow() - timedelta(hours=1)
    db.commit()
    dispatched.clear()
    assert scanner.reconcile_scans(db) == 1
    db.commit()
    db.refresh(scan)
    assert scan.state == "queued"
    assert dispatched == [("library.scan", {"scan_id": str(scan.id)})]
    assert run_pending_scans(db) == ["completed"]


def test_deleting_root_removes_catalog_entries(client: TestClient, music_dir: Path, db: Session) -> None:
    admin, root_id = setup_library(client, music_dir)
    run_pending_scans(db)
    recent_database_point()  # Sonara Vault: removing a library root needs a recent database point
    assert admin.delete(f"/api/v1/library/roots/{root_id}").status_code == 204
    assert admin.get("/api/v1/library/stats").json()["tracks"] == 0
    assert admin.get("/api/v1/artists").json()["items"] == []
    db.expire_all()
    assert db.scalar(select(Track)) is None
    assert (music_dir / "Daft Punk" / "RAM" / "01.mp3").exists()


def test_pagination_of_tracks_and_albums(client: TestClient, music_dir: Path, db: Session) -> None:
    admin, _ = setup_library(client, music_dir)
    for i in range(7):
        make_mp3(
            music_dir / "Bulk" / f"{i:02}.mp3", title=f"Bulk {i:02}", artist="Bulk Artist", album=f"Bulk {i}"
        )
    run_pending_scans(db)
    for sort in ("title", "added"):
        seen: list[str] = []
        cursor = None
        while True:
            params: dict[str, Any] = {"limit": 3, "sort": sort}
            if cursor:
                params["cursor"] = cursor
            page = admin.get("/api/v1/tracks", params=params).json()
            seen += [t["id"] for t in page["items"]]
            cursor = page["next_cursor"]
            if not cursor:
                break
        assert len(seen) == 12
        assert len(set(seen)) == 12
    albums: list[str] = []
    cursor = None
    while True:
        params = {"limit": 4, "sort": "year"} | ({"cursor": cursor} if cursor else {})
        page = admin.get("/api/v1/albums", params=params).json()
        albums += [a["id"] for a in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert len(albums) == len(set(albums)) == 10


def test_artist_detail(client: TestClient, music_dir: Path, db: Session) -> None:
    admin, _ = setup_library(client, music_dir)
    run_pending_scans(db)
    artists = {a["name"]: a["id"] for a in admin.get("/api/v1/artists").json()["items"]}
    daft = admin.get(f"/api/v1/artists/{artists['Daft Punk']}").json()
    assert [a["title"] for a in daft["albums"]] == ["Random Access Memories"]
    assert len(daft["tracks"]) == 2
    pharrell = admin.get(f"/api/v1/artists/{artists['Pharrell Williams']}").json()
    assert pharrell["albums"] == []
    assert [a["title"] for a in pharrell["appears_on"]] == ["Random Access Memories"]


def test_scheduled_scan_schedule_follows_settings(client: TestClient, db: Session) -> None:
    from sonara.models import ScheduledTask

    admin = complete_setup(client)
    background = admin.get("/api/v1/settings/background").json()
    background.update(scan_interval_minutes=30, scan_enabled=False)
    assert admin.put("/api/v1/settings/background", json=background).status_code == 200
    db.expire_all()
    task = db.scalar(select(ScheduledTask).where(ScheduledTask.task_name == "library.scan_scheduled"))
    assert task is not None
    assert task.interval_seconds == 1800
    assert task.enabled is False
