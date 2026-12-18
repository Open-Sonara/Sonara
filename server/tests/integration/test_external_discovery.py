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

from sonara.models import DiscoveryCandidate, LibraryScan, RecommendationOffer, User, WishlistItem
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


HB_MBID = "11111111-1111-4111-8111-111111111111"
SINGER_MBID = "22222222-2222-4222-8222-222222222222"
HARBOR_MBID = "33333333-3333-4333-8333-333333333333"
MIRAGE_MBID = "44444444-4444-4444-8444-444444444444"


class FakeDeezer:
    """Highway Band is similar to Desert Lights (a hidden gem) and Neon Coast (in the library).

    With ``open_data``, MusicBrainz knows Highway Band (Road Singer is a member) and Mirage (a music video), and
    ListenBrainz finds Quiet Harbor similar to Highway Band.
    """

    def __init__(self) -> None:
        self.calls: list[str] = []
        self.open_data = False

    def _open_data(self, request: httpx.Request) -> httpx.Response:
        path, params = request.url.path, request.url.params
        if request.url.host == "musicbrainz.org":
            if path == "/ws/2/artist" and "Highway Band" in params.get("query", ""):
                return httpx.Response(
                    200, json={"artists": [{"id": HB_MBID, "name": "Highway Band", "score": 100}]}
                )
            if path == f"/ws/2/artist/{HB_MBID}":
                return httpx.Response(200, json={"id": HB_MBID, "relations": [
                    {"type": "member of band", "direction": "backward", "artist": {"id": SINGER_MBID, "name": "Road Singer"}},
                    {"type": "teacher", "direction": "forward", "artist": {"id": HARBOR_MBID, "name": "Not Related Here"}}]})  # fmt: skip
            if path == "/ws/2/isrc/USDL12600001":
                return httpx.Response(200, json={"recordings": [{"id": MIRAGE_MBID, "title": "Mirage"}]})
            if path == f"/ws/2/recording/{MIRAGE_MBID}":
                return httpx.Response(200, json={"id": MIRAGE_MBID, "relations": [
                    {"type": "free streaming", "url": {"resource": "https://www.youtube.com/watch?v=mirageVid01"}}]})  # fmt: skip
            if path == "/ws/2/artist":
                return httpx.Response(200, json={"artists": []})
        if request.url.host == "api.listenbrainz.org":
            if path == f"/1/lb-radio/artist/{HB_MBID}":
                return httpx.Response(200, json={
                    HB_MBID: [{"recording_mbid": "r0", "similar_artist_mbid": HB_MBID, "similar_artist_name": "Highway Band",
                               "total_listen_count": 9}],
                    HARBOR_MBID: [{"recording_mbid": "r1", "similar_artist_mbid": HARBOR_MBID,
                                   "similar_artist_name": "Quiet Harbor", "total_listen_count": 5000}]})  # fmt: skip
            if path == f"/1/popularity/top-recordings-for-artist/{HARBOR_MBID}":
                return httpx.Response(200, json=[{
                    "recording_mbid": "55555555-5555-4555-8555-555555555555", "recording_name": "Harbor Lights",
                    "artist_name": "Quiet Harbor", "release_name": "Docks", "length": 201000,
                    "caa_release_mbid": "66666666-6666-4666-8666-666666666666", "caa_id": 123}])  # fmt: skip
        return httpx.Response(404)

    def handler(self, request: httpx.Request) -> httpx.Response:
        path, q = request.url.path, request.url.params.get("q", "")
        self.calls.append(request.url.host + path + ("?" + q if q else ""))
        if request.url.host != "api.deezer.com":
            return self._open_data(request) if self.open_data else httpx.Response(404)
        artists = {
            "Highway Band": 1,
            "Desert Lights": 2,
            "Neon Coast": 3,
            "Big Star": 4,
            "Sun Choir": 5,
            "Road Singer": 6,
        }
        if path == "/search/artist":
            match = next((n for n in artists if n.lower() == q.lower()), None)
            return httpx.Response(
                200, json={"data": [{"id": artists[match], "name": match}] if match else []}
            )
        if path == "/artist/1/related":
            return httpx.Response(200, json={"data": [
                {"id": 2, "name": "Desert Lights", "nb_fan": 1200, "picture_big": "https://e-cdns.example/a.jpg"},
                {"id": 3, "name": "Neon Coast", "nb_fan": 900000}, {"id": 4, "name": "Big Star", "nb_fan": 5000000}]})  # fmt: skip
        if path == "/artist/2/related":
            return httpx.Response(200, json={"data": [{"id": 5, "name": "Sun Choir", "nb_fan": 800000}]})
        if path == "/artist/2/top":
            return httpx.Response(200, json={"data": [dz_track(21, "Mirage", "Desert Lights", "USDL12600001"),
                                                      dz_track(22, "Dunes", "Desert Lights")]})  # fmt: skip
        if path == "/artist/3/top":
            return httpx.Response(
                200, json={"data": [dz_track(31, "Night Drive", "Neon Coast", seconds=210)]}
            )
        if path == "/artist/4/top":
            return httpx.Response(200, json={"data": [dz_track(41, "Stadium", "Big Star")]})
        if path == "/artist/5/top":
            return httpx.Response(200, json={"data": [dz_track(51, "Solstice", "Sun Choir")]})
        if path == "/artist/6/top":
            return httpx.Response(200, json={"data": [dz_track(61, "Solo Mile", "Road Singer")]})
        if path.endswith("/related"):
            return httpx.Response(200, json={"data": []})
        if path == "/artist/1/albums":
            return httpx.Response(200, json={"data": [
                {"id": 299, "title": "Somewhere", "release_date": "2015-01-01", "record_type": "album"},
                {"id": 300, "title": "Far Away", "release_date": "2019-05-01", "record_type": "album"},
                {"id": 301, "title": "Single Thing", "release_date": "2020-01-01", "record_type": "single"}]})  # fmt: skip
        if path == "/album/300":
            return httpx.Response(200, json={"title": "Far Away", "cover_big": "https://e-cdns.example/f.jpg",
                                             "tracks": {"data": [{**dz_track(3001, "Far Road", "Highway Band"), "rank": 5},
                                                                 {**dz_track(3002, "Quiet Mile", "Highway Band"), "rank": 1}]}})  # fmt: skip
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


