"""Demo mode (SONARA_DEMO_MODE): temporary guests, restricted features, purging."""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update

from sonara.core.config import get_settings
from sonara.db.session import session_scope
from sonara.models import Playlist, User
from sonara.services import demo
from tests.helpers import ApiClient, complete_setup

pytestmark = pytest.mark.integration


@pytest.fixture
def demo_on(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "demo_mode", True)


def new_client(app: Any) -> TestClient:
    return TestClient(app, base_url="https://testserver", client=("203.0.113.20", 4000))


def guest(app: Any) -> tuple[TestClient, ApiClient, dict[str, Any]]:
    c = new_client(app)
    api = ApiClient(c)
    r = api.post("/api/v1/auth/demo")
    assert r.status_code == 201, r.text
    return c, api, r.json()


def test_demo_off_by_default(app: Any) -> None:
    with new_client(app) as c:
        complete_setup(c)
        assert c.get("/api/v1/auth/demo").json() == {"enabled": False, "guest_hours": None, "restricted": {}}
        assert c.post("/api/v1/auth/demo").status_code == 404
        assert c.get("/api/v1/system/info").json()["demo_mode"] is False
        me = c.get("/api/v1/auth/me")
        assert me.status_code == 200 and me.json()["features"]["demo"] is None


def test_guest_session_permissions_and_info(app: Any, demo_on: None) -> None:
    with new_client(app) as c:
        complete_setup(c)
        info = c.get("/api/v1/auth/demo").json()
        assert info["enabled"] is True and info["guest_hours"] == 3 and "uploads" in info["restricted"]
        assert c.get("/api/v1/system/info").json()["demo_mode"] is True
        # the operator is an ordinary account
        assert c.get("/api/v1/auth/me").json()["features"]["demo"]["guest"] is False
    c, api, body = guest(app)
    with c:
        assert body["features"]["demo"]["guest"] is True  # in the session response itself
        assert body["user"]["username"].startswith("guest-")
        assert sorted(body["user"]["permissions"]) == sorted(demo.GUEST_PERMISSIONS)
        me = api.get("/api/v1/auth/me").json()
        assert me["features"]["demo"]["guest"] is True and me["features"]["demo"]["expires_at"]
        assert me["features"]["demo"]["restricted"] == demo.RESTRICTED
        # own things work
        r = api.post("/api/v1/playlists", json={"name": "Guest mix"})
        assert r.status_code == 201, r.text
        # administration does not
        assert api.get("/api/v1/users").status_code == 403
        # restricted features answer demo_restricted
        r = api.post(
            "/api/v1/auth/password", json={"current_password": "x", "new_password": "a-long-new-password"}
        )
        assert r.status_code == 403 and r.json()["error"]["code"] == "demo_restricted"
        assert r.json()["error"]["details"]["feature"] == "account"


def test_registration_closed_in_demo(app: Any, demo_on: None) -> None:
    with new_client(app) as c:
        admin = complete_setup(c)
        accounts = admin.get("/api/v1/settings/accounts").json()
        accounts.update(public_registration=True)
        assert admin.put("/api/v1/settings/accounts", json=accounts).status_code == 200
    with new_client(app) as c:
        assert c.get("/api/v1/system/info").json()["registration_open"] is False
        r = c.post("/api/v1/auth/register", json={"username": "listener", "password": "a-strong-password"})
        assert r.status_code == 403


def test_guests_and_people_are_invisible_to_each_other(app: Any, demo_on: None) -> None:
    with new_client(app) as c:
        admin = complete_setup(c)
        c2, api, _ = guest(app)
        with c2:
            assert api.get("/api/v1/people", params={"q": "adm"}).json()["items"] == []
        people = admin.get("/api/v1/people", params={"q": "guest"}).json()["items"]
        assert people == []
        users = admin.get("/api/v1/users").json()["items"]
        assert all(not u["username"].startswith("guest-") for u in users)


def test_purge_removes_expired_guests_and_their_things(app: Any, demo_on: None) -> None:
    with new_client(app) as c:
        complete_setup(c)
    c, api, body = guest(app)
    with c:
        assert api.post("/api/v1/playlists", json={"name": "Temporary"}).status_code == 201
    c2, _, other = guest(app)
    c2.close()
    with session_scope() as db:
        assert demo.purge(db) == 0  # nobody expired yet
        db.execute(update(User).where(User.username == body["user"]["username"])
                   .values(created_at=User.created_at - timedelta(hours=4)))  # fmt: skip
    with session_scope() as db:
        assert demo.purge(db) == 1
    with session_scope() as db:
        names = set(db.scalars(select(User.username)))
        assert body["user"]["username"] not in names and other["user"]["username"] in names
        assert db.scalar(select(Playlist).where(Playlist.name == "Temporary")) is None
    # the session of a removed guest no longer works
    with c:
        assert api.get("/api/v1/auth/me").status_code == 401


