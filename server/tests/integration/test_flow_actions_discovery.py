"""Sonara Flow discovery actions: the original-recording search feeding the wishlist, lists for For Each (videos,
similar tracks, related artists, other versions, missing album tracks), dry runs, permissions and scopes."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

import sonara.services.flow.nodes.actions_discovery  # noqa: F401  (registers the nodes)
from sonara.models import DiscoveryCandidate, WishlistItem
from sonara.providers.catalog.base import ExternalTrack
from sonara.services.external_discovery import sources
from sonara.services.versions import service as versions
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup
from tests.integration.fakes import FakeProvider
from tests.integration.flow_action_helpers import FLOW, action_graph, make_user, one_action, run_scans
from tests.integration.flow_helpers import create, drain, execution, graph, node, run, steps

pytestmark = pytest.mark.integration
VEVO, LYRIC = "vevoVideo01", "lyricVid001"


class FakeSource(sources.Source):
    """A discovery source that answers from memory (never the network)."""

    def search(self, query: str, limit: int = 10) -> list[ExternalTrack]:
        if "shooting stars" in query.lower():
            return [ExternalTrack("deezer", "1", "Shooting Stars", ["Bag Raiders"], duration_ms=230_000)]
        return []

    def similar_tracks(self, artist: str, title: str, limit: int = 10) -> list[ExternalTrack]:
        return [
            ExternalTrack("deezer", "2", "Far Song", ["Other Band"], url="https://www.deezer.com/track/2")
        ]

    def similar_artists(self, name: str, limit: int = 10) -> list[sources.ExtArtist]:
        return [sources.ExtArtist("Kestrel", "deezer", url="https://www.deezer.com/artist/9")]


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    monkeypatch.setattr(
        sources, "available", lambda db, allowed=None: [FakeSource("deezer", "Deezer", object())]
    )  # type: ignore[arg-type]
    make_mp3(music_dir / "road.mp3", title="Open Road", artist="Highway Band", album="Somewhere", seconds=200)
    make_mp3(
        music_dir / "night.mp3", title="Night Drive", artist="Neon Coast", album="Afterglow", seconds=210
    )
    make_mp3(music_dir / "nc.mp3", title="Shooting Stars (Nightcore)", artist="NightcoreReality", album="NC",
             seconds=160)  # fmt: skip
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    run_scans(db)
    versions.run_pending()
    tracks = {t["title"]: t for t in admin.get("/api/v1/tracks", params={"limit": 50}).json()["items"]}
    return {"admin": admin, "tracks": tracks}


def test_original_search_feeds_the_wishlist_and_dry_runs_change_nothing(lib: dict[str, Any], db: Session,
                                                                        dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    nightcore = lib["tracks"]["Shooting Stars (Nightcore)"]
    g = graph([node("start", "trigger.manual", entity="track"),
               node("orig", "action.discover.find_original"),
               node("wish", "action.discover.add_to_wishlist", recording_id="{{nodes.orig.items[0].recording_id}}",
                    note="Original of {{trigger.track.title}}")],
              [("start", "orig"), ("orig", "wish")])  # fmt: skip
    wf = create(admin, g, enable=False)
    # A dry run reads what was found earlier (nothing) and adds nothing.
    r = admin.post(f"{FLOW}/workflows/{wf['id']}/test",
                   json={"sample": {"entity_type": "track", "entity_id": nightcore["id"]}})  # fmt: skip
    assert r.status_code == 200, r.text
    drain(dispatched)
    sim = steps(execution(admin, r.json()["id"]))
    assert sim["orig"]["simulated"] and sim["orig"]["output"]["status"] == "missing"
    assert sim["orig"]["output"]["items"] == [] and "Search" in sim["orig"]["output"]["would"]
    assert sim["wish"]["simulated"] and "wishlist" in sim["wish"]["output"]["would"]
    assert db.scalar(select(func.count()).select_from(DiscoveryCandidate)) == 0
    assert db.scalar(select(func.count()).select_from(WishlistItem)) == 0
    # For real: the original is found on a service, and the wishlist gets it.
    ex = run(admin, wf["id"], dispatched, entity_type="track", entity_id=nightcore["id"])
    assert ex["state"] == "completed", ex
    by = steps(ex)
    found = by["orig"]["output"]
    assert found["status"] == "missing" and found["count"] == 1
    assert (found["items"][0]["title"], found["items"][0]["artists"]) == ("Shooting Stars", ["Bag Raiders"])
    assert by["wish"]["output"]["created"] is True and by["wish"]["output"]["title"] == "Shooting Stars"
    item = admin.get("/api/v1/me/wishlist").json()["items"][0]
    assert item["note"] == "Original of Shooting Stars (Nightcore)"
    # Running it again doesn't add the recording twice.
    again = steps(run(admin, wf["id"], dispatched, entity_type="track", entity_id=nightcore["id"]))
    assert again["wish"]["output"]["created"] is False
    assert len(admin.get("/api/v1/me/wishlist").json()["items"]) == 1


def test_lists_for_for_each(lib: dict[str, Any], fake: FakeProvider, dispatched: list[Any]) -> None:
    admin: ApiClient = lib["admin"]
    road = lib["tracks"]["Open Road"]
    fake.add(VEVO, "Highway Band - Open Road (Official Video)", uploader="HighwayBandVEVO", duration_s=205)
    fake.add(LYRIC, "Highway Band - Open Road (Lyric Video)", uploader="Lyrics Hub", duration_s=200)
    fake.search_results["highway band open road official video"] = [VEVO, LYRIC]
    g = graph([node("start", "trigger.manual", entity="track"),
               node("videos", "action.discover.find_videos"),
               node("similar", "action.discover.similar_tracks", source="both"),
               node("related", "action.discover.related_artists", source="services"),
               node("versions", "action.discover.find_versions", version_types=[]),
               node("missing", "action.discover.missing_album_tracks"),
               node("each", "logic.foreach", items="{{nodes.videos.items}}")],
              [("start", "videos"), ("start", "similar"), ("start", "related"), ("start", "versions"),
               ("start", "missing"), ("videos", "each")])  # fmt: skip
    ex = run(admin, create(admin, g)["id"], dispatched, entity_type="track", entity_id=road["id"])
    assert ex["state"] == "completed", ex
    by = steps(ex)
    found = {v["url"]: v["status"] for v in by["videos"]["output"]["items"]}
    assert found == {
        f"https://www.youtube.com/watch?v={VEVO}": "confirmed",
        f"https://www.youtube.com/watch?v={LYRIC}": "suggested",
    }  # the lyric video waits for review
    assert by["each"]["output"]["count"] == 2  # For Each takes the list as it is
    similar = by["similar"]["output"]["items"]
    assert any(i["source"] == "services" and i["title"] == "Far Song" and i["recording_id"] for i in similar)
    assert all(i.get("track_id") != road["id"] for i in similar)
    assert by["related"]["output"]["items"][0]["name"] == "Kestrel"
    assert by["related"]["output"]["artist"] == "Highway Band"
    assert by["versions"]["output"]["count"] == 0  # no other version of Open Road in the library
    missing = by["missing"]["output"]
    assert missing["album"] == "Somewhere" and missing["missing_numbers"] == list(
        range(2, 11)
    )  # track "1/10"


def test_permissions_and_scopes(lib: dict[str, Any], client: TestClient, dispatched: list[Any]) -> None:
    admin: ApiClient = lib["admin"]
    road = lib["tracks"]["Open Road"]
    listener, _ = make_user(admin, client, "listener")
    # Matching videos edits shared metadata: a listener's workflow can't.
    step = one_action(listener, dispatched, "action.discover.find_videos", track_id=road["id"])
    assert step["state"] == "failed" and step["error"]["code"] == "permission_missing"
    # The same listener may look for similar music (library only, for themselves).
    ok = one_action(listener, dispatched, "action.discover.similar_tracks", track_id=road["id"])
    assert ok["state"] == "completed" and all(i["source"] == "library" for i in ok["output"]["items"])
    # A wishlist is someone's: a system workflow must choose the person, a personal one may not.
    for scope, extra in (("system", {}), ("personal", {"as_user": "00000000-0000-4000-8000-000000000000"})):
        r = admin.post(f"{FLOW}/workflows", json={"name": "Wish", "scope": scope, "graph": action_graph(
            "action.discover.add_to_wishlist", title="Song", artist="Band", **extra)})  # fmt: skip
        assert r.status_code == 201, r.text
        published = admin.post(f"{FLOW}/workflows/{r.json()['id']}/publish")
        assert published.status_code == 422, published.text


def test_other_versions_in_the_library(lib: dict[str, Any], db: Session, music_dir: Path,
                                       dispatched: list[Any]) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    road = lib["tracks"]["Open Road"]
    make_mp3(music_dir / "road-acoustic.mp3", title="Open Road (Acoustic)", artist="Highway Band", album="Unplugged",
             seconds=230)  # fmt: skip
    assert admin.post("/api/v1/library/scan", json={}).status_code == 202
    run_scans(db)
    versions.run_pending()
    acoustic = one_action(admin, dispatched, "action.discover.find_versions", track_id=road["id"],
                          version_types=["acoustic"], source="library")  # fmt: skip
    assert [(i["title"], i["version_types"]) for i in acoustic["output"]["items"]] == [
        ("Open Road (Acoustic)", ["acoustic"])
    ], acoustic
    covers = one_action(admin, dispatched, "action.discover.find_versions", track_id=road["id"])
    assert covers["output"]["count"] == 0  # cover, nightcore and remix by default
