"""Sonara Collections (Phase 35) foundation: the collection core over the API — permissions, scopes and access,
definitions, the state machine, deleting without touching media, history, pagination, and parts not built yet."""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import (
    Album,
    Artist,
    Collection,
    CollectionHistory,
    CollectionRequirement,
    CollectionShare,
    Track,
    User,
)
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
BASE = "/api/v1/collections"


@pytest.fixture
def people(app: Any, client: TestClient) -> dict[str, Any]:
    admin = complete_setup(client)
    ids = {}
    for name, role in (("sam", "user"), ("ivy", "user"), ("lea", "library_manager"), ("kid", "restricted")):
        r = admin.post("/api/v1/users", json={"username": name, "password": f"{name}-password-1",
                                              "display_name": name.title(), "roles": [role]})  # fmt: skip
        assert r.status_code == 201, r.text
        ids[name] = r.json()["id"]
    return {"admin": admin, "ids": ids}


def _as(app: Any, name: str) -> tuple[TestClient, ApiClient]:
    c = TestClient(app, base_url="http://testserver")
    c.__enter__()
    return c, login(c, name, f"{name}-password-1")


def _artist(db: Session, name: str = "Band") -> Artist:
    artist = Artist(name=name, sort_name=name, name_normalized=name.lower())
    db.add(artist)
    db.commit()
    return artist


def test_create_list_get_update_and_states(app: Any, people: dict[str, Any], db: Session) -> None:
    artist = _artist(db)
    sam_c, sam = _as(app, "sam")
    try:
        r = sam.post(BASE, json={"kind": "artist", "name": "  Band, all of it ", "definition": {
            "artist_id": str(artist.id), "release_types": ["album", "ep", "album"]}})  # fmt: skip
        assert r.status_code == 201, r.text
        body = r.json()
        assert body["name"] == "Band, all of it" and body["scope"] == "personal" and body["access"] == "owner"
        assert (
            body["state"] == "active"
            and body["monitoring"] == "disabled"
            and body["acquisition_mode"] == "disabled"
        )
        assert body["artist_id"] == str(artist.id) and body["definition"]["release_types"] == ["album", "ep"]
        # nothing eligible yet: completeness is "not applicable", never 100 %
        assert body["stats"]["completion"] is None and body["stats"]["eligible"] == 0
        assert body["owner_name"] == "Sam"
        cid = body["id"]

        assert sam.get(f"{BASE}/{cid}").json()["id"] == cid
        page = sam.get(BASE).json()
        assert [c["id"] for c in page["items"]] == [cid] and page["next_cursor"] is None

        r = sam.patch(
            f"{BASE}/{cid}", json={"name": "Band studio albums", "description": "Only studio albums"}
        )
        assert r.status_code == 200 and r.json()["name"] == "Band studio albums"
        assert r.json()["description"] == "Only studio albums"

        assert sam.post(f"{BASE}/{cid}/pause").json()["state"] == "paused"
        assert sam.post(f"{BASE}/{cid}/resume").json()["state"] == "active"
        assert sam.post(f"{BASE}/{cid}/archive").json()["state"] == "archived"
        # archived collections leave the default list and can't be changed until restored
        assert sam.get(BASE).json()["items"] == []
        assert [c["id"] for c in sam.get(BASE, params={"state": "archived"}).json()["items"]] == [cid]
        r = sam.patch(f"{BASE}/{cid}", json={"name": "Nope"})
        assert r.status_code == 409
        assert sam.post(f"{BASE}/{cid}/resume").status_code == 409  # archived → resume isn't a thing
        assert sam.post(f"{BASE}/{cid}/restore").json()["state"] == "active"

        actions = list(db.scalars(select(CollectionHistory.action).where(CollectionHistory.collection_id == uuid.UUID(cid))
                                  .order_by(CollectionHistory.created_at)))  # fmt: skip
        assert actions == ["created", "updated", "paused", "resumed", "archived", "restored"]
    finally:
        sam_c.__exit__(None, None, None)


