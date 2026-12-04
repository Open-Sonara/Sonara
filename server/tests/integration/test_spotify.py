"""Spotify connection (OAuth PKCE), import by link and monitored Spotify playlists — against a mock API."""

from __future__ import annotations

import json
import time
import uuid
from collections.abc import Iterator
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core.crypto import decrypt_secret
from sonara.models import ImportBatch, ProviderAccount, SourceSyncRun
from sonara.providers import spotify
from sonara.services import subscriptions
from sonara.services.imports import service as import_service
from tests.audio import make_mp3
from tests.helpers import ApiClient, login
from tests.integration.fakes import FakeProvider, grant, run_jobs

pytestmark = pytest.mark.integration

CLIENT_ID = "0123456789abcdef0123456789abcdef"
OWNED = "1" * 22
FOLLOWED = "2" * 22


def track(tid: str, name: str, artist: str, album: str, ms: int, isrc: str | None = None) -> dict[str, Any]:
    return {"type": "track", "id": tid, "name": name, "artists": [{"name": artist}], "album": {"name": album},
            "duration_ms": ms, "explicit": False, "is_local": False, "external_ids": {"isrc": isrc} if isrc else {}}  # fmt: skip


class FakeSpotify:
    def __init__(self) -> None:
        self.tokens_issued = 0
        self.refreshes = 0
        self.fail_next_api_call_with_401 = False
        self.tracks = [
            track("t" * 22, "Neon Rain", "Nova Lines", "Night Signals", 215000, "QZABC2500001"),
            track("u" * 22, "Glass Garden", "Kestrel", "Field Notes", 198000),
            {"type": "episode", "id": "e" * 22, "name": "A podcast"},
        ]
        self.valid_tokens: set[str] = set()

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        if url.host == "accounts.spotify.com" and url.path == "/api/token":
            form = parse_qs(request.content.decode())
            grant_type = form["grant_type"][0]
            if grant_type == "authorization_code" and form["code"][0] == "bad":
                return httpx.Response(400, json={"error": "invalid_grant"})
            if grant_type == "refresh_token":
                self.refreshes += 1
            self.tokens_issued += 1
            token = f"access-{self.tokens_issued}"
            self.valid_tokens.add(token)
            return httpx.Response(200, json={"access_token": token, "refresh_token": f"refresh-{self.tokens_issued}",
                                             "expires_in": 3600, "scope": " ".join(spotify.SCOPES)})  # fmt: skip
        assert url.host == "api.spotify.com", f"unexpected host {url.host}"
        auth = request.headers.get("Authorization", "")
        if self.fail_next_api_call_with_401 or auth.removeprefix("Bearer ") not in self.valid_tokens:
            self.fail_next_api_call_with_401 = False
            return httpx.Response(401, json={"error": {"status": 401}})
        path = url.path.removeprefix("/v1")
        if path == "/me":
            return httpx.Response(200, json={"id": "zoeyspot", "display_name": "Zoey"})
        if path == "/me/playlists":
            return httpx.Response(200, json={"items": [
                {"id": OWNED, "name": "Mine", "owner": {"id": "zoeyspot", "display_name": "Zoey"}, "items": {"total": 3}},
                {"id": FOLLOWED, "name": "Theirs", "owner": {"id": "other", "display_name": "Other"}, "items": {"total": 9}},
            ], "next": None})  # fmt: skip
        if path == f"/playlists/{FOLLOWED}/items" or path == f"/playlists/{FOLLOWED}":
            return httpx.Response(403, json={"error": {"status": 403}})
        if path == f"/playlists/{OWNED}":
            return httpx.Response(
                200, json={"id": OWNED, "name": "Mine", "owner": {"id": "zoeyspot"}, "items": {"total": 3}}
            )
        if path == f"/playlists/{OWNED}/items":
            offset = int(url.params.get("offset", "0"))
            page = self.tracks[offset : offset + 2]
            next_url = (
                f"https://api.spotify.com/v1/playlists/{OWNED}/items?offset={offset + 2}"
                if offset + 2 < len(self.tracks)
                else None
            )
            return httpx.Response(200, json={"items": [{"item": t} for t in page], "next": next_url})
        return httpx.Response(404, json={"error": {"status": 404}})


