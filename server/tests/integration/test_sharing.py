"""Playlist sharing, collaboration, activity history and the notification center."""

from __future__ import annotations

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
def world(app: Any, client: TestClient, music_dir: Path, db: Session) -> dict[str, Any]:
    for i, title in enumerate(["Alpha", "Bravo", "Charlie", "Delta"], 1):
        make_mp3(
            music_dir / f"{i:02}.mp3", title=title, artist="Band", album="One", track=f"{i}/4", seconds=60
        )
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    tracks = {t["title"]: t["id"] for t in admin.get("/api/v1/tracks", params={"limit": 50}).json()["items"]}
    users = {}
    for name, role in (("sam", "user"), ("ivy", "user"), ("kid", "restricted")):
        r = admin.post("/api/v1/users", json={"username": name, "password": f"{name}-password-1",
                                              "display_name": name.title(), "roles": [role]})  # fmt: skip
        assert r.status_code == 201, r.text
        users[name] = r.json()["id"]
    return {"admin": admin, "tracks": tracks, "users": users}


def _as(app: Any, name: str) -> tuple[TestClient, ApiClient]:
    c = TestClient(app, base_url="http://testserver")
    c.__enter__()
    return c, login(c, name, f"{name}-password-1")


def titles(api: ApiClient, playlist_id: str) -> list[str]:
    return [e["track"]["title"] for e in api.get(f"/api/v1/playlists/{playlist_id}/entries").json()["items"]]


