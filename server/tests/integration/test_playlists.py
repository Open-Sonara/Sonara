from __future__ import annotations

import uuid
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.core.timeutil import utcnow
from sonara.models import LibraryScan, Track
from sonara.services.library import scanner
from tests.audio import make_mp3, png_bytes
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration


@pytest.fixture
def library(client: TestClient, music_dir: Path, db: Session) -> dict[str, Any]:
    cover = png_bytes((90, 30, 140))
    for i, title in enumerate(["Alpha", "Bravo", "Charlie", "Delta", "Echo"], 1):
        make_mp3(music_dir / "A" / f"{i:02}.mp3", title=title, artist="Band A", album="First", track=f"{i}/5",
                 seconds=60 + i, picture=cover)  # fmt: skip
    for i, title in enumerate(["Foxtrot", "Golf"], 1):
        make_mp3(music_dir / "B" / f"{i:02}.mp3", title=title, artist="Band B", album="Second", track=f"{i}/2",
                 seconds=120)  # fmt: skip
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    tracks = {t["title"]: t for t in admin.get("/api/v1/tracks", params={"limit": 100}).json()["items"]}
    albums = {a["title"]: a for a in admin.get("/api/v1/albums").json()["items"]}
    return {"admin": admin, "tracks": tracks, "albums": albums}


def titles(api: ApiClient, playlist_id: str, **params: Any) -> list[str]:
    items = api.get(f"/api/v1/playlists/{playlist_id}/entries", params=params).json()["items"]
    return [e["track"]["title"] if e["track"] else f"<{e['unavailable_title']}>" for e in items]


def test_a_cover_has_a_public_link_that_works_without_signing_in(
    library: dict[str, Any], client: TestClient
) -> None:
    admin: ApiClient = library["admin"]
    artwork_url = library["tracks"]["Alpha"]["artwork_url"]
    artwork_id = artwork_url.rsplit("/", 1)[-1]
    link = admin.get(f"/api/v1/artwork/{artwork_id}/public-link")
    assert link.status_code == 200, link.text
    body = link.json()
    assert "/api/v1/public/artwork/" in body["url"] and "sig=" in body["url"]
    assert body["absolute"] is body["url"].startswith(("http://", "https://"))
    # Anyone with the link gets the cover (a Discord status loads it), but only with its signature.
    anonymous = TestClient(client.app)
    path = body["url"].split("://", 1)[-1].split("/", 1)[-1] if body["absolute"] else body["url"].lstrip("/")
    assert anonymous.get(f"/{path}").headers["content-type"].startswith("image/")
    assert anonymous.get(f"/{path[:-2]}xx").status_code == 404
    assert admin.get(f"/api/v1/artwork/{uuid.uuid4()}/public-link").status_code == 404


def test_recently_played_playlist_shows_its_covers(library: dict[str, Any]) -> None:
    admin: ApiClient = library["admin"]
    alpha = library["tracks"]["Alpha"]["id"]
    pl = admin.post("/api/v1/playlists", json={"name": "Covers", "track_ids": [alpha]}).json()
    assert pl["artwork_url"] is None and pl["cover_urls"]
    started = (utcnow() - timedelta(minutes=5)).isoformat()
    event = {"client_event_id": "covers", "track_id": alpha, "started_at": started, "played_ms": 59_000, "final": True,
             "context": {"type": "playlist", "id": pl["id"]}}  # fmt: skip
    assert admin.post("/api/v1/playback/events", json=event).status_code == 200
    recent = {r["key"]: r for r in admin.get("/api/v1/me/library/recent").json()["items"]}
    # Home's "recently played" shows the same picture as Your Library, not an empty cover.
    assert recent[f"playlist:{pl['id']}"]["cover_urls"] == pl["cover_urls"]