@pytest.fixture
def fake_spotify() -> Iterator[FakeSpotify]:
    fake = FakeSpotify()
    spotify.transport = httpx.MockTransport(fake.handler)
    yield fake
    spotify.transport = None


def configure(admin: ApiClient) -> None:
    r = admin.put(
        "/api/v1/settings/integrations",
        json={"spotify_client_id": CLIENT_ID.upper(), "spotify_redirect_uri": None},
    )
    assert r.status_code == 200, r.text


def connect(api: ApiClient, client: TestClient) -> None:
    url = api.post("/api/v1/integrations/spotify/authorize").json()["authorize_url"]
    query = parse_qs(urlsplit(url).query)
    assert query["client_id"] == [CLIENT_ID]
    assert query["code_challenge_method"] == ["S256"]
    assert query["scope"] == ["playlist-read-private playlist-read-collaborative"]
    r = client.get("/api/v1/integrations/spotify/callback", params={"code": "good", "state": query["state"][0]},
                   follow_redirects=False)  # fmt: skip
    assert r.status_code == 303
    assert r.headers["location"] == "/settings/integrations?spotify=connected"


@pytest.fixture
def connected(setup: dict[str, Any], fake_spotify: FakeSpotify, client: TestClient) -> ApiClient:
    admin: ApiClient = setup["admin"]
    configure(admin)
    connect(admin, client)
    return admin


def test_settings_validation_and_status(setup: dict[str, Any], fake_spotify: FakeSpotify) -> None:
    admin: ApiClient = setup["admin"]
    status = admin.get("/api/v1/integrations/spotify").json()
    assert (status["configured"], status["connected"]) == (False, False)
    assert admin.post("/api/v1/integrations/spotify/authorize").status_code == 422
    assert (
        admin.put("/api/v1/settings/integrations", json={"spotify_client_id": "not-hex"}).status_code == 422
    )
    bad_redirect = admin.put("/api/v1/settings/integrations",
                             json={"spotify_client_id": CLIENT_ID, "spotify_redirect_uri": "http://192.168.1.5:8080/cb"})  # fmt: skip
    assert bad_redirect.status_code == 422
    configure(admin)
    status = admin.get("/api/v1/integrations/spotify").json()
    assert status["configured"] is True
    assert status["redirect_uri"] == "http://127.0.0.1:8080/api/v1/integrations/spotify/callback"
    integrations = {i["id"]: i for i in admin.get("/api/v1/integrations").json()["items"]}
    assert integrations["spotify"]["status"] == "configured"


def test_connect_stores_encrypted_tokens(connected: ApiClient, db: Session) -> None:
    status = connected.get("/api/v1/integrations/spotify").json()
    assert status["connected"] is True
    assert status["account"]["display_name"] == "Zoey"
    acct = db.scalar(select(ProviderAccount))
    assert acct is not None
    assert b"access-" not in acct.credentials_encrypted
    assert json.loads(decrypt_secret(acct.credentials_encrypted))["refresh_token"].startswith("refresh-")
    playlists = {
        p["name"]: p for p in connected.get("/api/v1/integrations/spotify/playlists").json()["items"]
    }
    assert playlists["Mine"]["can_monitor"] is True
    assert playlists["Theirs"]["can_monitor"] is False
    assert connected.delete("/api/v1/integrations/spotify").status_code == 204
    assert connected.get("/api/v1/integrations/spotify").json()["connected"] is False


def test_paste_flow_and_state_rules(app: Any, setup: dict[str, Any], fake_spotify: FakeSpotify) -> None:
    admin: ApiClient = setup["admin"]
    configure(admin)
    url = admin.post("/api/v1/integrations/spotify/authorize").json()["authorize_url"]
    state = parse_qs(urlsplit(url).query)["state"][0]
    # Another user cannot complete someone else's sign-in.
    admin.post("/api/v1/users", json={"username": "fan", "password": "fan-password1", "roles": ["user"]})
    with TestClient(app, base_url="http://testserver") as c:
        fan = login(c, "fan", "fan-password1")
        r = fan.post("/api/v1/integrations/spotify/complete",
                     json={"url": f"http://127.0.0.1:8080/api/v1/integrations/spotify/callback?code=good&state={state}"})  # fmt: skip
        assert r.status_code == 403
    # The state was consumed by that attempt (single use): start again and paste the address.
    url = admin.post("/api/v1/integrations/spotify/authorize").json()["authorize_url"]
    state = parse_qs(urlsplit(url).query)["state"][0]
    pasted = f"http://127.0.0.1:8080/api/v1/integrations/spotify/callback?code=good&state={state}"
    assert (
        admin.post("/api/v1/integrations/spotify/complete", json={"url": pasted}).json()["connected"] is True
    )
    assert admin.post("/api/v1/integrations/spotify/complete", json={"url": pasted}).status_code == 400
    denied = admin.post("/api/v1/integrations/spotify/complete",
                        json={"url": "http://127.0.0.1:8080/cb?error=access_denied&state=x"})  # fmt: skip
    assert "cancelled" in denied.json()["error"]["message"]