def test_purge_removes_every_guest_once_demo_mode_is_off(app: Any, demo_on: None,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    with new_client(app) as c:
        complete_setup(c)
    guest(app)[0].close()
    monkeypatch.setattr(get_settings(), "demo_mode", False)
    with session_scope() as db:
        assert demo.purge(db) == 1
        assert demo.guest_count(db) == 0


def test_guest_limits(app: Any, demo_on: None, monkeypatch: pytest.MonkeyPatch) -> None:
    with new_client(app) as c:
        complete_setup(c)
    monkeypatch.setattr(get_settings(), "demo_max_guests", 1)
    guest(app)[0].close()
    with new_client(app) as c:
        r = c.post("/api/v1/auth/demo")
        assert r.status_code == 503 and "full" in r.json()["error"]["message"]
    monkeypatch.setattr(get_settings(), "demo_max_guests", 100)
    monkeypatch.setattr(get_settings(), "demo_guests_per_ip", 3)
    with new_client(app) as c:
        # two attempts from this address already (one refused because the demo was full); three per hour
        answers = [c.post("/api/v1/auth/demo") for _ in range(3)]
        assert [r.status_code for r in answers] == [201, 429, 429]
        assert "minutes" in answers[1].json()["error"]["message"]


RANDOM = "0190f5a4-0000-7000-8000-000000000001"
RESTRICTED_CALLS = [
    ("post", "/api/v1/me/api-keys", {"name": "k", "scopes": ["library:read"]}, "account"),
    ("post", "/api/v1/auth/2fa/setup", {"password": "x"}, "account"),
    ("post", "/api/v1/auth/oidc/link", {}, "account"),
    ("post", "/api/v1/integrations/spotify/authorize", {}, "account"),
    ("post", "/api/v1/integrations/tidal/authorize", {}, "account"),
    ("patch", "/api/v1/me", {"email": "guest@example.org"}, "account"),
    ("post", "/api/v1/me/widgets", {"name": "w"}, "public_sharing"),
    ("put", "/api/v1/me/public-profile", {"enabled": True}, "public_sharing"),
    ("post", "/api/v1/playlists", {"name": "Everyone", "visibility": "authenticated"}, "public_sharing"),
    ("put", f"/api/v1/playlists/{RANDOM}/members/{RANDOM}", {"role": "viewer"}, "public_sharing"),
    ("post", "/api/v1/subscriptions", {"url": "https://example.org/feed.xml"}, "outbound"),
    ("post", "/api/v1/me/event-webhooks", {"url": "https://example.org/hook"}, "outbound"),
    ("post", "/api/v1/me/webhooks", {"url": "https://example.org/hook"}, "outbound"),
    ("post", "/api/v1/imports/youtube", {"url": "https://www.youtube.com/playlist?list=x"}, "outbound"),
    ("post", "/api/v1/integrations/resolve", {"url": "https://example.org/feed.xml"}, "outbound"),
    ("post", f"/api/v1/tracks/{RANDOM}/lyrics/fetch", {}, "shared_changes"),
    ("post", f"/api/v1/tracks/{RANDOM}/lyrics/share", {}, "public_sharing"),
    ("post", f"/api/v1/tracks/{RANDOM}/lyrics/report", {"reason": "x"}, "public_sharing"),
    ("post", f"/api/v1/tracks/{RANDOM}/original/search", {}, "shared_changes"),
    ("post", f"/api/v1/compilations/{RANDOM}/process", {"mode": "virtual"}, "shared_changes"),
    ("post", f"/api/v1/imports/{RANDOM}/find", {}, "acquisition"),
    ("post", f"/api/v1/me/wishlist/{RANDOM}/find-source", {}, "acquisition"),
    # Phase 38: every Migration route refuses guests (router-level no_demo)
    ("post", "/api/v1/migration/sources", {"adapter": "files"}, "migration"),
    ("post", "/api/v1/migration/jobs", {"plan_id": RANDOM}, "migration"),
    ("post", f"/api/v1/migration/sources/{RANDOM}/test", {}, "migration"),
]


def test_restricted_features_refuse_guests(app: Any, demo_on: None) -> None:
    with new_client(app) as c:
        complete_setup(c)
    c, api, _ = guest(app)
    with c:
        for method, url, body, feature in RESTRICTED_CALLS:
            r = getattr(api, method)(url, json=body)
            assert r.status_code == 403, (url, r.status_code, r.text)
            error = r.json()["error"]
            assert error["code"] == "demo_restricted" and error["details"]["feature"] == feature, (url, error)
        # an unchanged email (null) in the profile is fine
        assert api.patch("/api/v1/me", json={"email": None, "display_name": "Explorer"}).status_code == 200
        # private playlists are fine; exports never show file locations
        playlist = api.post("/api/v1/playlists", json={"name": "Mine"}).json()
        r = api.get(f"/api/v1/playlists/{playlist['id']}/export", params={"format": "m3u8"})
        assert r.status_code == 200
        me = api.get("/api/v1/auth/me").json()
        assert me["features"]["offline_downloads"] is False


def test_operator_is_not_restricted(app: Any, demo_on: None) -> None:
    with new_client(app) as c:
        admin = complete_setup(c)
        r = admin.post("/api/v1/me/api-keys", json={"name": "ops", "scopes": ["library:read"]})
        assert r.status_code == 201, r.text
        r = admin.post("/api/v1/playlists", json={"name": "Staff picks", "visibility": "authenticated"})
        assert r.status_code == 201, r.text


def test_signing_out_removes_the_guest(app: Any, demo_on: None) -> None:
    with new_client(app) as c:
        complete_setup(c)
    c, api, body = guest(app)
    with c:
        assert api.post("/api/v1/playlists", json={"name": "Gone soon"}).status_code == 201
        assert api.post("/api/v1/auth/logout").status_code == 204
    with session_scope() as db:
        assert db.scalar(select(User).where(User.username == body["user"]["username"])) is None
        assert db.scalar(select(Playlist).where(Playlist.name == "Gone soon")) is None


def test_the_demo_playlist_is_subscribed_downloaded_and_shown_to_guests(
    setup: dict[str, Any], fake: Any, demo_on: None, monkeypatch: pytest.MonkeyPatch, app: Any
) -> None:
    from sonara.models import AcquisitionSource, SourceSubscription
    from sonara.providers.acquisition import youtube
    from sonara.providers.acquisition.base import CollectionInfo
    from sonara.services import subscriptions
    from tests.integration.fakes import PLAYLIST, V2, V3, run_jobs

    fake.add(V2, "Nova Lines - Afterglow", uploader="Nova Lines")
    fake.add(V3, "Kestrel - Low Tide (Official Audio)", uploader="Kestrel")
    fake.collection = CollectionInfo(ref=youtube.playlist(PLAYLIST), title="Open Sounds", uploader="Demo",
                                     entries=[fake.media[V2], fake.media[V3]])  # fmt: skip
    settings = get_settings()
    with session_scope() as db:
        assert demo.ensure_playlist(db)["state"] == "off"  # no playlist configured
    monkeypatch.setattr(settings, "demo_playlist", f"https://www.youtube.com/playlist?list={PLAYLIST}")
    monkeypatch.setattr(settings, "demo_playlist_max_tracks", 10)
    with session_scope() as db:
        state = demo.ensure_playlist(db)
    assert state["state"] == "ready", state
    with session_scope() as db:
        sub = db.scalar(select(SourceSubscription))
        assert sub is not None and sub.acquisition_mode == "automatic" and sub.max_entries == 10
        grant = db.scalar(select(AcquisitionSource).where(AcquisitionSource.scope_value == PLAYLIST))
        assert (
            grant is not None and grant.scope_type == "playlist"
        )  # downloads allowed from that playlist only
    # the first sync downloads both tracks; the next check names the playlist after its source
    from sonara.models import SourceSyncRun

    with session_scope() as db:
        for run_id in list(db.scalars(select(SourceSyncRun.id).where(SourceSyncRun.state == "queued"))):
            subscriptions.run_sync(run_id)
    with session_scope() as db:
        assert run_jobs(db)
    with session_scope() as db:
        state = demo.ensure_playlist(db)
        assert state["name"] == "Open Sounds"
        assert demo.ensure_playlist(db)["playlist_id"] == state["playlist_id"]  # idempotent
    c, api, body = guest(app)
    with c:
        info = body["features"]["demo"]
        assert info["playlist"] == {"id": state["playlist_id"], "name": "Open Sounds"}
        assert "playlist_status" not in info  # only the operator sees the setup status
        entries = api.get(f"/api/v1/playlists/{state['playlist_id']}/entries").json()["items"]
        assert [e["track"]["title"] for e in entries if e["track"]] == ["Afterglow", "Low Tide"]
    me = setup["admin"].get("/api/v1/auth/me").json()
    assert me["features"]["demo"]["playlist_status"]["state"] == "ready"


def test_an_unusable_demo_playlist_is_explained(setup: dict[str, Any], demo_on: None,
                                              monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    monkeypatch.setattr(get_settings(), "demo_playlist", "https://example.org/not-a-playlist")
    with session_scope() as db:
        state = demo.ensure_playlist(db)
    assert state["state"] == "error" and "SONARA_DEMO_PLAYLIST" in state["message"]
