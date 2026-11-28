"""Regression tests for the pre-release security review."""

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import LibraryScan
from sonara.services import backup, oidc
from sonara.services.library import scanner
from sonara.services.library.transcode import snap_bitrate
from tests.audio import make_mp3
from tests.helpers import ADMIN, ApiClient, complete_setup, login

pytestmark = pytest.mark.integration


def test_redirect_and_bitrate_helpers() -> None:
    for bad in (
        "//evil.example",
        "/\\evil",
        "/\t/evil.example",
        "/\n/evil.example",
        "https://evil.example",
        "",
    ):
        assert oidc.safe_next(bad) == "/"
    assert oidc.safe_next("/stats?range=7d") == "/stats?range=7d"
    assert [snap_bitrate(v) for v in (32, 100, 111, 112, 300, 512)] == [64, 96, 96, 96, 320, 320]


def test_sign_in_lockout_is_per_address(app: Any, client: TestClient) -> None:
    complete_setup(client)
    with TestClient(app, base_url="http://testserver", client=("203.0.113.9", 4000)) as attacker:
        for _ in range(10):
            attacker.post("/api/v1/auth/login", json={"username": "admin", "password": "wrong-password"})
        r = attacker.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN["password"]})
        assert r.status_code == 429  # this address is locked out of the account...
    with TestClient(app, base_url="http://testserver", client=("198.51.100.7", 4000)) as owner:
        login(owner, "admin", ADMIN["password"])  # ...but the real user, elsewhere, isn't


@pytest.fixture
def library(client: TestClient, music_dir: Path, db: Session) -> dict[str, Any]:
    make_mp3(music_dir / "clean.mp3", title="Clean Song", artist="Band", album="One", seconds=60)
    make_mp3(music_dir / "rude.mp3", title="Rude Song", artist="Band", album="One", track="2/10", explicit=True,
             seconds=60)  # fmt: skip
    admin = complete_setup(client)
    admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)})
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        scanner.run_scan(scan_id)
    tracks = {t["title"]: t["id"] for t in admin.get("/api/v1/tracks").json()["items"]}
    return {"admin": admin, "tracks": tracks}


def test_restricted_users_cannot_copy_or_export_hidden_tracks(app: Any, library: dict[str, Any]) -> None:
    admin: ApiClient = library["admin"]
    t = library["tracks"]
    user = admin.post("/api/v1/users", json={"username": "teen", "password": "teen-password-1",
                                             "roles": ["user"]}).json()  # fmt: skip
    admin.patch(f"/api/v1/users/{user['id']}", json={"restrictions": {"hide_explicit": True}})
    shared = admin.post("/api/v1/playlists", json={"name": "Family\nMix", "visibility": "authenticated",
                                                   "track_ids": [t["Clean Song"], t["Rude Song"]]}).json()  # fmt: skip
    assert shared["name"] == "Family Mix"  # control characters never reach file formats
    with TestClient(app, base_url="http://testserver") as c:
        teen = login(c, "teen", "teen-password-1")
        for fmt in ("json", "csv", "m3u8"):
            text = teen.get(f"/api/v1/playlists/{shared['id']}/export", params={"format": fmt}).text
            assert "Rude Song" not in text and "Clean Song" in text
        own = teen.post("/api/v1/playlists", json={"name": "Mine"}).json()
        r = teen.post(f"/api/v1/playlists/{own['id']}/tracks", json={"playlist_id": shared["id"]})
        assert r.json()["added"] == 1
        copy = teen.post(f"/api/v1/playlists/{shared['id']}/duplicate", json={}).json()
        assert copy["entry_count"] == 1
        merged = teen.post(
            f"/api/v1/playlists/{own['id']}/merge", json={"playlist_ids": [shared["id"]]}
        ).json()
        assert merged["added"] == 1
        assert "Rude Song" not in teen.get("/api/v1/me/export").text


