"""Backups and restores, maintenance mode, the update check and low-disk warnings."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.config import get_settings
from sonara.models import BackupRecord, LibraryScan
from sonara.services import backup, maintenance
from sonara.services.library import scanner
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration


@pytest.fixture
def installed(client: TestClient, music_dir: Path, db: Session) -> dict[str, Any]:
    make_mp3(music_dir / "a.mp3", title="Keep Me", artist="Band", album="Saved", seconds=60)
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    track = admin.get("/api/v1/tracks").json()["items"][0]
    return {"admin": admin, "track": track}


def test_backup_and_restore_round_trip(
    installed: dict[str, Any], db: Session, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin: ApiClient = installed["admin"]
    keep = admin.post(
        "/api/v1/playlists", json={"name": "Keep", "track_ids": [installed["track"]["id"]]}
    ).json()
    settings = get_settings()
    # A secret key file (rather than SONARA_SECRET_KEY) goes into the backup.
    monkeypatch.setattr(settings, "secret_key", None)
    key_file = settings.resolved_config_dir / "secret.key"
    key_file.parent.mkdir(parents=True, exist_ok=True)
    key_file.write_text("original-secret-key-value-for-the-backup-test-123\n")
    art = settings.resolved_artwork_dir / "aa" / "user-cover.webp"
    art.parent.mkdir(parents=True, exist_ok=True)
    art.write_bytes(b"artwork bytes")

    path, manifest = backup.create(backup.Options(), path=tmp_path / "sonara-backup-test.tar.gz")
    assert manifest["format"] == "sonara-backup" and manifest["alembic_revision"]
    assert manifest["tables"]["playlists"]["rows"] == 1 and manifest["tables"]["tracks"]["rows"] == 1
    assert set(manifest["includes"]) == {"secret_key", "artwork"}
    names = backup.inspect(path).members
    assert (
        "db/playlists.csv" in names and "config/secret.key" in names and "artwork/aa/user-cover.webp" in names
    )

    # Change things after the backup...
    admin.delete(f"/api/v1/playlists/{keep['id']}")
    admin.post("/api/v1/playlists", json={"name": "Made later"})
    key_file.write_text("a-different-key-written-after-the-backup-456789\n")
    art.unlink()
    db.close()

    # ...and restore: everything is back as it was.
    lines: list[str] = []
    backup.restore(path, log=lines.append)
    assert lines[0] == "Dropping the current schema" and lines[-1] == "Migrating to the current version"
    names_now = [p["name"] for p in admin.get("/api/v1/playlists").json()["playlists"]]
    assert names_now == ["Keep"]
    assert key_file.read_text().startswith("original-secret-key")
    assert (key_file.parent / "secret.key.before-restore").read_text().startswith("a-different-key")
    assert art.read_bytes() == b"artwork bytes"
    assert (
        admin.get(f"/api/v1/playlists/{keep['id']}/entries").json()["items"][0]["track"]["title"] == "Keep Me"
    )


def test_restore_refuses_bad_files(tmp_path: Path, installed: dict[str, Any]) -> None:
    def archive(name: str, members: dict[str, bytes]) -> Path:
        path = tmp_path / name
        with tarfile.open(path, "w:gz") as tar:
            for member, data in members.items():
                info = tarfile.TarInfo(member)
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
        return path

    good = {
        "format": "sonara-backup",
        "format_version": 1,
        "alembic_revision": "0001",
        "tables": {},
        "includes": [],
    }
    with pytest.raises(backup.BackupError, match="unsafe path"):
        backup.inspect(archive("a.tar.gz", {"manifest.json": json.dumps(good).encode(), "../evil": b"x"}))
    with pytest.raises(backup.BackupError, match="not a Sonara backup"):
        backup.inspect(archive("b.tar.gz", {"readme.txt": b"hi"}))
    with pytest.raises(backup.BackupError, match="newer Sonara"):
        backup.inspect(
            archive("c.tar.gz", {"manifest.json": json.dumps({**good, "format_version": 9}).encode()})
        )
    unknown = archive(
        "d.tar.gz", {"manifest.json": json.dumps({**good, "alembic_revision": "9999"}).encode()}
    )
    with pytest.raises(backup.BackupError, match="unknown to this Sonara version"):
        backup.restore(unknown)


def test_backups_api_schedule_and_retention(
    app: Any, installed: dict[str, Any], db: Session, dispatched: list[Any]
) -> None:
    from sonara.worker import tasks

    admin: ApiClient = installed["admin"]
    r = admin.post("/api/v1/admin/backups")
    assert r.status_code == 202 and r.json()["status"] == "queued"
    record_id = r.json()["id"]
    assert ("maintenance.backup", {"record_id": record_id}) in dispatched
    assert tasks.maintenance_backup(record_id=record_id) == "completed"
    listed = admin.get("/api/v1/admin/backups").json()["items"]
    assert listed[0]["status"] == "completed" and listed[0]["file_present"] is True
    assert listed[0]["details"]["rows"] > 0
    download = admin.get(f"/api/v1/admin/backups/{record_id}/download")
    assert download.status_code == 200 and download.content[:2] == b"\x1f\x8b"  # gzip
    note = admin.get("/api/v1/notifications", params={"category": "system"}).json()["items"][0]
    assert note["title"] == "Backup completed"

    # Scheduled backups keep only the newest `keep`; manual ones stay.
    admin.put("/api/v1/settings/backups", json={"enabled": True, "interval": "daily", "keep": 1,
                                                "include_secret_key": False, "include_artwork": False})  # fmt: skip
    for _ in range(2):
        assert tasks.maintenance_backup() == "completed"
    db.expire_all()
    scheduled = list(db.scalars(select(BackupRecord).where(BackupRecord.kind == "scheduled")))
    assert len(scheduled) == 1 and scheduled[0].details["includes"] == []
    assert len(list(backup.backup_dir().glob("sonara-backup-*.tar.gz"))) == 2  # one manual + one scheduled

    admin.post("/api/v1/users", json={"username": "viewer", "password": "viewer-password", "roles": ["user"]})
    with TestClient(app, base_url="http://testserver") as c:
        viewer = login(c, "viewer", "viewer-password")
        assert viewer.get("/api/v1/admin/backups").status_code == 403
        assert viewer.get(f"/api/v1/admin/backups/{record_id}/download").status_code == 403
    assert admin.delete(f"/api/v1/admin/backups/{record_id}").status_code == 204
    assert admin.get(f"/api/v1/admin/backups/{record_id}/download").status_code == 404


def test_maintenance_mode(app: Any, installed: dict[str, Any]) -> None:
    admin: ApiClient = installed["admin"]
    admin.post("/api/v1/users", json={"username": "fan", "password": "fan-password-1", "roles": ["user"]})
    r = admin.put("/api/v1/settings/maintenance", json={"maintenance_mode": True, "message": "Moving disks, back at 9.",
                                                        "check_for_updates": False})  # fmt: skip
    assert r.status_code == 200, r.text
    info = admin.get("/api/v1/system/info").json()
    assert info["maintenance"] == {"enabled": True, "message": "Moving disks, back at 9."}
    assert admin.get("/api/v1/tracks").status_code == 200  # administrators keep working
    with TestClient(app, base_url="http://testserver") as c:
        fan = login(c, "fan", "fan-password-1")  # signing in still works...
        assert fan.get("/api/v1/auth/me").status_code == 200
        blocked = fan.get("/api/v1/tracks")  # ...but nothing else does
        assert blocked.status_code == 503 and blocked.json()["error"]["code"] == "maintenance"
        assert blocked.json()["error"]["message"] == "Moving disks, back at 9."
        admin.put("/api/v1/settings/maintenance", json={"maintenance_mode": False, "message": ""})
        assert fan.get("/api/v1/tracks").status_code == 200


def test_update_check_and_low_disk(
    installed: dict[str, Any], db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.services import health
    from sonara.services.health import StorageUsage

    assert maintenance.newer("v1.2.0", "1.1.9") and maintenance.newer("1.0.0", "1.0.0-rc.2")
    assert not maintenance.newer("v0.1.0", "0.1.0") and not maintenance.newer("1.0.0-rc.1", "1.0.0")

    admin: ApiClient = installed["admin"]
    assert admin.post("/api/v1/admin/update/check").status_code == 409  # off by default
    calls: list[httpx.Request] = []

    def github(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(
            200,
            json={
                "tag_name": "v99.0.0",
                "html_url": "https://github.com/Open-Sonara/Sonara/releases/tag/v99.0.0",
            },
        )

    monkeypatch.setattr(maintenance, "transport", httpx.MockTransport(github))
    admin.put(
        "/api/v1/settings/maintenance",
        json={"maintenance_mode": False, "message": "", "check_for_updates": True},
    )
    status = admin.post("/api/v1/admin/update/check").json()
    assert status["available"] is True and status["latest"] == "v99.0.0" and status["enabled"] is True
    assert calls[0].headers["user-agent"].startswith("Sonara/") and "Cookie" not in calls[0].headers
    titles = [
        n["title"] for n in admin.get("/api/v1/notifications", params={"category": "system"}).json()["items"]
    ]
    assert "Sonara v99.0.0 is available" in titles

    monkeypatch.setattr(health, "storage_usage", lambda: [
        StorageUsage("Data", "/data", 100 * 1024**3, 2 * 1024**3, 98 * 1024**3),
        StorageUsage("Music", "/music", 100 * 1024**3, 50 * 1024**3, 50 * 1024**3),
    ])  # fmt: skip
    assert maintenance.check_disk(db) == ["Data"]
    db.commit()
    titles = [
        n["title"] for n in admin.get("/api/v1/notifications", params={"category": "system"}).json()["items"]
    ]
    assert "Low disk space: Data" in titles

    me = admin.get("/api/v1/auth/me").json()
    assert me["features"] == {
        "offline_downloads": True,
        "webhooks": True,
        "single_sign_on": False,
        "demo": None,
    }


def test_relocate_library_folders(installed: dict[str, Any], music_dir: Path, db: Session) -> None:
    from sonara.cli import main
    from sonara.models import LibraryRoot

    base = get_settings().library_bases[0]
    target = base / "moved-library"
    assert main(["library", "relocate", "--from", str(music_dir), "--to", str(target), "--dry-run"]) == 0
    db.expire_all()
    assert db.scalar(select(LibraryRoot.path)) == str(music_dir)
    assert main(["library", "relocate", "--from", str(music_dir), "--to", str(target)]) == 0
    db.expire_all()
    assert Path(db.scalar(select(LibraryRoot.path))).as_posix() == target.as_posix()
    # A destination outside the allowed locations is refused.
    assert main(["library", "relocate", "--from", str(target), "--to", "/somewhere/else"]) == 1