def test_token_refresh_is_persisted(connected: ApiClient, fake_spotify: FakeSpotify, db: Session) -> None:
    fake_spotify.fail_next_api_call_with_401 = True
    assert connected.get("/api/v1/integrations/spotify/playlists").status_code == 200
    assert fake_spotify.refreshes == 1
    db.expire_all()
    acct = db.scalar(select(ProviderAccount))
    assert acct is not None
    stored = json.loads(decrypt_secret(acct.credentials_encrypted))
    assert stored["access_token"] == f"access-{fake_spotify.tokens_issued}"
    assert stored["expires_at"] > time.time()


def test_import_by_link_matches_by_isrc(connected: ApiClient, setup: dict[str, Any], db: Session) -> None:
    make_mp3(setup["managed"] / "Nova Lines" / "nr.mp3", title="Neon Rain (2025 Mix)", artist="Nova Lines",
             album="Night Signals", seconds=215, isrc="QZABC2500001")  # fmt: skip
    connected.post("/api/v1/library/scan", json={})
    from sonara.models import LibraryScan
    from sonara.services.library import scanner

    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        scanner.run_scan(scan_id)
    r = connected.post(
        "/api/v1/imports/spotify", json={"url": f"https://open.spotify.com/playlist/{OWNED}?si=abc"}
    )
    assert r.status_code == 201, r.text
    batch = r.json()
    assert (batch["source_type"], batch["total"]) == ("spotify_api", 2)  # the podcast episode is skipped
    db.expire_all()
    for batch_id in list(db.scalars(select(ImportBatch.id).where(ImportBatch.state == "queued"))):
        import_service.run_matching(batch_id)
    rows = connected.get(f"/api/v1/imports/{batch['id']}/entries").json()["items"]
    assert rows[0]["factors"]["identifier"] == "isrc"
    assert rows[0]["track"]["title"] == "Neon Rain (2025 Mix)"
    assert rows[1]["status"] == "unmatched"
    refused = connected.post(
        "/api/v1/imports/spotify", json={"url": f"https://open.spotify.com/playlist/{FOLLOWED}"}
    )
    assert refused.status_code == 422
    assert "own or collaborate" in refused.json()["error"]["message"]


