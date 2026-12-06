"""Phase 15: the provider interface, universal link import, recording identity and history import."""

from __future__ import annotations

import socket
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.models import (
    LibraryScan,
    ListeningEvent,
    MigrationJob,
    MigrationSource,
    TrackExternalId,
    User,
    UserTrackStatistics,
)
from sonara.providers.catalog import http, registry
from sonara.providers.catalog.base import Capability, Unsupported
from sonara.services import providers
from sonara.services.imports import service as imports
from sonara.services.library import scanner
from sonara.services.migrate import engine
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup
from tests.history_helpers import by_title_and_isrc

pytestmark = pytest.mark.integration


def deezer_track(tid: int, title: str, artist: str, isrc: str | None, seconds: int = 200) -> dict[str, Any]:
    return {"id": tid, "title": title, "duration": seconds, "isrc": isrc, "link": f"https://www.deezer.com/track/{tid}",
            "artist": {"name": artist}, "album": {"title": "Somewhere", "cover_big": "https://e-cdns.example/cover.jpg"},
            "preview": f"https://cdns-preview.example/{tid}.mp3", "explicit_lyrics": False}  # fmt: skip


class FakeServices:
    def __init__(self) -> None:
        self.down = False
        self.calls: list[str] = []
        self.more_listens: list[dict[str, Any]] = []
        self.listen_queries: list[dict[str, str]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        self.calls.append(f"{url.host}{url.path}")
        if self.down:
            return httpx.Response(503)
        if url.host == "api.deezer.com":
            if url.path == "/playlist/908622995":
                return httpx.Response(200, json={
                    "id": 908622995, "title": "Road Trip", "creator": {"name": "someone"}, "nb_tracks": 3,
                    "link": "https://www.deezer.com/playlist/908622995", "picture_big": "https://e-cdns.example/p.jpg",
                    "tracks": {"data": [deezer_track(1, "Open Road", "Highway Band", "USAAA2600001"),
                                        deezer_track(2, "Night Drive", "Neon Coast", None, 210),
                                        deezer_track(3, "Not In Library", "Nobody", None)]},
                })  # fmt: skip
            if url.path == "/track/2":
                return httpx.Response(
                    200, json=deezer_track(2, "Night Drive", "Neon Coast", "GBXXX2600002", 210)
                )
            if url.path == "/search":
                return httpx.Response(200, json={"data": [deezer_track(9, "Found", "Searcher", None)]})
            return httpx.Response(
                200, json={"error": {"type": "DataException", "message": "no data", "code": 800}}
            )
        if url.host == "itunes.apple.com" and url.path == "/lookup":
            return httpx.Response(200, json={"resultCount": 1, "results": [{
                "wrapperType": "track", "trackId": 1440811111, "trackName": "Open Road", "artistName": "Highway Band",
                "collectionName": "Somewhere", "trackTimeMillis": 200000, "releaseDate": "2024-05-01T07:00:00Z",
                "previewUrl": "https://audio.example/p.m4a", "artworkUrl100": "https://is1.example/100x100bb.jpg",
                "trackExplicitness": "notExplicit"}]})  # fmt: skip
        # outbound requests (Sonara Migration) connect to the address checked and name the host in the header
        if "api.listenbrainz.org" in (url.host, request.headers.get("host")):
            listens = [
                {"listened_at": 1764000600, "track_metadata": {"track_name": "Unknown Song", "artist_name": "Nobody"}},
                {"listened_at": 1764000300, "track_metadata": {"track_name": "Night Drive", "artist_name": "Neon Coast",
                                                               "additional_info": {"duration_ms": 210000}}},
                {"listened_at": 1764000000, "track_metadata": {"track_name": "Open Road", "artist_name": "Highway Band",
                                                               "additional_info": {"isrc": "USAAA2600001"}}},
                *self.more_listens,
            ]  # fmt: skip
            listens.sort(key=lambda listen: -int(listen["listened_at"]))
            if url.path.endswith("/listen-count"):
                return httpx.Response(200, json={"payload": {"count": len(listens)}})
            self.listen_queries.append(dict(url.params))
            if url.params.get("max_ts"):  # newest first, before max_ts (exclusive), as ListenBrainz answers
                listens = [x for x in listens if int(x["listened_at"]) < int(url.params["max_ts"])]
            if url.params.get("min_ts"):
                listens = [x for x in listens if int(x["listened_at"]) > int(url.params["min_ts"])]
            return httpx.Response(200, json={"payload": {"count": len(listens), "listens": listens}})
        return httpx.Response(404)


@pytest.fixture
def fake(monkeypatch: pytest.MonkeyPatch) -> FakeServices:
    services = FakeServices()
    monkeypatch.setattr(http, "transport", httpx.MockTransport(services.handler))
    monkeypatch.setattr(http.time, "sleep", lambda _s: None)
    # Unrecognized links are tried as feeds: answer those fetches here instead of on the internet.
    monkeypatch.setattr(outbound, "resolver", lambda host, port, **_: [(socket.AF_INET, socket.SOCK_STREAM, 6, "",
                                                                        ("93.184.216.34", port))])  # fmt: skip
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(lambda request: httpx.Response(404)))
    return services


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session) -> dict[str, Any]:
    make_mp3(music_dir / "road.mp3", title="Open Road", artist="Highway Band", album="Somewhere", isrc="USAAA2600001",
             seconds=200)  # fmt: skip
    make_mp3(
        music_dir / "night.mp3", title="Night Drive", artist="Neon Coast", album="Afterglow", seconds=210
    )
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    tracks = {t["title"]: t["id"] for t in admin.get("/api/v1/tracks", params={"limit": 50}).json()["items"]}
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return {"admin": admin, "tracks": tracks, "user_id": user.id}


