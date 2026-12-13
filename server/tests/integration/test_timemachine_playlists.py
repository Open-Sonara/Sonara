"""Sonara Time Machine (Phase 41, BV) playlist time travel: versions with their valid spans (a Vault revision is the
state replaced at its ``created_at``), a version's items resolved in order with duplicates, the playlist at a moment,
entries removed over time, saving a version as a new playlist (the original untouched), deleted playlists from the
recycle bin, playlist-creation markers on the timeline, and access (``vault.use``, other people's playlists 404, API
keys refused)."""

from __future__ import annotations

import uuid
from datetime import date, timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.models import Playlist, PlaylistEntry, Track, User, VaultRevision
from sonara.services import api_keys
from tests.helpers import ApiClient, complete_setup, login
from tests.timemachine_helpers import PASSWORD, WEST, make_track, make_user

pytestmark = pytest.mark.integration

API = "/api/v1"
TM = f"{API}/timemachine"


@pytest.fixture
def setup(client: TestClient, db: Session) -> dict[str, Any]:
    admin = complete_setup(client)
    assert admin.put(f"{API}/me/preferences", json={"timezone": WEST}).status_code == 200
    current = admin.get(f"{API}/settings/vault").json()
    assert admin.put(f"{API}/settings/vault", json={**current, "revision_window_min": 0}).status_code == 200
    tracks = {
        name: make_track(db, name, artist=f"{name} Band", album=f"{name} Album")
        for name in ("A", "B", "C", "D")
    }
    owner = db.scalar(select(User).where(User.username == "admin"))
    assert owner is not None
    return {"admin": admin, "owner": owner, "t": {k: v.id for k, v in tracks.items()}, "client": client}


def _create(api: ApiClient, name: str, track_ids: list[uuid.UUID]) -> str:
    r = api.post(f"{API}/playlists", json={"name": name, "track_ids": [str(t) for t in track_ids]})
    assert r.status_code == 201, r.text
    return str(r.json()["id"])


def _entry_ids(db: Session, playlist_id: str) -> list[uuid.UUID]:
    return list(db.scalars(select(PlaylistEntry.id).where(PlaylistEntry.playlist_id == uuid.UUID(playlist_id))
                           .order_by(PlaylistEntry.position)))  # fmt: skip


def _titles(items: list[dict[str, Any]]) -> list[str]:
    return [(i["track"] or {}).get("title") or (i["reference"] or {}).get("title") for i in items]


def _versions(api: ApiClient, playlist_id: str) -> dict[str, Any]:
    r = api.get(f"{TM}/playlists/{playlist_id}/versions")
    assert r.status_code == 200, r.text
    return dict(r.json())


