"""Phase 21: external discovery (Deezer through a fake), feedback, wishlist, following, originals and rules."""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import DiscoveryCandidate, LibraryScan, User, WishlistItem
from sonara.providers.catalog import http
from sonara.services.external_discovery import engine, originals, wishlist
from sonara.services.library import scanner
from sonara.services.versions import service as versions
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup, login
from tests.integration.fakes import FakeProvider, grant, run_jobs

pytestmark = pytest.mark.integration
RECENT = (date.today() - timedelta(days=3)).isoformat()


def dz_track(
    tid: int, title: str, artist: str, isrc: str | None = None, seconds: int = 200
) -> dict[str, Any]:
    return {"id": tid, "title": title, "duration": seconds, "isrc": isrc, "link": f"https://www.deezer.com/track/{tid}",
            "artist": {"id": tid * 10, "name": artist}, "album": {"title": f"{artist} LP", "cover_big": "https://e-cdns.example/c.jpg"},
            "preview": f"https://cdns-preview.example/{tid}.mp3", "explicit_lyrics": False}  # fmt: skip


class FakeDeezer:
    """Highway Band is similar to Desert Lights (a hidden gem) and Neon Coast (in the library)."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, q = request.url.path, request.url.params.get("q", "")
        self.calls.append(path + ("?" + q if q else ""))
        if request.url.host != "api.deezer.com":
            return httpx.Response(404)
        artists = {"Highway Band": 1, "Desert Lights": 2, "Neon Coast": 3, "Big Star": 4}
        if path == "/search/artist":
            match = next((n for n in artists if n.lower() == q.lower()), None)
            return httpx.Response(
                200, json={"data": [{"id": artists[match], "name": match}] if match else []}
            )
        if path == "/artist/1/related":
            return httpx.Response(200, json={"data": [
                {"id": 2, "name": "Desert Lights", "nb_fan": 1200, "picture_big": "https://e-cdns.example/a.jpg"},
                {"id": 3, "name": "Neon Coast", "nb_fan": 900000}, {"id": 4, "name": "Big Star", "nb_fan": 5000000}]})  # fmt: skip
        if path == "/artist/2/top":
            return httpx.Response(200, json={"data": [dz_track(21, "Mirage", "Desert Lights", "USDL12600001"),
                                                      dz_track(22, "Dunes", "Desert Lights")]})  # fmt: skip
        if path == "/artist/3/top":
            return httpx.Response(
                200, json={"data": [dz_track(31, "Night Drive", "Neon Coast", seconds=210)]}
            )
        if path == "/artist/4/top":
            return httpx.Response(200, json={"data": [dz_track(41, "Stadium", "Big Star")]})
        if path.endswith("/related"):
            return httpx.Response(200, json={"data": []})
        if path == "/artist/2/albums":
            return httpx.Response(
                200, json={"data": [{"id": 200, "title": "New Sands", "release_date": RECENT}]}
            )
        if path.startswith("/artist/") and path.endswith("/albums"):
            return httpx.Response(200, json={"data": []})
        if path == "/album/200":
            return httpx.Response(200, json={"title": "New Sands", "cover_big": "https://e-cdns.example/n.jpg",
                                             "tracks": {"data": [dz_track(201, "Oasis", "Desert Lights")]}})  # fmt: skip
        if path == "/genre":
            return httpx.Response(200, json={"data": [{"id": 0, "name": "All"}, {"id": 113, "name": "Dance"},
                                                      {"id": 152, "name": "Rock"}]})  # fmt: skip
        if path.startswith("/chart/"):
            return httpx.Response(200, json={"data": [dz_track(500, "Chart Hit", "Chart Act")]})
        if path == "/search":
            if "shooting stars" in q.lower():
                return httpx.Response(200, json={"data": [
                    dz_track(601, "Shooting Stars", "Bag Raiders", "AUXX12600001"),
                    dz_track(602, "Shooting Stars (Nightcore)", "Someone"),
                    dz_track(603, "Shooting Stars", "Someone Else")]})  # fmt: skip
            return httpx.Response(200, json={"data": []})
        return httpx.Response(200, json={"error": {"code": 800, "message": "no data"}})


@pytest.fixture
def deezer(monkeypatch: pytest.MonkeyPatch) -> FakeDeezer:
    fake = FakeDeezer()
    monkeypatch.setattr(http, "transport", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(http.time, "sleep", lambda _s: None)
    return fake


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session, deezer: FakeDeezer) -> dict[str, Any]:
    make_mp3(
        music_dir / "road.mp3",
        title="Open Road",
        artist="Highway Band",
        album="Somewhere",
        genre="Rock",
        seconds=200,
    )
    make_mp3(
        music_dir / "night.mp3", title="Night Drive", artist="Neon Coast", album="Afterglow", seconds=210
    )
    make_mp3(
        music_dir / "nc.mp3",
        title="Shooting Stars (Nightcore)",
        artist="NightcoreReality",
        album="NC",
        seconds=160,
    )
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    versions.run_pending()
    tracks = {t["title"]: t for t in admin.get("/api/v1/tracks", params={"limit": 50}).json()["items"]}
    now = datetime.now(UTC)
    for n in range(4):  # Highway Band is the listener's favorite
        admin.post("/api/v1/playback/events", json={"client_event_id": f"e{n}", "track_id": tracks["Open Road"]["id"],
                                                    "started_at": (now - timedelta(hours=n + 1)).isoformat(),
                                                    "played_ms": 190_000, "final": True})  # fmt: skip
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    return {"admin": admin, "tracks": tracks, "user": user}


def test_hybrid_discover_feedback_and_wishlist(
    lib: dict[str, Any], db: Session, dispatched: list[Any]
) -> None:
    admin: ApiClient = lib["admin"]
    admin.post("/api/v1/me/following", json={"name": "Desert Lights"})
    assert admin.post("/api/v1/discover/external/refresh").json() == {"queued": True}
    assert admin.post("/api/v1/discover/external/refresh").json() == {
        "queued": False
    }  # once every ten minutes
    assert ("discovery.generate", {"user_id": str(lib["user"].id)}) in dispatched
    db.expire_all()
    result = engine.generate(db, db.get(User, lib["user"].id))  # type: ignore[arg-type]
    db.commit()
    assert result["candidates"] > 0 and result["sources"] >= 1

    out = admin.get("/api/v1/discover/external").json()
    assert out["generated_at"] and {"id": "deezer", "name": "Deezer"} in out["sources"]
    by = {s["id"]: s for s in out["sections"]}
    new = by["new_for_you"]["items"]
    titles = [i["recording"]["title"] for i in new]
    # Night Drive is already in the library (left out); Desert Lights is new to the listener.
    assert "Mirage" in titles and "Night Drive" not in titles
    mirage = next(i for i in new if i["recording"]["title"] == "Mirage")
    assert mirage["reasons"][0]["text"] == "Similar to Highway Band, an artist you play often."
    assert (
        mirage["providers"] == ["deezer"]
        and mirage["recording"]["links"][0]["url"] == "https://www.deezer.com/track/21"
    )
    assert mirage["recording"]["preview_url"].startswith("https://")
    assert any(i["recording"]["title"] == "Mirage" for i in by["hidden_gems"]["items"])
    assert all(i["recording"]["title"] != "Stadium" for i in by["hidden_gems"]["items"])  # five million fans
    assert by["because:Highway Band"]["title"] == "Because You Listen To Highway Band"
    assert [i["recording"]["title"] for i in by["new_releases"]["items"]] == ["Oasis"]
    assert by["trending_genres:Rock"]["items"][0]["recording"]["title"] == "Chart Hit"
    assert "discovery_mix" in by

    # Feedback: not interested hides a recording; hiding an artist hides all of them; it can be undone.
    dunes = next(i for i in new if i["recording"]["title"] == "Dunes")
    assert admin.post("/api/v1/discover/external/feedback", json={"subject": "recording", "key": dunes["recording"]["id"],
                                                                  "action": "not_interested"}).status_code == 204  # fmt: skip
    titles = [
        i["recording"]["title"]
        for s in admin.get("/api/v1/discover/external").json()["sections"]
        for i in s["items"]
    ]
    assert "Dunes" not in titles and "Mirage" in titles
    admin.post(
        "/api/v1/discover/external/feedback", json={"subject": "artist", "key": "Big Star", "action": "hide"}
    )
    engine.generate(db, db.get(User, lib["user"].id))  # type: ignore[arg-type]
    db.commit()
    titles = [
        i["recording"]["title"]
        for s in admin.get("/api/v1/discover/external").json()["sections"]
        for i in s["items"]
    ]
    assert "Stadium" not in titles and "Dunes" not in titles
    feedback = admin.get("/api/v1/discover/external/feedback").json()["items"]
    assert {f["action"] for f in feedback} == {"not_interested", "hide"}
    hide = next(f for f in feedback if f["action"] == "hide")
    assert admin.delete(f"/api/v1/discover/external/feedback/{hide['id']}").status_code == 204

    # The wishlist: add a discovery, and it resolves on its own when the music arrives.
    added = admin.post("/api/v1/me/wishlist", json={"recording_id": mirage["recording"]["id"]})
    assert added.status_code == 201 and added.json()["status"] == "interested"
    again = admin.post("/api/v1/me/wishlist", json={"recording_id": mirage["recording"]["id"]}).json()
    assert again["id"] == added.json()["id"]  # no duplicates
    manual = admin.post(
        "/api/v1/me/wishlist", json={"title": "Night Drive", "artists": ["Neon Coast"]}
    ).json()
    assert manual["status"] == "added" and manual["track"]["title"] == "Night Drive"  # already in the library
    assert admin.post("/api/v1/me/wishlist", json={"title": ""}).status_code == 422
    library = {i["key"]: i for i in admin.get("/api/v1/me/library").json()["items"]}
    assert library["wishlist"]["kind"] == "wishlist" and library["wishlist"]["track_count"] == 1
    statuses = {i["title"]: i["status"] for i in admin.get("/api/v1/me/wishlist").json()["items"]}
    assert statuses == {"Mirage": "interested", "Night Drive": "added"}
    entry = db.get(WishlistItem, uuid.UUID(added.json()["id"]))
    assert entry is not None and not wishlist.resolve(db, entry)

    # Following: library artists and artists elsewhere.
    following = admin.get("/api/v1/me/following").json()["items"]
    assert [f["name"] for f in following] == ["Desert Lights"]
    assert (
        admin.post(
            "/api/v1/me/following", json={"artist_id": lib["tracks"]["Open Road"]["artists"][0]["id"]}
        ).status_code
        == 201
    )
    assert admin.delete(f"/api/v1/me/following/{following[0]['id']}").status_code == 204


def test_wishlist_acquisition_through_authorized_sources(lib: dict[str, Any], db: Session, fake: FakeProvider,
                                                          dispatched: list[Any], music_dir: Path) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    assert admin.post("/api/v1/library/roots", json={"name": "Managed", "path": str(music_dir.parent / f"managed-{music_dir.name}"), "managed": True,
                                                     "create": True}).status_code == 201  # fmt: skip
    item = admin.post("/api/v1/me/wishlist", json={"title": "Mirage", "artists": ["Desert Lights"]}).json()
    fake.add(
        "mirageVid01", "Desert Lights - Mirage (Official Audio)", uploader="Desert Lights", duration_s=200
    )
    fake.search_results["desert lights mirage"] = ["mirageVid01"]
    found = admin.post(f"/api/v1/me/wishlist/{item['id']}/find-source").json()
    assert (
        found["status"] == "source_available"
        and found["source_url"] == "https://www.youtube.com/watch?v=mirageVid01"
    )
    grant(admin, "provider")
    queued = admin.post(f"/api/v1/me/wishlist/{item['id']}/acquire", json={}).json()
    assert queued["status"] == "queued" and queued["download_job_id"]
    run_jobs(db)
    assert wishlist.reconcile()["added"] == 1
    done = admin.get("/api/v1/me/wishlist").json()["items"][0]
    assert done["status"] == "added" and done["track"]


def test_original_recordings_and_preferences(lib: dict[str, Any], db: Session, app: Any) -> None:
    admin: ApiClient = lib["admin"]
    nightcore = lib["tracks"]["Shooting Stars (Nightcore)"]
    original = admin.get(f"/api/v1/tracks/{nightcore['id']}/original").json()
    assert original["status"] == "missing" and original["mode"] == "suggest" and original["candidates"] == []
    assert (
        admin.get(f"/api/v1/tracks/{lib['tracks']['Open Road']['id']}/original").json()["status"]
        == "not_a_version"
    )

    # The track names the original artist once credited; the search keeps only the same song by that artist,
    # without version markers.
    admin.put(
        f"/api/v1/tracks/{nightcore['id']}/credits",
        json={"credits": [{"name": "Bag Raiders", "role": "original_artist"}]},
    )
    found = admin.post(f"/api/v1/tracks/{nightcore['id']}/original/search").json()
    assert [(c["recording"]["title"], c["recording"]["artists"]) for c in found["candidates"]] == [
        ("Shooting Stars", ["Bag Raiders"])
    ]
    assert found["candidates"][0]["confidence"] == 0.9

    # Preferences per version type: "always acquire originals of nightcore" sets an override.
    always = admin.post(f"/api/v1/tracks/{nightcore['id']}/original/action", json={"action": "always"}).json()
    assert always["mode"] == "auto"
    # Without acquisition.request, nobody can turn on automatic acquisition (or acquire) from here.
    admin.post(
        "/api/v1/users", json={"username": "listener", "password": "listener-pass-1", "roles": ["user"]}
    )
    with TestClient(app, base_url="http://testserver") as c:
        listener = login(c, "listener", "listener-pass-1")
        refused = listener.post(
            f"/api/v1/tracks/{nightcore['id']}/original/action", json={"action": "always"}
        )
        assert refused.status_code == 403
    prefs = admin.get("/api/v1/me/discovery-preferences").json()
    assert prefs["original_overrides"] == {"nightcore": "auto"} and prefs["original_mode"] == "suggest"
    assert (
        admin.put("/api/v1/me/discovery-preferences", json={**prefs, "reverse_types": ["bogus"]}).status_code
        == 422
    )
    saved = admin.put(
        "/api/v1/me/discovery-preferences", json={**prefs, "original_overrides": {"nightcore": "wishlist"}}
    )
    assert saved.json()["original_overrides"] == {"nightcore": "wishlist"}

    # The scheduled pass applies preferences for tracks the listener cares about (here: in a playlist).
    admin.post("/api/v1/playlists", json={"name": "NC", "track_ids": [nightcore["id"]]})
    counts = originals.run()
    assert counts["applied"] == 1
    item = admin.get("/api/v1/me/wishlist").json()["items"][0]
    assert (
        item["origin"] == "original"
        and item["related_track_id"] == nightcore["id"]
        and item["title"] == "Shooting Stars"
    )
    assert admin.get(f"/api/v1/tracks/{nightcore['id']}/original").json()["wishlist"]["id"] == item["id"]
    # Smart playlists can collect versions whose original is missing.
    smart = admin.post("/api/v1/smart-playlists", json={"name": "Missing originals", "rules": {"match": "all", "rules": [
        {"field": "original_missing", "op": "eq", "value": True}]}})  # fmt: skip
    entries = admin.get(f"/api/v1/playlists/{smart.json()['playlist']['id']}/entries").json()["items"]
    assert [e["track"]["id"] for e in entries] == [nightcore["id"]]
    # Dismissing a candidate stops it.
    candidate = admin.get(f"/api/v1/tracks/{nightcore['id']}/original").json()["candidates"][0]
    admin.post(
        f"/api/v1/tracks/{nightcore['id']}/original/action",
        json={"action": "dismiss", "candidate_id": candidate["id"]},
    )
    assert (
        db.scalar(select(DiscoveryCandidate).where(DiscoveryCandidate.id == uuid.UUID(candidate["id"])))
        is not None
    )


def test_acquisition_rules(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    bad = admin.post(
        "/api/v1/discover/acquisition-rules", json={"name": "Genres", "kind": "genres", "config": {}}
    )
    assert bad.status_code == 422
    rule = admin.post("/api/v1/discover/acquisition-rules", json={"name": "Ten a week", "kind": "recommendations",
                                                                  "config": {"limit_per_week": 2}}).json()  # fmt: skip
    assert rule["config"]["limit_per_week"] == 2
    # Nobody allowed automatic acquisition yet: the rule does nothing.
    assert admin.post(f"/api/v1/discover/acquisition-rules/{rule['id']}/run").json()["people"] == 0
    prefs = admin.get("/api/v1/me/discovery-preferences").json()
    admin.put("/api/v1/me/discovery-preferences", json={**prefs, "auto_acquire": True})
    engine.generate(db, db.get(User, lib["user"].id))  # type: ignore[arg-type]
    db.commit()
    result = admin.post(f"/api/v1/discover/acquisition-rules/{rule['id']}/run").json()
    assert result["people"] == 1
    rule_items = [i for i in admin.get("/api/v1/me/wishlist").json()["items"] if i["origin"] == "rule"]
    assert 0 < len(rule_items) <= 2
    assert admin.delete(f"/api/v1/discover/acquisition-rules/{rule['id']}").status_code == 204