def test_permissions_and_private_collections(app: Any, people: dict[str, Any], db: Session) -> None:
    sam_c, sam = _as(app, "sam")
    lea_c, lea = _as(app, "lea")
    kid_c, kid = _as(app, "kid")
    try:
        # restricted users don't hold collections.use
        assert kid.get(BASE).status_code == 403
        assert kid.post(BASE, json={"kind": "custom", "name": "X"}).status_code == 403
        cid = sam.post(BASE, json={"kind": "custom", "name": "Mine"}).json()["id"]
        # personal collections stay private, managers included
        assert lea.get(f"{BASE}/{cid}").status_code == 404
        assert people["admin"].get(f"{BASE}/{cid}").status_code == 404
        assert lea.get(BASE).json()["items"] == []
        # system collections: managers create them, everyone with collections.use views them read-only
        assert sam.post(BASE, json={"kind": "custom", "name": "Server", "scope": "system"}).status_code == 403
        r = lea.post(BASE, json={"kind": "custom", "name": "Server picks", "scope": "system"})
        assert r.status_code == 201 and r.json()["owner_id"] is None and r.json()["access"] == "manage"
        sid = r.json()["id"]
        seen = sam.get(f"{BASE}/{sid}").json()
        assert seen["access"] == "view" and seen["owner_name"] is None
        assert sam.patch(f"{BASE}/{sid}", json={"name": "Mine now"}).status_code == 403
        assert sam.delete(f"{BASE}/{sid}").status_code == 403
        assert sorted(c["name"] for c in sam.get(BASE).json()["items"]) == ["Mine", "Server picks"]
        assert [c["name"] for c in sam.get(BASE, params={"scope": "mine"}).json()["items"]] == ["Mine"]
        assert [c["name"] for c in sam.get(BASE, params={"scope": "system"}).json()["items"]] == [
            "Server picks"
        ]
    finally:
        for c in (sam_c, lea_c, kid_c):
            c.__exit__(None, None, None)


def test_shared_read_only_and_collaborative(app: Any, people: dict[str, Any], db: Session) -> None:
    ids = people["ids"]
    sam_c, sam = _as(app, "sam")
    ivy_c, ivy = _as(app, "ivy")
    lea_c, lea = _as(app, "lea")
    try:
        cid = uuid.UUID(sam.post(BASE, json={"kind": "custom", "name": "Road trip"}).json()["id"])
        # the sharing API is B5's: shares are rows, as it will write them
        collection = db.get(Collection, cid)
        assert collection is not None
        collection.scope = "shared"
        db.add(CollectionShare(collection_id=cid, user_id=uuid.UUID(ids["ivy"]), access="view"))
        db.commit()
        got = ivy.get(f"{BASE}/{cid}").json()
        assert got["access"] == "view" and got["scope"] == "shared"
        assert ivy.patch(f"{BASE}/{cid}", json={"name": "Hijacked"}).status_code == 403
        assert ivy.post(f"{BASE}/{cid}/archive").status_code == 403
        # managers manage shared collections
        assert lea.get(f"{BASE}/{cid}").json()["access"] == "manage"

        share = db.scalar(select(CollectionShare).where(CollectionShare.collection_id == cid))
        assert share is not None
        share.access = "edit"
        db.commit()
        r = ivy.patch(f"{BASE}/{cid}", json={"name": "Road trip 2026"})
        assert r.status_code == 200 and r.json()["access"] == "edit"
        # collaborators change the definition, not monitoring, acquisition, sharing or the collection's existence
        assert ivy.patch(f"{BASE}/{cid}", json={"monitoring": "manual"}).status_code == 403
        assert ivy.patch(f"{BASE}/{cid}", json={"acquisition_mode": "auto"}).status_code == 403
        assert ivy.delete(f"{BASE}/{cid}").status_code == 403
        # a role share reaches everyone with the role
        db.add(CollectionShare(collection_id=cid, role_code="library_manager", access="view"))
        db.commit()
        assert lea.get(f"{BASE}/{cid}").json()["access"] == "manage"
    finally:
        for c in (sam_c, ivy_c, lea_c):
            c.__exit__(None, None, None)