def test_m3u_and_csv_exports_are_neutralized(library: dict[str, Any], db: Session) -> None:
    from sonara.models import Playlist

    admin: ApiClient = library["admin"]
    pl = admin.post(
        "/api/v1/playlists", json={"name": "Plain", "track_ids": [library["tracks"]["Clean Song"]]}
    ).json()
    # Even a name that got in some other way can't add lines to an M3U file.
    row = db.get(Playlist, pl["id"])
    assert row is not None
    row.name = "Evil\r\n\\\\attacker\\share\\a.mp3"
    db.commit()
    lines = admin.get(f"/api/v1/playlists/{pl['id']}/export", params={"format": "m3u8"}).text.splitlines()
    assert lines[1] == "#PLAYLIST:Evil  \\\\attacker\\share\\a.mp3" and len(lines) == 4
    row.name = "\t=cmd"
    db.commit()
    data = admin.get(f"/api/v1/playlists/{pl['id']}/export", params={"format": "csv"}).text
    assert "Clean Song" in data


def test_restore_refuses_unknown_tables(tmp_path: Path, library: dict[str, Any]) -> None:
    manifest = {"format": "sonara-backup", "format_version": 1, "alembic_revision": "0001", "includes": [],
                "tables": {'x"; DROP TABLE users; --': {"columns": ["id"], "rows": 0}}}  # fmt: skip
    path = tmp_path / "evil.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        for name, data in (
            ("manifest.json", json.dumps(manifest).encode()),
            ('db/x"; DROP TABLE users; --.csv', b""),
        ):
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    with pytest.raises(backup.BackupError, match="unknown table"):
        backup.restore(path)
    # The installation is intact (the restore stopped before dropping anything it couldn't put back).
    assert library["admin"].get("/api/v1/tracks").status_code == 200


def test_private_webhooks_only_for_administrators(app: Any, library: dict[str, Any]) -> None:
    admin: ApiClient = library["admin"]
    admin.put(
        "/api/v1/settings/notifications", json={"webhooks_enabled": True, "allow_private_networks": True}
    )
    admin.post("/api/v1/users", json={"username": "lan", "password": "lan-password-1", "roles": ["user"]})
    lan_hook = {"name": "LAN", "kind": "generic", "url": "http://192.168.1.20:8123/hook"}
    assert admin.post("/api/v1/me/webhooks", json=lan_hook).status_code == 201
    with TestClient(app, base_url="http://testserver") as c:
        user = login(c, "lan", "lan-password-1")
        assert user.post("/api/v1/me/webhooks", json=lan_hook).status_code == 422
        public = {"name": "Pub", "kind": "generic", "url": "https://hooks.example.com/x"}
        assert user.post("/api/v1/me/webhooks", json=public).status_code == 201


def test_others_viewing_a_smart_playlist_dont_refresh_it(
    app: Any, library: dict[str, Any], db: Session
) -> None:
    from sonara.models import SmartPlaylist

    admin: ApiClient = library["admin"]
    smart = admin.post("/api/v1/smart-playlists", json={
        "name": "All", "visibility": "authenticated",
        "rules": {"match": "all", "rules": [{"field": "title", "op": "contains", "value": "song"}]}}).json()  # fmt: skip
    pid = smart["playlist"]["id"]
    sp = db.get(SmartPlaylist, pid)
    assert sp is not None
    sp.dirty = True
    db.commit()
    admin.post(
        "/api/v1/users", json={"username": "kid", "password": "kid-password-1", "roles": ["restricted"]}
    )
    kid_id = next(u["id"] for u in admin.get("/api/v1/users", params={"q": "kid"}).json()["items"])
    admin.patch(f"/api/v1/users/{kid_id}", json={"restrictions": {"hide_explicit": True}})
    with TestClient(app, base_url="http://testserver") as c:
        kid = login(c, "kid", "kid-password-1")
        kid.get(f"/api/v1/playlists/{pid}")
    db.expire_all()
    sp = db.get(SmartPlaylist, pid)
    assert sp is not None and sp.dirty is True  # still waiting for the owner or the scheduler
    assert admin.get(f"/api/v1/playlists/{pid}").json()["entry_count"] == 2  # the owner's view, unrestricted