def test_versions_items_at_removed_and_save(setup: dict[str, Any], db: Session) -> None:
    admin: ApiClient = setup["admin"]
    t = setup["t"]
    mix = _create(admin, "Mix", [t["A"], t["B"], t["A"]])
    assert _versions(admin, mix)["count"] == 0
    # version 1: [A, B, A] (replaced when C was added); version 2: [A, B, A, C] (replaced when B was removed)
    assert admin.post(f"{API}/playlists/{mix}/tracks", json={"track_ids": [str(t["C"])]}).status_code in (
        200,
        201,
    )
    second_entry = _entry_ids(db, mix)[1]
    r = admin.post(f"{API}/playlists/{mix}/entries/remove", json={"entry_ids": [str(second_entry)]})
    assert r.status_code == 200, r.text
    listed = admin.get(f"{TM}/playlists").json()
    mine = next(p for p in listed["items"] if p["id"] == mix)
    assert mine["versions"] == 2 and mine["oldest_version_at"] is not None and listed["deleted"] == []
    assert listed["warnings"][0]["code"] == "revisions_start_1_12"

    body = _versions(admin, mix)
    kinds = [v["kind"] for v in body["versions"]]
    assert kinds == ["current", "revision", "revision"]
    current, second, first = body["versions"]
    assert (first["number"], second["number"]) == (1, 2)
    assert (
        first["valid_from"] is None and first["from_known"] is False
    )  # the oldest kept: its start is unknown
    assert second["valid_from"] == first["valid_until"] and current["valid_from"] == second["valid_until"]
    assert (first["entries"], second["entries"], current["entries"]) == (3, 4, 3)

    items = admin.get(f"{TM}/playlists/{mix}/versions/{first['id']}/items").json()
    assert _titles(items["items"]) == ["A", "B", "A"]  # order and duplicates kept
    assert [i["kind"] for i in items["items"]] == ["owned_then"] * 3
    assert items["items"][0]["evidence"]["kinds"] == ["playlist"] and items["total"] == 3
    assert items["notes"]  # the oldest version's start is unknown

    # at a moment: before version 1 was replaced it held [A, B, A]; now [A, A, C]
    first_until = db.scalar(
        select(VaultRevision.created_at).where(VaultRevision.id == uuid.UUID(first["id"]))
    )
    assert first_until is not None
    then = admin.get(
        f"{TM}/playlists/{mix}/at", params={"at": (first_until - timedelta(microseconds=1)).isoformat()}
    )
    assert then.status_code == 200, then.text
    assert then.json()["exists"] is True and _titles(then.json()["items"]) == ["A", "B", "A"]
    assert then.json()["certain"] is False  # the earliest version kept may have begun after that moment
    now = admin.get(f"{TM}/playlists/{mix}/at", params={"date": date.today().isoformat()}).json()
    assert _titles(now["items"]) == ["A", "A", "C"] and now["version"]["kind"] == "current"
    before = admin.get(f"{TM}/playlists/{mix}/at", params={"date": "2001-01-01"}).json()
    assert before["exists"] is False and before["reason"] == "not_created"
    assert admin.get(f"{TM}/playlists/{mix}/at").status_code == 422

    removed = admin.get(f"{TM}/playlists/{mix}/removed").json()
    assert _titles(removed["items"]) == ["B"] and removed["items"][0]["evidence"]["in_playlist_now"] is False
    assert [(s["added"], s["removed"]) for s in removed["steps"]] == [(0, 1), (1, 0)]  # newest first

    # saved as a new private playlist; the original is untouched
    saved = admin.post(f"{TM}/playlists/{mix}/versions/{first['id']}/save", json={})
    assert saved.status_code == 201, saved.text
    copy = saved.json()
    assert copy["name"].startswith("Mix (as of ") and copy["entries"] == 3 and copy["slots"] == 0
    rows = list(db.scalars(select(PlaylistEntry.track_id).where(PlaylistEntry.playlist_id == uuid.UUID(
        copy["playlist_id"])).order_by(PlaylistEntry.position)))  # fmt: skip
    assert rows == [t["A"], t["B"], t["A"]]
    original = list(db.scalars(select(PlaylistEntry.track_id).where(PlaylistEntry.playlist_id == uuid.UUID(mix))
                               .order_by(PlaylistEntry.position)))  # fmt: skip
    assert original == [t["A"], t["A"], t["C"]]
    named = admin.post(f"{TM}/playlists/{mix}/versions/{second['id']}/save", json={"name": "Old mix"}).json()
    assert named["name"] == "Old mix" and named["entries"] == 4


def test_gone_tracks_become_slots_and_deleted_playlists_come_from_the_recycle_bin(setup: dict[str, Any],
                                                                                  db: Session) -> None:  # fmt: skip
    admin: ApiClient = setup["admin"]
    t = setup["t"]
    mix = _create(admin, "Road trip", [t["A"], t["D"]])
    assert admin.patch(f"{API}/playlists/{mix}", json={"name": "Road trip 2"}).status_code == 200
    first = _versions(admin, mix)["versions"][1]
    # D is deleted for good since (its slot keeps its name): the version shows it as a reference
    from sonara.services.vault import recycle_purge

    recycle_purge.fill_snapshots(db, [t["D"]])
    db.execute(update(PlaylistEntry).where(PlaylistEntry.track_id == t["D"]).values(track_id=None))
    db.execute(Track.__table__.delete().where(Track.id == t["D"]))
    db.commit()
    items = admin.get(f"{TM}/playlists/{mix}/versions/{first['id']}/items").json()["items"]
    assert _titles(items) == ["A", "D"]
    assert items[1]["kind"] == "owned_then" and items[1]["reference"]["reason"] == "deleted"
    saved = admin.post(f"{TM}/playlists/{mix}/versions/{first['id']}/save", json={}).json()
    assert saved["entries"] == 2 and saved["slots"] == 1
    slot = db.scalar(select(PlaylistEntry).where(PlaylistEntry.playlist_id == uuid.UUID(saved["playlist_id"]),
                                                 PlaylistEntry.track_id.is_(None)))  # fmt: skip
    assert slot is not None and slot.title_snapshot == "D"

    assert admin.delete(f"{API}/playlists/{mix}").status_code == 204
    listed = admin.get(f"{TM}/playlists").json()
    assert [p["id"] for p in listed["deleted"]] == [mix] and listed["deleted"][0]["versions"] == 1
    body = _versions(admin, mix)
    assert body["playlist"]["deleted"] is True and body["versions"][0]["kind"] == "deleted"
    assert body["versions"][0]["entries"] == 2 and body["versions"][0]["name"] == "Road trip 2"
    gone = admin.get(
        f"{TM}/playlists/{mix}/at", params={"date": (date.today() + timedelta(days=2)).isoformat()}
    )
    assert gone.json()["exists"] is False and gone.json()["reason"] == "deleted"
    # the version from before the deletion still answers, and can be saved again
    assert admin.post(f"{TM}/playlists/{mix}/versions/{first['id']}/save", json={}).status_code == 201


