"""Phase 17: the library sidebar (order, folders, pins, shortcuts, filters, sorts), layouts and panel state."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import LibraryScan
from sonara.services.library import scanner
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session) -> dict[str, Any]:
    make_mp3(music_dir / "a.mp3", title="Open Road", artist="Highway Band", album="Somewhere", seconds=60)
    make_mp3(music_dir / "b.mp3", title="Night Drive", artist="Neon Coast", album="Afterglow", seconds=60)
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    tracks = {t["title"]: t for t in admin.get("/api/v1/tracks", params={"limit": 50}).json()["items"]}
    return {"admin": admin, "tracks": tracks}


def keys(api: ApiClient, **params: Any) -> list[str]:
    response = api.get("/api/v1/me/library", params=params)
    assert response.status_code == 200, response.text
    return [i["key"] for i in response.json()["items"]]


def items(api: ApiClient, **params: Any) -> dict[str, dict[str, Any]]:
    return {i["key"]: i for i in api.get("/api/v1/me/library", params=params).json()["items"]}


def test_library_order_folders_and_pins(lib: dict[str, Any]) -> None:
    admin: ApiClient = lib["admin"]
    assert keys(admin) == ["liked"]
    ids = [admin.post("/api/v1/playlists", json={"name": n}).json()["id"] for n in ("Gym", "Chill", "Work")]
    gym, chill, work = (f"playlist:{i}" for i in ids)
    assert keys(admin) == ["liked", gym, chill, work]

    # Reorder among siblings: Work first, then Gym after Chill.
    assert admin.post("/api/v1/me/library/move", json={"key": work, "before": "liked"}).status_code == 204
    assert keys(admin) == [work, "liked", gym, chill]
    assert admin.post("/api/v1/me/library/move", json={"key": gym, "after": chill}).status_code == 204
    assert keys(admin) == [work, "liked", chill, gym]
    assert admin.post("/api/v1/me/library/move", json={"key": gym, "after": "nope"}).status_code == 422

    # Folders: a playlist moves into a folder (the playlist's own folder column agrees with GET /playlists).
    folder = admin.post("/api/v1/playlist-folders", json={"name": "Moods"}).json()["id"]
    inner = admin.post("/api/v1/playlist-folders", json={"name": "Calm"}).json()["id"]
    assert admin.post("/api/v1/me/library/move", json={"key": chill, "folder_id": folder}).status_code == 204
    library = items(admin)
    assert library[chill]["folder_id"] == folder
    assert (
        next(p for p in admin.get("/api/v1/playlists").json()["playlists"] if p["id"] == ids[1])["folder_id"]
        == folder
    )
    # A folder into a folder, but never into itself or its own child.
    assert (
        admin.post(
            "/api/v1/me/library/move", json={"key": f"folder:{inner}", "folder_id": folder}
        ).status_code
        == 204
    )
    cycle = admin.post("/api/v1/me/library/move", json={"key": f"folder:{folder}", "folder_id": inner})
    assert cycle.status_code == 422
    assert items(admin)[f"folder:{inner}"]["folder_id"] == folder
    # Back to the top level.
    assert admin.post("/api/v1/me/library/move", json={"key": chill, "folder_id": None}).status_code == 204
    assert items(admin)[chill]["folder_id"] is None

    # Pins come first, newest pin first, and can be reordered among themselves.
    assert admin.put("/api/v1/me/library/pins", params={"key": gym}).status_code == 204
    assert admin.put("/api/v1/me/library/pins", params={"key": "liked"}).status_code == 204
    assert keys(admin)[:2] == ["liked", gym]
    assert items(admin)[gym]["pinned"] is True and "unpin" in items(admin)[gym]["actions"]
    assert admin.post("/api/v1/me/library/move", json={"key": "liked", "after": gym}).status_code == 204
    assert keys(admin)[:2] == [gym, "liked"]
    assert keys(admin, sort="alphabetical")[:2] == [gym, "liked"]  # pins stay on top in every order
    assert admin.delete("/api/v1/me/library/pins", params={"key": gym}).status_code == 204
    assert keys(admin)[0] == "liked"
    assert (
        admin.put(
            "/api/v1/me/library/pins", params={"key": "playlist:00000000-0000-0000-0000-000000000000"}
        ).status_code
        == 404
    )
    assert admin.put("/api/v1/me/library/pins", params={"key": "bogus"}).status_code == 422

    # Your own playlists can't be "removed" from the sidebar (delete them instead); Liked Songs can be hidden.
    assert admin.delete("/api/v1/me/library/items", params={"key": work}).status_code == 409
    assert admin.delete("/api/v1/me/library/items", params={"key": "liked"}).status_code == 204
    assert "liked" not in keys(admin)
    assert items(admin, include_hidden=True)["liked"]["hidden"] is True
    assert admin.put("/api/v1/me/library/items", params={"key": "liked"}).status_code == 204
    assert "liked" in keys(admin)


def test_saved_items_shortcuts_filters_sorts_and_recent(lib: dict[str, Any], app: Any) -> None:
    admin: ApiClient = lib["admin"]
    road = lib["tracks"]["Open Road"]
    album, artist = road["album"]["id"], road["artists"][0]["id"]
    night = lib["tracks"]["Night Drive"]
    playlist = admin.post("/api/v1/playlists", json={"name": "Zebra", "track_ids": [night["id"]]}).json()[
        "id"
    ]
    # Saving an album or artist adds it to the library; removing it unsaves (the music stays).
    assert admin.put("/api/v1/me/library/items", params={"key": f"album:{album}"}).status_code == 204
    assert admin.put(f"/api/v1/me/favorites/artist/{artist}").status_code == 204
    library = items(admin)
    assert library[f"album:{album}"]["subtitle"] == "Album · Highway Band"
    assert library[f"artist:{artist}"]["kind"] == "artist"
    assert keys(admin, filter="albums") == [f"album:{album}"]
    assert keys(admin, filter="artists") == [f"artist:{artist}"]
    assert set(keys(admin, filter="playlists")) == {"liked", f"playlist:{playlist}"}
    assert keys(admin, q="zeb") == [f"playlist:{playlist}"]
    assert admin.get("/api/v1/me/library", params={"filter": "nope"}).status_code == 422

    # Shortcuts: genres and pages (only pages your permissions allow).
    genre = admin.get("/api/v1/genres").json()["items"][0]
    assert admin.put("/api/v1/me/library/items", params={"key": f"genre:{genre['id']}"}).status_code == 204
    assert admin.put("/api/v1/me/library/items", params={"key": "page:imports"}).status_code == 204
    assert admin.put("/api/v1/me/library/items", params={"key": "page:nowhere"}).status_code == 404
    library = items(admin)
    assert library["page:imports"]["destination"]["group"] == "management"
    assert keys(admin, filter="genres") == [f"genre:{genre['id']}"]
    destinations = {d["id"]: d for d in admin.get("/api/v1/me/library/destinations").json()["items"]}
    assert destinations["imports"]["added"] is True and "admin-users" in destinations

    # Play from the playlist (with its context) and from the album: most played and recently played follow.
    now = datetime.now(UTC)
    for n, ctx in enumerate(({"type": "playlist", "id": playlist}, {"type": "album", "id": album},
                             {"type": "playlist", "id": playlist})):  # fmt: skip
        started = (now - timedelta(minutes=30 - n * 5)).isoformat()
        track = road["id"] if ctx["type"] == "album" else night["id"]
        assert admin.post("/api/v1/playback/events", json={"client_event_id": f"ev{n}", "track_id": track,
                                                           "started_at": started, "played_ms": 59_000, "final": True,
                                                           "context": ctx}).status_code == 200  # fmt: skip
    assert keys(admin, sort="most_played")[0] == f"playlist:{playlist}"
    assert keys(admin, sort="recent_played")[0] == f"playlist:{playlist}"
    recent = admin.get("/api/v1/me/library/recent").json()["items"]
    assert [r["key"] for r in recent] == [f"playlist:{playlist}", f"album:{album}"]
    titles = [
        i["title"] for i in admin.get("/api/v1/me/library", params={"sort": "alphabetical"}).json()["items"]
    ]
    assert titles == sorted(titles, key=str.casefold)

    assert admin.delete("/api/v1/me/library/items", params={"key": f"album:{album}"}).status_code == 204
    assert f"album:{album}" not in keys(admin)
    assert admin.get("/api/v1/me/favorites/album/ids", params={"ids": [album]}).json()["items"] == []
    assert admin.delete("/api/v1/me/library/items", params={"key": "page:imports"}).status_code == 204
    assert "page:imports" not in keys(admin)

    # A standard user: no administration pages, and other people's private playlists are never listed.
    admin.post("/api/v1/users", json={"username": "user1", "password": "user1-password", "roles": ["user"]})
    with TestClient(app, base_url="http://testserver") as c:
        user = login(c, "user1", "user1-password")
        allowed = {d["id"] for d in user.get("/api/v1/me/library/destinations").json()["items"]}
        assert "admin-users" not in allowed and "imports" in allowed and "duplicates" not in allowed
        assert user.put("/api/v1/me/library/items", params={"key": "page:admin-users"}).status_code == 404
        assert keys(user) == ["liked"]
        assert user.put("/api/v1/me/library/pins", params={"key": f"playlist:{playlist}"}).status_code == 404


def test_layouts_presets_and_panels(lib: dict[str, Any]) -> None:
    admin: ApiClient = lib["admin"]
    workspace = admin.get("/api/v1/me/workspace").json()
    assert workspace["active_layout_id"] is None and workspace["layout"]["left"]["mode"] == "standard"
    assert {p["id"] for p in workspace["presets"]} >= {"classic", "compact", "library_focus", "fullscreen_player",
                                                       "discovery_focus", "management"}  # fmt: skip
    assert workspace["panels"]["library"] == {"filter": "all", "sort": "custom", "expanded_folders": [],
                                              "recent_open": True}  # fmt: skip

    assert workspace["layout"]["right"]["open"] is False  # the right panel starts closed

    # Resizing sends a partial config to the live layout; no saved layout appears.
    assert workspace["layout"]["left"]["style"] == "library"
    simple = admin.post("/api/v1/me/workspace/presets/simple_sidebar/apply").json()
    assert simple["layout"]["left"]["style"] == "simple" and simple["layout"]["left"]["width"] == 240
    assert admin.patch("/api/v1/me/workspace/layout", json={"left": {"style": "fancy"}}).status_code == 422
    admin.patch("/api/v1/me/workspace/layout", json={"left": {"style": "library", "width": 300}})
    live = admin.patch("/api/v1/me/workspace/layout", json={"left": {"width": 360}}).json()
    assert (
        live["layout"]["left"]["width"] == 360 and live["layouts"] == [] and live["active_layout_id"] is None
    )
    bad = admin.patch("/api/v1/me/workspace/layout", json={"left": {"width": 5000}})
    assert bad.status_code == 422 and "config.left.width" in bad.json()["error"]["details"]["fields"]
    assert admin.patch("/api/v1/me/workspace/layout", json={"left": {"bogus": 1}}).status_code == 422

    # Presets replace the live layout; saved layouts are snapshots that can be switched, renamed and deleted.
    applied = admin.post("/api/v1/me/workspace/presets/fullscreen_player/apply").json()
    assert applied["layout"]["player"] == "fullscreen" and applied["layouts"] == []
    assert admin.post("/api/v1/me/workspace/presets/nope/apply").status_code == 404
    mine = admin.post("/api/v1/me/workspace/layouts", json={"name": "Big player", "activate": False}).json()
    assert (
        mine["active"] is False and mine["config"]["player"] == "fullscreen"
    )  # a snapshot of the live layout
    focus = admin.post(
        "/api/v1/me/workspace/layouts", json={"name": "Reading", "preset": "library_focus"}
    ).json()
    assert focus["active"] is True and focus["config"]["left"]["view"] == "detailed"
    assert admin.post("/api/v1/me/workspace/layouts", json={"name": "reading"}).status_code == 422
    workspace = admin.get("/api/v1/me/workspace").json()
    assert workspace["active_layout_id"] == focus["id"] and workspace["layout"]["left"]["view"] == "detailed"
    admin.patch("/api/v1/me/workspace/layout", json={"right": {"open": True}})
    assert (
        admin.get("/api/v1/me/workspace").json()["layouts"][1]["config"]["right"]["open"] is False
    )  # saved stays
    switched = admin.post(f"/api/v1/me/workspace/layouts/{mine['id']}/activate").json()
    assert switched["active"] is True
    assert admin.get("/api/v1/me/workspace").json()["layout"]["player"] == "fullscreen"
    renamed = admin.patch(f"/api/v1/me/workspace/layouts/{focus['id']}", json={"name": "Wide",
                                                                             "config": {"right": {"open": True}}})  # fmt: skip
    assert renamed.json()["name"] == "Wide" and renamed.json()["config"]["left"]["view"] == "detailed"
    assert admin.delete(f"/api/v1/me/workspace/layouts/{mine['id']}").status_code == 204
    after = admin.get("/api/v1/me/workspace").json()
    assert (
        after["active_layout_id"] is None and after["layout"]["player"] == "fullscreen"
    )  # the live layout stays

    # Panels remember filter, sort, folders, mobile tabs and top bar options.
    panel = admin.put("/api/v1/me/workspace/panels/library", json={"sort": "recent_played"}).json()
    assert panel == {"filter": "all", "sort": "recent_played", "expanded_folders": [], "recent_open": True}
    assert admin.put("/api/v1/me/workspace/panels/library", json={"sort": "sideways"}).status_code == 422
    tabs = admin.put("/api/v1/me/workspace/panels/mobile_nav", json={"tabs": ["home", "library", "rewind"]})
    assert tabs.json()["tabs"] == ["home", "library", "rewind"]
    assert (
        admin.put("/api/v1/me/workspace/panels/mobile_nav", json={"tabs": ["home", "home"]}).status_code
        == 422
    )
    assert admin.put("/api/v1/me/workspace/panels/nowhere", json={}).status_code == 404
    assert admin.get("/api/v1/me/workspace").json()["panels"]["library"]["sort"] == "recent_played"


def test_followed_artists_album_details_and_liking(lib: dict[str, Any]) -> None:
    admin: ApiClient = lib["admin"]
    road, night = lib["tracks"]["Open Road"], lib["tracks"]["Night Drive"]
    highway, neon = road["artists"][0]["id"], night["artists"][0]["id"]
    # Following an artist (the artist page's Follow) lists it in Your Library, marked as followed.
    follow = admin.post("/api/v1/me/following", json={"artist_id": neon})
    assert follow.status_code == 201, follow.text
    library = items(admin)
    assert library[f"artist:{neon}"]["followed"] is True and library[f"artist:{neon}"]["saved"] is False
    assert library[f"artist:{neon}"]["subtitle"] == "Artist · Following"
    assert keys(admin, filter="artists") == [f"artist:{neon}"]
    # Saved and followed: still one entry.
    assert admin.put(f"/api/v1/me/favorites/artist/{neon}").status_code == 204
    assert admin.put(f"/api/v1/me/favorites/artist/{highway}").status_code == 204
    artists = [i for i in admin.get("/api/v1/me/library").json()["items"] if i["kind"] == "artist"]
    assert sorted(a["key"] for a in artists) == sorted([f"artist:{neon}", f"artist:{highway}"])
    both = items(admin)[f"artist:{neon}"]
    assert both["followed"] is True and both["saved"] is True
    assert items(admin)[f"artist:{highway}"]["followed"] is False
    # Removing the artist from Your Library unsaves and unfollows it.
    assert admin.delete("/api/v1/me/library/items", params={"key": f"artist:{neon}"}).status_code == 204
    assert f"artist:{neon}" not in keys(admin)
    assert admin.get("/api/v1/me/following").json()["items"] == []

    # Saved albums show their year, the tracks the library has and their total length.
    album = road["album"]["id"]
    assert admin.put("/api/v1/me/library/items", params={"key": f"album:{album}"}).status_code == 204
    entry = items(admin)[f"album:{album}"]
    assert (
        entry["track_count"] == 1 and entry["duration_ms"] == road["duration_ms"] and entry["saved"] is True
    )
    assert "year" in entry

    # Dropping tracks or an album on Liked Songs likes them.
    liked = admin.post("/api/v1/me/library/liked", json={"album_id": album})
    assert liked.status_code == 200 and liked.json() == {"added": 1}
    assert admin.post("/api/v1/me/library/liked", json={"album_id": album}).json() == {"added": 0}
    both_tracks = admin.post("/api/v1/me/library/liked", json={"track_ids": [road["id"], night["id"]]})
    assert both_tracks.json() == {"added": 1}
    assert items(admin)["liked"]["track_count"] == 2
    missing = "00000000-0000-0000-0000-000000000000"
    assert admin.post("/api/v1/me/library/liked", json={"track_ids": [missing]}).status_code == 404
    assert admin.post("/api/v1/me/library/liked", json={"album_id": missing}).status_code == 404
    assert admin.post("/api/v1/me/library/liked", json={}).status_code == 422


def test_every_entry_reorders_and_drags_into_and_out_of_pins(lib: dict[str, Any]) -> None:
    admin: ApiClient = lib["admin"]
    album = lib["tracks"]["Open Road"]["album"]["id"]
    gym = f"playlist:{admin.post('/api/v1/playlists', json={'name': 'Gym'}).json()['id']}"
    assert admin.put("/api/v1/me/library/items", params={"key": f"album:{album}"}).status_code == 204
    assert admin.put("/api/v1/me/library/items", params={"key": "page:imports"}).status_code == 204
    assert keys(admin) == ["liked", gym, f"album:{album}", "page:imports"]
    # Albums and shortcuts have no folder to go into, but they reorder like any entry in custom order.
    assert "move" not in items(admin)[f"album:{album}"]["actions"]
    assert (
        admin.post("/api/v1/me/library/move", json={"key": "page:imports", "before": "liked"}).status_code
        == 204
    )
    assert (
        admin.post(
            "/api/v1/me/library/move", json={"key": f"album:{album}", "after": "page:imports"}
        ).status_code
        == 204
    )
    assert keys(admin) == ["page:imports", f"album:{album}", "liked", gym]
    # ... but they can't go into folders.
    folder = admin.post("/api/v1/playlist-folders", json={"name": "Moods"}).json()["id"]
    assert (
        admin.post("/api/v1/me/library/move", json={"key": f"album:{album}", "folder_id": folder}).status_code
        == 422
    )

    # Dragging into the pinned area pins (next to a pinned entry); dragging out unpins next to unpinned ones.
    assert admin.post("/api/v1/me/library/move", json={"key": gym, "pinned": True}).status_code == 204
    assert items(admin)[gym]["pinned"] is True and keys(admin)[0] == gym
    assert (
        admin.post(
            "/api/v1/me/library/move", json={"key": "liked", "pinned": True, "before": gym}
        ).status_code
        == 204
    )
    assert keys(admin)[:2] == ["liked", gym]
    out = admin.post("/api/v1/me/library/move", json={"key": gym, "pinned": False, "after": f"album:{album}"})
    assert out.status_code == 204
    assert items(admin)[gym]["pinned"] is False
    assert keys(admin) == ["liked", "page:imports", f"album:{album}", gym, f"folder:{folder}"]
    # Pinning next to an entry that isn't pinned is refused (and nothing changes).
    bad = admin.post("/api/v1/me/library/move", json={"key": "page:imports", "pinned": True, "before": gym})
    assert bad.status_code == 422 and items(admin)["page:imports"]["pinned"] is False


def test_dividers(lib: dict[str, Any]) -> None:
    admin: ApiClient = lib["admin"]
    ids = [admin.post("/api/v1/playlists", json={"name": n}).json()["id"] for n in ("Gym", "Chill")]
    gym, chill = (f"playlist:{i}" for i in ids)
    folder = admin.post("/api/v1/playlist-folders", json={"name": "Moods"}).json()["id"]
    assert admin.post("/api/v1/me/library/move", json={"key": chill, "folder_id": folder}).status_code == 204
    # Without a place: above the first entry; or after (before) a top-level entry.
    first = admin.post("/api/v1/me/library/dividers", json={})
    assert first.status_code == 201, first.text
    top = first.json()
    assert (top["kind"], top["title"], top["actions"], top["pinned"]) == (
        "divider",
        "Divider",
        ["remove"],
        False,
    )
    below = admin.post("/api/v1/me/library/dividers", json={"after": gym}).json()["key"]
    order = keys(admin)
    assert order.index(top["key"]) == 0 and order.index(below) == order.index(gym) + 1
    # Only at the top level, never pinned or in folders; only in your own order with everything shown.
    assert admin.post("/api/v1/me/library/dividers", json={"after": chill}).status_code == 422
    assert admin.put("/api/v1/me/library/pins", params={"key": below}).status_code == 422
    assert admin.post("/api/v1/me/library/move", json={"key": below, "pinned": True}).status_code == 422
    assert admin.post("/api/v1/me/library/move", json={"key": below, "folder_id": folder}).status_code == 422
    assert all(not k.startswith("divider:") for k in keys(admin, sort="alphabetical"))
    assert all(not k.startswith("divider:") for k in keys(admin, filter="playlists"))
    assert all(not k.startswith("divider:") for k in keys(admin, q="gym"))
    # Moved like any entry, removed for good.
    assert admin.post("/api/v1/me/library/move", json={"key": below, "before": "liked"}).status_code == 204
    assert keys(admin).index(below) == keys(admin).index("liked") - 1
    assert admin.delete("/api/v1/me/library/items", params={"key": below}).status_code == 204
    assert below not in keys(admin, include_hidden=True)
    assert admin.post("/api/v1/me/library/dividers", json={"before": "nope"}).status_code == 422
