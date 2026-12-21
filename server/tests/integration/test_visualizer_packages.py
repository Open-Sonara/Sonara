"""Sonara Visualizer (Phase 44), packages: presets and collections of the registry or from a file, what is known about them
before anybody installs one, newer versions that keep what somebody changed, going back, and taking one away."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from sonara.models import (
    Theme,
    User,
    UserPreferences,
    VisualizerCollection,
    VisualizerImage,
    VisualizerPreset,
)
from sonara.services import events
from sonara.services.visualizer import catalog, images, refs, templates
from tests import visualizer_helpers as v
from tests.helpers import complete_setup
from tests.visualizer_helpers import API, document
from tests.visualizer_registry_helpers import Registry, collection_file, fake_registry, package

pytestmark = pytest.mark.integration
DUSK, EVENING = "io.github.ana.dusk", "io.github.ana.evening"


class World:
    def __init__(self, app: Any, client: TestClient, db: Session) -> None:
        self.app, self.db = app, db
        self.admin = complete_setup(client)
        self.users = {n: v.make_user(db, n) for n in ("ana", "ben")}
        self.ana, self.ben = (v.as_user(app, n) for n in ("ana", "ben"))

    def apply(self, ident: str, api: Any = None, **body: Any) -> dict[str, Any]:
        done: dict[str, Any] = _ok(
            (api or self.ana).post(f"/api/v1/registry/templates/{ident}/apply", json=body), 201
        )
        return done

    def preset(self, ref: str, api: Any = None) -> dict[str, Any]:
        found: dict[str, Any] = _ok((api or self.ana).get(f"{API}/presets/{ref}"))
        return found

    def installed(self, api: Any = None) -> list[dict[str, Any]]:
        found: list[dict[str, Any]] = _ok((api or self.ana).get(f"{API}/packages"))["items"]
        return found


@pytest.fixture
def world(app: Any, client: TestClient, db: Session) -> World:
    return World(app, client, db)


@pytest.fixture
def reg(monkeypatch: pytest.MonkeyPatch) -> Registry:
    return fake_registry(monkeypatch)


def _ok(answer: Any, status: int = 200) -> Any:
    assert answer.status_code == status, answer.text
    return answer.json() if answer.content else None


def _fails(answer: Any, status: int, code: str) -> dict[str, Any]:
    assert answer.status_code == status, answer.text
    error: dict[str, Any] = answer.json()["error"]
    assert error["code"] == code, error
    return error


def _files(user: User) -> list[str]:
    folder = images.images_dir() / str(user.id)
    return sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []


def _second(value: dict[str, Any]) -> dict[str, Any]:
    """The next version of a document: another speed, another description, and a layer more."""
    out = deepcopy(value)
    out["meta"]["description"] = "Now with another layer."
    out["scene"]["speed"] = 0.5
    out["scene"]["layers"].append({**deepcopy(out["scene"]["layers"][0]), "id": "second"})
    return out


# --- before installing ------------------------------------------------------------------------------------------------------


def test_what_a_package_is_before_it_is_installed(world: World, reg: Registry) -> None:
    file = package(DUSK, "1.0.0", v.with_picture(document("Dusk")))
    said = {"category": "calm", "flashing": "none", "motion": "low", "backends": ["webgl2"]}
    reg.publish(file, visualizer={**said, "later": True})
    layout = {**package("io.github.ana.focus", "1.0.0", document()), "kind": "layout"}
    reg.publish({**layout, "content": {"left": {"style": "simple", "width": 240}}}, visualizer=None)
    listed = {t["id"]: t for t in _ok(world.ana.get("/api/v1/registry"))["templates"]}
    dusk = listed[DUSK]
    assert {k: dusk["visualizer"][k] for k in said} == said and dusk["visualizer"]["presets"] is None
    assert (dusk["installed_version"], dusk["update_available"]) == (None, None)
    assert listed["io.github.ana.focus"]["visualizer"] is None
    found = _ok(world.ana.get(f"/api/v1/registry/templates/{DUSK}"))
    facts = found["visualizer"]
    checked = _ok(world.ana.post(f"{API}/presets/check", json={"document": file["content"]}))
    for key in ("flashing", "motion", "requirements", "category"):
        assert facts[key] == checked[key], key
    assert facts["requirements"]["images"] == 1 and found["can_apply"] is True
    assert _ok(world.ana.get("/api/v1/registry/templates/io.github.ana.focus"))["visualizer"] is None
    # the same for a file somebody has, without a registry
    here = _ok(world.ana.post(f"{API}/packages/check", json={"template": file}))
    assert here["facts"] == facts and here["installed_version"] is None
    assert (here["id"], here["kind"], here["name"], here["version"]) == (
        DUSK, "visualizer_preset", "Dusk", "1.0.0")  # fmt: skip
    assert world.db.scalar(select(func.count()).select_from(VisualizerPreset)) == 0


def test_what_a_collection_package_is(world: World) -> None:
    loud = document("Loud")
    loud["accessibility"] = {"flashing": "strong", "motion": "high"}
    inside = {"night": document("Night"), "loud": loud, "unused": document()}
    file = collection_file("Evening", inside, device_types=["tv"])
    file["items"] = [{"preset": "night"}, {"preset": "loud"}, {"preset": catalog.default_ref()}]
    found = _ok(world.ana.post(f"{API}/packages/check", json={"template": package(EVENING, "1.0.0", file)}))
    facts = found["facts"]
    assert (facts["flashing"], facts["motion"], facts["device_types"]) == ("strong", "high", ["tv"])
    assert facts["presets"] == ["Night", "Loud"] and facts["builtin"] == [catalog.default_ref()]
    assert facts["requirements"]["backends"] and facts["requirements"]["groups"]


@pytest.mark.parametrize(
    "name", ["a layer nobody has", "a target outside the scene", "a color that is markup"]
)
def test_files_nobody_may_install(world: World, name: str) -> None:
    for content in (v.HOSTILE[name], collection_file("Evening", {"night": v.HOSTILE[name]})):
        file = package(DUSK, "1.0.0", content, name="Dusk")
        for what in ("check", "install"):
            answer = world.ana.post(f"{API}/packages/{what}", json={"template": file})
            error = _fails(answer, 422, "validation_error")
            assert all(k.startswith("template.content") for k in error["details"]["fields"]), error
    assert world.db.scalar(select(func.count()).select_from(VisualizerPreset)) == 0


def test_files_that_are_something_else(world: World) -> None:
    url = f"{API}/packages/install"
    layout = {**package(DUSK, "1.0.0", document()), "kind": "layout", "content": {"left": {"style": "simple", "width": 240}}}  # fmt: skip
    error = _fails(world.ana.post(url, json={"template": layout}), 409, "conflict")
    assert error["details"] == {"reason": "other_kind", "kind": "layout"}
    for kind in ("visualizer_timeline", "visualizer_overlay"):
        if kind not in templates.kinds():  # nothing is half installed while a kind isn't there yet
            file = {**package(DUSK, "1.0.0", document()), "kind": kind}
            _fails(world.ana.post(url, json={"template": file}), 422, "validation_error")
    _fails(world.ana.post(url, json={"template": {"hello": "world"}}), 422, "validation_error")


# --- installing -------------------------------------------------------------------------------------------------------------


def test_a_preset_from_the_registry(world: World, reg: Registry) -> None:
    reg.publish(package(DUSK, "1.0.0", document("Dusk"), name="Dusk over water"))
    done = world.apply(DUSK)
    assert done["kind"] == "visualizer_preset" and done["name"] == "Dusk over water" and done["lost"] == []
    ref = done["preset_ref"]
    found = world.preset(ref)
    assert found["name"] == "Dusk over water" and found["origin"] == "template" and found["mine"] is True
    assert found["package"] == {"id": DUSK, "version": "1.0.0", "update": None, "part_of_collection": False}
    assert found["changed"] == [] == found["changes"] and found["visibility"] == "private"
    assert world.installed() == [{
        "package": DUSK, "version": "1.0.0", "update": None, "kind": "visualizer_preset", "name": "Dusk over water",
        "ids": {"preset_ref": ref}, "changed": False,
    }]  # fmt: skip
    assert world.installed(world.ben) == []
    # once more: nothing new, nothing twice
    assert world.apply(DUSK)["preset_ref"] == ref and world.preset(ref)["version"] == found["version"]
    (listed,) = _ok(world.ana.get("/api/v1/registry"))["templates"]
    assert (listed["installed_version"], listed["update_available"]) == ("1.0.0", None)
    assert _ok(world.ben.get("/api/v1/registry"))["templates"][0]["installed_version"] is None
    # another name is a change of theirs, which an update keeps
    named = world.apply(DUSK, world.ben, name="Mine")
    assert named["name"] == "Mine"
    assert world.preset(named["preset_ref"], world.ben)["changed"] == ["meta.name"]


def test_from_a_file_with_a_picture(world: World) -> None:
    file = package(DUSK, "1.0.0", v.with_picture(document("Dusk")))
    done = _ok(world.ana.post(f"{API}/packages/install", json={"template": file, "name": "Mine"}), 201)
    assert done == {
        "id": DUSK, "version": "1.0.0", "kind": "visualizer_preset", "name": "Mine", "lost": [],
        "preset_ref": done["preset_ref"], "collection_id": None, "timeline_id": None, "overlay_id": None,
    }  # fmt: skip
    (image,) = world.db.scalars(select(VisualizerImage))
    assert image.user_id == world.users["ana"].id and len(_files(world.users["ana"])) == 1
    again = _ok(world.ana.post(f"{API}/packages/check", json={"template": file}))
    assert again["installed_version"] == "1.0.0"
    out = world.ana.get(f"{API}/presets/{done['preset_ref']}/export").json()
    assert out["assets"][0]["mime"] == "image/webp"  # the file goes on with its picture


def test_who_may_install(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    file = package(DUSK, "1.0.0", document("Dusk"))
    key = v.api_key(world.ana, "visualizer:read", "library:read")
    raw = TestClient(world.app, base_url="http://testserver")
    for method, path, status in (
        ("GET", "packages", 403),
        ("POST", "packages/check", 403),
        ("POST", "packages/install", 403),
        ("DELETE", f"packages/{DUSK}", 403),
    ):
        body = {"template": file} if method == "POST" else None
        answer = raw.request(method, f"{API}/{path}", headers=key, json=body)
        assert answer.status_code == status, (method, path, answer.text)
    v.set_preferences(world.db, world.users["ben"], enabled=False)
    answer = world.ben.post(f"{API}/packages/install", json={"template": file})
    assert _fails(answer, 409, "visualizer_disabled")["details"]["reason"] == "person"
    guest = v.demo_guest(world.app, monkeypatch)
    assert guest.post(f"{API}/packages/install", json={"template": file}).status_code == 403
    assert world.db.scalar(select(func.count()).select_from(VisualizerPreset)) == 0


# --- newer versions ---------------------------------------------------------------------------------------------------------


def test_a_newer_version_is_known_without_asking_anybody(world: World, reg: Registry) -> None:
    first = document("Dusk")
    reg.publish(package(DUSK, "1.0.0", first))
    ref = world.apply(DUSK)["preset_ref"]
    reg.publish(package(DUSK, "1.1.0", _second(first)))
    reg.asked.clear()
    assert world.installed()[0]["update"] is None  # nobody looked at the registry since
    assert reg.asked == []
    reg.publish(package(DUSK, "9.0.0", _second(first)), minimum="99.0.0")  # for a server of the future
    _ok(world.ana.get("/api/v1/registry"))
    reg.asked.clear()
    assert world.installed()[0]["update"] == "1.1.0" == world.preset(ref)["package"]["update"]
    (listed,) = _ok(world.ana.get(f"{API}/presets", params={"origin": "template"}))["items"]
    assert listed["package"]["update"] == "1.1.0" and reg.asked == []
    (entry,) = _ok(world.ana.get("/api/v1/registry"))["templates"]
    assert (entry["installed_version"], entry["update_available"]) == ("1.0.0", "1.1.0")
    # somebody it's shared with can't update it, and isn't told
    _ok(world.ana.patch(f"{API}/presets/{ref}", json={"version": 1, "visibility": "server"}))
    assert world.preset(ref, world.ben)["package"]["update"] is None
    error = _fails(world.ben.post(f"{API}/presets/{ref}/update", json={}), 409, "conflict")
    assert error["details"]["reason"] == "not_yours"


def test_an_update_keeps_what_somebody_changed(world: World, reg: Registry) -> None:
    first = document("Dusk")
    reg.publish(package(DUSK, "1.0.0", first))
    ref = world.apply(DUSK)["preset_ref"]
    url = f"{API}/presets/{ref}"
    seen = world.preset(ref)
    mine = deepcopy(seen["document"])
    mine["meta"]["name"] = "My dusk"
    mine["scene"]["palette"]["colors"] = ["#ff0000", "#00ff00"]
    seen = _ok(world.ana.patch(url, json={"version": seen["version"], "document": mine}))["preset"]
    assert sorted(seen["changed"]) == ["meta.name", "scene.palette.colors"]
    assert {(c["path"], c["code"], c["label"]) for c in seen["changes"]} == {
        ("meta.name", "changed", "Name"), ("scene.palette.colors", "changed", "Colors")}  # fmt: skip
    assert world.installed()[0]["changed"] is True

    reg.publish(package(DUSK, "2.0.0", _second(first)))
    tried = _ok(world.ana.post(f"{url}/update", json={"dry_run": True}))
    assert (tried["dry_run"], tried["previous_version"], tried["version"]) == (True, "1.0.0", "2.0.0")
    assert {c["path"]: c["code"] for c in tried["changes"]} == {
        "meta.description": "changed", "scene.speed": "changed", "scene.layers.second": "added"}  # fmt: skip
    assert tried["lost"] == [] and tried["preset"]["name"] == "My dusk"
    assert tried["preset"]["document"]["scene"]["speed"] == 0.5
    now = world.preset(ref)
    assert (now["version"], now["package"]["version"]) == (seen["version"], "1.0.0")
    assert now["document"] == seen["document"]

    done = _ok(world.ana.post(f"{url}/update"))
    assert done["changes"] == tried["changes"] and done["dry_run"] is False
    now = world.preset(ref)
    assert now == done["preset"] and now["package"]["version"] == "2.0.0" and now["package"]["update"] is None
    assert now["name"] == "My dusk" and now["document"]["scene"]["palette"]["colors"] == [
        "#ff0000",
        "#00ff00",
    ]
    assert [la["id"] for la in now["document"]["scene"]["layers"]] == ["main", "second"]
    assert now["version"] == seen["version"] + 1
    # an older one can be asked for by its number, one that doesn't exist can't
    assert _ok(world.ana.post(f"{url}/update", json={"version": "1.0.0"}))["version"] == "1.0.0"
    _fails(world.ana.post(f"{url}/update", json={"version": "7.0.0"}), 404, "not_found")


def test_what_no_longer_fits_is_said(world: World, reg: Registry) -> None:
    reg.publish(package(DUSK, "1.0.0", _second(document("Dusk"))))
    ref = world.apply(DUSK)["preset_ref"]
    seen = world.preset(ref)
    mine = deepcopy(seen["document"])
    mine["scene"]["layers"][1]["opacity"] = 0.25
    mine["scene"]["speed"] = 2
    _ok(world.ana.patch(f"{API}/presets/{ref}", json={"version": seen["version"], "document": mine}))
    reg.publish(package(DUSK, "2.0.0", document("Dusk")))
    done = _ok(world.ana.post(f"{API}/presets/{ref}/update"))
    kind, _ = v.moving()
    assert [(c["path"], c["code"]) for c in done["lost"]] == [("scene.layers.second.opacity", "lost")]
    assert done["lost"][0]["label"].startswith(kind.label)
    assert done["preset"]["document"]["scene"]["speed"] == 2 and done["preset"]["changed"] == ["scene.speed"]


def test_trying_an_update_leaves_nothing_behind(
    world: World, reg: Registry, monkeypatch: pytest.MonkeyPatch
) -> None:
    ana = world.users["ana"]
    reg.publish(package(DUSK, "1.0.0", document("Dusk")))
    ref = world.apply(DUSK)["preset_ref"]
    reg.publish(package(DUSK, "2.0.0", v.with_picture(document("Dusk"))))
    sent: list[Any] = []
    monkeypatch.setattr(events, "publish", lambda *what, **how: sent.append(what))
    tried = _ok(world.ana.post(f"{API}/presets/{ref}/update", json={"dry_run": True}))
    assert sent == []
    assert tried["preset"]["document"]["assets"][0]["data"]  # it comes along: it has no address yet
    assert _files(ana) == [] and world.db.scalar(select(func.count()).select_from(VisualizerImage)) == 0
    done = _ok(world.ana.post(f"{API}/presets/{ref}/update"))
    assert "assets" not in done["preset"]["document"] and len(_files(ana)) == 1 and len(sent) == 1


def test_what_was_not_installed_has_no_update(world: World, reg: Registry) -> None:
    evening = collection_file("Evening", {"night": document("Night")})
    reg.publish(package(DUSK, "1.0.0", document("Dusk")), package(EVENING, "1.0.0", evening))
    own = refs.to_row(v.make_preset(world.db, world.users["ana"], "Own").id)
    error = _fails(world.ana.post(f"{API}/presets/{own}/update"), 409, "conflict")
    assert error["details"]["reason"] == "not_installed"
    _fails(world.ana.post(f"{API}/presets/{own}/reset"), 409, "conflict")
    made = _ok(world.ana.post(f"{API}/collections", json={"name": "Own"}), 201)["id"]
    _fails(world.ana.post(f"{API}/collections/{made}/update"), 409, "conflict")
    _fails(world.ana.post(f"{API}/collections/{made}/reset"), 409, "conflict")
    collection = world.apply(EVENING)["collection_id"]
    (part,) = _ok(world.ana.get(f"{API}/collections/{collection}"))["presets"]
    error = _fails(world.ana.post(f"{API}/presets/{part}/update"), 409, "conflict")
    assert error["details"] == {"reason": "part_of_collection", "package": EVENING}
    row = world.db.scalars(select(VisualizerPreset).where(VisualizerPreset.ref == f"{EVENING}#night")).one()
    row.origin = "module"
    world.db.commit()
    error = _fails(world.ana.post(f"{API}/presets/{part}/update"), 409, "conflict")
    assert error["details"]["reason"] == "module"
    # a package that became something else
    ref = world.apply(DUSK)["preset_ref"]
    reg.publish(package(DUSK, "2.0.0", collection_file("Dusk", {"night": document("Night")})))
    error = _fails(world.ana.post(f"{API}/presets/{ref}/update"), 409, "conflict")
    assert error["details"]["reason"] == "other_kind"


# --- back to what was published ---------------------------------------------------------------------------------------------


def test_back_to_what_was_published(world: World, reg: Registry) -> None:
    reg.publish(package(DUSK, "1.0.0", document("Dusk")))
    ref = world.apply(DUSK)["preset_ref"]
    url = f"{API}/presets/{ref}"
    published = world.preset(ref)
    mine = deepcopy(published["document"])
    mine["meta"]["tags"], mine["scene"]["speed"] = ["mine"], 2
    seen = _ok(world.ana.patch(url, json={"version": 1, "document": mine}))["preset"]
    marks = {"favorite": True, "controls": {"amount": v.moving()[1]["max"]}}
    _ok(world.ana.patch(f"{url}/marks", json=marks))
    _fails(world.ana.post(f"{url}/reset", json={"version": 1}), 409, "conflict")  # it's another one by now
    some = {"version": seen["version"], "paths": ["scene.speed"]}
    now = _ok(world.ana.post(f"{url}/reset", json=some))["preset"]
    assert now["document"]["scene"]["speed"] == 1 and now["changed"] == ["meta.tags"]
    assert now["marks"]["controls"]  # only what was asked for
    now = _ok(world.ana.post(f"{url}/reset"))["preset"]
    assert now["document"] == published["document"] and now["changed"] == []
    assert now["marks"]["controls"] == {} and now["marks"]["favorite"] is True
    _fails(world.ben.post(f"{url}/reset"), 404, "not_found")


# --- collections ------------------------------------------------------------------------------------------------------------


def test_a_collection_with_its_presets(world: World, reg: Registry) -> None:
    inside = {"night": v.with_picture(document("Night")), "rain": document("Rain")}
    file = collection_file("Evening", inside, device_types=["tv"], order="random")
    file["items"].append({"preset": catalog.default_ref(), "weight": 3})
    reg.publish(package(EVENING, "1.0.0", file))
    done = world.apply(EVENING)
    url = f"{API}/collections/{done['collection_id']}"
    seen = _ok(world.ana.get(url))
    assert done["presets"] == 2 and seen["count"] == 3 and seen["order"] == "random" and seen["changes"] == []
    came = {"id": EVENING, "version": "1.0.0", "update": None, "part_of_collection": False}
    assert seen["package"] == came
    assert seen["device_types"] == [] and seen["rotation"] is False  # it takes over nobody's television
    night, rain, _ = (item["ref"] for item in seen["config"]["items"])
    assert world.preset(night)["package"] == {**came, "part_of_collection": True}
    # its presets aren't packages of their own
    assert [(i["package"], i["kind"]) for i in world.installed()] == [(EVENING, "visualizer_collection")]

    # theirs: another order, and a color in one of the presets
    config = {**seen["config"], "order": "sequential"}
    seen = _ok(world.ana.patch(url, json={"version": seen["version"], "config": config}))
    assert [(c["path"], c["label"]) for c in seen["changes"]] == [("config.order", "Order")]
    mine = deepcopy(world.preset(rain)["document"])
    mine["scene"]["speed"] = 2
    _ok(world.ana.patch(f"{API}/presets/{rain}", json={"version": 1, "document": mine}))
    seen = _ok(world.ana.get(url))

    # the next version: without the night, with something new, and the rain is another one
    later = {"rain": _second(document("Rain")), "snow": document("Snow")}
    reg.publish(package(EVENING, "1.1.0", collection_file("Evenings", later, switch={"on": "time", "seconds": 300})))  # fmt: skip
    tried = _ok(world.ana.post(f"{url}/update", json={"dry_run": True}))
    assert (tried["previous_version"], tried["version"], tried["dry_run"]) == ("1.0.0", "1.1.0", True)
    assert _ok(world.ana.get(url)) == {**seen, "package": {**came, "update": "1.1.0"}}
    assert world.db.scalar(select(func.count()).select_from(VisualizerPreset)) == 2
    done = _ok(world.ana.post(f"{url}/update"))
    now = done["collection"]
    assert now["name"] == "Evenings" and now["switch"]["seconds"] == 300 and now["order"] == "sequential"
    assert [b["name"] for b in now["presets"].values()] == ["Rain", "Snow"] and done["lost"] == []
    assert {c["label"] for c in done["changes"]} >= {"Name", "Presets", "When it changes"}
    changed = world.preset(rain)["document"]["scene"]
    assert changed["speed"] == 2 and len(changed["layers"]) == 2
    # the preset it no longer has stays, as one of theirs
    left = world.preset(night)
    assert (left["origin"], left["package"], left["name"]) == ("import", None, "Night")

    back = _ok(world.ana.post(f"{url}/reset"))
    assert back["changes"] == [] and back["name"] == "Evenings" and back["order"] == "sequential"


def test_a_collection_that_no_longer_fits(world: World, reg: Registry) -> None:
    """Somebody weighted a preset the next version doesn't have."""
    both = {"a": document("A"), "b": document("B")}
    reg.publish(package(EVENING, "1.0.0", collection_file("Evening", both)))
    url = f"{API}/collections/{world.apply(EVENING)['collection_id']}"
    seen = _ok(world.ana.get(url))
    items = [{**item, "weight": 5} for item in seen["config"]["items"]]
    config = {**seen["config"], "items": items}
    _ok(world.ana.patch(url, json={"version": seen["version"], "config": config}))
    reg.publish(package(EVENING, "2.0.0", collection_file("Evening", {"b": document("B")})))
    done = _ok(world.ana.post(f"{url}/update"))
    assert [i["weight"] for i in done["collection"]["config"]["items"]] == [5]
    assert [(c["code"], c["label"]) for c in done["lost"]] == [("lost", "Presets")]


