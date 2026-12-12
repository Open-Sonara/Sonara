from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.helpers import complete_setup, login
from tests.vault_automation_helpers import recent_database_point

pytestmark = pytest.mark.integration


def new_client(app: Any) -> TestClient:
    return TestClient(app, base_url="http://testserver")


# --- users & permissions -------------------------------------------------------------------------------


def test_user_crud(client: TestClient) -> None:
    admin = complete_setup(client)
    r = admin.post(
        "/api/v1/users",
        json={
            "username": "Alice",
            "password": "alice-password",
            "email": "Alice@Example.com",
            "roles": ["user"],
        },
    )
    assert r.status_code == 201, r.text
    alice = r.json()
    assert alice["username"] == "alice" and alice["email"] == "alice@example.com"
    assert alice["display_name"] == "alice"

    dup = admin.post("/api/v1/users", json={"username": "ALICE", "password": "alice-password"})
    assert dup.status_code == 409
    assert "username" in dup.json()["error"]["details"]["fields"]
    dup_email = admin.post(
        "/api/v1/users",
        json={"username": "alice2", "password": "alice-password", "email": "alice@example.COM"},
    )
    assert dup_email.status_code == 409

    r = admin.patch(
        f"/api/v1/users/{alice['id']}", json={"roles": ["library_manager"], "display_name": "Alice L"}
    )
    assert r.status_code == 200
    assert r.json()["roles"] == ["library_manager"] and r.json()["display_name"] == "Alice L"

    page = admin.get("/api/v1/users", params={"q": "ali"}).json()
    assert [u["username"] for u in page["items"]] == ["alice"]

    recent_database_point()  # Sonara Vault: deleting an account needs a recent database point
    assert admin.delete(f"/api/v1/users/{alice['id']}").status_code == 204
    assert admin.get(f"/api/v1/users/{alice['id']}").status_code == 404