def test_delete_keeps_media_and_history(app: Any, people: dict[str, Any], db: Session) -> None:
    artist = _artist(db)
    album = Album(title="One", title_normalized="one", album_artist_id=artist.id)
    db.add(album)
    db.flush()
    track = Track(title="Alpha", title_normalized="alpha", album_id=album.id, search_text="alpha")
    db.add(track)
    db.commit()
    admin: ApiClient = people["admin"]
    r = admin.post(BASE, json={"kind": "release", "name": "One", "definition": {"album_id": str(album.id)}})
    assert r.status_code == 201 and r.json()["album_id"] == str(album.id)
    cid = uuid.UUID(r.json()["id"])
    db.add(CollectionRequirement(collection_id=cid, requirement_key=f"track:{track.id}", identity_key=f"track:{track.id}",
                                 kind="recording", track_id=track.id, satisfied_track_id=track.id,
                                 satisfaction="owned", source="user"))  # fmt: skip
    db.commit()
    r = admin.delete(f"{BASE}/{cid}")
    assert r.status_code == 200, r.text
    assert r.json() == {"id": str(cid), "name": "One", "requirements_removed": 1, "media_removed": 0}
    db.expire_all()
    assert db.get(Collection, cid) is None
    assert db.get(Track, track.id) is not None and db.get(Album, album.id) is not None
    assert db.scalar(select(func.count()).select_from(CollectionRequirement)) == 0
    # history stays, unlinked, with the name
    rows = list(db.scalars(select(CollectionHistory).order_by(CollectionHistory.created_at)))
    assert [r.action for r in rows] == ["created", "deleted"]
    assert all(r.collection_id is None for r in rows) and rows[-1].details["name"] == "One"
    assert admin.get(f"{BASE}/{cid}").status_code == 404