def test_imported_and_monitored_playlists_go_into_folders(connected: ApiClient, db: Session) -> None:
    link = f"https://open.spotify.com/playlist/{OWNED}"
    year = connected.post("/api/v1/playlist-folders", json={"name": "2026 Playlist"}).json()

    def folders() -> dict[str, str]:
        return {f["name"]: f["id"] for f in connected.get("/api/v1/playlists").json()["folders"]}

    def imported(**folder: Any) -> dict[str, Any]:
        r = connected.post("/api/v1/imports/spotify", json={"url": link, **folder})
        assert r.status_code == 201, r.text
        db.expire_all()
        for batch_id in list(db.scalars(select(ImportBatch.id).where(ImportBatch.state == "queued"))):
            import_service.run_matching(batch_id)
        return r.json()

    def apply(batch: dict[str, Any], **body: Any) -> str | None:
        r = connected.post(f"/api/v1/imports/{batch['id']}/apply", json=body)
        assert r.status_code == 200, r.text
        return r.json()["playlist"]["folder_id"]

    # An existing folder, remembered on the import until its playlist is created.
    chosen = imported(folder_id=year["id"])
    assert (chosen["folder_id"], chosen["folder_name"]) == (year["id"], None)
    assert apply(chosen) == year["id"]
    # A folder by name: the existing one regardless of case, otherwise made when the playlist is created.
    assert apply(imported(folder_name="2026 playlist")) == year["id"]
    later = imported(folder_name="2025 Playlist")
    assert later["folder_name"] == "2025 Playlist"
    assert "2025 Playlist" not in folders()
    assert apply(later) == folders()["2025 Playlist"]
    # Applying can change the choice, or clear it.
    assert apply(imported(folder_name="2025 Playlist"), folder_id=None) is None
    assert apply(imported(), folder_name="2024 Playlist") == folders()["2024 Playlist"]
    # Someone else's (or a missing) folder, and both at once, are refused.
    missing = connected.post("/api/v1/imports/spotify", json={"url": link, "folder_id": str(uuid.uuid4())})
    assert missing.status_code == 422
    both = connected.post(
        "/api/v1/imports/spotify", json={"url": link, "folder_id": year["id"], "folder_name": "x"}
    )
    assert both.status_code == 422

    # A monitored playlist is created right away, in the folder.
    sub = connected.post("/api/v1/subscriptions", json={"url": link, "folder_name": "2026 PLAYLIST"})
    assert sub.status_code == 201, sub.text
    playlist = connected.get(f"/api/v1/playlists/{sub.json()['playlist_id']}").json()
    assert playlist["folder_id"] == year["id"]
    refused = connected.post("/api/v1/subscriptions", json={"url": f"https://open.spotify.com/playlist/{FOLLOWED}",
                                                            "folder_id": str(uuid.uuid4())})  # fmt: skip
    assert refused.status_code == 422
    assert list(folders()) == ["2026 Playlist", "2025 Playlist", "2024 Playlist"]


def test_import_by_link_requires_connection(setup: dict[str, Any], fake_spotify: FakeSpotify) -> None:
    admin: ApiClient = setup["admin"]
    configure(admin)
    r = admin.post("/api/v1/imports/spotify", json={"url": f"https://open.spotify.com/playlist/{OWNED}"})
    assert r.status_code == 422
    assert "Playlist1.json" in r.json()["error"]["message"]


def test_monitored_spotify_playlist_downloads_youtube_matches(connected: ApiClient, fake: FakeProvider,
                                                              db: Session) -> None:  # fmt: skip
    fake.add(
        "neonrainoff",
        "Neon Rain",
        uploader="Nova Lines - Topic",
        artist="Nova Lines",
        track="Neon Rain",
        duration_s=215,
    )
    fake.add("glassclip01", "Kestrel - Glass Garden (Official Video)", uploader="KestrelVEVO", duration_s=240)
    fake.search_results = {"nova lines neon rain": ["neonrainoff"], "kestrel glass garden": ["glassclip01"]}
    grant(connected, "provider")
    r = connected.post("/api/v1/subscriptions", json={"url": f"https://open.spotify.com/playlist/{OWNED}",
                                                      "acquisition_mode": "automatic"})  # fmt: skip
    assert r.status_code == 201, r.text
    sub = r.json()
    assert (sub["provider"], sub["source_id"]) == ("spotify", OWNED)
    db.expire_all()
    for run_id in list(db.scalars(select(SourceSyncRun.id).where(SourceSyncRun.state == "queued"))):
        assert subscriptions.run_sync(run_id) == "completed"
    entries = {
        e["title"]: e for e in connected.get(f"/api/v1/subscriptions/{sub['id']}/entries").json()["items"]
    }
    assert entries["Neon Rain"]["status"] == "acquiring"
    glass = entries["Glass Garden"]
    assert glass["status"] == "unmatched"
    assert "No confident YouTube match" in glass["message"]
    assert glass["found_url"] is None
    assert [c["url"] for c in glass["found_candidates"]] == ["https://www.youtube.com/watch?v=glassclip01"]
    assert glass["found_candidates"][0]["score"] < 95
    assert run_jobs(db) == ["completed"]
    slots = connected.get(f"/api/v1/playlists/{sub['playlist_id']}/entries").json()["items"]
    assert [s["track"]["title"] if s["track"] else s["unavailable_title"] for s in slots] == [
        "Neon Rain",
        "Glass Garden",
    ]
    assert slots[1]["track"] is None
    # The user picks the found candidate by hand; it downloads and fills the slot in place.
    pick_url = f"/api/v1/subscriptions/{sub['id']}/entries/{glass['id']}/acquire"
    picked = connected.post(pick_url, json={"url": glass["found_candidates"][0]["url"]})
    assert picked.status_code == 201, picked.text
    assert (picked.json()["status"], picked.json()["message"]) == ("acquiring", None)
    assert picked.json()["found_url"] == "https://www.youtube.com/watch?v=glassclip01"
    assert connected.post(pick_url, json={"url": glass["found_candidates"][0]["url"]}).status_code == 409
    assert run_jobs(db) == ["completed"]
    entries = {
        e["title"]: e for e in connected.get(f"/api/v1/subscriptions/{sub['id']}/entries").json()["items"]
    }
    assert entries["Glass Garden"]["status"] == "matched"
    slots = connected.get(f"/api/v1/playlists/{sub['playlist_id']}/entries").json()["items"]
    assert all(s["track"] for s in slots)
    missing = connected.post(f"/api/v1/subscriptions/{sub['id']}/entries/{sub['id']}/acquire",
                             json={"url": glass["found_candidates"][0]["url"]})  # fmt: skip
    assert missing.status_code == 404
    # Authorizing a Spotify source makes no sense: downloads come from YouTube.
    again = connected.post("/api/v1/subscriptions", json={"url": f"https://open.spotify.com/playlist/{'3' * 22}",
                                                          "authorize_source": True})  # fmt: skip
    assert again.status_code == 422


