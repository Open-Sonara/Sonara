"""Phase 23: Jamendo, the Internet Archive and RSS/podcast feeds — import, subscribe and authorized downloads."""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.core.config import get_settings
from sonara.models import AudioFile, DownloadJob, ImportBatch, ImportEntry, SourceSyncRun
from sonara.providers.catalog import archive, feeds, http, registry
from sonara.providers.catalog.base import ProviderError
from sonara.services import subscriptions
from sonara.services.imports import find
from sonara.services.imports import service as imports
from tests.audio import make_mp3
from tests.helpers import ApiClient
from tests.integration.fakes import FakeProvider, run_jobs

pytestmark = pytest.mark.integration

RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0" xmlns:itunes="http://www.itunes.com/dtds/podcast-1.0.dtd">
  <channel>
    <title>Night Sessions</title>
    <itunes:author>Radio Lumen</itunes:author>
    <itunes:image href="https://podcasts.example.org/cover.jpg"/>
    <item>
      <title>Session One</title>
      <guid>night-1</guid>
      <pubDate>Tue, 03 Feb 2026 20:00:00 GMT</pubDate>
      <itunes:duration>00:03:20</itunes:duration>
      <enclosure url="https://tracking.example.net/r/cdn.example.org/one.mp3" type="audio/mpeg" length="1000"/>
    </item>
    <item>
      <title>Show notes only</title>
      <guid>notes</guid>
      <enclosure url="https://cdn.example.org/notes.pdf" type="application/pdf"/>
    </item>
    <item>
      <title>Session Two</title>
      <itunes:author>Guest DJ</itunes:author>
      <guid>night-2</guid>
      <itunes:duration>200</itunes:duration>
      <enclosure url="https://cdn.example.org/two.mp3" type="audio/mpeg"/>
    </item>
  </channel>
</rss>"""

ATOM = """<?xml version="1.0" encoding="utf-8"?>
<feed xmlns="http://www.w3.org/2005/Atom">
  <title>Netlabel Releases</title>
  <author><name>Quiet Label</name></author>
  <entry>
    <title>Fog Study</title><id>tag:label,2026:fog</id><published>2025-05-01T00:00:00Z</published>
    <link rel="alternate" href="https://label.example.org/fog"/>
    <link rel="enclosure" type="audio/ogg" href="https://label.example.org/fog.ogg"/>
  </entry>