def test_share_view_and_collaborate(app: Any, world: dict[str, Any]) -> None:
    admin: ApiClient = world["admin"]
    t, u = world["tracks"], world["users"]
    pl = admin.post("/api/v1/playlists", json={"name": "Road Trip", "track_ids": [t["Alpha"]]}).json()
    assert pl["access"]["role"] == "owner" and pl["member_count"] == 0

    sam_c, sam = _as(app, "sam")
    ivy_c, ivy = _as(app, "ivy")
    try:
        # Private: nobody else can open it, and the people search finds users to share with.
        assert sam.get(f"/api/v1/playlists/{pl['id']}").status_code == 404
        people = admin.get("/api/v1/people", params={"q": "sa"}).json()["items"]
        assert [p["username"] for p in people] == ["sam"]

        # Sharing to view makes a private playlist "shared".
        r = admin.put(f"/api/v1/playlists/{pl['id']}/members/{u['sam']}", json={"role": "viewer"})
        assert r.status_code == 200, r.text
        assert r.json()["visibility"] == "shared"
        assert [m["user"]["username"] for m in r.json()["members"]] == ["sam"]
        got = sam.get(f"/api/v1/playlists/{pl['id']}").json()
        assert got["access"]["role"] == "viewer" and got["access"]["can_add"] is False
        assert got["member_count"] == 1
        assert [p["name"] for p in sam.get("/api/v1/playlists").json()["playlists"]] == ["Road Trip"]
        assert (
            sam.post(f"/api/v1/playlists/{pl['id']}/tracks", json={"track_ids": [t["Bravo"]]}).status_code
            == 403
        )
        assert sam.get(f"/api/v1/playlists/{pl['id']}/members").status_code == 200
        # Someone it isn't shared with can't open it or see who has access.
        assert ivy.get(f"/api/v1/playlists/{pl['id']}").status_code == 404
        assert ivy.get(f"/api/v1/playlists/{pl['id']}/members").status_code == 404

        # The viewer was told about it.
        inbox = sam.get("/api/v1/notifications").json()
        assert inbox["unread_count"] == 1
        assert inbox["items"][0]["title"] == "Admin shared “Road Trip” with you"
        assert inbox["items"][0]["data"]["playlist_id"] == pl["id"]

        # Upgrade to collaborator: can add, remove own, but not others' entries or reorder.
        admin.put(f"/api/v1/playlists/{pl['id']}/members/{u['sam']}", json={"role": "collaborator"})
        assert sam.get("/api/v1/notifications/unread-count").json()["unread_count"] == 2
        got = sam.get(f"/api/v1/playlists/{pl['id']}").json()
        assert got["collaborative"] is True
        assert got["access"] | {} == {"role": "collaborator", "can_edit": False, "can_share": False,
                                      "can_add": True, "can_remove": False, "can_remove_own": True,
                                      "can_reorder": False}  # fmt: skip
        r = sam.post(f"/api/v1/playlists/{pl['id']}/tracks", json={"track_ids": [t["Bravo"]]})
        assert r.status_code == 200, r.text
        sam.post(f"/api/v1/playlists/{pl['id']}/tracks", json={"track_ids": [t["Charlie"]]})
        assert titles(admin, pl["id"]) == ["Alpha", "Bravo", "Charlie"]
        entries = sam.get(f"/api/v1/playlists/{pl['id']}/entries").json()["items"]
        assert [e["added_by_user"]["username"] for e in entries] == ["admin", "sam", "sam"]
        alpha_entry, bravo_entry, charlie_entry = (e["id"] for e in entries)
        assert sam.delete(f"/api/v1/playlists/{pl['id']}/entries/{alpha_entry}").status_code == 403
        assert sam.delete(f"/api/v1/playlists/{pl['id']}/entries/{charlie_entry}").status_code == 200
        assert sam.patch(f"/api/v1/playlists/{pl['id']}/order",
                         json={"entry_ids": [bravo_entry], "before_entry_id": alpha_entry}).status_code == 403  # fmt: skip
        # Details, sharing and deletion stay with the owner.
        assert sam.patch(f"/api/v1/playlists/{pl['id']}", json={"name": "Mine now"}).status_code == 403
        assert sam.patch(f"/api/v1/playlists/{pl['id']}", json={"visibility": "private"}).status_code == 403
        assert (
            sam.put(f"/api/v1/playlists/{pl['id']}/members/{u['ivy']}", json={"role": "viewer"}).status_code
            == 403
        )
        assert sam.delete(f"/api/v1/playlists/{pl['id']}").status_code == 403

        # The owner hears about it once per person and change, merged while unread.
        owner_inbox = admin.get("/api/v1/notifications", params={"category": "playlists"}).json()["items"]
        assert [n["title"] for n in owner_inbox] == [
            "Sam removed 1 track from “Road Trip”",
            "Sam added 2 tracks to “Road Trip”",
        ]
        assert owner_inbox[1]["count"] == 2

        # Granting remove and reorder.
        admin.put(f"/api/v1/playlists/{pl['id']}/members/{u['sam']}",
                  json={"role": "collaborator", "can_remove": True, "can_reorder": True})  # fmt: skip
        r = sam.patch(f"/api/v1/playlists/{pl['id']}/order",
                      json={"entry_ids": [bravo_entry], "before_entry_id": alpha_entry, "expected_version": 1})  # fmt: skip
        assert r.status_code == 409  # stale version: someone changed it since
        version = sam.get(f"/api/v1/playlists/{pl['id']}").json()["version"]
        r = sam.patch(f"/api/v1/playlists/{pl['id']}/order",
                      json={"entry_ids": [bravo_entry], "before_entry_id": alpha_entry, "expected_version": version})  # fmt: skip
        assert r.status_code == 200, r.text
        assert titles(admin, pl["id"]) == ["Bravo", "Alpha"]
        assert sam.delete(f"/api/v1/playlists/{pl['id']}/entries/{alpha_entry}").status_code == 200

        # Activity history, newest first; Sam's two quick additions are one entry.
        activity = sam.get(f"/api/v1/playlists/{pl['id']}/activity").json()["items"]
        actions = [(a["action"], a["actor"]["username"] if a["actor"] else None) for a in activity]
        assert actions == [
            ("tracks_removed", "sam"),
            ("reordered", "sam"),
            ("member_updated", "admin"),
            ("tracks_removed", "sam"),
            ("tracks_added", "sam"),
            ("member_updated", "admin"),
            ("member_added", "admin"),
            ("visibility_changed", "admin"),
            ("tracks_added", "admin"),
            ("created", "admin"),
        ]
        added = next(a for a in activity if a["action"] == "tracks_added" and a["actor"]["username"] == "sam")
        assert added["details"]["count"] == 2
        assert [x["title"] for x in added["details"]["tracks"]] == ["Bravo", "Charlie"]
        assert activity[0]["details"] == {"count": 1, "tracks": [{"title": "Alpha", "artist": "Band"}]}

        # Making it private hides it from members without forgetting them; sharing again restores access.
        admin.patch(f"/api/v1/playlists/{pl['id']}", json={"visibility": "private"})
        assert sam.get(f"/api/v1/playlists/{pl['id']}").status_code == 404
        assert sam.get("/api/v1/playlists").json()["playlists"] == []
        assert (
            admin.get(f"/api/v1/playlists/{pl['id']}/members").json()["members"][0]["user"]["username"]
            == "sam"
        )
        admin.patch(f"/api/v1/playlists/{pl['id']}", json={"visibility": "shared"})
        assert sam.get(f"/api/v1/playlists/{pl['id']}").status_code == 200

        # Everyone-visible: Ivy can open and duplicate it, but not see members or edit.
        admin.patch(f"/api/v1/playlists/{pl['id']}", json={"visibility": "authenticated"})
        assert ivy.get(f"/api/v1/playlists/{pl['id']}").json()["access"]["role"] == "public"
        assert ivy.get(f"/api/v1/playlists/{pl['id']}/members").status_code == 403
        assert (
            ivy.post(f"/api/v1/playlists/{pl['id']}/tracks", json={"track_ids": [t["Delta"]]}).status_code
            == 403
        )

        # Leaving.
        assert sam.delete(f"/api/v1/playlists/{pl['id']}/members/{u['sam']}").status_code == 204
        assert sam.get(f"/api/v1/playlists/{pl['id']}").json()["access"]["role"] == "public"
        assert admin.get(f"/api/v1/playlists/{pl['id']}").json()["collaborative"] is False
        assert (
            admin.get(f"/api/v1/playlists/{pl['id']}/activity").json()["items"][0]["action"] == "member_left"
        )
    finally:
        sam_c.__exit__(None, None, None)
        ivy_c.__exit__(None, None, None)


