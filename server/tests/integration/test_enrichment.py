"""Phase 6b: MusicBrainz enrichment and Cover Art Archive artwork, against a mock web service."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import LibraryScan, TrackEnrichment
from sonara.providers.metadata import musicbrainz as mb
from sonara.services.library import scanner
from sonara.services.metadata import enrichment
from tests.audio import make_flac, png_bytes
from tests.helpers import ApiClient, complete_setup

pytestmark = pytest.mark.integration

DAFT = "056e4f3e-d505-4dad-8ec1-d04f521cbb56"
PHARRELL = "149e6720-4e4a-41a4-afca-6d29083fc091"
VA = "89ad4ac3-39f7-470e-963a-56509c546377"
REC_LUCKY = "11111111-1111-4111-8111-111111111111"
REC_GLASS = "22222222-2222-4222-8222-222222222222"
REC_FOG = "33333333-3333-4333-8333-333333333333"
REL_RAM = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
REL_HITS = "bbbbbbbb-bbbb-4bbb-8bbb-bbbbbbbbbbbb"
REL_FIELD = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
RG_RAM = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"


def credit(name: str, artist_id: str, joinphrase: str = "") -> dict[str, Any]:
    return {
        "name": name,
        "joinphrase": joinphrase,
        "artist": {"id": artist_id, "name": name, "sort-name": name},
    }


def release(rel_id: str, title: str, *, number: int, total: int, date: str, secondary: list[str] | None = None,
            artist: list[dict[str, Any]] | None = None, key: str = "tracks") -> dict[str, Any]:  # fmt: skip
    return {
        "id": rel_id, "title": title, "status": "Official", "date": date, "country": "XW",
        "artist-credit": artist or [credit("Daft Punk", DAFT)], "track-count": total,
        "release-group": {"id": RG_RAM if rel_id == REL_RAM else rel_id[:-4] + "eeee", "primary-type": "Album",
                          "secondary-types": secondary or []},
        "media": [{"position": 1, "format": "Digital Media", "track-count": total, "track-offset": number - 1,
                   key: [{"id": "t" + rel_id[1:], "number": str(number), "position": number, "title": "x",
                          "length": 4000}]}],
    }  # fmt: skip


LUCKY = {
    "id": REC_LUCKY, "title": "Get Lucky", "length": 4000, "first-release-date": "2013-04-19",
    "artist-credit": [credit("Daft Punk", DAFT, " feat. "), credit("Pharrell Williams", PHARRELL)],
    "isrcs": ["USQX91300108"], "genres": [{"id": "g1", "name": "disco", "count": 6},
                                          {"id": "g2", "name": "house", "count": 2}],
    "tags": [{"name": "funk", "count": 3}],
    "releases": [release(REL_HITS, "Summer Hits", number=4, total=20, date="2013-07-01", secondary=["Compilation"],
                         artist=[credit("Various Artists", VA)]),
                 release(REL_RAM, "Random Access Memories", number=8, total=13, date="2013-05-17")],
}  # fmt: skip
GLASS = {
    "id": REC_GLASS, "title": "Glass Garden", "length": 4000, "first-release-date": "2019-03-01",
    "artist-credit": [credit("Kestrel", "44444444-4444-4444-8444-444444444444")],
    "isrcs": [], "genres": [{"id": "g3", "name": "electronic", "count": 4}],
    "releases": [release(REL_FIELD, "Field Notes", number=2, total=9, date="2019-03-01",
                         artist=[credit("Kestrel", "44444444-4444-4444-8444-444444444444")])],
}  # fmt: skip
FOG = {
    "id": REC_FOG, "title": "Fog Over The Water", "length": 4000,
    "artist-credit": [credit("Harbor", "55555555-5555-4555-8555-555555555555")],
    "releases": [],
}  # fmt: skip


class FakeMusicBrainz:
    def __init__(self) -> None:
        self.calls: list[str] = []
        self.down = False
        self.user_agents: set[str] = set()

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = request.url
        self.calls.append(f"{url.host}{url.path}")
        self.user_agents.add(request.headers.get("User-Agent", ""))
        if self.down:
            return httpx.Response(503, headers={"Retry-After": "0"})
        if url.host == "coverartarchive.org":
            if url.path == f"/release/{REL_RAM}/front-500":
                return httpx.Response(307, headers={"Location": "https://archive.org/download/ram/front.png"})
            return httpx.Response(404)
        if url.host == "archive.org":
            return httpx.Response(
                200, content=png_bytes((200, 160, 20), size=500), headers={"Content-Type": "image/png"}
            )
        assert url.host == "musicbrainz.org"
        assert url.params.get("fmt") == "json"
        path = url.path.removeprefix("/ws/2/")
        if path == f"recording/{REC_LUCKY}":
            return httpx.Response(200, json=LUCKY)
        if path == f"recording/{REC_GLASS}":
            return httpx.Response(200, json=GLASS)
        if path == "isrc/USQX91300108":
            # ISRC lookups carry releases but no genres; search results use "track" (singular) in media
            bare = {k: v for k, v in LUCKY.items() if k not in ("genres", "tags")}
            return httpx.Response(200, json={"isrc": "USQX91300108", "recordings": [bare]})
        if path == "recording":
            query = parse_qs(url.query.decode())["query"][0].lower()
            found = []
            if "glass garden" in query:
                glass = {**GLASS, "score": 100, "releases": [release(REL_FIELD, "Field Notes", number=2, total=9,
                                                                     date="2019-03-01", key="track")]}  # fmt: skip
                found.append({k: v for k, v in glass.items() if k != "genres"})
            if "fog over water" in query:
                found.append({**FOG, "score": 90})
            return httpx.Response(200, json={"count": len(found), "offset": 0, "recordings": found})
        if path.startswith("release/"):
            rel_id = path.split("/")[1]
            if rel_id == REL_RAM:
                return httpx.Response(200, json={
                    "id": REL_RAM, "title": "Random Access Memories", "date": "2013-05-17", "status": "Official",
                    "label-info": [{"catalog-number": "88883716861", "label": {"id": "l1", "name": "Columbia"}}],
                    "release-group": {"id": RG_RAM, "primary-type": "Album", "secondary-types": [],
                                      "first-release-date": "2013-05-17"},
                    "text-representation": {"language": "eng", "script": "Latn"},
                    "cover-art-archive": {"artwork": True, "front": True, "back": False, "count": 1},
                    "artist-credit": [credit("Daft Punk", DAFT)],
                })  # fmt: skip
            if rel_id == REL_FIELD:
                return httpx.Response(200, json={
                    "id": REL_FIELD, "title": "Field Notes", "date": "2019-03-01", "status": "Official",
                    "label-info": [{"label": {"id": "l2", "name": "Small Label"}}],
                    "release-group": {"id": "rg-field", "primary-type": "EP", "secondary-types": []},
                    "cover-art-archive": {"front": False},
                    "artist-credit": [credit("Kestrel", "44444444-4444-4444-8444-444444444444")],
                })  # fmt: skip
        return httpx.Response(404, json={"error": "Not Found"})


@pytest.fixture
def fake_mb(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeMusicBrainz]:
    fake = FakeMusicBrainz()
    monkeypatch.setattr(mb, "transport", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(mb, "MIN_INTERVAL_MS", 0)
    monkeypatch.setattr(mb.time, "sleep", lambda _s: None)
    return fake


def build(root: Path) -> None:
    make_flac(root / "ram" / "08.flac", tags={"title": "Get Lucky (feat. Pharrell Williams)", "artist": "Daft Punk",
              "album": "Random Access Memories", "tracknumber": "8", "date": "2013", "musicbrainz_trackid": REC_LUCKY})  # fmt: skip
    make_flac(root / "hits" / "01.flac", tags={"title": "Get Lucky", "artist": "Daft Punk", "album": "RAM",
                                               "isrc": "USQX91300108"})  # fmt: skip
    make_flac(root / "kestrel" / "02.flac", tags={"title": "Glass Garden", "artist": "Kestrel", "album": "Field Notes",
                                                  "tracknumber": "2"})  # fmt: skip
    make_flac(
        root / "harbor" / "01.flac",
        tags={"title": "Fog Over Water", "artist": "Harbor", "album": "Tides", "genre": "Jazz"},
    )
    make_flac(
        root / "nobody" / "01.flac", tags={"title": "Completely Unknown", "artist": "Nobody", "album": "Void"}
    )


@pytest.fixture
def lib(
    client: TestClient, music_dir: Path, db: Session, dispatched: list[Any], fake_mb: FakeMusicBrainz
) -> ApiClient:
    build(music_dir)
    admin = complete_setup(client)
    assert (
        admin.post("/api/v1/library/roots", json={"name": "Main", "path": str(music_dir)}).status_code == 201
    )
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    db.expire_all()
    return admin


def all_tracks(admin: ApiClient) -> list[dict[str, Any]]:
    return list(admin.get("/api/v1/tracks", params={"limit": 100}).json()["items"])


def find(admin: ApiClient, title_part: str, album: str | None = None) -> dict[str, Any]:
    items = admin.get("/api/v1/tracks", params={"limit": 100}).json()["items"]
    matches = [
        t
        for t in items
        if title_part in t["title"] and (album is None or (t["album"] or {}).get("title") == album)
    ]
    assert len(matches) == 1, [t["title"] for t in items]
    return matches[0]


def test_background_run_matches_by_id_isrc_and_search(
    lib: ApiClient, db: Session, fake_mb: FakeMusicBrainz
) -> None:
    result = enrichment.run_pending()
    assert result == {"matched": 3, "review": 1, "no_match": 1}
    assert all(ua.startswith("Sonara/") for ua in fake_mb.user_agents)
    db.expire_all()

    # 1. Recording id from tags: verified, so MusicBrainz values win over the tags.
    both = [t for t in all_tracks(lib) if t["title"] == "Get Lucky"]
    methods = {t["id"]: lib.get(f"/api/v1/tracks/{t['id']}/enrichment").json()["method"] for t in both}
    lucky = next(t for t in both if methods[t["id"]] == "recording_id")
    assert lucky["title"] == "Get Lucky"
    assert [a["name"] for a in lucky["artists"]] == ["Daft Punk", "Pharrell Williams"]
    assert lucky["track_number"] == 8
    assert {g["name"] for g in lucky["genres"]} >= {
        "House"
    }  # "disco" is unknown and providers don't create genres
    meta = lib.get(f"/api/v1/tracks/{lucky['id']}/metadata").json()
    assert meta["fields"]["title"]["source"] == "musicbrainz"
    mb_source = next(s for s in meta["sources"] if s["source"] == "musicbrainz")
    assert (mb_source["verified"], mb_source["category"]) == (True, "authoritative")
    album = lib.get(f"/api/v1/albums/{lucky['album']['id']}").json()
    assert (album["label"], album["album_type"], album["year"]) == ("Columbia", "album", 2013)
    assert album["artwork_url"], "front cover from the Cover Art Archive"
    state = lib.get(f"/api/v1/tracks/{lucky['id']}/enrichment").json()
    assert (state["status"], state["method"], state["score"]) == ("matched", "recording_id", 100)

    # 2. ISRC: the same recording; the release that keeps the track's album name is preferred, never the compilation.
    isrc_track = next(t for t in both if t["id"] != lucky["id"])
    assert isrc_track["album"]["title"] == "Random Access Memories"
    isrc_state = lib.get(f"/api/v1/tracks/{isrc_track['id']}/enrichment").json()
    assert isrc_state["method"] == "isrc"
    artists = {a["name"]: a for a in lib.get("/api/v1/artists", params={"limit": 100}).json()["items"]}
    assert "Daft Punk" in artists and "Various Artists" not in artists

    # 3. Search with an exact match: applied as enrichment, so the tags still win where they have values.
    glass = find(lib, "Glass Garden")
    assert {g["name"] for g in glass["genres"]} == {"Electronic"}
    glass_meta = lib.get(f"/api/v1/tracks/{glass['id']}/metadata").json()
    assert glass_meta["fields"]["title"]["source"] == "embedded"
    assert next(s for s in glass_meta["sources"] if s["source"] == "musicbrainz")["category"] == "enrichment"
    field_album = lib.get(f"/api/v1/albums/{glass['album']['id']}").json()
    assert field_album["label"] == "Small Label"  # gaps are filled
    assert field_album["artwork_url"] is None  # no cover on the archive

    # 4. A similar but not identical title: kept for review, not applied.
    fog = find(lib, "Fog Over Water")
    review = lib.get("/api/v1/metadata/review/enrichment").json()
    assert review["total"] == 1
    assert review["items"][0]["track"]["id"] == fog["id"]
    assert review["items"][0]["enrichment"]["candidates"][0]["recording_id"] == REC_FOG

    status = lib.get("/api/v1/metadata/enrichment").json()
    assert status["counts"] == {"matched": 3, "review": 1, "no_match": 1, "pending": 0}
    assert status["musicbrainz_enabled"] is True
    integrations = {i["id"]: i for i in lib.get("/api/v1/integrations").json()["items"]}
    assert integrations["musicbrainz"]["status"] == "configured"

    # Nothing is due again until the refresh interval passes.
    assert enrichment.run_pending() == {}


def test_locks_choices_and_rejection(lib: ApiClient, db: Session, fake_mb: FakeMusicBrainz) -> None:
    lucky = find(lib, "Get Lucky (feat")
    assert lib.patch(f"/api/v1/tracks/{lucky['id']}", json={"title": "My Lucky Title"}).status_code == 200
    refreshed = lib.post(f"/api/v1/tracks/{lucky['id']}/enrichment/refresh")
    assert refreshed.status_code == 200, refreshed.text
    assert refreshed.json()["status"] == "matched"
    meta = lib.get(f"/api/v1/tracks/{lucky['id']}/metadata").json()
    assert meta["fields"]["title"] == {"value": "My Lucky Title", "source": "user", "locked": True}
    assert meta["fields"]["artists"]["source"] == "musicbrainz"
    changes = lib.get("/api/v1/metadata/changes", params={"entity_id": lucky["id"]}).json()["items"]
    assert changes[0]["action"] == "enrich" and changes[0]["source"] == "provider:musicbrainz"
    assert changes[0]["undoable"] is False

    # Manual search and choice for the track that went to review.
    fog = find(lib, "Fog Over Water")
    found = lib.get(
        f"/api/v1/tracks/{fog['id']}/enrichment/search", params={"title": "Fog Over Water"}
    ).json()
    assert [c["recording_id"] for c in found["items"]] == [REC_FOG]
    assert found["items"][0]["factors"]["fuzzy_title"] is True
    glass = find(lib, "Glass Garden")
    chosen = lib.post(f"/api/v1/tracks/{glass['id']}/enrichment", json={"recording_id": REC_GLASS})
    assert chosen.status_code == 200, chosen.text
    assert (chosen.json()["status"], chosen.json()["method"]) == ("matched", "manual")
    glass_meta = lib.get(f"/api/v1/tracks/{glass['id']}/metadata").json()
    assert next(s for s in glass_meta["sources"] if s["source"] == "musicbrainz")["verified"] is True
    bad_release = lib.post(f"/api/v1/tracks/{glass['id']}/enrichment",
                           json={"recording_id": REC_GLASS, "release_id": REL_RAM})  # fmt: skip
    assert bad_release.status_code == 422

    # Rejecting removes the MusicBrainz values and stops automatic lookups.
    rejected = lib.delete(f"/api/v1/tracks/{lucky['id']}/enrichment").json()
    assert rejected["status"] == "rejected"
    meta = lib.get(f"/api/v1/tracks/{lucky['id']}/metadata").json()
    assert {s["source"] for s in meta["sources"]} == {"embedded", "filename"}
    assert [a["name"] for a in meta["track"]["artists"]] == ["Daft Punk"]  # the locked title has no "feat."
    db.expire_all()
    assert lucky["id"] not in {str(i) for i in enrichment.due_track_ids(db, 100)}
    queued = lib.post("/api/v1/metadata/enrichment/refresh", json={"track_ids": [lucky["id"]]})
    assert queued.status_code == 202 and queued.json() == {"queued": 1}
    db.expire_all()
    assert lucky["id"] in {str(i) for i in enrichment.due_track_ids(db, 100)}


def test_service_outage_backs_off(lib: ApiClient, db: Session, fake_mb: FakeMusicBrainz) -> None:
    fake_mb.down = True
    assert enrichment.run_pending() == {"unavailable": 1}
    db.expire_all()
    errored = list(db.scalars(select(TrackEnrichment).where(TrackEnrichment.status == "error")))
    assert len(errored) == 1
    assert errored[0].next_attempt_at is not None and "busy" in (errored[0].last_error or "")
    track_id = str(errored[0].track_id)
    r = lib.post(f"/api/v1/tracks/{track_id}/enrichment/refresh")
    assert r.status_code == 503
    fake_mb.down = False
    # Disabled enrichment never contacts MusicBrainz.
    settings = lib.get("/api/v1/settings/library").json()
    settings["enrichment"]["providers"] = ["embedded"]
    assert lib.put("/api/v1/settings/library", json=settings).status_code == 200
    calls = len(fake_mb.calls)
    assert enrichment.run_pending() == {"disabled": 1}
    assert len(fake_mb.calls) == calls


def test_changed_tags_queue_a_new_lookup(lib: ApiClient, db: Session, music_dir: Path) -> None:
    enrichment.run_pending()
    nobody = find(lib, "Completely Unknown")
    assert lib.get(f"/api/v1/tracks/{nobody['id']}/enrichment").json()["status"] == "no_match"
    make_flac(
        music_dir / "nobody" / "01.flac", tags={"title": "Glass Garden", "artist": "Kestrel", "album": "Void"}
    )
    r = lib.post("/api/v1/library/scan", json={"kind": "full"})
    assert r.status_code == 202
    db.expire_all()
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id, "test-worker") == "completed"
    assert lib.get(f"/api/v1/tracks/{nobody['id']}/enrichment").json()["status"] == "pending"


def test_parsers_handle_search_and_lookup_shapes() -> None:
    lookup = mb.parse_recording(LUCKY)
    assert [c.name for c in lookup.credits] == ["Daft Punk", "Pharrell Williams"]
    ram = next(r for r in lookup.releases if r.id == REL_RAM)
    assert (ram.track_number, ram.disc_number, ram.track_count) == (8, 1, 13)
    searched = mb.parse_recording({**GLASS, "releases": [release(REL_FIELD, "Field Notes", number=2, total=9,
                                                                   date="2019", key="track")]})  # fmt: skip
    assert searched.releases[0].track_number == 2
    assert mb._lucene('AC/DC "Live"') == '"AC\\/DC \\"Live\\""'
    primary, featured = enrichment._split_credits(lookup.credits)
    assert ([c.name for c in primary], [c.name for c in featured]) == (["Daft Punk"], ["Pharrell Williams"])


class FakeLastfm:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str]] = []
        self.key_valid = True

    def handler(self, request: httpx.Request) -> httpx.Response:
        params = request.url.params
        assert request.url.host == "ws.audioscrobbler.com"
        assert params["format"] == "json" and params["api_key"] == "a" * 32
        method, artist, track = params["method"], params.get("artist", ""), params.get("track", "")
        self.calls.append((method, f"{artist}/{track}"))
        if not self.key_valid:
            return httpx.Response(403, json={"error": 10, "message": "Invalid API key"})
        tags: dict[str, list[dict[str, Any]]] = {
            "track.gettoptags:Kestrel/glass garden": [{"name": "chillout", "count": 100},
                                                      {"name": "electronic", "count": 80},
                                                      {"name": "seen live", "count": 50},
                                                      {"name": "sad", "count": 20}],
            "track.gettoptags:Harbor/fog over water": [{"name": "rock", "count": 100}],
            "artist.gettoptags:Nobody/": [{"name": "rock", "count": 100}, {"name": "happy", "count": 60}],
        }  # fmt: skip
        found = tags.get(f"{method}:{artist}/{track.lower()}")
        if found is None:
            return httpx.Response(200, json={"error": 6, "message": "Track not found"})
        return httpx.Response(200, json={"toptags": {"tag": found, "@attr": {"artist": artist}}})


@pytest.fixture
def fake_lastfm(monkeypatch: pytest.MonkeyPatch) -> FakeLastfm:
    from sonara.core.config import get_settings
    from sonara.providers.metadata import lastfm

    fake = FakeLastfm()
    monkeypatch.setattr(lastfm, "transport", httpx.MockTransport(fake.handler))
    monkeypatch.setattr(lastfm, "MIN_INTERVAL_MS", 0)
    monkeypatch.setattr(lastfm.time, "sleep", lambda _s: None)
    monkeypatch.setattr(get_settings(), "lastfm_api_key", "a" * 32)
    return fake


def test_lastfm_tags_fill_genres_and_suggest_moods(
    lib: ApiClient, db: Session, fake_lastfm: FakeLastfm
) -> None:
    settings = lib.get("/api/v1/settings/library").json()
    settings["enrichment"]["providers"] = ["embedded", "lastfm"]  # Last.fm only, to see its effect alone
    assert lib.put("/api/v1/settings/library", json=settings).status_code == 200
    integrations = {i["id"]: i for i in lib.get("/api/v1/integrations").json()["items"]}
    assert integrations["lastfm"]["status"] == "configured"
    result = enrichment.run_pending()
    assert result["lastfm_matched"] == 3 and result.get("matched") is None
    glass = find(lib, "Glass Garden")
    assert {g["name"] for g in glass["genres"]} == {"Electronic"}  # filled in: the file has no genre tag
    meta = lib.get(f"/api/v1/tracks/{glass['id']}/metadata").json()
    assert [m["name"] for m in meta["fields"]["moods"]["value"]] == ["Relaxed"]  # "chillout" at full weight
    assert "Melancholic" in {
        s["name"] for s in meta["suggestions"]
    }  # "sad" with a low weight is only suggested
    lastfm_source = next(s for s in meta["sources"] if s["source"] == "lastfm")
    assert lastfm_source["values"]["tag_scope"] == "track" and "seen live" in lastfm_source["values"]["tags"]
    fog = find(lib, "Fog Over Water")
    assert [g["name"] for g in fog["genres"]] == [
        "Jazz"
    ]  # the file's own genre wins; Last.fm only fills gaps
    nobody = find(lib, "Completely Unknown")
    assert [g["name"] for g in nobody["genres"]] == ["Rock"]  # from the artist's tags
    assert ("artist.gettoptags", "Nobody/") in fake_lastfm.calls
    status = lib.get("/api/v1/metadata/enrichment").json()
    assert status["lastfm_enabled"] is True and status["lastfm_counts"]["matched"] == 3
    # An invalid key stops the run without marking tracks as failed.
    db.execute(TrackEnrichment.__table__.delete().where(TrackEnrichment.provider == "lastfm"))
    db.commit()
    fake_lastfm.key_valid = False
    assert enrichment.run_pending() == {"lastfm_error": 1}