def test_create_add_reorder_remove(library: dict[str, Any]) -> None:
    admin: ApiClient = library["admin"]
    t = library["tracks"]
    r = admin.post(
        "/api/v1/playlists", json={"name": "Mix", "track_ids": [t["Alpha"]["id"], t["Bravo"]["id"]]}
    )
    assert r.status_code == 201, r.text
    pl = r.json()
    assert pl["entry_count"] == 2
    assert pl["is_owner"] is True
    assert pl["cover_urls"]

    # Append an album, insert a track before "Bravo".
    added = admin.post(
        f"/api/v1/playlists/{pl['id']}/tracks", json={"album_id": library["albums"]["Second"]["id"]}
    ).json()
    assert added["added"] == 2
    entries = admin.get(f"/api/v1/playlists/{pl['id']}/entries").json()["items"]
    bravo_entry = entries[1]["id"]
    admin.post(
        f"/api/v1/playlists/{pl['id']}/tracks",
        json={"track_ids": [t["Echo"]["id"]], "before_entry_id": bravo_entry},
    )
    assert titles(admin, pl["id"]) == ["Alpha", "Echo", "Bravo", "Foxtrot", "Golf"]

    # Drag "Golf" and "Alpha" (in that order) after "Echo".
    entries = {
        e["track"]["title"]: e["id"]
        for e in admin.get(f"/api/v1/playlists/{pl['id']}/entries").json()["items"]
    }
    r = admin.patch(f"/api/v1/playlists/{pl['id']}/order",
                    json={"entry_ids": [entries["Golf"], entries["Alpha"]], "after_entry_id": entries["Echo"]})  # fmt: skip
    assert r.status_code == 200, r.text
    assert titles(admin, pl["id"]) == ["Echo", "Golf", "Alpha", "Bravo", "Foxtrot"]
    # Move to the very end, and to the very start.
    admin.patch(f"/api/v1/playlists/{pl['id']}/order", json={"entry_ids": [entries["Echo"]]})
    admin.patch(
        f"/api/v1/playlists/{pl['id']}/order",
        json={"entry_ids": [entries["Foxtrot"]], "before_entry_id": entries["Golf"]},
    )
    assert titles(admin, pl["id"]) == ["Foxtrot", "Golf", "Alpha", "Bravo", "Echo"]

    # Remove several entries; counters follow.
    r = admin.post(
        f"/api/v1/playlists/{pl['id']}/entries/remove",
        json={"entry_ids": [entries["Golf"], entries["Bravo"]]},
    )
    body = r.json()
    assert body["entry_count"] == 3
    assert body["duration_ms"] == sum(t[n]["duration_ms"] for n in ("Foxtrot", "Alpha", "Echo"))
    assert admin.delete(f"/api/v1/playlists/{pl['id']}/entries/{entries['Alpha']}").json()["entry_count"] == 2


def test_duplicates_and_versions(library: dict[str, Any]) -> None:
    admin: ApiClient = library["admin"]
    alpha = library["tracks"]["Alpha"]["id"]
    pl = admin.post("/api/v1/playlists", json={"name": "Dupes", "track_ids": [alpha]}).json()
    r = admin.post(f"/api/v1/playlists/{pl['id']}/tracks", json={"track_ids": [alpha]})
    assert r.json()["added"] == 1  # intentional duplicates are preserved
    r = admin.post(
        f"/api/v1/playlists/{pl['id']}/tracks", json={"track_ids": [alpha], "skip_duplicates": True}
    )
    assert r.json()["added"] == 0
    assert r.json()["skipped_duplicates"] == 1
    version = r.json()["playlist"]["version"]
    stale = admin.patch(
        f"/api/v1/playlists/{pl['id']}", json={"name": "Renamed", "expected_version": version - 1}
    )
    assert stale.status_code == 409
    assert stale.json()["error"]["details"]["current_version"] == version
    ok = admin.patch(f"/api/v1/playlists/{pl['id']}", json={"name": "Renamed", "expected_version": version})
    assert ok.json()["name"] == "Renamed"
    bad = admin.post(f"/api/v1/playlists/{pl['id']}/tracks", json={"track_ids": [str(uuid.uuid4())]})
    assert bad.status_code == 422