class FakeLastfm:
    """Decade, language and mood tags, and tracks similar to Open Road."""

    def __init__(self) -> None:
        self.calls: list[dict[str, str]] = []

    def handler(self, request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        self.calls.append(params)
        method = params.get("method")

        def tracks(key: str, items: list[tuple[str, str]]) -> httpx.Response:
            return httpx.Response(200, json={key: {"track": [
                {"name": t, "artist": {"name": a}, "url": f"https://www.last.fm/music/{a.replace(' ', '+')}/_/{t.replace(' ', '+')}"}
                for t, a in items]}})  # fmt: skip

        if method == "tag.gettoptracks":
            by_tag = {
                "2020s": [("Now Song", "Modern Act")],
                "japanese": [("Sakura", "Tokyo Bloom")],
                "happy": [("Sunny Day", "Bright Band")],
            }
            return tracks("tracks", by_tag.get(params.get("tag", ""), []))
        if method == "track.getsimilar" and params.get("track") == "Open Road":
            return tracks("similartracks", [("Long Highway", "Wide Roads")])
        if method == "track.getsimilar":
            return tracks("similartracks", [])
        if method == "artist.getsimilar":
            return httpx.Response(200, json={"similarartists": {"artist": []}})
        if method == "artist.gettoptracks":
            return tracks("toptracks", [])
        return httpx.Response(200, json={"error": 6, "message": "not found"})


@pytest.fixture
def deezer(monkeypatch: pytest.MonkeyPatch) -> FakeDeezer:
    from sonara.providers.metadata import musicbrainz as mb
    from sonara.services.external_discovery import sources

    fake = FakeDeezer()
    monkeypatch.setattr(http, "transport", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(mb, "transport", httpx.MockTransport(fake.handler))  # no MusicBrainz artist found
    monkeypatch.setattr(mb, "MIN_INTERVAL_MS", 0)
    monkeypatch.setattr(sources, "LISTENBRAINZ_INTERVAL_MS", 0)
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
    # Phase 43: each section is remembered with its algorithm, without whose music it was about
    offered = db.scalars(select(RecommendationOffer)).all()
    assert {(o.surface, o.user_id) for o in offered} == {("discover", lib["user"].id)}
    assert {o.algorithm for o in offered} == {s["section"] for s in out["sections"] if s["items"]}
    assert {o.recording_key for o in offered if o.algorithm == "new_releases"} == {
        f"x:{i['recording']['id']}" for i in by["new_releases"]["items"]
    }
    assert all(o.providers == ["deezer"] for o in offered)
    assert "Highway" not in str([o.sets for o in offered])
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
    # Dismissing a candidate stops it: it is no longer offered to that person (the library-wide row stays for others).
    candidate = admin.get(f"/api/v1/tracks/{nightcore['id']}/original").json()["candidates"][0]
    after = admin.post(
        f"/api/v1/tracks/{nightcore['id']}/original/action",
        json={"action": "dismiss", "candidate_id": candidate["id"]},
    ).json()
    assert after["candidates"] == []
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


# --- Phase 27: completing §42 ------------------------------------------------------------------------------------


@pytest.fixture
def lastfm_fake(monkeypatch: pytest.MonkeyPatch) -> FakeLastfm:
    from sonara.core.config import get_settings
    from sonara.providers.metadata import lastfm

    fake = FakeLastfm()
    monkeypatch.setattr(lastfm, "transport", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(lastfm, "MIN_INTERVAL_MS", 0)
    monkeypatch.setattr(get_settings(), "lastfm_api_key", "a" * 32)
    return fake


def _generate(db: Session, user: User) -> None:
    db.expire_all()
    engine.generate(db, db.get(User, user.id))  # type: ignore[arg-type]
    db.commit()


def _sections(admin: ApiClient) -> dict[str, dict[str, Any]]:
    return {s["id"]: s for s in admin.get("/api/v1/discover/external").json()["sections"]}


def _all_items(admin: ApiClient) -> list[dict[str, Any]]:
    return [i for s in admin.get("/api/v1/discover/external").json()["sections"] for i in s["items"]]


def test_recording_more_and_less_change_the_ranking(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    _generate(db, lib["user"])
    order = [i["recording"]["title"] for i in _sections(admin)["new_for_you"]["items"]]
    assert order.index("Mirage") < order.index("Stadium")  # Desert Lights is the closest match
    mirage = next(i for i in _sections(admin)["new_for_you"]["items"] if i["recording"]["title"] == "Mirage")
    stadium = next(
        i for i in _sections(admin)["new_for_you"]["items"] if i["recording"]["title"] == "Stadium"
    )

    # "Less like this" on a recording: the recording and its artist go down; it is kept as recording feedback.
    assert admin.post("/api/v1/discover/external/feedback", json={"subject": "recording", "key": mirage["recording"]["id"],
                                                                  "action": "less", "label": "Mirage"}).status_code == 204  # fmt: skip
    # "More like this" on another: up.
    admin.post(
        "/api/v1/discover/external/feedback",
        json={"subject": "recording", "key": stadium["recording"]["id"], "action": "more"},
    )
    _generate(db, lib["user"])
    items = {i["recording"]["title"]: i for i in _sections(admin)["new_for_you"]["items"]}
    order = [i["recording"]["title"] for i in _sections(admin)["new_for_you"]["items"]]
    assert order.index("Stadium") < order.index("Dunes") < order.index("Mirage")
    assert items["Mirage"]["score"] < mirage["score"] and items["Stadium"]["score"] > stadium["score"]
    assert items["Dunes"]["score"] < 0.9  # the artist of a "less" recording counts less too
    feedback = admin.get("/api/v1/discover/external/feedback").json()["items"]
    assert {(f["subject"], f["action"]) for f in feedback} == {("recording", "less"), ("recording", "more")}
    # The artist of a recording you want more of becomes a seed, with a reason that says so.
    t = engine.taste(db, db.get(User, lib["user"].id))  # type: ignore[arg-type]
    assert ("Big Star", "liked_here") in [(s.name, s.why) for s in t.seeds]


def test_interest_artists_get_their_own_reason(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    prefs = admin.get("/api/v1/me/discovery-preferences").json()
    admin.put("/api/v1/me/discovery-preferences", json={**prefs, "interests": {"artists": ["Desert Lights"]}})
    _generate(db, lib["user"])
    by = _sections(admin)
    solstice = next(i for i in by["because:Desert Lights"]["items"] if i["recording"]["title"] == "Solstice")
    assert solstice["reasons"][0]["text"] == "Similar to Desert Lights, an artist you said you like."
    oasis = next(i for i in by["this_week"]["items"] if i["recording"]["title"] == "Oasis")
    assert oasis["reasons"][0]["text"] == "Just released by Desert Lights, an artist you said you like."
    texts = [r["text"] for i in _all_items(admin) for r in i["reasons"]]
    assert not any("Desert Lights, an artist you play often" in x for x in texts)  # never played


def test_hide_genre_filters_every_section(lib: dict[str, Any], db: Session) -> None:
    from sonara.models import ExternalRecording

    admin: ApiClient = lib["admin"]
    _generate(db, lib["user"])
    mirage_id = next(i["recording"]["id"] for i in _all_items(admin) if i["recording"]["title"] == "Mirage")
    rec = db.get(ExternalRecording, uuid.UUID(mirage_id))
    assert rec is not None
    rec.genres = ["Dream Pop"]  # as a source tagged it
    db.commit()
    assert sum(i["recording"]["title"] == "Mirage" for i in _all_items(admin)) > 1  # in several sections
    assert admin.post("/api/v1/discover/external/feedback", json={"subject": "genre", "key": "Dream Pop",
                                                                  "action": "hide"}).status_code == 204  # fmt: skip
    assert all(i["recording"]["title"] != "Mirage" for i in _all_items(admin))  # right away, in every section
    _generate(db, lib["user"])
    assert all(i["recording"]["title"] != "Mirage" for i in _all_items(admin))  # and after the next refresh
    assert any(i["recording"]["title"] == "Dunes" for i in _all_items(admin))


def test_unheard_albums_dismissed_wishlist_and_sources(lib: dict[str, Any], db: Session) -> None:
    admin: ApiClient = lib["admin"]
    _generate(db, lib["user"])
    by = _sections(admin)
    # Albums by artists you like that aren't in the library: "Somewhere" is, "Far Away" isn't; singles don't count.
    albums = by["unheard_albums"]["items"]
    assert [i["recording"]["title"] for i in albums] == ["Far Road"]
    assert (
        albums[0]["reasons"][0]["text"]
        == "From “Far Away” (2019) by Highway Band, an artist you play often; it isn't in your library."
    )
    assert "similar_songs" not in by and not any(k.startswith("favorite_era") for k in by)  # no Last.fm key

    # A dismissed wishlist entry no longer shows "On your wishlist".
    mirage = next(i for i in by["new_for_you"]["items"] if i["recording"]["title"] == "Mirage")
    entry = admin.post("/api/v1/me/wishlist", json={"recording_id": mirage["recording"]["id"]}).json()
    assert next(i for i in _sections(admin)["new_for_you"]["items"] if i["recording"]["title"] == "Mirage")[
        "wishlisted"
    ]
    admin.patch(f"/api/v1/me/wishlist/{entry['id']}", json={"status": "dismissed"})
    again = next(i for i in _sections(admin)["new_for_you"]["items"] if i["recording"]["title"] == "Mirage")
    assert not again["wishlisted"] and again["status"] == "new"
    _generate(db, lib["user"])
    again = next(i for i in _sections(admin)["new_for_you"]["items"] if i["recording"]["title"] == "Mirage")
    assert not again["wishlisted"] and again["status"] == "new"

    # Sources: only those that can suggest music count; the others say why not.
    out = admin.get("/api/v1/discover/external/sources").json()
    items = {s["id"]: s for s in out["items"]}
    assert items["deezer"]["discovery"] and items["deezer"]["enabled"]
    assert items["listenbrainz"]["discovery"] and items["musicbrainz"]["discovery"]
    for name in ("spotify", "youtube", "soundcloud"):
        assert not items[name]["discovery"] and items[name]["reason"]
    assert (
        items["lastfm"]["discovery"]
        and not items["lastfm"]["enabled"]
        and "API keys" in items["lastfm"]["reason"]
    )
    assert out["signals"] == {
        "languages": False,
        "eras": False,
        "similar_songs": False,
        "moods": False,
        "periods": True,
    }
    # Choosing only a service that can't suggest music no longer leaves Discover without sources.
    prefs = admin.get("/api/v1/me/discovery-preferences").json()
    admin.put("/api/v1/me/discovery-preferences", json={**prefs, "providers": ["spotify"]})
    names = [s["id"] for s in admin.get("/api/v1/discover/external").json()["sources"]]
    assert "deezer" in names and "apple_music" not in names  # search-only sources aren't listed as suggesting
    admin.put("/api/v1/me/discovery-preferences", json={**prefs, "providers": ["deezer"]})
    assert [s["id"] for s in admin.get("/api/v1/discover/external").json()["sources"]] == ["deezer"]


def test_lastfm_similar_songs_era_languages_and_periods(
    lib: dict[str, Any], db: Session, lastfm_fake: FakeLastfm
) -> None:
    from sonara.models import Mood, TrackMood
    from sonara.services.discovery import library_index

    # Open Road is a happy song, and the listener plays it a lot: "happy" is a mood they play often.
    happy = db.scalar(select(Mood.id).where(Mood.name == "Happy"))
    assert happy is not None
    db.add(
        TrackMood(
            track_id=uuid.UUID(lib["tracks"]["Open Road"]["id"]),
            mood_id=happy,
            source="accepted",
            confidence=1.0,
        )
    )
    db.commit()
    library_index.clear_cache()
    admin: ApiClient = lib["admin"]
    admin.post("/api/v1/me/following", json={"name": "Desert Lights"})
    prefs = admin.get("/api/v1/me/discovery-preferences").json()
    admin.put(
        "/api/v1/me/discovery-preferences",
        json={**prefs, "interests": {"languages": ["jpn"], "periods": ["2020s"]}},
    )
    _generate(db, lib["user"])
    by = _sections(admin)
    similar = by["similar_songs"]["items"]
    assert [i["recording"]["title"] for i in similar] == ["Long Highway"]
    assert (
        similar[0]["reasons"][0]["text"]
        == "Similar to “Open Road” by Highway Band, a song you like, on Last.fm."
    )
    # The library is mostly from the 2020s (and the listener chose them): the era section asks Last.fm's tag chart.
    era = by["favorite_era:2020s"]
    assert era["title"] == "Rediscover Your Favorite Era: the 2020s"
    assert [i["recording"]["title"] for i in era["items"]] == ["Now Song"]
    assert "the 2020s are a period you chose" in era["items"][0]["reasons"][0]["text"]
    language = by["languages:Japanese"]
    assert language["title"] == "Music in Japanese" and language["items"][0]["recording"]["title"] == "Sakura"
    assert language["items"][0]["reasons"][0]["text"] == "Tagged “japanese” on Last.fm, a language you chose."
    # Preferred periods rank by release date where it is known (Deezer's new releases).
    oasis = next(i for i in by["new_releases"]["items"] if i["recording"]["title"] == "Oasis")
    assert any(r["code"] == "period" for r in oasis["reasons"])
    assert {"method": "tag.gettoptracks", "tag": "japanese"}.items() <= next(
        c for c in lastfm_fake.calls if c.get("tag") == "japanese"
    ).items()
    assert admin.get("/api/v1/discover/external/sources").json()["signals"]["languages"] is True
    # Preferred moods reach Discover through Last.fm mood tags.
    sunny = next(i for i in by["new_for_you"]["items"] if i["recording"]["title"] == "Sunny Day")
    assert sunny["reasons"][0]["text"] == "Tagged “happy” on Last.fm, a mood you play often."


def test_listenbrainz_musicbrainz_relationships_and_videos(
    lib: dict[str, Any], db: Session, deezer: FakeDeezer
) -> None:
    admin: ApiClient = lib["admin"]
    deezer.open_data = True
    _generate(db, lib["user"])
    by = _sections(admin)
    because = {i["recording"]["title"]: i for i in by["because:Highway Band"]["items"]}
    harbor = because["Harbor Lights"]
    assert harbor["providers"] == ["listenbrainz"] and harbor["recording"]["album"] == "Docks"
    assert harbor["reasons"][0]["text"] == "Similar to Highway Band, an artist you play often."
    assert harbor["recording"]["links"][0] == {"provider": "listenbrainz", "name": "ListenBrainz",
                                               "url": "https://musicbrainz.org/recording/55555555-5555-4555-8555-555555555555"}  # fmt: skip
    solo = because[
        "Solo Mile"
    ]  # Road Singer is a member of Highway Band (MusicBrainz); the track is Deezer's
    assert solo["providers"] == ["musicbrainz", "deezer"]
    assert solo["reasons"][0]["text"] == "A member of Highway Band, an artist you play often."
    assert "Not Related Here" not in str(by)  # relationships Sonara doesn't describe are left out

    # Music videos of remote recordings: MusicBrainz's links, found by ISRC.
    mirage = next(i for i in by["new_for_you"]["items"] if i["recording"]["title"] == "Mirage")
    dunes = next(i for i in by["new_for_you"]["items"] if i["recording"]["title"] == "Dunes")
    assert mirage["recording"]["can_find_video"] and not dunes["recording"]["can_find_video"]
    videos = admin.get(f"/api/v1/discover/external/recordings/{mirage['recording']['id']}/videos").json()
    assert videos["items"] == [{"source": "youtube", "video_id": "mirageVid01", "url": "https://www.youtube.com/watch?v=mirageVid01",
                                "embed_url": "https://www.youtube-nocookie.com/embed/mirageVid01"}] and videos["reason"] is None  # fmt: skip
    none = admin.get(f"/api/v1/discover/external/recordings/{dunes['recording']['id']}/videos").json()
    assert none == {"items": [], "reason": "MusicBrainz doesn't know this recording."}


def test_more_recommendation_inputs(lib: dict[str, Any], db: Session) -> None:
    from sqlalchemy import delete

    from sonara.models import AudioFeatures, AudioFile, ListeningEvent, Track
    from sonara.services.discovery import library_index

    admin: ApiClient = lib["admin"]
    tracks = lib["tracks"]
    now = datetime.now(UTC)
    # Hearted artist; Neon Coast discovered recently (first played this week); NightcoreReality skipped again and again.
    nc_artist = tracks["Shooting Stars (Nightcore)"]["artists"][0]["id"]
    assert admin.put(f"/api/v1/me/favorites/artist/{nc_artist}").status_code == 204
    for n in range(2):
        admin.post("/api/v1/playback/events", json={"client_event_id": f"nc{n}", "track_id": tracks["Night Drive"]["id"],
                                                    "started_at": (now - timedelta(hours=n + 10)).isoformat(),
                                                    "played_ms": 200_000, "final": True})  # fmt: skip
    for n in range(4):
        admin.post("/api/v1/playback/events", json={"client_event_id": f"sk{n}", "track_id": tracks["Shooting Stars (Nightcore)"]["id"],
                                                    "started_at": (now - timedelta(hours=n + 20)).isoformat(),
                                                    "played_ms": 3_000, "final": True})  # fmt: skip
    t = engine.taste(db, db.get(User, lib["user"].id))  # type: ignore[arg-type]
    seeds = {s.name: s.why for s in t.seeds}
    assert (
        seeds["NightcoreReality"] == "hearted"
        and seeds["Neon Coast"] == "recent"
        and seeds["Highway Band"] == "played"
    )
    assert t.skipped_artists == {"nightcorereality": 0.3}
    rec = engine.upsert_recording(
        db, engine.ExternalTrack(provider="deezer", id="777", title="Other", artists=["NightcoreReality"])
    )
    assert engine.rank(1.0, rec, t) == pytest.approx(0.7)  # skips count against an artist's music

    # Audio similarity: Neon Coast's song sounds like the favorite (tempo, energy, danceability, key) -> a seed.
    def features(title: str, bpm: float) -> None:
        track = db.get(Track, uuid.UUID(tracks[title]["id"]))
        assert track is not None and track.primary_audio_file_id is not None
        audio = db.get(AudioFile, track.primary_audio_file_id)
        assert audio is not None
        db.add(AudioFeatures(audio_file_id=audio.id, analyzer_version=1, status="ok", file_size=audio.size_bytes,
                             file_mtime=audio.mtime, bpm=bpm, energy=0.8, danceability=0.7, camelot="8A"))  # fmt: skip

    db.query(AudioFeatures).delete()
    features("Open Road", 120.0)
    features("Night Drive", 121.0)
    db.commit()
    library_index.clear_cache()
    admin.delete(f"/api/v1/me/favorites/artist/{nc_artist}")
    db.execute(delete(ListeningEvent).where(ListeningEvent.client_event_id.in_(["nc0", "nc1"])))
    db.commit()
    t = engine.taste(db, db.get(User, lib["user"].id))  # type: ignore[arg-type]
    assert {s.name: s.why for s in t.seeds}.get("Neon Coast") == "sounds_like"
    assert engine.WHY["sounds_like"] == "whose songs in your library sound like your favorites"


def test_find_source_runs_in_the_background_with_authorized_alternatives(lib: dict[str, Any], db: Session, fake: FakeProvider,
                                                                         dispatched: list[Any], music_dir: Path) -> None:  # fmt: skip
    from sonara.services import acquisition

    admin: ApiClient = lib["admin"]
    assert admin.post("/api/v1/library/roots", json={"name": "Managed", "path": str(music_dir.parent / f"managed-{music_dir.name}"),
                                                     "managed": True, "create": True}).status_code == 201  # fmt: skip
    item = admin.post("/api/v1/me/wishlist", json={"title": "Mirage", "artists": ["Desert Lights"]}).json()
    fake.add(
        "mirageVid01", "Desert Lights - Mirage (Official Audio)", uploader="Desert Lights", duration_s=200
    )
    fake.add("mirageVid02", "Desert Lights - Mirage (Lyrics)", uploader="Lyrics Channel", duration_s=201,
             channel_id="UC" + "y" * 22)  # fmt: skip
    fake.search_results["desert lights mirage"] = ["mirageVid01", "mirageVid02"]

    # The search runs in the worker; until then the entry is really "searching".
    started = admin.post(f"/api/v1/me/wishlist/{item['id']}/find-source").json()
    assert started["status"] == "searching" and started["source_candidates"] == []
    assert ("wishlist.find_source", {"item_id": item["id"]}) in dispatched
    assert wishlist.run_find(uuid.UUID(item["id"])) == "unavailable"  # nothing is authorized yet
    found = admin.get("/api/v1/me/wishlist").json()["items"][0]
    assert found["status"] == "unavailable" and found["source_url"] is None
    assert [c["url"] for c in found["source_candidates"]] == ["https://www.youtube.com/watch?v=mirageVid01",
                                                              "https://www.youtube.com/watch?v=mirageVid02"]  # fmt: skip
    assert (
        not any(c["authorized"] for c in found["source_candidates"])
        and "no authorized source" in found["message"]
    )

    # A channel grant authorizes the official upload only: that one becomes the source; the other stays an alternative.
    grant(admin, "channel", "https://www.youtube.com/channel/" + "UC" + "x" * 22)
    admin.post(f"/api/v1/me/wishlist/{item['id']}/find-source")
    assert wishlist.run_find(uuid.UUID(item["id"])) == "source_available"
    found = admin.get("/api/v1/me/wishlist").json()["items"][0]
    assert found["source_url"] == "https://www.youtube.com/watch?v=mirageVid01"
    assert [c["authorized"] for c in found["source_candidates"]] == [True, False]
    queued = admin.post(f"/api/v1/me/wishlist/{item['id']}/acquire", json={}).json()
    assert queued["status"] == "queued" and queued["download_job_id"]
    run_jobs(db)
    done = admin.get("/api/v1/me/wishlist").json()["items"][0]
    assert done["status"] == "added" and done["track"]

    # Resolving on import: a manual entry resolves as soon as a matching download is imported (no polling).
    other = admin.post("/api/v1/me/wishlist", json={"title": "Dunes", "artists": ["Desert Lights"]}).json()
    fake.add("dunesVid001", "Desert Lights - Dunes", uploader="Desert Lights", duration_s=200)
    user = db.get(User, lib["user"].id)
    assert user is not None
    acquisition.request(db, user, "https://www.youtube.com/watch?v=dunesVid001")
    db.commit()
    run_jobs(db)
    db.expire_all()
    entry = db.get(WishlistItem, uuid.UUID(other["id"]))
    assert entry is not None and entry.status == "added" and entry.track_id is not None


def test_scan_resolves_wishlist_and_playlist_references(lib: dict[str, Any], db: Session, music_dir: Path,
                                                         dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    _generate(db, lib["user"])
    dunes = next(i for i in _all_items(admin) if i["recording"]["title"] == "Dunes")
    entry = admin.post("/api/v1/me/wishlist", json={"recording_id": dunes["recording"]["id"]}).json()
    assert entry["status"] == "interested"

    # An external-reference playlist entry: shown as not in the library, with its links.
    playlist = admin.post(
        "/api/v1/playlists", json={"name": "Road trip", "track_ids": [lib["tracks"]["Open Road"]["id"]]}
    ).json()
    added = admin.post(
        f"/api/v1/playlists/{playlist['id']}/external-entries",
        json={"recording_id": dunes["recording"]["id"]},
    )
    assert added.status_code == 201 and added.json()["in_library"] is False
    assert admin.post(f"/api/v1/playlists/{playlist['id']}/external-entries",
                      json={"recording_id": dunes["recording"]["id"]}).status_code == 409  # fmt: skip
    entries = admin.get(f"/api/v1/playlists/{playlist['id']}/entries").json()["items"]
    ref = entries[1]
    assert ref["track"] is None and ref["unavailable_title"] == "Dunes"
    assert ref["external"]["title"] == "Dunes" and ref["external"]["links"][0]["provider"] == "deezer"

    # The matching track arrives with a scan: both resolve.
    make_mp3(
        music_dir / "dunes.mp3", title="Dunes", artist="Desert Lights", album="Desert Lights LP", seconds=200
    )
    admin.post("/api/v1/library/scan", json={})
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    assert ("wishlist.reconcile", {}) in dispatched
    counts = wishlist.reconcile()
    assert counts["added"] == 1 and counts["references"] == 1
    assert admin.get("/api/v1/me/wishlist").json()["items"][0]["status"] == "added"
    entries = admin.get(f"/api/v1/playlists/{playlist['id']}/entries").json()["items"]
    assert entries[1]["track"]["title"] == "Dunes" and entries[1]["external"] is None


class FakeJamendo:
    """An acquisition provider standing in for Jamendo: artist 77 has three tracks, artist 88 one."""

    id = "jamendo"
    name = "Jamendo"

    def __init__(self) -> None:
        from sonara.providers.acquisition.base import MediaInfo, SourceRef

        def media(
            track_id: str, title: str, artist_id: str, artist: str, year: int, seconds: int = 180
        ) -> MediaInfo:
            return MediaInfo(ref=SourceRef("jamendo", "track", track_id, f"https://www.jamendo.com/track/{track_id}"),
                             title=title, uploader=artist, channel_id=artist_id, duration_s=seconds, availability="public",
                             artist=artist, track=title, album="CC Album", release_year=year)  # fmt: skip

        self.tracks = {"701": media("701", "Open Road", "77", "Highway Band", 2024, 200),  # already in the library
                       "702": media("702", "Free Song", "77", "Highway Band", 2023),
                       "703": media("703", "Older Free Song", "77", "Highway Band", 2010),
                       "801": media("801", "Elsewhere", "88", "Someone", 2022)}  # fmt: skip
        self.acquired: list[str] = []

    def parse(self, url: str) -> Any:
        import re

        from sonara.providers.acquisition.base import SourceRef

        m = re.match(r"^https://www\.jamendo\.com/(track|artist)/(\d+)$", url.strip())
        if not m:
            from sonara.providers.acquisition.base import InvalidSource

            raise InvalidSource("not a Jamendo link")
        kind = "track" if m[1] == "track" else "channel"
        return SourceRef("jamendo", kind, m[2], f"https://www.jamendo.com/{m[1]}/{m[2]}")  # type: ignore[arg-type]

    def describe(self, ref: Any) -> Any:
        return self.tracks[ref.id]

    def enumerate(self, ref: Any, *, limit: int) -> Any:
        from sonara.providers.acquisition.base import CollectionInfo

        return CollectionInfo(ref=ref, title="Artist", uploader=None,
                              entries=[m for m in self.tracks.values() if m.channel_id == ref.id][:limit])  # fmt: skip

    def search(self, query: str, *, limit: int) -> list[Any]:
        return []

    def acquire(self, ref: Any, workdir: Path, progress: Any, *, max_bytes: int) -> Path:
        self.acquired.append(ref.id)
        return make_mp3(
            workdir / f"{ref.id}.mp3", title=None, artist=None, album=None, track=None, year=None, seconds=60
        )

    def health(self) -> dict[str, object]:
        return {"provider": "jamendo", "status": "ok"}


def test_creator_catalog_rules_and_the_storage_quota(lib: dict[str, Any], db: Session, fake: FakeProvider, app: Any,
                                                      music_dir: Path) -> None:  # fmt: skip
    from sonara.models import AudioFile, DownloadJob
    from sonara.providers.acquisition import registry
    from sonara.services.external_discovery import quota

    admin: ApiClient = lib["admin"]
    jamendo = FakeJamendo()
    registry.register(jamendo)  # type: ignore[arg-type]
    assert admin.post("/api/v1/library/roots", json={"name": "Managed", "path": str(music_dir.parent / f"managed-{music_dir.name}"),
                                                     "managed": True, "create": True}).status_code == 201  # fmt: skip
    grant(admin, "channel", "https://www.jamendo.com/artist/77")
    refused = admin.post("/api/v1/discover/acquisition-rules", json={"name": "Other", "kind": "creator_catalogs",
                                                                     "config": {"catalogs": ["https://www.jamendo.com/artist/88"]}})  # fmt: skip
    assert refused.status_code == 422 and "not authorized" in refused.text
    assert admin.post("/api/v1/discover/acquisition-rules", json={"name": "Bad", "kind": "creator_catalogs",
                                                                  "config": {"catalogs": []}}).status_code == 422  # fmt: skip
    rule = admin.post("/api/v1/discover/acquisition-rules", json={"name": "CC artist", "kind": "creator_catalogs",
                                                                  "config": {"catalogs": ["https://www.jamendo.com/artist/77"], "limit_per_week": 1}})  # fmt: skip
    assert rule.status_code == 201, rule.text
    rule_id = rule.json()["id"]
    # Only administrators manage rules.
    admin.post(
        "/api/v1/users", json={"username": "listener", "password": "listener-pass-1", "roles": ["user"]}
    )
    with TestClient(app, base_url="http://testserver") as c:
        listener = login(c, "listener", "listener-pass-1")
        assert listener.post(f"/api/v1/discover/acquisition-rules/{rule_id}/run").status_code == 403

    # Newest first, never what the library has (Open Road), within the weekly limit.
    result = admin.post(f"/api/v1/discover/acquisition-rules/{rule_id}/run").json()
    assert result["requested"] == 1 and result["skipped"] == 1
    rule_items = [i for i in admin.get("/api/v1/me/wishlist").json()["items"] if i["origin"] == "rule"]
    assert [(i["title"], i["automatic"]) for i in rule_items] == [("Free Song", True)]
    assert (
        admin.post(f"/api/v1/discover/acquisition-rules/{rule_id}/run").json()["requested"] == 0
    )  # weekly limit
    run_jobs(db)
    assert jamendo.acquired == ["702"]
    db.expire_all()
    assert quota.used_bytes(db) > 0

    # The storage quota: when automatic acquisitions fill it, rules stop and the engine refuses rule-made downloads.
    group = admin.get("/api/v1/settings/discovery").json()
    assert group["auto_acquire_quota_gb"] == 25
    assert (
        admin.put("/api/v1/settings/discovery", json={**group, "auto_acquire_quota_gb": 1}).status_code == 200
    )
    job = db.scalar(select(DownloadJob).where(DownloadJob.source_id == "702"))
    assert job is not None and job.result_track_id is not None
    db.execute(
        AudioFile.__table__.update()
        .where(AudioFile.track_id == job.result_track_id)
        .values(size_bytes=2 * 1024**3)
    )  # type: ignore[attr-defined]
    db.commit()
    assert quota.problem(db) == "The storage quota for automatic discovery acquisitions (1 GB) is full."
    admin.patch(f"/api/v1/discover/acquisition-rules/{rule_id}", json={"config": {"catalogs": ["https://www.jamendo.com/artist/77"],
                                                                                   "limit_per_week": 5}})  # fmt: skip
    assert admin.post(f"/api/v1/discover/acquisition-rules/{rule_id}/run").json() == {"people": 0, "requested": 0,
                                                                                      "skipped": 0, "quota_full": 1}  # fmt: skip
    # A download a rule requested earlier is refused by the acquisition engine once the quota is full.
    user = db.get(User, lib["user"].id)
    assert user is not None
    from sonara.services import acquisition

    pending = acquisition.request(db, user, "https://www.jamendo.com/track/703")
    db.add(WishlistItem(user_id=user.id, title="Older Free Song", artists=["Highway Band"], origin="rule",
                        note=f"rule:{rule_id}", automatic=True, download_job_id=pending.job.id))  # fmt: skip
    db.commit()
    assert run_jobs(db) == ["failed"]
    db.expire_all()
    failed = db.get(DownloadJob, pending.job.id)
    assert (
        failed is not None and failed.failure_kind == "policy" and "storage quota" in (failed.message or "")
    )
    assert "703" not in jamendo.acquired
    # 0 turns automatic acquisition off.
    admin.put("/api/v1/settings/discovery", json={**group, "auto_acquire_quota_gb": 0})
    assert quota.problem(db) == "Automatic acquisition is off: its storage quota is 0 GB."
