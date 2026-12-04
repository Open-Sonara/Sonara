"""Phase 24: TIDAL (developer platform, metadata only) and SoundCloud (official API, or oEmbed without an app)."""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from pydantic import SecretStr
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.core.config import get_settings
from sonara.providers.catalog import http, soundcloud, tidal
from tests.audio import make_mp3
from tests.helpers import ApiClient
from tests.integration.fakes import FakeProvider, run_jobs

pytestmark = pytest.mark.integration


def tidal_track(
    tid: str, title: str, isrc: str, *, album: str = "500", version: str | None = None
) -> dict[str, Any]:
    return {"id": tid, "type": "tracks",
            "attributes": {"title": title, "version": version, "isrc": isrc, "duration": "PT3M20S", "explicit": False},
            "relationships": {"artists": {"data": [{"id": "77", "type": "artists"}]},
                              "albums": {"data": [{"id": album, "type": "albums"}]}}}  # fmt: skip


TIDAL_INCLUDED = [
    {"id": "77", "type": "artists", "attributes": {"name": "Highway Band"}},
    {"id": "500", "type": "albums", "attributes": {"title": "Somewhere", "releaseDate": "2021-05-07"},
     "relationships": {"coverArt": {"data": [{"id": "art1", "type": "artworks"}]}}},
    {"id": "art1", "type": "artworks", "attributes": {"mediaType": "IMAGE", "files": [
        {"href": "https://resources.tidal.com/images/a/80x80.jpg", "meta": {"width": 80, "height": 80}},
        {"href": "https://resources.tidal.com/images/a/1280x1280.jpg", "meta": {"width": 1280, "height": 1280}},
        {"href": "https://resources.tidal.com/images/a/3000x3000.jpg", "meta": {"width": 3000, "height": 3000}}]}},
]  # fmt: skip