def test_provider_interface_and_url_detection() -> None:
    deezer = registry.get("deezer")
    assert (
        deezer is not None
        and deezer.supports(Capability.AUDIO_PREVIEWS)
        and not deezer.supports(Capability.AUTHORIZED_ACQUISITION)
    )
    with pytest.raises(Unsupported) as info:
        deezer.resolve_authorized_acquisition("https://www.deezer.com/track/1")
    assert (info.value.provider, info.value.operation) == ("deezer", "resolve_authorized_acquisition")
    cases = {
        "https://www.deezer.com/en/playlist/908622995": ("deezer", "playlist", "908622995"),
        "https://music.apple.com/us/album/somewhere/1440811000?i=1440811111": ("apple_music", "track", "us:1440811111"),
        "https://music.apple.com/gb/playlist/road/pl.u-abc": ("apple_music", "playlist", "gb:pl.u-abc"),
        "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M": ("spotify", "playlist", "37i9dQZF1DXcBWIGoYBM5M"),
        "https://music.youtube.com/playlist?list=PLtestplaylist123": ("youtube", "playlist", "PLtestplaylist123"),
        "https://musicbrainz.org/release/aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa": ("musicbrainz", "album",
                                                                                "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"),
    }  # fmt: skip
    for url, expected in cases.items():
        ref = registry.detect(url)
        assert ref is not None and (ref.provider, ref.kind, ref.id) == expected, url
    assert registry.detect("https://example.com/song") is None