def test_users_pagination(client: TestClient) -> None:
    admin = complete_setup(client)
    for i in range(5):
        assert (
            admin.post(
                "/api/v1/users", json={"username": f"user{i}", "password": "a-long-password"}
            ).status_code
            == 201
        )
    seen: list[str] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        page = admin.get("/api/v1/users", params=params).json()
        seen += [u["username"] for u in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == sorted(seen)
    assert len(seen) == 6 and len(set(seen)) == 6
    assert admin.get("/api/v1/users", params={"cursor": "garbage"}).status_code == 400


def test_last_admin_is_protected(client: TestClient) -> None:
    admin = complete_setup(client)
    me = admin.get("/api/v1/auth/me").json()["user"]
    assert admin.patch(f"/api/v1/users/{me['id']}", json={"roles": ["user"]}).status_code == 403
    assert admin.patch(f"/api/v1/users/{me['id']}", json={"is_active": False}).status_code == 403
    assert admin.delete(f"/api/v1/users/{me['id']}").status_code == 403


def test_standard_user_cannot_reach_admin_endpoints(app: Any) -> None:
    with new_client(app) as c:
        admin = complete_setup(c)
        admin.post("/api/v1/users", json={"username": "bob", "password": "bob-password-1", "roles": ["user"]})
    with new_client(app) as c:
        bob = login(c, "bob", "bob-password-1")
        for method, url in [
            ("get", "/api/v1/users"),
            ("get", "/api/v1/roles"),
            ("get", "/api/v1/invites"),
            ("get", "/api/v1/settings"),
            ("get", "/api/v1/system/status"),
            ("get", "/api/v1/admin/audit-logs"),
            ("get", "/api/v1/library/browse"),
            ("post", "/api/v1/library/roots"),
        ]:
            r = getattr(bob, method)(
                url, **({"json": {"name": "x", "path": "/x"}} if method == "post" else {})
            )
            assert r.status_code == 403, (url, r.status_code)
            assert r.json()["error"]["code"] == "forbidden"
        assert bob.get("/api/v1/library/roots").status_code == 200  # library.view
        assert bob.get("/api/v1/integrations").status_code == 200


def test_roles_listing(client: TestClient) -> None:
    admin = complete_setup(client)
    roles = {r["code"]: r for r in admin.get("/api/v1/roles").json()["items"]}
    assert set(roles) == {"admin", "library_manager", "user", "restricted"}
    assert roles["restricted"]["permissions"] == ["library.stream", "library.view"]
    from sonara.services.permissions import PERMISSIONS

    assert set(roles["admin"]["permissions"]) == set(PERMISSIONS)


def test_invite_revoke_and_listing(client: TestClient) -> None:
    admin = complete_setup(client)
    created = admin.post("/api/v1/invites", json={"role": "restricted", "email": "guest@example.com"}).json()
    assert admin.delete(f"/api/v1/invites/{created['invite']['id']}").status_code == 204
    invites = admin.get("/api/v1/invites").json()["items"]
    assert invites[0]["status"] == "revoked" and invites[0]["created_by"]["username"] == "admin"
    assert client.get(f"/api/v1/auth/invites/{created['token']}").json()["valid"] is False


def test_invite_email_must_match(app: Any) -> None:
    with new_client(app) as c:
        admin = complete_setup(c)
        token = admin.post("/api/v1/invites", json={"email": "guest@example.com"}).json()["token"]
    with new_client(app) as g:
        body = {"username": "guest", "password": "guest-password", "invite_token": token}
        assert g.post("/api/v1/auth/register", json={**body, "email": "other@example.com"}).status_code == 422
        assert g.post("/api/v1/auth/register", json={**body, "email": "Guest@Example.com"}).status_code == 201


# --- library roots ---------------------------------------------------------------------------------------


def test_library_root_lifecycle(client: TestClient, music_dir: Path) -> None:
    admin = complete_setup(client)
    r = admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir), "read_only": True})
    assert r.status_code == 201, r.text
    root = r.json()
    assert root["path"] == os.path.realpath(music_dir)

    bad = admin.patch(f"/api/v1/library/roots/{root['id']}", json={"managed": True})
    assert bad.status_code == 422  # read-only roots cannot be managed
    r = admin.patch(f"/api/v1/library/roots/{root['id']}", json={"read_only": False, "managed": True})
    assert r.status_code == 200 and r.json()["managed"] is True

    nested = music_dir / "inner"
    nested.mkdir()
    overlap = admin.post("/api/v1/library/roots", json={"name": "Inner", "path": str(nested)})
    assert overlap.status_code == 409

    recent_database_point()  # Sonara Vault: removing a library root needs a recent database point
    assert admin.delete(f"/api/v1/library/roots/{root['id']}").status_code == 204
    assert music_dir.exists(), "deleting a root must never touch files"


def test_library_root_path_safety(client: TestClient, music_dir: Path, tmp_root: Path) -> None:
    admin = complete_setup(client)
    outside = tmp_root / "outside"
    outside.mkdir(exist_ok=True)
    for path in [str(outside), str(music_dir / ".." / ".." / "outside"), "relative/path", "/etc"]:
        r = admin.post("/api/v1/library/roots", json={"name": "Bad", "path": path})
        assert r.status_code == 400, (path, r.text)
        assert r.json()["error"]["code"] == "path_not_allowed"
    missing = admin.post("/api/v1/library/roots", json={"name": "Missing", "path": str(music_dir / "nope")})
    assert missing.status_code == 422


