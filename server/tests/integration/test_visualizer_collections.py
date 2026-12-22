"""Sonara Visualizer (Phase 44), collections: presets that take turns, what of them can be shown to whom, files, and the one a
person rotates through."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import VisualizerCollection, VisualizerPreset
from sonara.services.visualizer import catalog, collection_files, collections, refs, registry
from tests import visualizer_helpers as v
from tests.helpers import complete_setup
from tests.visualizer_helpers import API, document

pytestmark = pytest.mark.integration
URL = f"{API}/collections"


class World:
    def __init__(self, app: Any, client: TestClient, db: Session) -> None:
        self.app, self.db = app, db
        self.admin = complete_setup(client)
        self.users = {n: v.make_user(db, n) for n in ("ana", "ben")}
        self.ana, self.ben = (v.as_user(app, n) for n in ("ana", "ben"))

    def preset(self, name: str, who: str = "ana", **more: Any) -> str:
        return refs.to_row(v.make_preset(self.db, self.users[who], name, **more).id)


@pytest.fixture
def world(app: Any, client: TestClient, db: Session) -> World:
    return World(app, client, db)


def _ok(answer: Any, status: int = 200) -> Any:
    assert answer.status_code == status, answer.text
    return answer.json() if answer.content else None


def _fails(answer: Any, status: int, code: str) -> dict[str, Any]:
    assert answer.status_code == status, answer.text
    error: dict[str, Any] = answer.json()["error"]
    assert error["code"] == code, error
    return error


def _items(*names: str) -> list[dict[str, Any]]:
    return [{"ref": name} for name in names]


def _make(api: Any, *names: str, name: str = "Evening", **config: Any) -> dict[str, Any]:
    made: dict[str, Any] = _ok(
        api.post(URL, json={"name": name, "config": {"items": _items(*names), **config}}), 201
    )
    return made


# --- making and changing ----------------------------------------------------------------------------------------------------


def test_a_collection_from_start_to_end(world: World) -> None:
    first, second = catalog.default_ref(), world.preset("Night")
    made = _make(world.ana, first, second, switch={"on": "time", "seconds": 30})
    assert (
        made["count"] == 2 and made["order"] == "sequential" and made["version"] == 1 and made["mine"] is True
    )
    assert made["switch"] == {"on": "time", "seconds": 30, "beats": 64} and made["origin"] == "own"
    assert [p["ref"] for p in made["previews"]] == [first, second] and made["missing"] == []
    assert made["presets"][second]["name"] == "Night" and made["package"] is None and made["changes"] == []
    url = f"{URL}/{made['id']}"
    config = {**made["config"], "order": "weighted", "items": [{"ref": second, "weight": 5}, {"ref": first}]}
    with pytest.MonkeyPatch.context() as patch, v.recorded_events(patch) as seen:
        saved = _ok(world.ana.patch(url, json={"version": 1, "name": " Late  evening ", "config": config}))
    assert saved["name"] == "Late evening" and saved["version"] == 2 and saved["order"] == "weighted"
    assert saved["config"]["items"] == [{"ref": second, "weight": 5}, {"ref": first, "weight": 1}]
    told = [e for e in seen.realtime if "visualizer" in json.dumps(e, default=str)]
    assert told and "Late evening" not in json.dumps(told, default=str)
    error = _fails(world.ana.patch(url, json={"version": 1, "name": "x"}), 409, "conflict")
    assert error["details"] == {"current_version": 2, "reason": "version"}
    assert [c["name"] for c in _ok(world.ana.get(URL))["items"]] == ["Late evening"]
    _ok(world.ana.delete(url), 204)
    _fails(world.ana.get(url), 404, "not_found")
    assert world.db.scalar(select(func.count()).select_from(VisualizerPreset)) == 1


@pytest.mark.parametrize(
    ("config", "where"),
    [
        ({"items": "all"}, "config.items"),
        ({"items": [{"ref": "winamp:geiss"}]}, "config.items.0.ref"),
        ({"items": [{"ref": "builtin:nobody-made-this"}]}, "config.items.0.ref"),
        ({"items": [{"ref": f"preset:{uuid.uuid4()}"}]}, "config.items.0.ref"),
        ({"items": [{"ref": "builtin:x", "weight": 0}]}, "config.items.0.weight"),
        ({"items": [{"ref": "builtin:x"}, {"ref": "builtin:x"}]}, "config.items"),
        ({"items": [{"ref": f"builtin:x{n}"} for n in range(201)]}, "config.items"),
        ({"order": "by mood"}, "config.order"),
        ({"switch": {"on": "time", "seconds": 1}}, "config.switch.seconds"),
        ({"transition": {"type": "teleport"}}, "config.transition.type"),
        ({"devices": [str(uuid.uuid4())]}, "config.devices"),
        ({"themes": ["io.github.nobody.theme"]}, "config.themes"),
        ({"device_types": ["fridge"]}, "config.device_types.0"),
        ({"surprise": True}, "config.surprise"),
    ],
)
def test_what_a_collection_cant_be(world: World, config: dict[str, Any], where: str) -> None:
    error = _fails(world.ana.post(URL, json={"name": "Evening", "config": config}), 422, "validation_error")
    assert where in error["details"]["fields"], error


def test_names_and_limits(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    _fails(world.ana.post(URL, json={"name": "   "}), 422, "validation_error")
    _fails(world.ana.post(URL, json={"name": "x" * 101}), 422, "validation_error")
    monkeypatch.setattr(collections, "MAX", 1)
    made = _make(world.ana)
    assert made["count"] == 0
    error = _fails(world.ana.post(URL, json={"name": "Two"}), 409, "conflict")
    assert error["details"] == {"limit": 1, "reason": "limit"}
    _fails(world.ana.post(f"{URL}/{made['id']}/copy"), 409, "conflict")


def test_the_list_in_pages(world: World) -> None:
    for n in range(5):
        _make(world.ana, name=f"Number {n}")
    _ok(
        world.ben.patch(
            f"{URL}/{_make(world.ben, name='Theirs')['id']}", json={"version": 1, "visibility": "server"}
        )
    )
    names = [c["name"] for page in v.pages(world.ana, URL, limit=2) for c in page]
    assert names == ["Theirs", "Number 4", "Number 3", "Number 2", "Number 1", "Number 0"]
    assert [c["name"] for c in _ok(world.ana.get(URL, params={"origin": "shared"}))["items"]] == ["Theirs"]
    assert [
        c["name"] for c in _ok(world.ana.get(URL, params={"origin": "mine", "q": "NUMBER 3"}))["items"]
    ] == ["Number 3"]
    assert _ok(world.ana.get(URL, params={"q": "%"}))["items"] == []
    _fails(world.ana.get(URL, params={"cursor": "nonsense"}), 400, "bad_request")


# --- others -----------------------------------------------------------------------------------------------------------------


def test_a_shared_collection_shows_no_more_than_it_should(world: World) -> None:
    shared, private = world.preset("Seen", visibility="server"), world.preset("Diary")
    device = v.make_device(world.db, world.users["ana"], "Bedroom", "tv")
    made = _make(world.ana, shared, private, catalog.default_ref(), devices=[str(device.id)])
    url = f"{URL}/{made['id']}"
    for path in ("", "/resolved", "/export"):
        _fails(world.ben.get(url + path), 404, "not_found")
    saved = _ok(world.ana.patch(url, json={"version": 1, "visibility": "server"}))
    assert saved["hidden_from_others"] == [private]  # she's told that nobody else will see this one
    seen = _ok(world.ben.get(url))
    assert (
        seen["mine"] is False
        and seen["shared_by"]
        and seen["missing"] == [private]
        and seen["hidden_from_others"] == []
    )
    assert set(seen["presets"]) == {shared, catalog.default_ref()} and seen["devices"] == []
    assert "Diary" not in json.dumps(seen) and str(device.id) not in json.dumps(seen)
    found = _ok(world.ben.get(f"{url}/resolved"))
    assert [i["ref"] for i in found["items"]] == [shared, catalog.default_ref()]
    assert found["skipped"] == [{"ref": private, "name": None, "reason": "missing"}]
    file = world.ben.get(f"{url}/export").text
    assert "Diary" not in file and private not in file
    _fails(world.ben.patch(url, json={"version": 2, "name": "Mine"}), 409, "conflict")
    _fails(world.ben.delete(url), 409, "conflict")
    copy = _ok(world.ben.post(f"{url}/copy"), 201)
    assert copy["mine"] is True and copy["name"] == "Evening (copy)" and copy["visibility"] == "private"
    assert [i["ref"] for i in copy["config"]["items"]] == [shared, catalog.default_ref()] and copy[
        "origin"
    ] == "copy"


def test_a_guest_and_a_key(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    made = _make(world.ana, catalog.default_ref())
    key = v.api_key(world.ana, registry.SCOPE)
    with TestClient(world.app, base_url="http://testserver") as raw:
        for path in ("", f"/{made['id']}", f"/{made['id']}/resolved", f"/{made['id']}/export"):
            assert raw.get(URL + path, headers=key).status_code == 200, path
        assert raw.post(URL, headers=key, json={"name": "x"}).status_code == 403
        assert raw.delete(f"{URL}/{made['id']}", headers=key).status_code == 403
    guest = v.demo_guest(world.app, monkeypatch)
    theirs = _make(guest, catalog.default_ref())
    _fails(
        guest.patch(f"{URL}/{theirs['id']}", json={"version": 1, "visibility": "server"}),
        403,
        "demo_restricted",
    )
    file = guest.get(f"{URL}/{theirs['id']}/export").json()
    _fails(guest.post(f"{URL}/import", json={"collection": file}), 403, "demo_restricted")


# --- what can be shown ------------------------------------------------------------------------------------------------------


def _strong(world: World) -> str:
    """A preset with strong flashing."""
    value = document("Lightning")
    value["accessibility"]["flashing"] = "strong"
    return refs.to_row(v.make_preset(world.db, world.users["ana"], value=value).id)


def test_what_is_skipped_and_why(world: World) -> None:
    gone, left_out, strong, plain = (
        world.preset("Gone"),
        world.preset("Left out"),
        _strong(world),
        world.preset("Plain"),
    )
    kinds = list(catalog.catalog().categories)
    other = world.preset("Other kind", category=kinds[1])
    made = _make(world.ana, gone, left_out, strong, other, plain)
    _ok(world.ana.delete(f"{API}/presets/{gone}"), 204)
    _ok(world.ana.patch(f"{API}/presets/{left_out}/marks", json={"skip_rotation": True}))
    _ok(world.ana.patch(f"{API}/settings", json={"disabled_categories": [kinds[1]]}))
    device = v.make_device(world.db, world.users["ana"], "Kitchen", "browser")
    url = f"{URL}/{made['id']}/resolved"

    def ask(**params: Any) -> tuple[list[str], dict[str, str]]:
        found = _ok(world.ana.get(url, params=params))
        return [i["ref"] for i in found["items"]], {s["ref"]: s["reason"] for s in found["skipped"]}

    assert ask() == ([plain], {gone: "missing", left_out: "left_out", strong: "strong", other: "category"})
    assert ask(device_id=str(device.id))[1][strong] == "strong"
    _ok(world.ana.put(f"{API}/settings/devices/{device.id}", json={"strong_allowed": True}))
    assert ask(device_id=str(device.id))[0] == [strong, plain]
    assert ask(device_id=str(v.make_device(world.db, world.users["ben"], "Theirs").id))[0] == [plain]
    detail = _ok(world.ana.get(f"{URL}/{made['id']}"))
    assert detail["missing"] == [gone] and detail["count"] == 5
    # it may stay in while something else changes, but nobody adds one that isn't there
    config = {**detail["config"], "order": "random"}
    assert _ok(world.ana.patch(f"{URL}/{made['id']}", json={"version": 1, "config": config}))["count"] == 5


def test_a_resolved_one_says_when_to_load_again(world: World) -> None:
    mine = world.preset("Mine")
    made = _make(
        world.ana, mine, transition={"type": next(iter(catalog.catalog().transitions)), "duration": 2}
    )
    url = f"{URL}/{made['id']}/resolved"
    found = _ok(world.ana.get(url))
    assert (
        found["items"][0]["version"] == 1 and found["transition"]["duration"] == 2 and found["version"] == 1
    )
    assert found["items"][0]["requirements"]["backends"] and "document" not in found["items"][0]
    _ok(world.ana.patch(f"{API}/presets/{mine}", json={"version": 1, "name": "Mine still"}))
    again = _ok(world.ana.get(url))["items"][0]
    assert (again["version"], again["name"]) == (2, "Mine still")


# --- the one that plays -----------------------------------------------------------------------------------------------------


def test_one_collection_rotates(world: World) -> None:
    one, two = _make(world.ana, name="One"), _make(world.ana, name="Two")

    def state() -> tuple[Any, list[str], int]:
        world.db.expire_all()
        marked = world.db.scalar(select(func.count()).where(VisualizerCollection.is_rotation_default))
        chosen = _ok(world.ana.get(f"{API}/settings"))["settings"]["rotation_collection"]
        return chosen, [c["name"] for c in _ok(world.ana.get(URL))["items"] if c["rotation"]], marked or 0

    assert state() == (None, [], 0)
    assert (
        _ok(world.ana.patch(f"{URL}/{one['id']}", json={"version": 1, "rotation": True}))["rotation"] is True
    )
    assert state() == (one["id"], ["One"], 1)
    _ok(world.ana.patch(f"{API}/settings", json={"rotation_collection": two["id"]}))
    assert state() == (two["id"], ["Two"], 1)
    _ok(world.ana.patch(f"{URL}/{two['id']}", json={"version": 1, "rotation": False}))
    assert state() == (None, [], 0)
    _ok(world.ana.patch(f"{URL}/{two['id']}", json={"version": 2, "rotation": True}))
    _ok(world.ana.delete(f"{URL}/{two['id']}"), 204)
    assert state() == (None, [], 0)


# --- files ------------------------------------------------------------------------------------------------------------------


def test_a_collection_goes_out_and_comes_back(world: World) -> None:
    pictured = _ok(world.ana.post(f"{API}/presets/import", json={"document": v.with_picture()}), 201)[
        "preset"
    ]["ref"]
    mine, twin = world.preset("Night"), world.preset("Night")
    made = _make(world.ana, pictured, mine, twin, catalog.default_ref(), name="Winter: 1", order="random")
    answer = world.ana.get(f"{URL}/{made['id']}/export")
    assert (
        answer.headers["content-disposition"]
        == 'attachment; filename="winter-1.sonara-visualizer-collection.json"'
    )
    file = answer.json()
    assert [i["preset"] for i in file["items"]] == [
        "with-a-picture",
        "night",
        "night-2",
        catalog.default_ref(),
    ]
    assert (
        set(file["presets"]) == {"with-a-picture", "night", "night-2"}
        and file["presets"]["with-a-picture"]["assets"]
    )
    for secret in (str(world.users["ana"].id), made["id"], str(refs.preset_id(mine))):
        assert secret not in answer.text
    done = _ok(world.ben.post(f"{URL}/import", json={"collection": file, "name": "From Ana"}), 201)
    got = done["collection"]
    assert (
        got["name"] == "From Ana"
        and got["origin"] == "import"
        and got["order"] == "random"
        and got["count"] == 3
    )
    assert done["notes"] == []  # two that are exactly the same come in once
    theirs = world.db.scalars(
        select(VisualizerPreset.name).where(VisualizerPreset.user_id == world.users["ben"].id)
    )
    assert sorted(theirs) == ["Night", "With a picture"]
    _ok(
        world.ben.post(f"{URL}/import", json={"collection": file}), 201
    )  # again: the presets are there already
    assert len(_ok(world.ben.get(f"{API}/presets", params={"origin": "mine"}))["items"]) == 2
    back = world.ben.get(f"{URL}/{got['id']}/export").json()
    assert back["presets"]["night"] == file["presets"]["night"] and back["order"] == "random"


def _file(**changes: Any) -> dict[str, Any]:
    return {"format": collection_files.FORMAT, "version": 1, "name": "Evening",
            "items": [{"preset": "night", "weight": 2}, {"preset": catalog.default_ref()}],
            "presets": {"night": document("Night")}, **changes}  # fmt: skip


@pytest.mark.parametrize(
    ("changes", "where"),
    [
        ({"format": "sonara.playlist"}, "collection.format"),
        ({"version": 2}, "collection.version"),
        ({"name": ""}, "collection.name"),
        ({"name": "\ud800"}, None),
        ({"items": []}, "collection.items"),
        ({"items": [{"preset": "other"}]}, "collection"),
        ({"items": [{"preset": "night"}, {"preset": "night"}]}, "collection"),
        ({"items": [{"preset": "night", "weight": 99}]}, "collection.items.0.weight"),
        ({"presets": {"../night": document()}}, None),
        ({"presets": {"night": v.HOSTILE["a layer nobody has"]}}, None),
        ({"presets": {f"n{n}": document() for n in range(61)}}, "collection.presets"),
        ({"switch": {"on": "never"}}, "collection.switch.on"),
    ],
)
def test_files_nobody_may_bring(world: World, changes: dict[str, Any], where: str | None) -> None:
    body = json.dumps({"collection": _file(**changes)}).encode()
    headers = {"X-CSRF-Token": world.ana.csrf or "", "Content-Type": "application/json"}
    error = _fails(
        world.ana.client.post(f"{URL}/import", content=body, headers=headers), 422, "validation_error"
    )
    if where is not None:
        assert where in error["details"]["fields"], error
    assert world.db.scalar(select(func.count()).select_from(VisualizerPreset)) == 0
    assert world.db.scalar(select(func.count()).select_from(VisualizerCollection)) == 0


def test_a_file_of_another_version(world: World) -> None:
    file = _file(rating=5, items=[{"preset": "night"}, {"preset": "builtin:from-the-future"}])
    done = _ok(world.ana.post(f"{URL}/import", json={"collection": file}), 201)
    assert done["collection"]["count"] == 1
    assert [(n["path"], n["code"]) for n in done["notes"]] == [("rating", "dropped"), ("items.1", "dropped")]


def test_a_collection_that_is_too_large_for_a_file(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    made = _make(world.ana, world.preset("One"), world.preset("Two"))
    monkeypatch.setattr(collection_files, "MAX_PRESETS", 1)
    put_in = collection_files.images.put_in
    # Counted before any picture is made smaller: that is the work an export does.
    monkeypatch.setattr(
        collection_files.images, "put_in", lambda *_, **__: pytest.fail("pictures before counting")
    )
    error = _fails(world.ana.get(f"{URL}/{made['id']}/export"), 409, "conflict")
    assert error["details"]["reason"] == "too_large"
    monkeypatch.setattr(collection_files.images, "put_in", put_in)
    monkeypatch.setattr(collection_files, "MAX_PRESETS", 60)
    monkeypatch.setattr(registry, "BODY_IMPORT", collection_files._ROOM + 100)
    _fails(world.ana.get(f"{URL}/{made['id']}/export"), 409, "conflict")