def test_link_preview_import_and_identity(lib: dict[str, Any], fake: FakeServices, db: Session) -> None:
    admin: ApiClient = lib["admin"]
    assert (
        admin.post("/api/v1/integrations/resolve", json={"url": "https://example.com/x"}).json()["error"][
            "code"
        ]
        == "integration_unrecognized"
    )
    r = admin.post(
        "/api/v1/integrations/resolve", json={"url": "https://www.deezer.com/en/playlist/908622995"}
    )
    assert r.status_code == 200, r.text
    preview = r.json()
    assert (preview["provider"], preview["kind"], preview["name"], preview["total"]) == (
        "deezer",
        "playlist",
        "Road Trip",
        3,
    )
    assert preview["counts"] == {"matched": 1, "review": 1, "unmatched": 1}  # another album: a person decides
    by_title = {i["track"]["title"]: i for i in preview["items"]}
    assert by_title["Open Road"]["match"]["track_id"] == lib["tracks"]["Open Road"]
    assert by_title["Open Road"]["track"]["preview_url"].endswith("1.mp3")

    # Importing goes through the normal import flow (matching, review, apply) and remembers the service ids.
    r = admin.post("/api/v1/integrations/import", json={"url": "https://www.deezer.com/playlist/908622995"})
    assert r.status_code == 201, r.text
    batch_id = uuid.UUID(r.json()["batch_id"])
    assert r.json()["source_type"] == "deezer" and r.json()["total"] == 3
    imports.run_matching(batch_id)
    db.expire_all()
    applied = admin.post(f"/api/v1/imports/{batch_id}/apply", json={})
    assert applied.status_code == 200, applied.text
    links = {(r.provider, r.external_id): r.track_id for r in db.scalars(select(TrackExternalId))}
    assert links[("deezer", "1")] == uuid.UUID(lib["tracks"]["Open Road"])
    ident = admin.get(f"/api/v1/tracks/{lib['tracks']['Open Road']}/identifiers").json()
    assert ident["isrc"] == "USAAA2600001" and {"provider": "deezer", "id": "1", "url": "https://www.deezer.com/track/1",
                                                 "source": "import"} in ident["external_ids"]  # fmt: skip
    # Known service ids match directly next time.
    again = admin.post(
        "/api/v1/integrations/resolve", json={"url": "https://www.deezer.com/playlist/908622995"}
    ).json()
    assert next(i for i in again["items"] if i["track"]["id"] == "1")["match"]["identifier"] == "external_id"

    # A single Apple Music song resolves through the public catalog; playlists need MusicKit.
    song = admin.post(
        "/api/v1/integrations/resolve",
        json={"url": "https://music.apple.com/us/album/x/1440811000?i=1440811111"},
    )
    assert song.json()["kind"] == "track" and song.json()["counts"]["matched"] == 1
    playlist = admin.post(
        "/api/v1/integrations/resolve", json={"url": "https://music.apple.com/us/playlist/road/pl.u-abc"}
    )
    assert playlist.status_code == 409 and playlist.json()["error"]["code"] == "integration_auth_required"
    spotify = admin.post(
        "/api/v1/integrations/resolve",
        json={"url": "https://open.spotify.com/playlist/37i9dQZF1DXcBWIGoYBM5M"},
    )
    assert spotify.status_code == 409 and "Spotify" in spotify.json()["error"]["message"]


def test_management_health_and_outages(lib: dict[str, Any], fake: FakeServices) -> None:
    admin: ApiClient = lib["admin"]
    items = {p["id"]: p for p in admin.get("/api/v1/integrations/providers").json()["items"]}
    assert items["deezer"]["enabled"] and "audio_previews" in items["deezer"]["capabilities"]
    assert items["tidal"]["available"] is False and "API keys" in items["tidal"]["requires"]
    found = admin.get("/api/v1/integrations/providers/deezer/search", params={"q": "found"}).json()["items"]
    assert found[0]["title"] == "Found"
    assert admin.post("/api/v1/integrations/providers/deezer/check").json()["ok"] is True

    fake.down = True
    down = admin.post(
        "/api/v1/integrations/resolve", json={"url": "https://www.deezer.com/playlist/908622995"}
    )
    assert down.status_code == 503 and down.json()["error"]["code"] == "integration_unavailable"
    health = admin.get("/api/v1/integrations/providers").json()["items"][3]["health"]
    assert health["last_error"].startswith("HTTP 503") and health["last_success_at"]
    assert admin.get("/api/v1/tracks").status_code == 200  # the library keeps working

    fake.down = False
    r = admin.put("/api/v1/integrations/providers/deezer", json={"enabled": False})
    assert r.status_code == 200 and r.json()["enabled"] is False
    calls = len(fake.calls)
    off = admin.post(
        "/api/v1/integrations/resolve", json={"url": "https://www.deezer.com/playlist/908622995"}
    )
    assert (
        off.status_code == 409
        and off.json()["error"]["code"] == "integration_disabled"
        and len(fake.calls) == calls
    )
    admin.put("/api/v1/integrations/providers/deezer", json={"enabled": True})