def test_sharing_rules(app: Any, world: dict[str, Any]) -> None:
    admin: ApiClient = world["admin"]
    t, u = world["tracks"], world["users"]
    pl = admin.post("/api/v1/playlists", json={"name": "Mine", "track_ids": [t["Alpha"]]}).json()
    url = f"/api/v1/playlists/{pl['id']}/members"
    # A restricted user can be given view access but can't edit playlists.
    assert admin.put(f"{url}/{u['kid']}", json={"role": "collaborator"}).status_code == 422
    assert admin.put(f"{url}/{u['kid']}", json={"role": "viewer"}).status_code == 200
    # Not with yourself, and not with unknown users.
    assert admin.put(f"{url}/{pl['owner']['id']}", json={"role": "viewer"}).status_code == 422
    assert admin.put(f"{url}/{pl['id']}", json={"role": "viewer"}).status_code == 422
    # Removing someone who isn't a member.
    assert admin.delete(f"{url}/{u['ivy']}").status_code == 404

    # Smart playlists fill themselves, so they can only be shared to view.
    smart = admin.post("/api/v1/smart-playlists", json={
        "name": "Everything", "rules": {"match": "all", "rules": [
            {"field": "title", "op": "contains", "value": "a"}]},
    })  # fmt: skip
    assert smart.status_code == 201, smart.text
    smart_id = smart.json()["playlist"]["id"]
    assert (
        admin.put(
            f"/api/v1/playlists/{smart_id}/members/{u['sam']}", json={"role": "collaborator"}
        ).status_code
        == 422
    )
    assert (
        admin.put(f"/api/v1/playlists/{smart_id}/members/{u['sam']}", json={"role": "viewer"}).status_code
        == 200
    )

    sam_c, sam = _as(app, "sam")
    try:
        assert sam.get(f"/api/v1/smart-playlists/{smart_id}").status_code == 200
        # Liking someone's private playlist reveals nothing.
        assert sam.put(f"/api/v1/me/favorites/playlist/{pl['id']}").status_code == 404
        assert sam.put(f"/api/v1/me/favorites/playlist/{smart_id}").status_code == 204
        # Search finds shared playlists by name.
        names = [
            p["name"] for p in sam.get("/api/v1/search/extras", params={"q": "every"}).json()["playlists"]
        ]
        assert names == ["Everything"]
    finally:
        sam_c.__exit__(None, None, None)


