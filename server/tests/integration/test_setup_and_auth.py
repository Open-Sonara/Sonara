from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from tests.helpers import ADMIN, ApiClient, complete_setup, create_admin, login

pytestmark = pytest.mark.integration


def new_client(app: Any) -> TestClient:
    return TestClient(app, base_url="http://testserver")


# --- setup wizard -----------------------------------------------------------------------------------


def test_fresh_install_status(client: TestClient) -> None:
    body = client.get("/api/v1/setup/status").json()
    assert body == {
        "completed": False,
        "admin_exists": False,
        "requires_setup_token": False,
        "steps": {
            "admin": False,
            "library": False,
            "audio": False,
            "integrations": False,
            "background": False,
        },
    }
    info = client.get("/api/v1/system/info").json()
    assert info["setup_completed"] is False and info["registration_open"] is False


def test_full_setup_flow(client: TestClient, music_dir: Any) -> None:
    api = create_admin(client)
    me = api.get("/api/v1/auth/me").json()
    assert me["user"]["roles"] == ["admin"]
    assert "users.manage" in me["user"]["permissions"]
    assert client.cookies.get("sonara_session")

    # Step 2: library root
    r = api.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir), "read_only": True})
    assert r.status_code == 201, r.text
    assert r.json()["health"]["exists"] is True

    # Step 3: audio + library preferences
    audio = api.get("/api/v1/settings/audio").json()
    audio["preferred_formats"] = ["opus", "flac"]
    assert api.put("/api/v1/settings/audio", json=audio).status_code == 200
    library = api.get("/api/v1/settings/library").json()
    assert api.put("/api/v1/settings/library", json=library).status_code == 200

    # Step 4: integrations are listed honestly: unshipped ones say which phase delivers them
    integrations = {i["id"]: i for i in api.get("/api/v1/integrations").json()["items"]}
    assert set(integrations) >= {"spotify", "youtube", "musicbrainz"}
    assert integrations["spotify"]["status"] == "not_configured"
    assert integrations["youtube"]["status"] == "configured"
    assert integrations["lrclib"]["status"] == "configured"  # free and keyless: on by default
    unshipped = [i for i in integrations.values() if not i["available"]]
    assert all(i["status"] == "unavailable" and i["available_in"] for i in unshipped)
    assert api.post("/api/v1/setup/integrations/ack").status_code == 204

    # Step 5: background
    background = api.get("/api/v1/settings/background").json()
    background["scan_interval_minutes"] = 60
    assert api.put("/api/v1/settings/background", json=background).json()["scan_interval_minutes"] == 60

    status = client.get("/api/v1/setup/status").json()
    assert status["steps"] == dict.fromkeys(status["steps"], True)
    assert status["completed"] is False

    # Step 6: summary + complete
    summary = api.get("/api/v1/setup/summary").json()
    assert summary["library_roots"][0]["name"] == "Main"
    assert summary["settings"]["audio"]["preferred_formats"] == ["opus", "flac"]
    assert set(summary["services"]) == {"database", "redis", "worker", "scheduler"}
    assert summary["services"]["database"]["status"] == "ok"

    done = api.post("/api/v1/setup/complete")
    assert done.status_code == 200
    assert client.get("/api/v1/setup/status").json()["completed"] is True
    assert api.post("/api/v1/setup/complete").json()["error"]["code"] == "setup_already_completed"


def test_second_admin_creation_is_rejected(app: Any) -> None:
    with new_client(app) as first, new_client(app) as second:
        create_admin(first)
        r = second.post("/api/v1/setup/admin", json={**ADMIN, "username": "intruder"})
        assert r.status_code == 409
        assert r.json()["error"]["code"] == "setup_admin_exists"


def test_setup_admin_validates_password(client: TestClient) -> None:
    r = client.post("/api/v1/setup/admin", json={"username": "admin", "password": "short"})
    assert r.status_code == 422
    assert "password" in r.json()["error"]["details"]["fields"]
    r = client.post("/api/v1/setup/admin", json={"username": "longusername", "password": "LongUsername"})
    assert r.status_code == 422