class FakeServices:
    def __init__(self, audio: bytes) -> None:
        self.audio = audio
        self.requests: list[httpx.Request] = []
        self.tokens = 0
        self.expire_once = False

    def resolve(self, host: str, port: int, **_: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host = request.headers.get("host") or request.url.host
        path = request.url.path
        query = parse_qs(request.url.query.decode())
        if host == "auth.tidal.com":
            assert request.headers["authorization"].startswith("Basic ")
            self.tokens += 1
            return httpx.Response(
                200, json={"access_token": f"tidal-token-{self.tokens}", "expires_in": 86400}
            )
        if host == "openapi.tidal.com":
            if self.expire_once:
                self.expire_once = False
                return httpx.Response(401, json={"errors": [{"status": "401"}]})
            assert request.headers["authorization"].startswith("Bearer tidal-token-")
            assert query["countryCode"] == ["SE"]
            if path == "/v2/searchResults":
                assert query["filter[query]"] == ["open road"]
                return httpx.Response(200, json={"data": [{"id": "open road", "type": "searchResults", "relationships": {
                    "tracks": {"data": [{"id": "2", "type": "tracks"}, {"id": "1", "type": "tracks"}]}}}]})  # fmt: skip
            if path == "/v2/tracks":
                ids = query["filter[id]"]
                tracks = {"1": tidal_track("1", "Open Road", "USAAA2600001"),
                          "2": tidal_track("2", "Open Road", "USAAA2600002", version="Live")}  # fmt: skip
                return httpx.Response(
                    200, json={"data": [tracks[i] for i in ids if i in tracks], "included": TIDAL_INCLUDED}
                )
            if path == "/v2/albums/500":
                return httpx.Response(200, json={"data": {"id": "500", "type": "albums", "attributes": {
                    "title": "Somewhere", "numberOfItems": 2}, "relationships": {
                    "artists": {"data": [{"id": "77", "type": "artists"}]},
                    "coverArt": {"data": [{"id": "art1", "type": "artworks"}]}}}, "included": TIDAL_INCLUDED})  # fmt: skip
            if path == "/v2/albums/500/relationships/items":
                if query.get("page[cursor]") == ["p2"]:
                    return httpx.Response(200, json={"data": [{"id": "2", "type": "tracks"}], "links": {}})
                return httpx.Response(200, json={"data": [{"id": "1", "type": "tracks"}, {"id": "v9", "type": "videos"}],
                                                 "links": {"next": "/albums/500/relationships/items?page%5Bcursor%5D=p2"}})  # fmt: skip
            return httpx.Response(404, json={"errors": [{"status": "404"}]})
        if host == "secure.soundcloud.com":
            return httpx.Response(200, json={"access_token": "sc-token", "expires_in": 3600})
        if host == "soundcloud.com" and path == "/oembed":
            return httpx.Response(200, json={"title": "Night Drive by Neon Coast", "author_name": "Neon Coast",
                                             "thumbnail_url": "https://i1.sndcdn.com/artworks-x-large.jpg"})  # fmt: skip
        if host == "api.soundcloud.com":
            if path == "/tracks/sc-download":
                assert request.headers["authorization"] == "OAuth sc-token"
                return httpx.Response(
                    302, headers={"location": "https://cf-media.sndcdn.com/file.mp3?Policy=x"}
                )
            assert request.headers["authorization"] == "OAuth sc-token"
            if path == "/resolve":
                url = query["url"][0]
                if url.endswith("/night-drive"):
                    return httpx.Response(200, json=self.sc_track(42, downloadable=True))
                if url.endswith("/sets/drive"):
                    return httpx.Response(200, json={"kind": "playlist", "urn": "soundcloud:playlists:9"})
                return httpx.Response(404)
            if path == "/tracks/soundcloud:tracks:42":
                return httpx.Response(200, json=self.sc_track(42, downloadable=True))
            if path == "/tracks/soundcloud:tracks:43":
                return httpx.Response(200, json=self.sc_track(43, downloadable=False))
            if path == "/playlists/soundcloud:playlists:9":
                return httpx.Response(200, json={"kind": "playlist", "title": "Drive", "track_count": 2,
                                                 "user": {"username": "neoncoast"}, "permalink_url": "https://soundcloud.com/neoncoast/sets/drive",
                                                 "tracks": [self.sc_track(42, downloadable=True), self.sc_track(43, downloadable=False)]})  # fmt: skip
            if path == "/tracks":
                assert query["q"] == ["night"] and query["linked_partitioning"] == ["true"]
                return httpx.Response(
                    200, json={"collection": [self.sc_track(42, downloadable=True)], "next_href": None}
                )
            return httpx.Response(404)
        if host == "cf-media.sndcdn.com":
            assert "authorization" not in request.headers  # the API token never goes to the file host
            return httpx.Response(200, content=self.audio, headers={"content-type": "audio/mpeg"})
        return httpx.Response(404)

    @staticmethod
    def sc_track(tid: int, *, downloadable: bool) -> dict[str, Any]:
        return {"kind": "track", "urn": f"soundcloud:tracks:{tid}", "title": f"Night Drive {tid}", "duration": 200000,
                "user": {"urn": "soundcloud:users:5", "username": "Neon Coast"}, "access": "playable",
                "permalink_url": "https://soundcloud.com/neoncoast/night-drive", "isrc": "GBXYZ2600042",
                "artwork_url": "https://i1.sndcdn.com/artworks-x-large.jpg", "downloadable": downloadable,
                "download_url": "https://api.soundcloud.com/tracks/sc-download" if downloadable else None}  # fmt: skip


@pytest.fixture
def services(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeServices:
    make_mp3(tmp_path / "clip.mp3", title=None, artist=None, album=None, seconds=3.0)
    fake = FakeServices((tmp_path / "clip.mp3").read_bytes())
    monkeypatch.setattr(http, "transport", httpx.MockTransport(fake.handle))
    monkeypatch.setattr(http.time, "sleep", lambda _s: None)
    monkeypatch.setattr(outbound, "resolver", fake.resolve)
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(fake.handle))
    cfg = get_settings()
    monkeypatch.setattr(cfg, "tidal_client_id", "tidal-id")
    monkeypatch.setattr(cfg, "tidal_client_secret", SecretStr("tidal-secret"))
    monkeypatch.setattr(cfg, "tidal_country", "se")
    monkeypatch.setattr(cfg, "soundcloud_client_id", "sc-id")
    monkeypatch.setattr(cfg, "soundcloud_client_secret", SecretStr("sc-secret"))
    tidal.forget_token()
    soundcloud.forget_token()
    return fake


def test_tidal_catalog(setup: dict[str, Any], services: FakeServices) -> None:
    provider = tidal.Tidal()
    assert tidal.duration_ms("PT3M20S") == 200000 and tidal.duration_ms("PT1H0M0.5S") == 3600500
    found = provider.search_tracks("open road")
    assert [(t.id, t.title, t.isrc) for t in found] == [("2", "Open Road (Live)", "USAAA2600002"),
                                                        ("1", "Open Road", "USAAA2600001")]  # fmt: skip
    first = found[1]
    assert (first.artists, first.album, first.release_year, first.duration_ms) == (
        ["Highway Band"],
        "Somewhere",
        2021,
        200000,
    )
    assert first.artwork_url == "https://resources.tidal.com/images/a/1280x1280.jpg"
    assert first.url == "https://tidal.com/browse/track/1"

    # Albums page through their items (videos skipped); an expired token is renewed once.
    services.expire_once = True
    album = provider.get_album("500")
    assert (
        [t.id for t in album.tracks] == ["1", "2"] and album.owner == "Highway Band" and services.tokens == 2
    )

    admin: ApiClient = setup["admin"]
    preview = admin.post(
        "/api/v1/integrations/resolve", json={"url": "https://listen.tidal.com/album/500"}
    ).json()
    assert preview["provider"] == "tidal" and preview["importable"] and preview["total"] == 2
    r = admin.post("/api/v1/integrations/import", json={"url": "https://tidal.com/browse/album/500"})
    assert r.status_code == 201 and r.json()["source_type"] == "tidal"
    items = {p["id"]: p for p in admin.get("/api/v1/integrations/providers").json()["items"]}
    assert items["tidal"]["available"] and "playlist_import" in items["tidal"]["capabilities"]


def test_soundcloud_with_and_without_an_app(setup: dict[str, Any], services: FakeServices, db: Session,
                                            fake: FakeProvider, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    admin: ApiClient = setup["admin"]
    found = soundcloud.SoundCloud().search_tracks("night", limit=5)
    assert [(t.id, t.title, t.artists, t.isrc, t.duration_ms) for t in found] == [
        ("42", "Night Drive 42", ["Neon Coast"], "GBXYZ2600042", 200000)]  # fmt: skip
    assert found[0].artwork_url == "https://i1.sndcdn.com/artworks-x-t500x500.jpg"
    body = admin.post(
        "/api/v1/integrations/resolve", json={"url": "https://soundcloud.com/neoncoast/sets/drive"}
    ).json()
    assert body["provider"] == "soundcloud" and body["name"] == "Drive" and body["total"] == 2

    # Downloads: only tracks the artist made downloadable, the token only sent to SoundCloud's API.
    r = admin.post(
        "/api/v1/acquisition/sources",
        json={"scope_type": "provider", "provider": "soundcloud", "confirm_all": True},
    )
    assert r.status_code == 201, r.text
    ok = admin.post("/api/v1/downloads", json={"url": "https://soundcloud.com/neoncoast/night-drive"})
    assert ok.status_code == 201, ok.text
    no = admin.post("/api/v1/downloads", json={"url": "https://api.soundcloud.com/tracks/43"}).json()
    assert run_jobs(db) == ["completed", "failed"]
    failed = admin.get(f"/api/v1/downloads/{no['id']}").json()
    assert failed["failure_kind"] == "policy" and "downloadable" in failed["message"]
    assert any((r.headers.get("host") or r.url.host) == "cf-media.sndcdn.com" for r in services.requests)

    # Without an app: one track link is still described through oEmbed; playlists need the app.
    monkeypatch.setattr(get_settings(), "soundcloud_client_id", None)
    body = admin.post(
        "/api/v1/integrations/resolve", json={"url": "https://soundcloud.com/neoncoast/night-drive"}
    ).json()
    assert body["provider"] == "soundcloud" and body["items"][0]["track"]["title"] == "Night Drive"
    assert body["items"][0]["track"]["artists"] == ["Neon Coast"]
    r = admin.post(
        "/api/v1/integrations/resolve", json={"url": "https://soundcloud.com/neoncoast/sets/drive"}
    )
    assert r.json()["error"]["code"] == "integration_auth_required"
    items = {p["id"]: p for p in admin.get("/api/v1/integrations/providers").json()["items"]}
    assert items["soundcloud"]["available"] and items["soundcloud"]["capabilities"] == [
        "artwork",
        "catalog_metadata",
    ]


class FakeTidalAccounts(FakeServices):
    """TIDAL with a person signing in: authorization codes, refreshes, /users/me and private playlists."""

    def __init__(self, audio: bytes) -> None:
        super().__init__(audio)
        self.grants: list[dict[str, list[str]]] = []
        self.user_expired_once = False

    def handle(self, request: httpx.Request) -> httpx.Response:
        host = request.headers.get("host") or request.url.host
        if host == "auth.tidal.com":
            form = parse_qs(request.content.decode())
            self.grants.append(form)
            grant = form["grant_type"][0]
            if grant == "authorization_code":
                assert (
                    form["code"] == ["the-code"]
                    and form["code_verifier"][0]
                    and form["client_id"] == ["tidal-id"]
                )
                return httpx.Response(200, json={"access_token": "user-token-1", "refresh_token": "refresh-1",
                                                 "expires_in": 3600, "scope": "playlists.read user.read"})  # fmt: skip
            if grant == "refresh_token":
                assert form["refresh_token"] == ["refresh-1"]
                return httpx.Response(200, json={"access_token": "user-token-2", "expires_in": 3600})
        if host == "openapi.tidal.com" and request.headers.get("authorization", "").startswith(
            "Bearer user-token"
        ):
            self.requests.append(request)
            path, query = request.url.path, parse_qs(request.url.query.decode())
            if self.user_expired_once:
                self.user_expired_once = False
                return httpx.Response(401, json={"errors": [{"status": "401"}]})
            if path == "/v2/users/me":
                return httpx.Response(
                    200, json={"data": {"id": "u-9", "type": "users", "attributes": {"username": "sam"}}}
                )
            if path == "/v2/playlists" and query.get("filter[owners.id]") == ["me"]:
                return httpx.Response(200, json={"data": [{"id": "priv-1", "type": "playlists", "attributes": {
                    "name": "Secret Mix", "numberOfTrackItems": 1, "description": "just mine"}}]})  # fmt: skip
            if path == "/v2/playlists/priv-1":
                return httpx.Response(
                    200,
                    json={
                        "data": {"id": "priv-1", "type": "playlists", "attributes": {"name": "Secret Mix"}}
                    },
                )
            if path == "/v2/playlists/priv-1/relationships/items":
                return httpx.Response(200, json={"data": [{"id": "1", "type": "tracks"}]})
            if path == "/v2/tracks":
                return httpx.Response(
                    200,
                    json={
                        "data": [tidal_track("1", "Open Road", "USAAA2600001")],
                        "included": TIDAL_INCLUDED,
                    },
                )
        if host == "openapi.tidal.com" and "/playlists/priv-1" in request.url.path:
            return httpx.Response(
                404, json={"errors": [{"status": "404"}]}
            )  # private: the app alone can't read it
        return super().handle(request)


def test_tidal_account_and_private_playlists(setup: dict[str, Any], services: FakeServices,
                                             monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    accounts = FakeTidalAccounts(services.audio)
    monkeypatch.setattr(http, "transport", httpx.MockTransport(accounts.handle))
    admin: ApiClient = setup["admin"]
    status = admin.get("/api/v1/integrations/tidal").json()
    assert (
        status["configured"]
        and not status["connected"]
        and status["redirect_uri"].endswith("/api/v1/integrations/tidal/callback")
    )
    url = admin.post("/api/v1/integrations/tidal/authorize").json()["authorize_url"]
    query = parse_qs(httpx.URL(url).query.decode())
    assert url.startswith("https://login.tidal.com/authorize?") and query["code_challenge_method"] == ["S256"]
    assert query["scope"] == ["playlists.read user.read"] and query["client_id"] == ["tidal-id"]
    assert admin.post("/api/v1/integrations/tidal/complete",
                      json={"url": "https://music.example/cb?code=the-code&state=wrong"}).status_code == 400  # fmt: skip
    done = admin.post("/api/v1/integrations/tidal/complete",
                      json={"url": f"https://music.example/cb?code=the-code&state={query['state'][0]}"})  # fmt: skip
    assert done.status_code == 200, done.text
    assert done.json()["connected"] and done.json()["account"]["display_name"] == "sam"

    # Their own playlists (an expired token is refreshed and kept), and importing a private one by its link.
    accounts.user_expired_once = True
    items = admin.get("/api/v1/integrations/tidal/playlists").json()["items"]
    assert items == [{"id": "priv-1", "name": "Secret Mix", "description": "just mine", "track_count": 1, "image_url": None,
                      "url": "https://tidal.com/browse/playlist/priv-1", "in_sonara": None}]  # fmt: skip
    assert [g["grant_type"][0] for g in accounts.grants] == ["authorization_code", "refresh_token"]
    preview = admin.post(
        "/api/v1/integrations/resolve", json={"url": "https://tidal.com/browse/playlist/priv-1"}
    ).json()
    assert preview["name"] == "Secret Mix" and [i["track"]["title"] for i in preview["items"]] == [
        "Open Road"
    ]
    assert all(r.headers["authorization"] == "Bearer user-token-2" for r in accounts.requests[-3:])
    # Imported from a link in another shape: the list says so and links to the import until its playlist is made.
    started = admin.post(
        "/api/v1/integrations/import", json={"url": "https://listen.tidal.com/playlist/priv-1?u"}
    )
    assert started.status_code == 201, started.text
    listed = admin.get("/api/v1/integrations/tidal/playlists").json()["items"][0]["in_sonara"]
    assert listed == {"status": "importing", "name": "Secret Mix", "playlist_id": None,
                      "import_id": str(started.json()["batch_id"]), "subscription_id": None}  # fmt: skip

    assert admin.delete("/api/v1/integrations/tidal").status_code == 204
    gone = admin.post(
        "/api/v1/integrations/resolve", json={"url": "https://tidal.com/browse/playlist/priv-1"}
    )
    assert (
        gone.json()["error"]["code"] == "integration_not_found"
    )  # without the account, the app can't read it