def test_privacy_permissions_and_api_keys(setup: dict[str, Any], db: Session) -> None:
    admin: ApiClient = setup["admin"]
    t = setup["t"]
    mix = _create(admin, "Mine", [t["A"]])
    assert admin.patch(f"{API}/playlists/{mix}", json={"name": "Mine 2"}).status_code == 200
    revision = _versions(admin, mix)["versions"][1]["id"]
    make_user(db, "other", tz=WEST)
    other = login(TestClient(setup["client"].app, base_url="http://testserver"), "other", PASSWORD)
    assert other.get(f"{TM}/playlists").json()["items"] == []
    for path in (f"/playlists/{mix}/versions", f"/playlists/{mix}/versions/{revision}/items",
                 f"/playlists/{mix}/removed"):  # fmt: skip
        assert other.get(f"{TM}{path}").status_code == 404, path
    assert other.post(f"{TM}/playlists/{mix}/versions/{revision}/save", json={}).status_code == 404
    # another playlist's id with this version: 404 too
    theirs = _create(other, "Theirs", [t["B"]])
    assert admin.get(f"{TM}/playlists/{theirs}/versions").status_code == 404
    assert admin.get(f"{TM}/playlists/{uuid.uuid4()}/versions/{revision}/items").status_code == 404
    # vault.use is needed (the restricted role doesn't have it)
    make_user(db, "kid", role="restricted", tz=WEST)
    kid = login(TestClient(setup["client"].app, base_url="http://testserver"), "kid", PASSWORD)
    assert kid.get(f"{TM}/playlists").status_code == 403
    # API keys can't reach playlist versions or recovery points (as /vault), but read the approximation
    assert api_keys.needed_scope("GET", f"{TM}/playlists") is None
    assert api_keys.needed_scope("GET", f"{TM}/playlists/{mix}/versions") is None
    assert api_keys.needed_scope("GET", f"{TM}/library/points") is None
    assert api_keys.needed_scope("GET", f"{TM}/library/around") == "statistics:read"
    assert api_keys.needed_scope("GET", f"{TM}/rewind") == "statistics:read"


def test_restricted_tracks_are_hidden_and_counted(setup: dict[str, Any], db: Session) -> None:
    t = setup["t"]
    make_user(db, "teen", tz=WEST, hide_explicit=True)
    teen = login(TestClient(setup["client"].app, base_url="http://testserver"), "teen", PASSWORD)
    db.execute(update(Track).where(Track.id == t["B"]).values(explicit=True))
    db.commit()
    mix = _create(teen, "Teen mix", [t["A"], t["C"]])
    teen_user = db.scalar(select(User).where(User.username == "teen"))
    assert teen_user is not None
    # an explicit track got into an earlier version (added before the restriction, say)
    playlist = db.get(Playlist, uuid.UUID(mix))
    assert playlist is not None
    db.add(PlaylistEntry(playlist_id=playlist.id, track_id=t["B"], position="zz", added_by_id=teen_user.id))
    db.commit()
    assert teen.patch(f"{API}/playlists/{mix}", json={"name": "Teen mix 2"}).status_code == 200
    first = _versions(teen, mix)["versions"][1]
    items = teen.get(f"{TM}/playlists/{mix}/versions/{first['id']}/items").json()
    assert _titles(items["items"]) == ["A", "C"] and items["hidden"] == 1
    assert items["warnings"][0]["code"] == "restricted_hidden"
    saved = teen.post(f"{TM}/playlists/{mix}/versions/{first['id']}/save", json={}).json()
    assert saved["entries"] == 2 and saved["hidden"] == 1


def test_playlist_creation_markers(setup: dict[str, Any], db: Session) -> None:
    from sonara.services.timemachine import history, playlists

    admin: ApiClient = setup["admin"]
    t = setup["t"]
    first = _create(admin, "Solo", [t["A"]])
    owner: User = setup["owner"]
    sc = history.scope(db, owner)
    today = sc.today
    markers = playlists._created_markers(db, owner, sc, today - timedelta(days=1), today + timedelta(days=1))
    assert [(m.kind, m.label, m.id, m.count) for m in markers] == [
        ("playlist_created", "Solo created", first, 1)
    ]
    _create(admin, "Duo", [t["B"]])
    markers = playlists._created_markers(db, owner, sc, today - timedelta(days=1), today + timedelta(days=1))
    assert [(m.label, m.id, m.count) for m in markers] == [("2 playlists created", None, 2)]
    old = playlists._created_markers(db, owner, sc, date(2001, 1, 1), date(2001, 12, 31))
    assert old == []