# --- taking away ------------------------------------------------------------------------------------------------------------


def test_taking_a_package_away(world: World, reg: Registry) -> None:
    evening = collection_file("Evening", {"night": document("Night")})
    reg.publish(package(DUSK, "1.0.0", document("Dusk")), package(EVENING, "1.0.0", evening))
    first = world.apply(DUSK)["preset_ref"]
    collection = world.apply(EVENING)["collection_id"]
    world.apply(DUSK, world.ben)
    _ok(world.ana.delete(f"{API}/packages/{EVENING}"), 204)
    _fails(world.ana.get(f"{API}/collections/{collection}"), 404, "not_found")
    assert [i["package"] for i in world.installed()] == [DUSK]
    _ok(world.ana.delete(f"{API}/packages/{DUSK}"), 204)
    assert world.installed() == [] and [i["package"] for i in world.installed(world.ben)] == [DUSK]
    _fails(world.ana.delete(f"{API}/packages/{DUSK}"), 404, "not_found")
    rows = world.db.scalars(select(VisualizerPreset).where(VisualizerPreset.user_id == world.users["ana"].id))
    assert list(rows) == [] and world.db.scalar(select(VisualizerCollection)) is None
    # installed again it's a new one; what was thrown away stays its own thing in the bin
    assert world.apply(DUSK)["preset_ref"] != first