def test_listening_history_import(
    lib: dict[str, Any],
    fake: FakeServices,
    db: Session,
    monkeypatch: pytest.MonkeyPatch,
    dispatched: list[tuple[str, dict[str, Any]]],
) -> None:
    """The Phase 15 endpoint is a thin wrapper now (Phase 38): it starts a personal ListenBrainz migration job
    (history only), the worker makes its preview and approves it, the migration worker imports. Listens whose
    recording isn't in the library are kept as unmatched plays; a second request only fetches newer listens."""
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(fake.handler))
    by_title_and_isrc(monkeypatch)
    admin: ApiClient = lib["admin"]
    assert admin.get("/api/v1/me/history/import").json()["status"] is None
    r = admin.post("/api/v1/me/history/import", json={"username": "someone"})
    assert r.status_code == 202, r.text
    assert dispatched[-1][0] == "history.import"
    job_id = uuid.UUID(dispatched[-1][1]["job_id"])
    job = db.get(MigrationJob, job_id)
    assert job is not None and job.kind == "import" and job.params["requested_via"] == "history_import"
    source = db.get(MigrationSource, job.source_id)
    assert source is not None and (source.adapter, source.account_ref) == ("listenbrainz", "someone")
    # asking again while it's under way returns the same import
    assert admin.post("/api/v1/me/history/import", json={"username": "someone"}).json()["job_id"] == str(
        job_id
    )

    status = providers.run_history_import(lib["user_id"], "listenbrainz", "someone", job_id=job_id)
    assert status is not None and status["state"] == "queued"  # approved: the migration worker imports
    outcome = engine.run(job_id, worker_id="test")
    db.expire_all()
    failed = db.get(MigrationJob, job_id)
    assert outcome == "completed", (failed.error if failed else None, failed.report if failed else None)
    status = admin.get("/api/v1/me/history/import").json()["status"]
    assert (status["state"], status["fetched"], status["added"], status["unmatched"]) == (
        "completed",
        3,
        3,
        1,
    )
    events = db.scalars(select(ListeningEvent).where(ListeningEvent.user_id == lib["user_id"])
                        .order_by(ListeningEvent.started_at)).all()  # fmt: skip
    assert [(e.origin, e.migration_source_id, e.started_at.timestamp()) for e in events] == [
        ("migration", source.id, 1764000000),
        ("migration", source.id, 1764000300),
        ("migration", source.id, 1764000600),
    ]
    assert events[2].track_id is None and events[2].title_snapshot == "Unknown Song"
    # the track's length isn't a play time
    assert events[1].duration_source == "unknown" and events[1].played_ms == 0
    stats = db.scalar(
        select(UserTrackStatistics).where(
            UserTrackStatistics.track_id == uuid.UUID(lib["tracks"]["Night Drive"])
        )
    )
    assert stats is not None and (stats.play_count, stats.imported_play_count) == (1, 1)

    # again: a sync job that asks only for listens after the newest one imported
    fake.more_listens = [{"listened_at": 1764090000, "track_metadata": {"track_name": "Open Road",
                                                                         "artist_name": "Highway Band"}}]  # fmt: skip
    asked = len(fake.listen_queries)
    assert admin.post("/api/v1/me/history/import", json={"username": "someone"}).status_code == 202
    again_id = uuid.UUID(dispatched[-1][1]["job_id"])
    again = db.get(MigrationJob, again_id)
    assert again is not None and again.kind == "sync" and again_id != job_id
    providers.run_history_import(lib["user_id"], "listenbrainz", "someone", job_id=again_id)
    assert engine.run(again_id, worker_id="test") == "completed"
    # incremental: after the newest listen imported
    queries = fake.listen_queries[asked:]
    assert any(q.get("min_ts") == "1764000600" for q in queries), queries
    status = admin.get("/api/v1/me/history/import").json()["status"]
    assert (status["job_id"], status["added"], status["unmatched"]) == (str(again_id), 1, 0)
    total = db.scalar(
        select(func.count()).select_from(ListeningEvent).where(ListeningEvent.user_id == lib["user_id"])
    )
    assert total == 4  # nothing imported twice

    assert (
        admin.post("/api/v1/me/history/import", json={"provider": "lastfm", "username": "x"}).status_code
        == 422
    )


def test_batch_track_lookup(lib: dict[str, Any]) -> None:
    admin: ApiClient = lib["admin"]
    wanted = [lib["tracks"]["Night Drive"], lib["tracks"]["Open Road"], str(uuid.uuid4())]
    items = admin.get("/api/v1/tracks", params={"ids": wanted}).json()["items"]
    assert [t["id"] for t in items] == wanted[:2]  # in the order asked, unknown ids left out