def test_definitions_are_validated(app: Any, people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    assert admin.post(BASE, json={"kind": "galaxy", "name": "X"}).status_code == 422
    r = admin.post(BASE, json={"kind": "artist", "name": "X", "definition": {}})
    assert r.status_code == 422 and "definition" in r.json()["error"]["details"]["fields"]
    r = admin.post(BASE, json={"kind": "artist", "name": "X", "definition": {"artist_id": str(uuid.uuid4())}})
    assert r.status_code == 404
    r = admin.post(BASE, json={"kind": "artist", "name": "X", "definition": {
        "musicbrainz_artist_id": str(uuid.uuid4()), "release_types": ["album", "symphony"]}})  # fmt: skip
    assert r.status_code == 422
    r = admin.post(BASE, json={"kind": "custom", "name": "X", "definition": {"unknown": 1}})
    assert r.status_code == 422
    # module kinds wait for a manifest section
    r = admin.post(BASE, json={"kind": "module:io.example.mod:set", "name": "X"})
    assert r.status_code == 501 and r.json()["error"]["code"] == "not_supported"
    r = admin.post(BASE, json={"kind": "dynamic", "name": "Lossless", "definition": {
        "rules": {"match": "all", "rules": [{"field": "lossless", "op": "eq", "value": True}]}}})  # fmt: skip
    assert r.status_code == 201, r.text
    assert r.json()["definition"]["rules"]["rules"][0]["field"] == "lossless"
    # an artist known only from MusicBrainz is fine (no library row)
    mbid = str(uuid.uuid4())
    r = admin.post(
        BASE, json={"kind": "artist", "name": "Elsewhere", "definition": {"musicbrainz_artist_id": mbid}}
    )
    assert r.status_code == 201 and r.json()["artist_id"] is None


def test_turned_off_limits_and_modes(app: Any, people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    cid = admin.post(BASE, json={"kind": "custom", "name": "Before"}).json()["id"]
    settings = admin.get("/api/v1/settings/collections").json()
    assert settings["enabled"] is True and settings["monitoring_enabled"] is False
    assert settings["auto_acquire_enabled"] is False and settings["enrollment_enabled"] is False
    assert (
        admin.put(
            "/api/v1/settings/collections", json={**settings, "max_collections_per_user": 2}
        ).status_code
        == 200
    )
    assert admin.post(BASE, json={"kind": "custom", "name": "Two"}).status_code == 201
    r = admin.post(BASE, json={"kind": "custom", "name": "Three"})
    assert r.status_code == 409 and r.json()["error"]["details"]["limit"] == "max_collections_per_user"
    assert admin.put("/api/v1/settings/collections", json={**settings, "enabled": False}).status_code == 200
    r = admin.post(BASE, json={"kind": "custom", "name": "Off"})
    assert r.status_code == 409 and r.json()["error"]["code"] == "collections_disabled"
    assert admin.get(f"{BASE}/{cid}").status_code == 200  # existing collections stay readable
    assert admin.get(f"{BASE}/config").json()["enabled"] is False
    assert admin.put("/api/v1/settings/collections", json=settings).status_code == 200
    # monitoring and acquisition modes are checked by their builders' services: monitoring is off by default and
    # automatic acquisition needs the server switch
    r = admin.patch(f"{BASE}/{cid}", json={"monitoring": "full"})
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "monitoring_disabled"
    r = admin.patch(f"{BASE}/{cid}", json={"acquisition_mode": "auto"})
    assert r.status_code == 409 and r.json()["error"]["details"]["reason"] == "auto_acquire_disabled"
    assert admin.get(f"{BASE}/{cid}").json()["monitoring"] == "disabled"


def test_pagination_and_sorting(app: Any, people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    for name in ("delta", "Alpha", "charlie", "Bravo", "echo"):
        assert admin.post(BASE, json={"kind": "custom", "name": name}).status_code == 201
    names: list[str] = []
    cursor = None
    while True:
        params: dict[str, Any] = {"limit": 2}
        if cursor:
            params["cursor"] = cursor
        page = admin.get(BASE, params=params).json()
        names += [c["name"] for c in page["items"]]
        cursor = page["next_cursor"]
        if not cursor:
            break
    assert names == ["Alpha", "Bravo", "charlie", "delta", "echo"]
    # completion: lowest first, not-applicable last
    owner = db.scalar(select(User).where(User.username == "admin"))
    assert owner is not None
    for name, eligible, satisfied in (("Alpha", 10, 9), ("Bravo", 4, 1), ("charlie", 2, 2)):
        row = db.scalar(select(Collection).where(Collection.name == name))
        assert row is not None
        row.eligible_count, row.satisfied_count = eligible, satisfied
    db.commit()
    first = admin.get(BASE, params={"sort": "completion", "limit": 2}).json()
    rest = admin.get(BASE, params={"sort": "completion", "limit": 10, "cursor": first["next_cursor"]}).json()
    ordered = [c["name"] for c in first["items"] + rest["items"]]
    assert ordered[:3] == ["Bravo", "Alpha", "charlie"] and sorted(ordered[3:]) == ["delta", "echo"]
    assert first["items"][0]["stats"]["completion"] == 25.0
    assert admin.get(BASE, params={"q": "char"}).json()["items"][0]["name"] == "charlie"
    assert admin.get(BASE, params={"cursor": "not-a-cursor"}).status_code == 400


def test_every_part_is_built(app: Any, people: dict[str, Any], db: Session) -> None:
    admin: ApiClient = people["admin"]
    cid = admin.post(BASE, json={"kind": "custom", "name": "Later"}).json()["id"]
    for method, path in (("get", f"{BASE}/{cid}/requirements"), ("get", f"{BASE}/{cid}/statistics"),
                         ("get", f"{BASE}/{cid}/history"), ("get", f"{BASE}/{cid}/missing"),
                         ("get", f"{BASE}/{cid}/listen"), ("get", f"{BASE}/{cid}/matrix"),
                         ("get", "/api/v1/library/missing-recordings"), ("get", "/api/v1/collection-profiles"),
                         ("get", "/api/v1/collections/overview")):  # fmt: skip
        r = getattr(admin, method)(path)
        assert r.status_code == 200, (path, r.status_code, r.text)
    # reading them writes nothing
    assert db.scalar(select(func.count()).select_from(CollectionRequirement)) == 0


def test_jobs_api(
    app: Any, people: dict[str, Any], db: Session, dispatched: list[tuple[str, dict[str, Any]]]
) -> None:
    from sonara.services.collections import jobs

    admin: ApiClient = people["admin"]
    cid = uuid.UUID(admin.post(BASE, json={"kind": "custom", "name": "Jobs"}).json()["id"])
    owner = db.scalar(select(User).where(User.username == "admin"))
    collection = db.get(Collection, cid)
    assert owner is not None and collection is not None
    job, created = jobs.create(db, "report", collection=collection, user=owner, job_key=f"report:{cid}")
    db.commit()
    assert created and ("collections.job", {"job_id": str(job.id)}) in dispatched
    got = admin.get(f"/api/v1/collection-jobs/{job.id}").json()
    assert got["state"] == "queued" and got["kind"] == "report"
    listed = admin.get(f"{BASE}/{cid}/jobs").json()["items"]
    # newest first: this report, then the scan creating the collection queued (requirements.on_definition_changed)
    assert (listed[0]["id"], listed[0]["kind"]) == (str(job.id), "report")
    assert [j["kind"] for j in listed] == ["report", "scan"]
    sam_c, sam = _as(app, "sam")
    try:
        assert sam.get(f"/api/v1/collection-jobs/{job.id}").status_code == 404
    finally:
        sam_c.__exit__(None, None, None)
    assert admin.post(f"/api/v1/collection-jobs/{job.id}/cancel").json()["state"] == "cancelled"
    assert admin.post(f"/api/v1/collection-jobs/{job.id}/cancel").status_code == 409