</feed>"""

BOMB = """<?xml version="1.0"?>
<!DOCTYPE lolz [<!ENTITY lol "lol"><!ENTITY lol2 "&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;&lol;">]>
<rss version="2.0"><channel><title>&lol2;</title></channel></rss>"""


def jamendo_track(tid: int, name: str, *, allowed: bool = True) -> dict[str, Any]:
    return {"id": str(tid), "name": name, "duration": 200, "artist_id": "77", "artist_name": "Ada Lumen",
            "album_id": "500", "album_name": "Paper Lanterns", "album_image": "https://usercontent.jamendo.com/a.jpg",
            "releasedate": "2024-03-01", "audio": f"https://prod-1.storage.jamendo.com/?trackid={tid}&format=mp31",
            "audiodownload": f"https://prod-1.storage.jamendo.com/download/track/{tid}/mp32/",
            "audiodownload_allowed": allowed, "license_ccurl": "http://creativecommons.org/licenses/by/3.0/",
            "shareurl": f"https://www.jamendo.com/track/{tid}"}  # fmt: skip


class FakeNet:
    """The services' APIs (catalog HTTP) and the files they serve (outbound, through the checked address)."""

    def __init__(self, audio: bytes) -> None:
        self.audio = audio
        self.requests: list[str] = []
        self.feed = RSS
        self.license = "https://creativecommons.org/licenses/by-sa/4.0/"

    def resolve(self, host: str, port: int, **_: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    def handle(self, request: httpx.Request) -> httpx.Response:
        host = request.headers.get("host") or request.url.host
        path, query = request.url.path, {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        self.requests.append(f"{host}{path}")
        if host == "api.jamendo.com":
            assert query["client_id"] == "jamendo-test-id"
            ok = {"status": "success", "code": 0, "error_message": ""}
            if path == "/v3.0/tracks/" and query.get("id"):
                tid = int(query["id"])
                return httpx.Response(
                    200,
                    json={"headers": ok, "results": [jamendo_track(tid, f"Track {tid}", allowed=tid != 3)]},
                )
            if path == "/v3.0/tracks/" and query.get("album_id") == "500":
                tracks = [jamendo_track(1, "Lantern Song"), jamendo_track(3, "Closed Door", allowed=False)]
                return httpx.Response(200, json={"headers": ok, "results": tracks})
            if path == "/v3.0/albums/":
                return httpx.Response(200, json={"headers": ok, "results": [{"id": "500", "name": "Paper Lanterns",
                                                                               "artist_name": "Ada Lumen"}]})  # fmt: skip
            return httpx.Response(200, json={"headers": {"status": "failed", "code": 5, "error_message": "bad"},
                                             "results": []})  # fmt: skip
        if host == "prod-1.storage.jamendo.com" and path.startswith("/download/track/"):
            return httpx.Response(200, content=self.audio, headers={"content-type": "audio/mpeg"})
        if host == "archive.org" and path == "/metadata/night_tapes":
            return httpx.Response(200, json={
                "metadata": {"identifier": "night_tapes", "title": "Night Tapes", "creator": "The Owls",
                             "date": "1999", "licenseurl": self.license},
                "files": [{"name": "01 Owl Call.flac", "source": "original", "format": "Flac", "length": "200.0",
                           "title": "Owl Call", "track": "1"},
                          {"name": "01 Owl Call.mp3", "source": "derivative", "format": "VBR MP3"},
                          {"name": "cover.jpg", "source": "original", "format": "JPEG"},
                          {"name": "02 Moth.mp3", "source": "original", "format": "VBR MP3", "length": "3:20",
                           "title": "Moth", "track": "2"}],
            })  # fmt: skip
        if host == "archive.org" and path.startswith("/download/night_tapes/"):
            return httpx.Response(
                302, headers={"location": "https://ia800.us.archive.org/1/items/night_tapes/02%20Moth.mp3"}
            )
        if host == "ia800.us.archive.org":
            return httpx.Response(200, content=self.audio, headers={"content-type": "audio/mpeg"})
        if host == "podcasts.example.org" and path == "/show":
            return httpx.Response(
                200, content=self.feed.encode(), headers={"content-type": "application/rss+xml"}
            )
        if host == "tracking.example.net":
            return httpx.Response(302, headers={"location": "https://" + path.removeprefix("/r/")})
        if host == "cdn.example.org" and path.endswith(".mp3"):
            return httpx.Response(200, content=self.audio, headers={"content-type": "audio/mpeg"})
        return httpx.Response(404)


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> FakeNet:
    make_mp3(tmp_path / "clip.mp3", title=None, artist=None, album=None, seconds=3.0)
    fake = FakeNet((tmp_path / "clip.mp3").read_bytes())
    monkeypatch.setattr(http, "transport", httpx.MockTransport(fake.handle))
    monkeypatch.setattr(http.time, "sleep", lambda _s: None)
    monkeypatch.setattr(outbound, "resolver", fake.resolve)
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(fake.handle))
    monkeypatch.setattr(get_settings(), "jamendo_client_id", "jamendo-test-id")
    feeds._cache.clear()
    archive._cache.clear()
    return fake


def grant(api: ApiClient, scope: str, url: str | None = None, provider: str = "youtube") -> dict[str, Any]:
    body = {
        "scope_type": scope,
        "url": url,
        "label": scope,
        "provider": provider,
        "confirm_all": scope == "provider",
    }
    r = api.post("/api/v1/acquisition/sources", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_feeds_are_parsed_safely() -> None:
    feed = feeds.parse(RSS.encode(), "https://podcasts.example.org/show")
    assert (feed.title, feed.author, feed.image) == (
        "Night Sessions",
        "Radio Lumen",
        "https://podcasts.example.org/cover.jpg",
    )
    assert [(i.title, i.author, i.duration_s, i.year) for i in feed.items] == [
        ("Session One", "Radio Lumen", 200, 2026), ("Session Two", "Guest DJ", 200, None)]  # fmt: skip
    atom = feeds.parse(ATOM.encode(), "https://label.example.org/atom.xml")
    [entry] = atom.items
    assert (atom.title, entry.title, entry.author, entry.enclosure, entry.year, entry.link) == (
        "Netlabel Releases", "Fog Study", "Quiet Label", "https://label.example.org/fog.ogg", 2025, "https://label.example.org/fog")  # fmt: skip
    for bad in (BOMB.encode(), b"<html><body>not a feed</body></html>", b"\x00\x01"):
        with pytest.raises(ProviderError):
            feeds.parse(bad, "https://example.org/x")
    assert feeds.looks_like_feed("https://example.org/podcast/feed.xml")
    assert feeds.looks_like_feed("https://feeds.example.org/show")
    assert not feeds.looks_like_feed("https://example.org/show")


def test_new_providers_are_listed(setup: dict[str, Any], net: FakeNet) -> None:
    admin: ApiClient = setup["admin"]
    items = {p["id"]: p for p in admin.get("/api/v1/integrations/providers").json()["items"]}
    assert items["jamendo"]["available"] and "authorized_acquisition" in items["jamendo"]["capabilities"]
    assert (
        items["internet_archive"]["available"] and "album_search" in items["internet_archive"]["capabilities"]
    )
    assert items["feeds"]["available"] and "playlist_sync" in items["feeds"]["capabilities"]
    assert {"tidal", "qobuz", "soundcloud", "bandcamp"} <= set(items) and not items["tidal"]["available"]
    status = admin.get("/api/v1/acquisition/status").json()
    assert {p["provider"] for p in status["providers"]} >= {"youtube", "jamendo", "internet_archive", "feeds"}


def test_jamendo_import_find_and_download(
    setup: dict[str, Any], net: FakeNet, db: Session, fake: FakeProvider
) -> None:
    admin: ApiClient = setup["admin"]
    preview = admin.post(
        "/api/v1/integrations/resolve", json={"url": "https://www.jamendo.com/album/500/paper-lanterns"}
    )
    assert preview.status_code == 200, preview.text
    body = preview.json()
    assert body["importable"] and body["name"] == "Paper Lanterns" and body["total"] == 2
    assert body["items"][0]["track"]["url"] == "https://www.jamendo.com/track/1"
    assert (
        body["subscribable"] is False
    )  # an album is imported once; playlists, artists and feeds can be followed

    r = admin.post("/api/v1/integrations/import", json={"url": "https://www.jamendo.com/album/500"})
    assert r.status_code == 201 and r.json()["source_type"] == "jamendo"
    batch_id = r.json()["batch_id"]
    imports.run_matching(batch_id)

    # "Find sources" uses the tracks' own Jamendo pages; nothing is downloaded without an authorization.
    r = admin.post(f"/api/v1/imports/{batch_id}/find", json={"all_unmatched": True, "download": True})
    assert r.status_code == 202, r.text
    find.run_find(batch_id)
    db.expire_all()
    entries = {e.title: e for e in db.scalars(select(ImportEntry).where(ImportEntry.batch_id == batch_id))}
    assert entries["Lantern Song"].found_url == "https://www.jamendo.com/track/1"
    assert entries["Lantern Song"].found_candidates[0]["channel"] == "Jamendo"
    batch = db.get(ImportBatch, batch_id)
    assert batch is not None and batch.options["find"]["not_authorized"] == 2
    assert db.scalar(select(DownloadJob).where(DownloadJob.provider == "jamendo")) is None

    # Authorizing Jamendo needs explicit confirmation; then a track downloads, a track whose artist forbids it doesn't.
    r = admin.post("/api/v1/acquisition/sources", json={"scope_type": "provider", "provider": "jamendo"})
    assert r.status_code == 422
    assert grant(admin, "provider", provider="jamendo")["provider"] == "jamendo"
    ok = admin.post("/api/v1/downloads", json={"url": "https://www.jamendo.com/en/track/1/lantern-song"})
    assert ok.status_code == 201, ok.text
    closed = admin.post("/api/v1/downloads", json={"url": "https://www.jamendo.com/track/3"}).json()
    assert run_jobs(db) == ["completed", "failed"]
    done = admin.get(f"/api/v1/downloads/{ok.json()['id']}").json()
    assert (done["artist"], done["title"]) == ("Ada Lumen", "Track 1")
    assert (setup["managed"] / "Ada Lumen" / "Paper Lanterns" / "Track 1.mp3").is_file()
    failed = admin.get(f"/api/v1/downloads/{closed['id']}").json()
    assert failed["failure_kind"] == "policy" and "doesn't allow downloads" in failed["message"]
    db.expire_all()
    assert (
        db.scalar(select(AudioFile.source_key).where(AudioFile.source_key == "jamendo:track:1")) is not None
    )


def test_internet_archive_needs_an_open_license(setup: dict[str, Any], net: FakeNet, db: Session,
                                                fake: FakeProvider) -> None:  # fmt: skip
    admin: ApiClient = setup["admin"]
    body = admin.post(
        "/api/v1/integrations/resolve", json={"url": "https://archive.org/details/night_tapes"}
    ).json()
    assert body["name"] == "Night Tapes" and [i["track"]["title"] for i in body["items"]] == [
        "Owl Call",
        "Moth",
    ]
    # The item's file list (what "Download options" links to) and a file inside it name the same item.
    for link in (
        "https://archive.org/download/night_tapes",
        "https://archive.org/download/night_tapes/02%20Moth.mp3",
    ):
        same = admin.post("/api/v1/integrations/resolve", json={"url": link})
        assert same.status_code == 200 and same.json()["id"] == "night_tapes", (link, same.text)
    moth = body["items"][1]["track"]
    assert moth["url"] == "https://archive.org/download/night_tapes/02%20Moth.mp3" and moth["artists"] == [
        "The Owls"
    ]

    # An item grant (the archive's "channel"), then a download that follows the archive's redirect.
    assert grant(admin, "channel", "https://archive.org/details/night_tapes")["scope_value"] == "night_tapes"
    r = admin.post("/api/v1/downloads", json={"url": moth["url"]})
    assert r.status_code == 201, r.text
    assert run_jobs(db) == ["completed"]
    assert "ia800.us.archive.org/1/items/night_tapes/02 Moth.mp3" in net.requests

    # Without a Creative Commons or public-domain license nothing is downloaded.
    archive._cache.clear()
    net.license = ""
    r = admin.post(
        "/api/v1/downloads", json={"url": "https://archive.org/download/night_tapes/01%20Owl%20Call.flac"}
    )
    assert run_jobs(db) == ["failed"]
    job = admin.get(f"/api/v1/downloads/{r.json()['id']}").json()
    assert job["failure_kind"] == "policy" and "license" in job["message"]

    # An administrator can allow items without one (Settings → Acquisition) and take responsibility for them.
    cfg = admin.get("/api/v1/settings/acquisition").json()
    assert cfg["archive_open_license_only"] is True
    put = admin.put("/api/v1/settings/acquisition", json={**cfg, "archive_open_license_only": False})
    assert put.status_code == 200, put.text
    assert admin.post(f"/api/v1/downloads/{r.json()['id']}/retry").status_code == 200
    assert run_jobs(db)[0] in {"completed", "skipped"}  # the fake archive serves Moth's audio again


def test_feeds_import_subscribe_and_download(setup: dict[str, Any], net: FakeNet, db: Session,
                                            fake: FakeProvider) -> None:  # fmt: skip
    admin: ApiClient = setup["admin"]
    # An address no integration knows is tried as a feed.
    body = admin.post(
        "/api/v1/integrations/resolve", json={"url": "https://podcasts.example.org/show"}
    ).json()
    assert (body["provider"], body["name"], body["total"], body["importable"]) == (
        "feeds",
        "Night Sessions",
        2,
        True,
    )
    assert body["items"][0]["track"]["album"] == "Night Sessions"
    assert body["subscribable"] is True
    r = admin.post("/api/v1/integrations/import", json={"url": "https://podcasts.example.org/show"})
    assert r.status_code == 201 and r.json()["source_type"] == "feed"
    net.feed = "<html>gone</html>"
    feeds._cache.clear()
    gone = admin.post("/api/v1/integrations/resolve", json={"url": "https://podcasts.example.org/show"})
    assert gone.json()["error"]["code"] == "integration_unrecognized"
    net.feed = RSS
    feeds._cache.clear()

    # Subscribing to the feed mirrors it into a playlist; with the feed authorized, new items download.
    grant(admin, "channel", "https://podcasts.example.org/show")
    r = admin.post(
        "/api/v1/subscriptions",
        json={"url": "https://podcasts.example.org/show", "acquisition_mode": "automatic"},
    )
    assert r.status_code == 201, r.text
    sub = r.json()
    assert sub["name"] == "Night Sessions" and sub["provider"] == "feeds"
    db.expire_all()
    for run_id in list(db.scalars(select(SourceSyncRun.id).where(SourceSyncRun.state == "queued"))):
        assert subscriptions.run_sync(run_id) == "completed"
    assert run_jobs(db) == ["completed", "completed"]
    titles = [
        e["track"]["title"]
        for e in admin.get(f"/api/v1/playlists/{sub['playlist_id']}/entries").json()["items"]
    ]
    assert titles == ["Session One", "Session Two"]
    assert {"cdn.example.org/one.mp3", "cdn.example.org/two.mp3"} <= set(
        net.requests
    )  # through the tracking redirect

    # A pasted address that isn't a feed can't be authorized as one.
    r = admin.post(
        "/api/v1/acquisition/sources", json={"scope_type": "channel", "url": "https://example.org/nothing"}
    )
    assert r.status_code == 422


def test_feed_sources_never_reach_private_networks(
    setup: dict[str, Any], net: FakeNet, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin: ApiClient = setup["admin"]
    monkeypatch.setattr(outbound, "resolver", lambda host, port, **_: [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                                                                        ("10.0.0.5", port))])  # fmt: skip
    r = admin.post("/api/v1/integrations/resolve", json={"url": "https://podcasts.example.org/show"})
    assert r.json()["error"]["code"] == "integration_unrecognized"
    assert not [x for x in net.requests if x.startswith("podcasts.example.org")]
    assert registry.get("feeds") is not None