def test_create_library_folder_without_permission(
    client: TestClient, music_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A music folder Docker created as root: Sonara (PUID/PGID) can't make folders in it.
    admin = complete_setup(client)

    def denied(self: Path, *args: Any, **kwargs: Any) -> None:
        raise PermissionError(13, "Permission denied", str(self))

    monkeypatch.setattr(Path, "mkdir", denied)
    r = admin.post(
        "/api/v1/library/roots",
        json={"name": "Music", "path": str(music_dir / "Music"), "managed": True, "create": True},
    )
    assert r.status_code == 422, r.text
    assert "PUID/PGID" in r.json()["error"]["details"]["fields"]["path"][0]


def test_create_empty_managed_library(client: TestClient, music_dir: Path) -> None:
    admin = complete_setup(client)
    target = music_dir / "Managed" / "Library"
    r = admin.post(
        "/api/v1/library/roots",
        json={"name": "Managed", "path": str(target), "managed": True, "create": True},
    )
    assert r.status_code == 201, r.text
    assert target.is_dir()
    assert r.json()["managed"] is True and r.json()["health"]["writable"] is True


def test_browse_is_restricted_to_bases(client: TestClient, music_dir: Path, music_base: Path) -> None:
    admin = complete_setup(client)
    (music_dir / "Rock").mkdir()
    (music_dir / ".hidden").mkdir()
    (music_dir / "file.flac").write_bytes(b"")

    top = admin.get("/api/v1/library/browse").json()
    assert top["path"] is None
    assert [e["path"] for e in top["entries"]] == [str(music_base)]

    listing = admin.get("/api/v1/library/browse", params={"path": str(music_dir)}).json()
    assert [e["name"] for e in listing["entries"]] == ["Rock"]
    assert listing["parent"] == os.path.realpath(music_dir.parent)

    base_listing = admin.get("/api/v1/library/browse", params={"path": str(music_base)}).json()
    assert base_listing["parent"] is None

    escape = admin.get("/api/v1/library/browse", params={"path": str(music_base / "..")})
    assert escape.status_code == 400


# --- system & audit ------------------------------------------------------------------------------------------


def test_health_endpoints(client: TestClient) -> None:
    assert client.get("/api/v1/health").json() == {"status": "ok"}
    ready = client.get("/api/v1/health/ready")
    assert ready.status_code == 200
    assert ready.json()["checks"] == {"database": "ok", "redis": "ok", "migrations": "ok"}


def test_system_status_reports_missing_processes(client: TestClient) -> None:
    admin = complete_setup(client)
    status = admin.get("/api/v1/system/status").json()
    assert status["services"]["database"]["status"] == "ok"
    assert status["services"]["redis"]["status"] == "ok"
    assert status["services"]["worker"]["status"] == "down"
    assert status["services"]["scheduler"]["status"] == "down"
    assert any(s["label"] == "Data" for s in status["storage"])

    from sonara.core.redis import get_redis
    from sonara.services.health import SCHEDULER_HEARTBEAT_KEY, WORKER_HEARTBEAT_PREFIX, write_heartbeat

    write_heartbeat(get_redis(), WORKER_HEARTBEAT_PREFIX + "w1")
    write_heartbeat(get_redis(), SCHEDULER_HEARTBEAT_KEY)
    status = admin.get("/api/v1/system/status").json()
    assert status["services"]["worker"]["status"] == "ok"
    assert status["services"]["scheduler"]["status"] == "ok"


def test_audit_log_records_admin_actions_without_secrets(client: TestClient) -> None:
    admin = complete_setup(client)
    admin.post("/api/v1/users", json={"username": "carol", "password": "carol-password"})
    entries = admin.get("/api/v1/admin/audit-logs").json()["items"]
    actions = [e["action"] for e in entries]
    assert "user.create" in actions and "setup.complete" in actions
    assert "carol-password" not in str(entries)
    only = admin.get("/api/v1/admin/audit-logs", params={"action": "user.create"}).json()["items"]
    assert {e["action"] for e in only} == {"user.create"}


def test_openapi_is_served(client: TestClient) -> None:
    spec = client.get("/api/openapi.json").json()
    assert spec["info"]["title"] == "Sonara API"
    assert "/api/v1/auth/login" in spec["paths"]