def test_spotify_subscription_errors_are_recorded(connected: ApiClient, db: Session) -> None:
    sub = connected.post(
        "/api/v1/subscriptions", json={"url": f"https://open.spotify.com/playlist/{FOLLOWED}"}
    ).json()
    db.expire_all()
    for run_id in list(db.scalars(select(SourceSyncRun.id).where(SourceSyncRun.state == "queued"))):
        assert subscriptions.run_sync(run_id) == "failed"
    info = connected.get(f"/api/v1/subscriptions/{sub['id']}").json()
    assert "own or collaborate" in info["last_error"]


def test_listed_playlists_say_which_are_already_in_sonara(connected: ApiClient, db: Session) -> None:
    def listed() -> dict[str, Any]:
        r = connected.get("/api/v1/integrations/spotify/playlists")
        assert r.status_code == 200, r.text
        return {p["name"]: p["in_sonara"] for p in r.json()["items"]}

    assert listed() == {"Mine": None, "Theirs": None}
    # Imported from a link pasted in another shape: being imported until its playlist is made, then imported as it.
    pasted = f"https://open.spotify.com/intl-de/playlist/{OWNED}?si=abc"
    r = connected.post("/api/v1/integrations/import", json={"url": pasted})
    assert r.status_code == 201, r.text
    batch_id = str(r.json()["batch_id"])
    assert listed() == {"Mine": {"status": "importing", "name": "Mine", "playlist_id": None, "import_id": batch_id,
                                 "subscription_id": None}, "Theirs": None}  # fmt: skip
    db.expire_all()
    import_service.run_matching(uuid.UUID(batch_id))
    applied = connected.post(f"/api/v1/imports/{batch_id}/apply", json={"name": "Mine in Sonara"})
    assert applied.status_code == 200, applied.text
    playlist_id = applied.json()["playlist"]["id"]
    assert listed()["Mine"] == {"status": "imported", "name": "Mine in Sonara", "playlist_id": playlist_id,
                                "import_id": batch_id, "subscription_id": None}  # fmt: skip
    # Its playlist deleted: no longer counts.
    assert connected.delete(f"/api/v1/playlists/{playlist_id}").status_code == 204
    assert listed()["Mine"] is None
    # Monitored: the subscription and the playlist it keeps.
    sub = connected.post("/api/v1/subscriptions", json={"url": f"https://open.spotify.com/playlist/{OWNED}",
                                                        "name": "Mine, synced"}).json()  # fmt: skip
    assert listed() == {"Mine": {"status": "monitored", "name": "Mine, synced", "playlist_id": sub["playlist_id"],
                                 "import_id": None, "subscription_id": sub["id"]}, "Theirs": None}  # fmt: skip