def test_setup_token_required_when_configured(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from pydantic import SecretStr

    from sonara.core.config import get_settings

    monkeypatch.setattr(get_settings(), "setup_token", SecretStr("let-me-in"))
    assert client.get("/api/v1/setup/status").json()["requires_setup_token"] is True
    r = client.post("/api/v1/setup/admin", json={**ADMIN, "setup_token": "wrong"})
    assert r.status_code == 403
    r = client.post("/api/v1/setup/admin", json={**ADMIN, "setup_token": "let-me-in"})
    assert r.status_code == 201


def test_wizard_endpoints_require_admin(client: TestClient) -> None:
    assert client.get("/api/v1/setup/summary").status_code == 401
    assert client.post("/api/v1/setup/complete").status_code == 401
    assert client.put("/api/v1/settings/audio", json={}).status_code == 401


def test_settings_validation_errors_map_to_fields(client: TestClient) -> None:
    api = create_admin(client)
    r = api.put("/api/v1/settings/library", json={"organization_template": "{artist}/{album}"})
    assert r.status_code == 422
    assert "organization_template" in r.json()["error"]["details"]["fields"]
    r = api.put("/api/v1/settings/audio", json={"unknown": 1})
    assert r.status_code == 422
    assert api.get("/api/v1/settings/nope").status_code == 404


# --- authentication ----------------------------------------------------------------------------------


def test_login_logout_and_me(app: Any) -> None:
    with new_client(app) as setup_client:
        complete_setup(setup_client)
    with new_client(app) as c:
        assert c.get("/api/v1/auth/me").status_code == 401
        api = login(c, ADMIN["username"].upper(), ADMIN["password"])  # usernames are case-insensitive
        assert api.get("/api/v1/auth/me").json()["user"]["username"] == "admin"
        assert api.post("/api/v1/auth/logout").status_code == 204
        assert c.get("/api/v1/auth/me").status_code == 401


def test_invalid_credentials_and_rate_limit(app: Any) -> None:
    from sonara.core.config import get_settings

    with new_client(app) as c:
        complete_setup(c)
    with new_client(app) as c:
        limit = get_settings().login_rate_limit_per_user
        for _ in range(limit):
            r = c.post("/api/v1/auth/login", json={"username": "admin", "password": "nope-nope-nope"})
            assert r.status_code == 401
            assert r.json()["error"]["code"] == "invalid_credentials"
        r = c.post("/api/v1/auth/login", json={"username": "admin", "password": ADMIN["password"]})
        assert r.status_code == 429
        assert int(r.headers["Retry-After"]) > 0
        r = c.post("/api/v1/auth/login", json={"username": "ghost", "password": "whatever-123"})
        assert r.status_code == 401


def test_csrf_required_for_cookie_auth(app: Any) -> None:
    with new_client(app) as c:
        api = create_admin(c)
        r = c.patch("/api/v1/me", json={"display_name": "No CSRF"})
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "csrf_failed"
        r = c.patch("/api/v1/me", json={"display_name": "Bad"}, headers={"X-CSRF-Token": "wrong"})
        assert r.status_code == 403
        assert api.patch("/api/v1/me", json={"display_name": "With CSRF"}).status_code == 200


def test_bearer_token_auth_without_csrf(app: Any) -> None:
    with new_client(app) as c:
        complete_setup(c)
    with new_client(app) as c:
        r = c.post(
            "/api/v1/auth/login",
            json={**{k: ADMIN[k] for k in ("username", "password")}, "issue_token": True},
        )
        token = r.json()["token"]
        assert token
    with new_client(app) as bare:
        headers = {"Authorization": f"Bearer {token}"}
        assert bare.get("/api/v1/auth/me", headers=headers).status_code == 200
        assert bare.patch("/api/v1/me", json={"display_name": "Via API"}, headers=headers).status_code == 200
        assert bare.get("/api/v1/auth/me", headers={"Authorization": "Bearer nope"}).status_code == 401


def test_refresh_rotates_token(app: Any) -> None:
    with new_client(app) as c:
        api = create_admin(c)
        old = c.cookies.get("sonara_session")
        r = api.post("/api/v1/auth/refresh")
        assert r.status_code == 200
        new = c.cookies.get("sonara_session")
        assert new and new != old
        assert api.get("/api/v1/auth/me").status_code == 200
    with new_client(app) as stale:
        stale.cookies.set("sonara_session", old)
        assert stale.get("/api/v1/auth/me").status_code == 401


def test_sessions_list_and_revoke(app: Any) -> None:
    with new_client(app) as c:
        complete_setup(c)
    with new_client(app) as a, new_client(app) as b:
        api_a = login(a, ADMIN["username"], ADMIN["password"])
        login(b, ADMIN["username"], ADMIN["password"])
        sessions = api_a.get("/api/v1/auth/sessions").json()["items"]
        assert len(sessions) >= 2
        other = next(s for s in sessions if not s["current"])
        assert api_a.delete(f"/api/v1/auth/sessions/{other['id']}").status_code == 204
        remaining = {s["id"] for s in api_a.get("/api/v1/auth/sessions").json()["items"]}
        assert other["id"] not in remaining


def test_password_change_revokes_other_sessions(app: Any) -> None:
    with new_client(app) as c:
        complete_setup(c)
    with new_client(app) as a, new_client(app) as b:
        api_a = login(a, ADMIN["username"], ADMIN["password"])
        login(b, ADMIN["username"], ADMIN["password"])
        r = api_a.post(
            "/api/v1/auth/password",
            json={"current_password": "wrong-password", "new_password": "another-good-pass"},
        )
        assert r.status_code == 422
        r = api_a.post(
            "/api/v1/auth/password",
            json={"current_password": ADMIN["password"], "new_password": "another-good-pass"},
        )
        assert r.status_code == 204
        assert api_a.get("/api/v1/auth/me").status_code == 200
        assert b.get("/api/v1/auth/me").status_code == 401
        login(b, ADMIN["username"], "another-good-pass")


def test_preferences_roundtrip(client: TestClient) -> None:
    api = create_admin(client)
    prefs = api.get("/api/v1/me/preferences").json()
    assert prefs["theme"] == "dark" and prefs["accent_color"] is None
    r = api.put(
        "/api/v1/me/preferences",
        json={
            "theme": "light",
            "accent_color": "#FF7A45",
            "streaming_quality": "custom",
            "custom_bitrate_kbps": 128,
        },
    )
    assert r.status_code == 200
    assert r.json()["accent_color"] == "#ff7a45"
    bad = api.put("/api/v1/me/preferences", json={"streaming_quality": "custom"})
    assert bad.status_code == 422
    assert api.put("/api/v1/me/preferences", json={"accent_color": "red"}).status_code == 422


def test_error_envelope_and_request_id(client: TestClient) -> None:
    r = client.get("/api/v1/does-not-exist", headers={"X-Request-ID": "test-request-1234"})
    assert r.status_code == 404
    body = r.json()["error"]
    assert body["code"] == "not_found"
    assert body["request_id"] == "test-request-1234"
    assert r.headers["X-Request-ID"] == "test-request-1234"


def test_registration_closed_by_default_and_invites(app: Any) -> None:
    with new_client(app) as c:
        admin = complete_setup(c)
        r = admin.post("/api/v1/invites", json={"role": "user", "expires_in_hours": 1})
        assert r.status_code == 201
        token = r.json()["token"]
        assert r.json()["path"].endswith(token)
        assert r.json()["invite"]["status"] == "pending"

    with new_client(app) as guest:
        body = {"username": "newbie", "password": "a-strong-password"}
        r = guest.post("/api/v1/auth/register", json=body)
        assert r.status_code == 403
        assert r.json()["error"]["code"] == "registration_closed"

        assert guest.get(f"/api/v1/auth/invites/{token}").json()["valid"] is True
        r = guest.post("/api/v1/auth/register", json={**body, "invite_token": token})
        assert r.status_code == 201, r.text
        assert r.json()["user"]["roles"] == ["user"]
        assert guest.get(f"/api/v1/auth/invites/{token}").json() == {
            "valid": False,
            "role": None,
            "email": None,
            "expires_at": None,
            "claim": None,
        }

    with new_client(app) as again:
        r = again.post("/api/v1/auth/register", json={"username": "second", "password": "a-strong-password",
                                                      "invite_token": token})  # fmt: skip
        assert r.status_code == 403


def test_public_registration(app: Any) -> None:
    with new_client(app) as c:
        admin = complete_setup(c)
        accounts = admin.get("/api/v1/settings/accounts").json()
        accounts.update(public_registration=True, default_role="restricted")
        assert admin.put("/api/v1/settings/accounts", json=accounts).status_code == 200
    with new_client(app) as guest:
        assert guest.get("/api/v1/system/info").json()["registration_open"] is True
        r = guest.post(
            "/api/v1/auth/register", json={"username": "listener", "password": "a-strong-password"}
        )
        assert r.status_code == 201
        assert r.json()["user"]["roles"] == ["restricted"]
        r = guest.post(
            "/api/v1/auth/register", json={"username": "LISTENER", "password": "a-strong-password"}
        )
        assert r.status_code == 409


def test_disabled_user_cannot_login_and_is_signed_out(app: Any) -> None:
    with new_client(app) as c:
        admin = complete_setup(c)
        user = admin.post(
            "/api/v1/users", json={"username": "temp", "password": "temp-password-1", "roles": ["user"]}
        ).json()
        with new_client(app) as u:
            login(u, "temp", "temp-password-1")
            assert admin.patch(f"/api/v1/users/{user['id']}", json={"is_active": False}).status_code == 200
            assert u.get("/api/v1/auth/me").status_code == 401
            r = u.post("/api/v1/auth/login", json={"username": "temp", "password": "temp-password-1"})
            assert r.status_code == 403
            assert r.json()["error"]["code"] == "account_disabled"


def test_api_client_helper_keeps_csrf(client: TestClient) -> None:
    api = ApiClient(client)
    assert api.csrf is None
    create_admin(client)


def test_settings_limits(client: TestClient) -> None:
    api = create_admin(client)
    limits = api.get("/api/v1/settings/limits").json()
    assert limits["max_download_concurrency"] >= 1
    assert client.get("/api/v1/settings/limits", headers={"Authorization": "Bearer nope"}).status_code == 401