def test_entries_sorting_search_and_pagination(library: dict[str, Any]) -> None:
    admin: ApiClient = library["admin"]
    pl = admin.post("/api/v1/playlists", json={"name": "All"}).json()
    admin.post(f"/api/v1/playlists/{pl['id']}/tracks", json={"album_id": library["albums"]["First"]["id"]})
    admin.post(f"/api/v1/playlists/{pl['id']}/tracks", json={"album_id": library["albums"]["Second"]["id"]})
    assert titles(admin, pl["id"], sort="title", direction="desc")[:2] == ["Golf", "Foxtrot"]
    assert titles(admin, pl["id"], q="char") == ["Charlie"]
    seen: list[str] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"limit": 3} | ({"cursor": cursor} if cursor else {})
        page = admin.get(f"/api/v1/playlists/{pl['id']}/entries", params=params).json()
        seen += [e["track"]["title"] for e in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == ["Alpha", "Bravo", "Charlie", "Delta", "Echo", "Foxtrot", "Golf"]

    # Other orders are sorted by the database and paged too.
    seen, cursor = [], None
    while True:
        params = {"limit": 3, "sort": "title", "direction": "desc"} | ({"cursor": cursor} if cursor else {})
        page = admin.get(f"/api/v1/playlists/{pl['id']}/entries", params=params).json()
        seen += [e["track"]["title"] for e in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert seen == ["Golf", "Foxtrot", "Echo", "Delta", "Charlie", "Bravo", "Alpha"]
    assert titles(admin, pl["id"], sort="artist")[:5] == ["Alpha", "Bravo", "Charlie", "Delta", "Echo"]
    assert titles(admin, pl["id"], sort="album", direction="desc")[:2] == ["Golf", "Foxtrot"]
    assert titles(admin, pl["id"], sort="duration", direction="desc")[:2] == ["Foxtrot", "Golf"]
    assert titles(admin, pl["id"], sort="added")[0] == "Alpha"


def test_visibility_rules(app: Any, library: dict[str, Any]) -> None:
    admin: ApiClient = library["admin"]
    alpha = library["tracks"]["Alpha"]["id"]
    private = admin.post("/api/v1/playlists", json={"name": "Secret", "track_ids": [alpha]}).json()
    public = admin.post("/api/v1/playlists", json={"name": "For everyone", "visibility": "authenticated",
                                                    "track_ids": [alpha]}).json()  # fmt: skip
    # Shared with nobody yet: only the owner can open it.
    shared = admin.post("/api/v1/playlists", json={"name": "x", "visibility": "shared"}).json()
    assert admin.post("/api/v1/playlists", json={"name": "x", "visibility": "everyone"}).status_code == 422
    admin.post("/api/v1/users", json={"username": "guest", "password": "guest-password", "roles": ["user"]})
    with TestClient(app, base_url="http://testserver") as c:
        guest = login(c, "guest", "guest-password")
        sidebar = guest.get("/api/v1/playlists").json()
        assert [p["name"] for p in sidebar["playlists"]] == ["For everyone"]
        assert sidebar["playlists"][0]["is_owner"] is False
        assert guest.get(f"/api/v1/playlists/{private['id']}").status_code == 404
        assert guest.get(f"/api/v1/playlists/{private['id']}/entries").status_code == 404
        assert guest.get(f"/api/v1/playlists/{shared['id']}").status_code == 404
        assert guest.patch(f"/api/v1/playlists/{public['id']}", json={"name": "Hijack"}).status_code == 403
        assert guest.delete(f"/api/v1/playlists/{public['id']}").status_code == 403
        copy = guest.post(f"/api/v1/playlists/{public['id']}/duplicate", json={}).json()
        assert copy["name"] == "For everyone (copy)"
        assert copy["entry_count"] == 1
        assert copy["is_owner"] is True


def test_restricted_user_cannot_create_playlists(app: Any, library: dict[str, Any]) -> None:
    library["admin"].post(
        "/api/v1/users", json={"username": "kid", "password": "kid-password-1", "roles": ["restricted"]}
    )
    with TestClient(app, base_url="http://testserver") as c:
        kid = login(c, "kid", "kid-password-1")
        assert kid.post("/api/v1/playlists", json={"name": "Nope"}).status_code == 403
        assert kid.put(f"/api/v1/me/favorites/track/{library['tracks']['Alpha']['id']}").status_code == 204


def test_export_formats(library: dict[str, Any], db: Session) -> None:
    admin: ApiClient = library["admin"]
    t = library["tracks"]
    pl = admin.post(
        "/api/v1/playlists", json={"name": "=Export", "track_ids": [t["Alpha"]["id"], t["Golf"]["id"]]}
    ).json()
    m3u = admin.get(f"/api/v1/playlists/{pl['id']}/export", params={"format": "m3u8"})
    assert m3u.headers["content-type"].startswith("audio/x-mpegurl")
    assert "attachment" in m3u.headers["content-disposition"]
    lines = m3u.text.splitlines()
    assert lines[0] == "#EXTM3U"
    assert lines[2].startswith("#EXTINF:61,Band A - Alpha")
    assert lines[3].endswith("A/01.mp3")
    rel = admin.get(f"/api/v1/playlists/{pl['id']}/export", params={"paths": "relative"}).text.splitlines()
    assert rel[3] == "A/01.mp3"
    data = admin.get(f"/api/v1/playlists/{pl['id']}/export", params={"format": "json"}).json()
    assert [x["title"] for x in data["tracks"]] == ["Alpha", "Golf"]
    csv_text = admin.get(f"/api/v1/playlists/{pl['id']}/export", params={"format": "csv"}).text
    assert csv_text.splitlines()[0].startswith("title,artists,album")
    db.execute(update(Track).where(Track.id == uuid.UUID(t["Alpha"]["id"])).values(title="  =1+1"))
    db.commit()
    csv_text = admin.get(f"/api/v1/playlists/{pl['id']}/export", params={"format": "csv"}).text
    assert csv_text.splitlines()[1].startswith("'  =1+1,Band A,")  # text a spreadsheet won't calculate


def test_folders(library: dict[str, Any]) -> None:
    admin: ApiClient = library["admin"]
    parent = admin.post("/api/v1/playlist-folders", json={"name": "Moods"}).json()
    child = admin.post("/api/v1/playlist-folders", json={"name": "Calm", "parent_id": parent["id"]}).json()
    assert child["depth"] == 1
    deep = child
    for i in range(2):
        deep = admin.post("/api/v1/playlist-folders", json={"name": f"L{i}", "parent_id": deep["id"]}).json()
    assert (
        admin.post("/api/v1/playlist-folders", json={"name": "Too deep", "parent_id": deep["id"]}).status_code
        == 422
    )
    pl = admin.post("/api/v1/playlists", json={"name": "Inside", "folder_id": child["id"]}).json()
    assert pl["folder_id"] == child["id"]
    assert (
        admin.patch(f"/api/v1/playlist-folders/{parent['id']}", json={"name": "Feelings"}).json()["name"]
        == "Feelings"
    )
    assert admin.delete(f"/api/v1/playlist-folders/{parent['id']}").status_code == 204
    sidebar = admin.get("/api/v1/playlists").json()
    assert sidebar["folders"] == []
    assert sidebar["playlists"][0]["folder_id"] is None, "playlists survive folder deletion"


def test_unavailable_tracks_keep_their_slot(library: dict[str, Any], db: Session) -> None:
    admin: ApiClient = library["admin"]
    t = library["tracks"]
    pl = admin.post(
        "/api/v1/playlists", json={"name": "Keep", "track_ids": [t["Alpha"]["id"], t["Bravo"]["id"]]}
    ).json()
    db.execute(update(Track).where(Track.id == uuid.UUID(t["Alpha"]["id"])).values(available=False))
    db.commit()
    assert titles(admin, pl["id"]) == ["<Alpha>", "Bravo"]


def test_favorites_and_liked_songs(library: dict[str, Any]) -> None:
    admin: ApiClient = library["admin"]
    t = library["tracks"]
    for name in ("Alpha", "Golf"):
        assert admin.put(f"/api/v1/me/favorites/track/{t[name]['id']}").status_code == 204
    admin.put(f"/api/v1/me/favorites/track/{t['Golf']['id']}")  # idempotent
    liked = admin.get("/api/v1/me/favorites/tracks").json()["items"]
    assert [x["track"]["title"] for x in liked] == ["Golf", "Alpha"]
    assert all(x["track"]["liked"] for x in liked)
    flags = {
        x["title"]: x["liked"] for x in admin.get("/api/v1/tracks", params={"limit": 100}).json()["items"]
    }
    assert flags["Alpha"] is True
    assert flags["Bravo"] is False
    assert admin.get("/api/v1/playlists").json()["liked_count"] == 2
    admin.delete(f"/api/v1/me/favorites/track/{t['Alpha']['id']}")
    ids = admin.get(
        "/api/v1/me/favorites/track/ids", params={"ids": [t["Alpha"]["id"], t["Golf"]["id"]]}
    ).json()
    assert ids["items"] == [t["Golf"]["id"]]
    assert admin.put(f"/api/v1/me/favorites/track/{uuid.uuid4()}").status_code == 404
    assert admin.put(f"/api/v1/me/favorites/song/{uuid.uuid4()}").status_code == 404
    album_id = library["albums"]["First"]["id"]
    assert admin.put(f"/api/v1/me/favorites/album/{album_id}").status_code == 204


def test_queue_roundtrip(library: dict[str, Any], db: Session) -> None:
    admin: ApiClient = library["admin"]
    t = library["tracks"]
    empty = admin.get("/api/v1/playback/queue").json()
    assert empty["tracks"] == []
    ids = [t[n]["id"] for n in ("Alpha", "Bravo", "Charlie")]
    q = admin.put("/api/v1/playback/queue", json={"track_ids": ids, "current_index": 1, "position_ms": 15000,
                                                   "repeat_mode": "all",
                                                   "context": {"type": "album", "id": library["albums"]["First"]["id"]}}).json()  # fmt: skip
    assert [x["title"] for x in q["tracks"]] == ["Alpha", "Bravo", "Charlie"]
    assert q["current_index"] == 1
    assert q["context"]["type"] == "album"
    q2 = admin.patch("/api/v1/playback/queue", json={"current_index": 2, "position_ms": 0, "shuffle": True,
                                                     "expected_version": q["version"]}).json()  # fmt: skip
    assert q2["current_index"] == 2
    assert q2["shuffle"] is True
    saved = admin.patch(
        "/api/v1/playback/queue", json={"position_ms": 9000, "expected_version": q2["version"]}
    )
    assert saved.json()["position_ms"] == 9000 and saved.json()["version"] == q2["version"]  # position only
    conflict = admin.patch(
        "/api/v1/playback/queue", json={"position_ms": 5, "expected_version": q["version"]}
    )
    assert conflict.status_code == 409
    assert admin.patch("/api/v1/playback/queue", json={"current_index": 9}).status_code == 422
    db.execute(update(Track).where(Track.id == uuid.UUID(ids[0])).values(available=False))
    db.commit()
    assert [x["title"] for x in admin.get("/api/v1/playback/queue").json()["tracks"]] == ["Bravo", "Charlie"]


def test_queue_new_current_track_starts_at_zero(library: dict[str, Any]) -> None:
    """Moving to another track without a position doesn't keep the last track's position: a device that restores the
    queue then would seek the new track to where the old one was (past its end for a shorter track)."""
    admin: ApiClient = library["admin"]
    t = library["tracks"]
    ids = [t[n]["id"] for n in ("Alpha", "Bravo", "Charlie")]
    q = admin.put("/api/v1/playback/queue", json={"track_ids": ids, "current_index": 0, "position_ms": 58_000,
                                                   "repeat_mode": "off"}).json()  # fmt: skip
    moved = admin.patch(
        "/api/v1/playback/queue", json={"current_index": 1, "expected_version": q["version"]}
    ).json()
    assert moved["current_index"] == 1
    assert moved["position_ms"] == 0
    # With a position, that position is kept; the same index again leaves the position alone.
    given = admin.patch("/api/v1/playback/queue", json={"current_index": 2, "position_ms": 1_500}).json()
    assert given["position_ms"] == 1_500
    same = admin.patch("/api/v1/playback/queue", json={"current_index": 2, "shuffle": True}).json()
    assert same["position_ms"] == 1_500


def _event(
    api: ApiClient, track_id: str, cid: str, played_ms: int, *, final: bool, ago_s: int = 600
) -> dict[str, Any]:
    started = (utcnow() - timedelta(seconds=ago_s)).isoformat()
    r = api.post("/api/v1/playback/events", json={"client_event_id": cid, "track_id": track_id, "started_at": started,
                                                  "played_ms": played_ms, "final": final})  # fmt: skip
    assert r.status_code == 200, r.text
    return r.json()


def test_play_counting_rules(library: dict[str, Any], db: Session) -> None:
    from sonara.models import UserTrackStatistics

    admin: ApiClient = library["admin"]
    alpha = library["tracks"]["Alpha"]  # 61 s long -> play threshold 30 s
    assert _event(admin, alpha["id"], "e1", 10_000, final=False) == {
        "recorded": True, "counted": False, "completed": False, "skipped": False}  # fmt: skip
    assert _event(admin, alpha["id"], "e1", 31_000, final=False)["counted"] is True
    assert _event(admin, alpha["id"], "e1", 31_000, final=False)["counted"] is True  # resend: idempotent
    done = _event(admin, alpha["id"], "e1", 60_000, final=True)
    assert done["completed"] is True
    # A short listen is a skip.
    assert _event(admin, alpha["id"], "e2", 5_000, final=True, ago_s=300)["skipped"] is True
    # A second device reporting the same moment is not counted twice.
    assert _event(admin, alpha["id"], "e3", 45_000, final=True, ago_s=600)["counted"] is False

    stats = db.scalar(select(UserTrackStatistics))
    assert stats is not None
    assert (stats.play_count, stats.complete_count, stats.skip_count) == (1, 1, 1)
    assert stats.total_listened_ms == 60_000 + 5_000 + 45_000

    history = admin.get("/api/v1/me/history").json()["items"]
    assert [h["track"]["title"] for h in history] == ["Alpha"]
    assert history[0]["completed"] is True

    # Reported time can't exceed the wall-clock time since the start.
    capped = _event(admin, library["tracks"]["Golf"]["id"], "e4", 100_000, final=True, ago_s=1)
    assert capped["counted"] is False

    assert admin.delete("/api/v1/me/history").status_code == 204
    assert admin.get("/api/v1/me/history").json()["items"] == []


def test_history_disabled_records_nothing(library: dict[str, Any]) -> None:
    admin: ApiClient = library["admin"]
    admin.patch("/api/v1/me", json={"history_enabled": False})
    outcome = _event(admin, library["tracks"]["Alpha"]["id"], "x1", 50_000, final=True)
    assert outcome["recorded"] is False
    assert admin.get("/api/v1/me/history").json()["items"] == []


def test_cover_upload_and_reset(library: dict[str, Any]) -> None:
    admin: ApiClient = library["admin"]
    pl = admin.post(
        "/api/v1/playlists", json={"name": "Covered", "track_ids": [library["tracks"]["Alpha"]["id"]]}
    ).json()
    assert pl["artwork_url"] is None and pl["cover_urls"]
    bad = admin.put(f"/api/v1/playlists/{pl['id']}/artwork", files={"file": ("x.png", b"not an image")})
    assert bad.status_code == 422
    r = admin.put(
        f"/api/v1/playlists/{pl['id']}/artwork", files={"file": ("cover.png", png_bytes((10, 200, 30)))}
    )
    assert r.status_code == 200, r.text
    url = r.json()["artwork_url"]
    assert url and r.json()["version"] == pl["version"] + 1
    assert admin.get(url).status_code == 200
    activity = admin.get(f"/api/v1/playlists/{pl['id']}/activity").json()["items"]
    assert activity[0]["action"] == "cover_changed"
    assert admin.delete(f"/api/v1/playlists/{pl['id']}/artwork").json()["artwork_url"] is None


def test_merge_playlists(library: dict[str, Any]) -> None:
    admin: ApiClient = library["admin"]
    t = library["tracks"]
    target = admin.post("/api/v1/playlists", json={"name": "All", "track_ids": [t["Alpha"]["id"]]}).json()
    one = admin.post(
        "/api/v1/playlists", json={"name": "One", "track_ids": [t["Bravo"]["id"], t["Alpha"]["id"]]}
    ).json()
    two = admin.post("/api/v1/playlists", json={"name": "Two", "track_ids": [t["Golf"]["id"]]}).json()
    url = f"/api/v1/playlists/{target['id']}/merge"
    assert admin.post(url, json={"playlist_ids": [target["id"]]}).status_code == 422
    r = admin.post(url, json={"playlist_ids": [one["id"], two["id"]], "skip_duplicates": True})
    assert r.status_code == 200, r.text
    assert (r.json()["added"], r.json()["skipped_duplicates"], r.json()["deleted"]) == (2, 1, [])
    assert titles(admin, target["id"]) == ["Alpha", "Bravo", "Golf"]
    assert admin.get(f"/api/v1/playlists/{target['id']}/activity").json()["items"][0]["details"] == {
        "from": ["One", "Two"], "count": 2}  # fmt: skip
    # Merging and deleting the sources (keeping duplicates this time).
    r = admin.post(url, json={"playlist_ids": [one["id"]], "delete_sources": True}).json()
    assert r["added"] == 2 and r["deleted"] == [one["id"]]
    assert admin.get(f"/api/v1/playlists/{one['id']}").status_code == 404
    assert titles(admin, target["id"]) == ["Alpha", "Bravo", "Golf", "Bravo", "Alpha"]


def test_playlists_holding_a_track(app: Any, library: dict[str, Any]) -> None:
    admin: ApiClient = library["admin"]
    alpha, golf = library["tracks"]["Alpha"]["id"], library["tracks"]["Golf"]["id"]
    mine = admin.post("/api/v1/playlists", json={"name": "Mine", "track_ids": [alpha, golf]}).json()
    admin.post("/api/v1/playlists", json={"name": "Other", "track_ids": [golf]})
    public = admin.post("/api/v1/playlists", json={"name": "Everyone", "visibility": "authenticated",
                                                    "track_ids": [alpha]}).json()  # fmt: skip
    names = [p["name"] for p in admin.get(f"/api/v1/tracks/{alpha}/playlists").json()["items"]]
    assert sorted(names) == ["Everyone", "Mine"]
    admin.post("/api/v1/users", json={"username": "guest2", "password": "guest-password", "roles": ["user"]})
    with TestClient(app, base_url="http://testserver") as c:
        guest = login(c, "guest2", "guest-password")
        # Others see the public one, but can't add to it.
        assert [p["id"] for p in guest.get(f"/api/v1/tracks/{alpha}/playlists").json()["items"]] == [
            public["id"]
        ]
        assert (
            guest.get(f"/api/v1/tracks/{alpha}/playlists", params={"editable": "true"}).json()["items"] == []
        )
    editable = admin.get(f"/api/v1/tracks/{alpha}/playlists", params={"editable": "true"}).json()["items"]
    assert mine["id"] in [p["id"] for p in editable]