def test_notification_center(app: Any, world: dict[str, Any]) -> None:
    admin: ApiClient = world["admin"]
    u = world["users"]
    first = admin.post("/api/v1/playlists", json={"name": "One"}).json()
    second = admin.post("/api/v1/playlists", json={"name": "Two"}).json()
    sam_c, sam = _as(app, "sam")
    try:
        settings = {c["key"]: c for c in sam.get("/api/v1/me/notification-settings").json()["categories"]}
        # A standard user can't download, scan the library or see system health, so those aren't offered.
        assert set(settings) == {"playlists", "imports", "subscriptions", "rewind", "flow", "collections",
                                 "quality", "watch", "migration", "vault", "timemachine", "blend",
                                 "scrobbling", "insights", "account"}  # fmt: skip
        assert settings["account"]["mutable"] is False
        assert sam.put("/api/v1/me/notification-settings", json={"muted": ["account"]}).status_code == 422

        admin.put(f"/api/v1/playlists/{first['id']}/members/{u['sam']}", json={"role": "viewer"})
        admin.put(f"/api/v1/playlists/{second['id']}/members/{u['sam']}", json={"role": "viewer"})
        page = sam.get("/api/v1/notifications", params={"limit": 1}).json()
        assert page["unread_count"] == 2 and len(page["items"]) == 1 and page["next_cursor"]
        rest = sam.get("/api/v1/notifications", params={"limit": 1, "cursor": page["next_cursor"]}).json()
        assert [n["title"] for n in page["items"] + rest["items"]] == [
            "Admin shared “Two” with you",
            "Admin shared “One” with you",
        ]
        newest = page["items"][0]["id"]
        assert sam.post("/api/v1/notifications/read", json={"ids": [newest]}).json()["unread_count"] == 1
        assert [
            n["title"] for n in sam.get("/api/v1/notifications", params={"unread": True}).json()["items"]
        ] == ["Admin shared “One” with you"]
        assert sam.post("/api/v1/notifications/read", json={"all": True}).json()["unread_count"] == 0
        assert (
            sam.post("/api/v1/notifications/read", json={"ids": [newest], "read": False}).json()[
                "unread_count"
            ]
            == 1
        )
        assert sam.post("/api/v1/notifications/read", json={}).status_code == 422
        assert sam.delete(f"/api/v1/notifications/{newest}").status_code == 204
        assert sam.delete(f"/api/v1/notifications/{newest}").status_code == 404
        # Another user's notification can't be touched.
        mine = admin.post("/api/v1/playlists", json={"name": "Three"}).json()
        admin.put(f"/api/v1/playlists/{mine['id']}/members/{u['sam']}", json={"role": "viewer"})

        # Muting a category stops new ones from arriving.
        assert sam.put("/api/v1/me/notification-settings", json={"muted": ["playlists"]}).status_code == 200
        fourth = admin.post("/api/v1/playlists", json={"name": "Four"}).json()
        admin.put(f"/api/v1/playlists/{fourth['id']}/members/{u['sam']}", json={"role": "viewer"})
        titles_now = [n["title"] for n in sam.get("/api/v1/notifications").json()["items"]]
        assert "Admin shared “Four” with you" not in titles_now
        assert sam.delete("/api/v1/notifications", params={"read_only": True}).json()["unread_count"] == 1
        assert sam.delete("/api/v1/notifications").json()["unread_count"] == 0
    finally:
        sam_c.__exit__(None, None, None)


def test_notifications_are_pushed_over_connect(app: Any, world: dict[str, Any]) -> None:
    from sonara.services import connect

    admin: ApiClient = world["admin"]
    u = world["users"]
    seen: list[tuple[str, dict[str, Any]]] = []
    original = connect.hub.publish

    def spy(user_id: Any, event: dict[str, Any], **kw: Any) -> None:
        seen.append((str(user_id), event))
        original(user_id, event, **kw)

    connect.hub.publish = spy  # type: ignore[method-assign]
    try:
        pl = admin.post("/api/v1/playlists", json={"name": "Live"}).json()
        admin.put(f"/api/v1/playlists/{pl['id']}/members/{u['sam']}", json={"role": "viewer"})
    finally:
        connect.hub.publish = original  # type: ignore[method-assign]
    pushes = [e for who, e in seen if who == u["sam"] and e["type"] == "notification"]
    assert len(pushes) == 1
    assert pushes[0]["unread"] == 1
    assert pushes[0]["notification"]["title"] == "Admin shared “Live” with you"
