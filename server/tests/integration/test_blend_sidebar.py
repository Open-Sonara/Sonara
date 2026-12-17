"""Sonara Blend (Phase 42): Blends in "Your Library", recently played, destinations and search (decisions §16)."""

from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import Session

from sonara.models import Blend, User
from sonara.services import workspace
from sonara.services.blend import service
from tests import blend_helpers as h
from tests.helpers import ApiClient, complete_setup, login


@pytest.fixture(autouse=True)
def _foundation_only(monkeypatch: pytest.MonkeyPatch) -> None:
    h.foundation_only(monkeypatch)


@pytest.fixture
def two(client: TestClient, app: Any, db: Session) -> dict[str, Any]:
    admin = complete_setup(client)
    ana, ben = h.make_user(db, "ana"), h.make_user(db, "ben")
    blend = h.make_blend(db, ana, ben, name="Road trip")
    return {"admin": admin, "ana": ana, "ben": ben, "blend": blend, "key": f"blend:{blend.id}",
            "a": login(TestClient(app), "ana", h.PASSWORD), "b": login(TestClient(app), "ben", h.PASSWORD)}  # fmt: skip


def _keys(api: ApiClient, **params: Any) -> list[str]:
    response = api.get("/api/v1/me/library", params=params)
    assert response.status_code == 200, response.text
    return [i["key"] for i in response.json()["items"]]


def _move(api: ApiClient, **body: Any) -> int:
    return int(api.post("/api/v1/me/library/move", json=body).status_code)


def test_blends_are_in_everyones_library(two: dict[str, Any], db: Session) -> None:
    a, b, key = two["a"], two["b"], two["key"]
    (item,) = [i for i in a.get("/api/v1/me/library").json()["items"] if i["key"] == key]
    assert (item["kind"], item["title"], item["subtitle"]) == ("blend", "Road trip", "Blend · 2 participants")
    assert {"pin", "move", "remove", "open"} == set(item["actions"]) and key not in _keys(two["admin"])
    h.snapshot(db, two["blend"], [h.entry(h.song(db, "Highway"))])
    (item,) = [i for i in a.get("/api/v1/me/library").json()["items"] if i["key"] == key]
    assert {"play", "shuffle"} <= set(item["actions"])  # nothing to play before
    assert key in _keys(a, filter="playlists") and key not in _keys(a, filter="albums")

    # each person has folders of their own
    folder = a.post("/api/v1/playlist-folders", json={"name": "Friends"}).json()["id"]
    playlist = a.post("/api/v1/playlists", json={"name": "Mine"}).json()["id"]
    assert (
        _move(a, key=key, folder_id=folder) == 204
        and _move(a, key=f"playlist:{playlist}", folder_id=folder) == 204
    )
    found = {i["key"]: i["folder_id"] for i in a.get("/api/v1/me/library").json()["items"]}
    assert found[key] == folder and key in _keys(a, filter="folders")
    assert key not in _keys(b, filter="folders")
    assert _move(b, key=key, folder_id=folder) == 404  # someone else's folder
    assert _move(a, key=key, before=f"playlist:{playlist}") == 204
    order = _keys(a)
    assert order.index(key) < order.index(f"playlist:{playlist}")
    assert a.delete(f"/api/v1/playlist-folders/{folder}").status_code in (200, 204)
    assert {i["key"]: i["folder_id"] for i in a.get("/api/v1/me/library").json()["items"]}[key] is None

    # pinned, taken out of the sidebar (they stay in the Blend) and shown again
    assert a.put("/api/v1/me/library/pins", params={"key": key}).status_code == 204
    assert a.delete("/api/v1/me/library/items", params={"key": key}).status_code == 204
    assert key not in _keys(a) and key in _keys(b)
    page = f"/api/v1/blends/{two['blend'].id}"
    assert a.get(page).json()["me"]["in_library"] is False and b.get(page).json()["me"]["in_library"] is True
    assert h.member(db, two["blend"], two["ana"]).status == "active"
    assert a.put("/api/v1/me/library/items", params={"key": key}).status_code == 204
    assert key in _keys(a) and a.get(page).json()["me"]["in_library"] is True
    assert two["admin"].put("/api/v1/me/library/items", params={"key": key}).status_code == 404


def test_what_leaves_the_sidebar(two: dict[str, Any], db: Session) -> None:
    a, b, key, blend = two["a"], two["b"], two["key"], two["blend"]
    for api in (a, b):
        assert api.put("/api/v1/me/library/pins", params={"key": key}).status_code == 204
    h.leave(db, blend, two["ben"])
    assert key not in _keys(b) and key in _keys(a)
    service.archive(db, blend, actor=two["ana"])
    db.commit()
    assert key not in _keys(a)  # archived ones are on the Blends page
    service.restore(db, blend, actor=two["ana"])
    db.commit()
    assert key in _keys(a)
    h.set_settings(db, enabled=False)
    assert key not in _keys(a)
    h.set_settings(db, enabled=True)
    service.delete(db, blend, actor=two["ana"])
    db.commit()
    assert key not in _keys(a)
    assert workspace.forget(db, key) == 0  # nothing is left behind


def test_recently_played_and_destinations(two: dict[str, Any], db: Session) -> None:
    a, b = two["a"], two["b"]
    track = h.song(db, "One")
    h.plays(db, two["ana"], track, 2, blend=two["blend"])
    recent = a.get("/api/v1/me/library/recent").json()["items"]
    assert [(i["key"], i["title"]) for i in recent] == [(two["key"], "Road trip")]
    assert b.get("/api/v1/me/library/recent").json()["items"] == []
    (item,) = [i for i in a.get("/api/v1/me/library").json()["items"] if i["key"] == two["key"]]
    assert item["play_count"] == 2 and item["last_played_at"]
    ids = [d["id"] for d in a.get("/api/v1/me/library/destinations").json()["items"]]
    assert "blends" in ids
    h.set_settings(db, enabled=False)
    assert "blends" not in [d["id"] for d in a.get("/api/v1/me/library/destinations").json()["items"]]
    assert a.get("/api/v1/me/library/recent").json()["items"] == []


def test_search_finds_ones_own_blends(two: dict[str, Any], db: Session) -> None:
    def blends(api: ApiClient) -> list[dict[str, Any]]:
        response = api.get("/api/v1/search/extras", params={"q": "road"})
        assert response.status_code == 200, response.text
        return list(response.json()["blends"])

    assert [(b["id"], b["name"], b["kind"]) for b in blends(two["a"])] == [
        (str(two["blend"].id), "Road trip", "group")]  # fmt: skip
    assert blends(two["admin"]) == []
    h.set_settings(db, enabled=False)
    assert blends(two["a"]) == []


def test_keys(db: Session) -> None:
    owner: User = h.make_user(db, "ana")
    blend: Blend = h.make_blend(db, owner)
    assert workspace.check_key(f"blend:{blend.id}") == f"blend:{blend.id}"