# --- themes -----------------------------------------------------------------------------------------------------------------


def test_the_preset_a_theme_suggests(world: World, reg: Registry) -> None:
    db, look_id = world.db, "io.github.ana.look"
    shown = {"visualizer_preset": DUSK, "visualizer_palette": "theme", "visualizer_transition": "fade"}
    db.add(Theme(id=look_id, name="Look", version="1.0.0", source="upload", modes={}, components={"now_playing": shown}))  # fmt: skip
    db.get_one(UserPreferences, world.users["ana"].id).theme_id = look_id
    db.commit()

    def look(api: Any = None) -> dict[str, Any]:
        found: dict[str, Any] = _ok((api or world.ana).get(f"{API}/capabilities"))["theme"]
        return found

    nothing = {"theme": None, "preset": None, "suggested": None, "palette": None, "transition": None}
    assert look(world.ben) == nothing
    asked = {
        "theme": look_id,
        "preset": None,
        "suggested": DUSK,
        "palette": "theme",
        "transition": "fade",
    }
    assert look() == asked and _ok(world.ana.post(f"{API}/pick", json={}))["by"] == "default"
    reg.publish(package(DUSK, "1.0.0", document("Dusk")))
    ref = world.apply(DUSK)["preset_ref"]
    assert look() == {**asked, "preset": ref, "suggested": None}
    found = _ok(world.ana.post(f"{API}/pick", json={}))
    assert (found["by"], found["preset"]["ref"], found["palette"]["source"]) == ("theme", ref, "theme")
    db.get_one(Theme, look_id).enabled = False
    db.commit()
    assert look() == nothing


def test_what_is_told_has_nothing_of_the_file(world: World, reg: Registry) -> None:
    reg.publish(package(DUSK, "1.0.0", document("A name only Ana sees")))
    with pytest.MonkeyPatch.context() as patch, v.recorded_events(patch) as seen:
        world.apply(DUSK)
    said = json.dumps([str(e) for e in [*seen.realtime, *seen.hooks]])
    assert said != "[]" and "only Ana sees" not in said
