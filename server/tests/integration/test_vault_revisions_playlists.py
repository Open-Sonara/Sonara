"""Phase 40 revisions (BV): playlists, smart playlists and folders keep revisions users can browse, compare and
restore (spec 55.24) — the revision window, significant changes, order with duplicates restored exactly, selected
entries put back at their old places with newer edits kept, duplicating a deleted playlist, unavailable entries listed
and nothing acquired, Subsonic replacements, smart rules (not their entries), folders, and other people's history
answering 404."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from sonara.models import (
    Playlist,
    PlaylistActivity,
    PlaylistEntry,
    PlaylistFolder,
    Track,
    User,
    VaultRevision,
)
from sonara.services import playlists
from tests.helpers import ApiClient, login
from tests.integration.subsonic_helpers import Library, Subsonic, make_account

pytestmark = pytest.mark.integration


def _window(api: ApiClient, minutes: int) -> None:
    current = api.get("/api/v1/settings/vault").json()
    r = api.put("/api/v1/settings/vault", json={**current, "revision_window_min": minutes})
    assert r.status_code == 200, r.text


def _revisions(api: ApiClient, entity_type: str, entity_id: str) -> list[dict[str, Any]]:
    r = api.get("/api/v1/vault/revisions", params={"entity_type": entity_type, "entity_id": entity_id})
    assert r.status_code == 200, r.text
    return list(r.json()["items"])


def _entries(api: ApiClient, playlist_id: str) -> list[dict[str, Any]]:
    r = api.get(f"/api/v1/playlists/{playlist_id}/entries", params={"limit": 200})
    assert r.status_code == 200, r.text
    return list(r.json()["items"])


def _titles(api: ApiClient, playlist_id: str) -> list[str]:
    return [
        e["track"]["title"] if e["track"] else f"<{e['unavailable_title']}>"
        for e in _entries(api, playlist_id)
    ]


def _create(api: ApiClient, name: str, track_ids: list[uuid.UUID]) -> str:
    r = api.post("/api/v1/playlists", json={"name": name, "track_ids": [str(t) for t in track_ids]})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _restore(api: ApiClient, revision_id: str, **body: Any) -> dict[str, Any]:
    r = api.post(f"/api/v1/vault/revisions/{revision_id}/restore", json=body)
    assert r.status_code == 200, r.text
    return dict(r.json())


def test_quick_edits_make_one_revision_and_a_significant_change_always_one(subsonic_library: Library) -> None:
    admin, t = subsonic_library.admin, subsonic_library.tracks
    mix = _create(admin, "Mix", [t["Alpha"], t["Bravo"]])
    other = _create(admin, "Other", [t["Charlie"]])
    # made with its tracks in one request: no revision of the empty playlist
    assert _revisions(admin, "playlist", mix) == []
    assert admin.patch(f"/api/v1/playlists/{mix}", json={"name": "Mix 2"}).status_code == 200
    assert admin.patch(f"/api/v1/playlists/{mix}", json={"name": "Mix 3"}).status_code == 200
    first = _revisions(admin, "playlist", mix)
    assert [r["number"] for r in first] == [1] and first[0][
        "name"
    ] == "Mix"  # the state before the first edit
    assert first[0]["details"] == {"visibility": "private", "entries": 2} and first[0]["source"] == "user"
    # a merge is significant: always a revision, even within the window
    assert admin.post(f"/api/v1/playlists/{mix}/merge", json={"playlist_ids": [other]}).status_code == 200
    after = _revisions(admin, "playlist", mix)
    assert [r["number"] for r in after] == [2, 1] and after[0]["significant"] is True
    full = admin.get(f"/api/v1/vault/revisions/{after[0]['id']}").json()
    assert full["state"]["name"] == "Mix 3" and [e["title"] for e in full["state"]["entries"]] == [
        "Alpha",
        "Bravo",
    ]
    # compare to now: the merged entry was added
    diff = admin.get("/api/v1/vault/revisions/compare", params={"a": after[0]["id"]}).json()
    assert diff["current"] is True and diff["entries"]["added_count"] == 1
    assert [e["title"] for e in diff["entries"]["added"]] == ["Charlie"]
    two = admin.get(
        "/api/v1/vault/revisions/compare", params={"a": after[1]["id"], "b": after[0]["id"]}
    ).json()
    assert two["fields"] == [{"field": "name", "before": "Mix", "after": "Mix 3"}]


def test_replace_restores_order_with_duplicates_exactly_and_can_be_undone(
    subsonic_library: Library, db: Session
) -> None:
    admin, t = subsonic_library.admin, subsonic_library.tracks
    _window(admin, 0)
    mix = _create(admin, "Mix", [t["Alpha"], t["Bravo"], t["Alpha"], t["Charlie"]])
    original = _entries(admin, mix)
    ids = [e["id"] for e in original]
    r = admin.patch(f"/api/v1/playlists/{mix}/order", json={"entry_ids": [ids[3]], "before_entry_id": ids[0]})
    assert r.status_code == 200, r.text
    assert (
        admin.post(f"/api/v1/playlists/{mix}/entries/remove", json={"entry_ids": [ids[1]]}).status_code == 200
    )
    assert admin.post(f"/api/v1/playlists/{mix}/tracks", json={"track_ids": [str(t["Delta"])]}).status_code in (
        200, 201)  # fmt: skip
    assert _titles(admin, mix) == ["Charlie", "Alpha", "Alpha", "Delta"]
    history = _revisions(admin, "playlist", mix)
    assert [r["number"] for r in history] == [3, 2, 1]
    oldest = history[-1]
    done = _restore(admin, oldest["id"], mode="replace")
    assert done["mode"] == "replace" and done["kept"] == 3 and done["restored"] == 1 and done["removed"] == 1
    restored = _entries(admin, mix)
    assert [e["track"]["title"] for e in restored] == ["Alpha", "Bravo", "Alpha", "Charlie"]
    assert [e["id"] for e in restored] == ids  # the same entries, the removed one back with its id
    activity = db.scalar(select(PlaylistActivity).where(PlaylistActivity.playlist_id == uuid.UUID(mix),
                                                        PlaylistActivity.action == "restored"))  # fmt: skip
    assert activity is not None and activity.details["revision"] == 1
    # the restore kept what was there before as a revision: restoring that undoes it
    undo = done["undo_revision_id"]
    assert undo is not None
    _restore(admin, undo, mode="replace")
    assert _titles(admin, mix) == ["Charlie", "Alpha", "Alpha", "Delta"]


def test_selected_entries_go_back_to_their_places_and_newer_edits_stay(subsonic_library: Library) -> None:
    admin, t = subsonic_library.admin, subsonic_library.tracks
    _window(admin, 0)
    mix = _create(admin, "Mix", [t["Alpha"], t["Bravo"], t["Charlie"], t["Delta"]])
    ids = [e["id"] for e in _entries(admin, mix)]
    assert admin.post(f"/api/v1/playlists/{mix}/entries/remove", json={"entry_ids": [ids[1], ids[3]]}).status_code in (
        200, 204)  # fmt: skip
    assert admin.post(f"/api/v1/playlists/{mix}/tracks", json={"track_ids": [str(t["Alpha"])]}).status_code in (
        200, 201)  # fmt: skip
    before_removal = _revisions(admin, "playlist", mix)[-1]
    # entries mode is the default: only Bravo comes back, after Alpha; the newer Alpha stays at the end
    done = _restore(admin, before_removal["id"], entry_ids=[ids[1]])
    assert done["mode"] == "entries" and done["restored"] == 1
    assert _titles(admin, mix) == ["Alpha", "Bravo", "Charlie", "Alpha"]
    # every entry the playlist no longer holds: Delta goes back after Charlie, before the newer Alpha
    done = _restore(admin, before_removal["id"], mode="entries")
    assert done["restored"] == 1
    entries = _entries(admin, mix)
    assert [e["track"]["title"] for e in entries] == ["Alpha", "Bravo", "Charlie", "Delta", "Alpha"]
    assert entries[1]["id"] == ids[1] and entries[3]["id"] == ids[3]
    # selected entries must belong to the revision
    r = admin.post(
        f"/api/v1/vault/revisions/{before_removal['id']}/restore", json={"entry_ids": [str(uuid.uuid4())]}
    )
    assert r.status_code == 422
    r = admin.post(f"/api/v1/vault/revisions/{before_removal['id']}/restore",
                   json={"mode": "replace", "entry_ids": [ids[1]]})  # fmt: skip
    assert r.status_code == 422


def test_duplicate_works_after_deletion_lists_unavailable_entries_and_acquires_nothing(
    subsonic_library: Library, db: Session, dispatched: list[Any]
) -> None:
    admin, t = subsonic_library.admin, subsonic_library.tracks
    _window(admin, 0)
    mix = _create(admin, "Road trip", [t["Alpha"], t["Delta"], t["Alpha"]])
    assert admin.patch(f"/api/v1/playlists/{mix}", json={"description": "Summer"}).status_code == 200
    revision = _revisions(admin, "playlist", mix)[0]
    db.execute(update(Track).where(Track.id == t["Delta"]).values(available=False))
    db.commit()
    assert admin.delete(f"/api/v1/playlists/{mix}").status_code == 204
    r = admin.post(f"/api/v1/vault/revisions/{revision['id']}/restore", json={"mode": "replace"})
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "entity_deleted"
    sent_before = len(dispatched)
    done = _restore(admin, revision["id"], mode="duplicate")
    copy = str(done["playlist_id"])
    assert copy != mix and done["entity_id"] == copy and done["undo_revision_id"] is None
    db.expire_all()
    playlist = db.get(Playlist, uuid.UUID(copy))
    assert (
        playlist is not None and playlist.name == "Road trip (restored)" and playlist.visibility == "private"
    )
    rows = list(db.execute(select(PlaylistEntry.track_id, PlaylistEntry.title_snapshot)
                           .where(PlaylistEntry.playlist_id == playlist.id).order_by(PlaylistEntry.position)))  # fmt: skip
    assert [r.track_id for r in rows] == [t["Alpha"], t["Delta"], t["Alpha"]]  # order and duplicates kept
    assert [u["title"] for u in done["unavailable"]] == ["Delta"] and done["unavailable"][0][
        "reason"
    ] == "unavailable"
    assert done["unavailable_count"] == 1
    # nothing was downloaded or queued for it
    assert not [name for name, _ in dispatched[sent_before:] if "acqui" in name]


def test_smart_playlists_keep_their_rules_not_their_entries(subsonic_library: Library) -> None:
    admin = subsonic_library.admin
    _window(admin, 0)
    rules_a = {"match": "all", "rules": [{"field": "artist", "op": "contains", "value": "Artist A"}]}
    rules_b = {"match": "all", "rules": [{"field": "artist", "op": "contains", "value": "Artist B"}]}
    r = admin.post("/api/v1/smart-playlists", json={"name": "By A", "rules": rules_a})
    assert r.status_code == 201, r.text
    smart_id = r.json()["playlist"]["id"]
    assert admin.post(f"/api/v1/smart-playlists/{smart_id}/refresh").status_code == 200
    assert admin.post(f"/api/v1/smart-playlists/{smart_id}/reshuffle").status_code == 200
    assert _revisions(admin, "smart_playlist", smart_id) == []  # rebuilding the entries isn't a revision
    assert admin.put(f"/api/v1/smart-playlists/{smart_id}", json={"rules": rules_b}).status_code == 200
    history = _revisions(admin, "smart_playlist", smart_id)
    assert len(history) == 1
    state = admin.get(f"/api/v1/vault/revisions/{history[0]['id']}").json()["state"]
    assert "entries" not in state and state["rules"]["rules"]["rules"][0]["value"] == "Artist A"
    done = _restore(admin, history[0]["id"])
    assert done["mode"] == "replace"
    smart = admin.get(f"/api/v1/smart-playlists/{smart_id}").json()
    assert smart["rules"]["rules"][0]["value"] == "Artist A"
    copy = _restore(admin, history[0]["id"], mode="duplicate")
    assert admin.get(f"/api/v1/smart-playlists/{copy['playlist_id']}").json()["playlist"]["kind"] == "smart"
    r = admin.post(f"/api/v1/vault/revisions/{history[0]['id']}/restore", json={"mode": "entries"})
    assert r.status_code == 422


def test_folders_keep_their_name_and_place(subsonic_library: Library, db: Session) -> None:
    admin = subsonic_library.admin
    _window(admin, 0)
    parent = admin.post("/api/v1/playlist-folders", json={"name": "Parent"})
    assert parent.status_code == 201, parent.text
    folder = admin.post(
        "/api/v1/playlist-folders", json={"name": "Old name", "parent_id": parent.json()["id"]}
    ).json()
    assert (
        admin.patch(f"/api/v1/playlist-folders/{folder['id']}", json={"name": "New name"}).status_code == 200
    )
    history = _revisions(admin, "playlist_folder", folder["id"])
    assert len(history) == 1 and history[0]["name"] == "Old name"
    _restore(admin, history[0]["id"])
    db.expire_all()
    restored = db.get(PlaylistFolder, uuid.UUID(folder["id"]))
    assert (
        restored is not None
        and restored.name == "Old name"
        and str(restored.parent_id) == parent.json()["id"]
    )


def test_subsonic_replace_keeps_one_revision_of_what_was_there(
    client: TestClient, subsonic_library: Library, db: Session
) -> None:
    lib = subsonic_library
    _window(lib.admin, 0)
    fan = make_account(db, "fan")
    user = db.get(User, fan.user_id)
    assert user is not None
    playlist = playlists.create_playlist(db, user, name="Phone")
    db.commit()
    playlists.add_tracks(db, playlist, user, track_ids=[lib.tracks["Alpha"], lib.tracks["Bravo"]])
    db.commit()
    before = db.scalar(
        select(func.count()).select_from(VaultRevision).where(VaultRevision.entity_id == str(playlist.id))
    )
    Subsonic(client, fan).ok(
        "createPlaylist", {"playlistId": str(playlist.id), "songId": [str(lib.tracks["Charlie"])]}
    )
    db.expire_all()
    rows = list(db.scalars(select(VaultRevision).where(VaultRevision.entity_id == str(playlist.id))
                           .order_by(VaultRevision.number)))  # fmt: skip
    assert len(rows) == (before or 0) + 1  # one revision, not one per removal and addition
    assert rows[-1].significant and [e["title"] for e in rows[-1].state["entries"]] == ["Alpha", "Bravo"]


def test_other_peoples_playlist_history_answers_404(client: TestClient, subsonic_library: Library) -> None:
    admin, t = subsonic_library.admin, subsonic_library.tracks
    _window(admin, 0)
    mix = _create(admin, "Mine", [t["Alpha"]])
    assert admin.patch(f"/api/v1/playlists/{mix}", json={"name": "Still mine"}).status_code == 200
    revision = _revisions(admin, "playlist", mix)[0]
    r = admin.post(
        "/api/v1/users", json={"username": "neighbor", "password": "neighbor-password-1", "roles": ["user"]}
    )
    assert r.status_code == 201, r.text
    other = login(TestClient(client.app, base_url="http://testserver"), "neighbor", "neighbor-password-1")
    assert other.get("/api/v1/vault/revisions", params={"entity_type": "playlist", "entity_id": mix}).json()[
        "items"] == []  # fmt: skip
    assert other.get(f"/api/v1/vault/revisions/{revision['id']}").status_code == 404
    assert other.get("/api/v1/vault/revisions/compare", params={"a": revision["id"]}).status_code == 404
    assert other.post(f"/api/v1/vault/revisions/{revision['id']}/restore", json={}).status_code == 404
    # their own playlists' history is theirs
    theirs = _create(other, "Theirs", [t["Bravo"]])
    assert other.patch(f"/api/v1/playlists/{theirs}", json={"name": "Renamed"}).status_code == 200
    assert len(_revisions(other, "playlist", theirs)) == 1
    assert (
        other.get("/api/v1/vault/revisions", params={"mine": True}).json()["items"][0]["entity_id"] == theirs
    )
