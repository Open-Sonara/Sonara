"""Sonara Visualizer (Phase 44), the foundation's API: what is offered, settings per person and device, presets with marks,
who may do what, bodies that are too large or too deep, and what is off."""

from __future__ import annotations

import json
import uuid
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.models import User, VisualizerMark, VisualizerPreset
from sonara.services import accounts as account_service
from sonara.services.visualizer import catalog, documents, refs, registry
from tests import visualizer_helpers as v
from tests.helpers import ApiClient, complete_setup
from tests.visualizer_helpers import API, document

pytestmark = pytest.mark.integration


class World:
    """An administrator, Ana and Ben (who may make presets) and Rob, who may not even play music."""

    def __init__(self, app: Any, client: TestClient, db: Session) -> None:
        self.app, self.db = app, db
        self.admin = complete_setup(client)
        self.users = {n: v.make_user(db, n) for n in ("ana", "ben")}
        self.users["rob"] = v.make_user(db, "rob", role="restricted")
        self.ana, self.ben, self.rob = (v.as_user(app, n) for n in ("ana", "ben", "rob"))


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


# --- what is there ----------------------------------------------------------------------------------------------------------


def test_what_a_person_can_do_here(world: World) -> None:
    found = _ok(world.ana.get(f"{API}/capabilities"))
    assert found["can_edit"] is True and found["can_manage"] is False
    assert found["default_preset"] == catalog.default_ref()
    assert (
        found["formats"]["preset"] == documents.VERSION and found["formats"]["catalog_etag"] == catalog.etag()
    )
    assert found["limits"]["max_presets"] == 500 and found["limits"]["document"]["layers"] >= 8
    assert [c["id"] for c in found["categories"]] == list(catalog.catalog().categories)
    assert all(c["label"] for c in found["categories"])
    assert _ok(world.admin.get(f"{API}/capabilities"))["can_manage"] is True
    assert _ok(world.ana.get("/api/v1/auth/me"))["features"]["visualizer"] is True


def test_who_is_let_in(world: World, client: TestClient) -> None:
    for path in ("capabilities", "settings", "presets", f"presets/{catalog.default_ref()}"):
        with TestClient(world.app, base_url="http://testserver") as nobody:
            assert nobody.get(f"{API}/{path}").status_code == 401, path
        assert world.rob.get(f"{API}/{path}").status_code == (200 if _streams(world, "rob") else 403), path
    if not world.users["rob"].has_permission(registry.USE):
        _fails(world.rob.post(f"{API}/presets", json={"document": document()}), 403, "forbidden")


def _streams(world: World, name: str) -> bool:
    return world.users[name].has_permission(registry.READ)


def test_off_for_everyone_and_off_for_one(world: World) -> None:
    v.set_preferences(world.db, world.users["ana"], enabled=False)
    error = _fails(world.ana.get(f"{API}/presets"), 409, "visualizer_disabled")
    assert error["details"]["reason"] == "person"
    assert _ok(world.ana.get(f"{API}/settings"))["settings"]["enabled"] is False  # to turn it on again
    _ok(world.ben.get(f"{API}/presets"))
    _ok(world.ana.patch(f"{API}/settings", json={"enabled": True}))
    _ok(world.ana.get(f"{API}/presets"))
    v.set_settings(world.db, enabled=False)
    for api in (world.ana, world.admin):
        error = _fails(api.get(f"{API}/capabilities"), 409, "visualizer_disabled")
        assert error["details"]["reason"] == "server"
    found = _ok(world.ana.get(f"{API}/settings"))
    assert found["server_enabled"] is False
    assert _ok(world.ana.get("/api/v1/auth/me"))["features"]["visualizer"] is False
    extras = _ok(world.ana.get("/api/v1/search/extras", params={"q": "aurora"}))
    assert extras["visualizer_presets"] == []


# --- settings -----------------------------------------------------------------------------------------------------------------


def test_a_persons_settings(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    before = _ok(world.ana.get(f"{API}/settings"))["settings"]
    assert before["keep_choice"] == "song" and before["safety"]["flashing"] == "standard"
    with v.recorded_events(monkeypatch) as seen:
        after = _ok(world.ana.patch(f"{API}/settings", json={
            "safety": {"flashing": "reduced"},
            "palette": {"source": "custom", "colors": ["#FFAA00", "#001122"], "look": "high_contrast"},
            "start_preset": catalog.default_ref(),
        }))["settings"]  # fmt: skip
    assert after["safety"] == {**before["safety"], "flashing": "reduced"}
    assert (
        after["palette"]["colors"] == ["#ffaa00", "#001122"]
        and (before["palette"]["look"], after["palette"]["look"]) == ("normal", "high_contrast")
        and after["start_preset"] == catalog.default_ref()
    )
    (told,) = seen.of("visualizer.settings.updated")
    assert told["what"] == "person" and set(told["fields"]) == {"safety", "palette", "start_preset"}
    assert "ffaa00" not in json.dumps(told)
    back = _ok(
        world.ana.patch(f"{API}/settings", json={"safety": None, "palette": None, "start_preset": None})
    )
    assert back["settings"] == before
    # the general preferences route keeps them, whatever it's sent
    _ok(world.ana.patch(f"{API}/settings", json={"track_info": "off"}))
    prefs = _ok(world.ana.get("/api/v1/me/preferences"))
    sent = {**prefs["preferences"], "visualizer": {"track_info": "always"}} if "preferences" in prefs else {}
    if sent:
        _ok(world.ana.put("/api/v1/me/preferences", json={"preferences": sent}))
    assert _ok(world.ana.get(f"{API}/settings"))["settings"]["track_info"] == "off"
    assert _ok(world.ben.get(f"{API}/settings"))["settings"] == before


@pytest.mark.parametrize("body", [
    {"nothing": 1}, {"safety": {"flashing": "wild"}}, {"safety": {"other": 1}}, {"safety": "no"},
    {"palette": {"colors": ["red"]}}, {"palette": {"colors": ["#ffffff"] * 20}}, {"palette": {"look": "sepia"}},
    {"start_preset": "aurora"},
    {"start_preset": "builtin:nope"}, {"start_preset": f"preset:{uuid.uuid4()}"}, {"disabled_categories": ["nope"]},
    {"rotation_collection": str(uuid.uuid4())}, {"lyrics": {"size": 1e9}}, {"enabled": "maybe"},
])  # fmt: skip
def test_settings_that_make_no_sense(world: World, body: dict[str, Any]) -> None:
    error = _fails(world.ana.patch(f"{API}/settings", json=body), 422, "validation_error")
    assert error["details"]["fields"]


def test_settings_of_a_device(world: World) -> None:
    tv = v.make_device(world.db, world.users["ana"], "TV", "browser")
    url = f"{API}/settings/devices/{tv.id}"
    before = _ok(world.ana.get(url))
    assert before["updated_at"] is None and before["settings"]["profile"] == "balanced"
    after = _ok(
        world.ana.put(url, json={"profile": "custom", "sync_offset_ms": -120, "strong_allowed": True})
    )
    assert after["settings"]["quality"]["max_fps"] == 60 and after["updated_at"]
    assert _ok(world.ana.get(url)) == after
    assert _ok(world.ana.put(url, json={}))["settings"] == before["settings"]  # what is left out: its default
    assert _fails(world.ana.put(url, json={"profile": "insane"}), 422, "validation_error")
    assert _fails(world.ana.put(url, json={"default_preset": "builtin:nope"}), 422, "validation_error")
    for other in (world.ben, world.admin):
        _fails(other.get(url), 404, "not_found")
        _fails(other.put(url, json={}), 404, "not_found")


# --- presets -------------------------------------------------------------------------------------------------------------------


def test_the_list_begins_with_what_comes_with_sonara(world: World) -> None:
    found = _ok(world.ana.get(f"{API}/presets"))
    listed = [p["ref"] for p in found["items"]]
    assert listed == [refs.builtin(str(b["id"])) for b in catalog.catalog().builtin][:60]
    first = found["items"][0]
    assert first["origin"] == "builtin" and first["mine"] is False and first["shared_by"] is None
    assert first["preview_url"] == f"/visualizer/{first['ref'].partition(':')[2]}.webp"
    assert first["requirements"]["backends"] and "document" not in first
    one = _ok(world.ana.get(f"{API}/presets/{first['ref']}"))
    assert one["document"]["format"] == documents.FORMAT and one["changed"] == []


def test_making_changing_and_deleting(world: World, monkeypatch: pytest.MonkeyPatch) -> None:
    value = v.foreign(document("Night drive"))
    with v.recorded_events(monkeypatch) as seen:
        made = _ok(world.ana.post(f"{API}/presets", json={"document": value}), 201)
    preset, ref = made["preset"], made["preset"]["ref"]
    assert (
        preset["mine"]
        and preset["origin"] == "own"
        and preset["version"] == 1
        and preset["visibility"] == "private"
    )
    assert {n["code"] for n in made["notes"]} == {"dropped"}
    (told,) = seen.of("visualizer.settings.updated")
    assert told == {"what": "presets", "preset_ref": ref} and "Night" not in json.dumps(told)

    changed = _ok(
        world.ana.patch(f"{API}/presets/{ref}", json={"version": 1, "name": "Night", "tags": ["car"]})
    )
    assert changed["preset"]["name"] == "Night" and changed["preset"]["tags"] == ["car"]
    assert changed["preset"]["document"]["meta"]["name"] == "Night" and changed["preset"]["version"] == 2
    error = _fails(
        world.ana.patch(f"{API}/presets/{ref}", json={"version": 1, "name": "Old"}), 409, "conflict"
    )
    assert error["details"] == {"current_version": 2, "reason": "version"}

    louder = changed["preset"]["document"]
    louder["scene"]["layers"][0]["opacity"] = 0.5
    saved = _ok(world.ana.patch(f"{API}/presets/{ref}", json={"version": 2, "document": louder}))
    assert saved["preset"]["document"]["scene"]["layers"][0]["opacity"] == 0.5
    assert world.ana.delete(f"{API}/presets/{ref}").status_code == 204
    _fails(world.ana.get(f"{API}/presets/{ref}"), 404, "not_found")


@pytest.mark.parametrize("name", ["not a preset", "a layer nobody has", "a target outside the scene", "a newer version",
                                  "pictures smuggled in", "half a character"])  # fmt: skip
def test_what_isnt_a_preset_isnt_stored(world: World, name: str) -> None:
    raw = json.dumps({"document": v.HOSTILE[name]})
    answer = world.ana.post(f"{API}/presets", content=raw, headers={"Content-Type": "application/json"})
    error = _fails(answer, 422, "validation_error")
    assert error["details"]["fields"]
    assert world.db.scalar(select(VisualizerPreset)) is None


def test_others_see_only_what_is_shared_and_change_nothing(world: World) -> None:
    ref = refs.to_row(v.make_preset(world.db, world.users["ana"], "Mine").id)
    for api in (world.ben, world.admin):  # also not an administrator: it's somebody's own
        _fails(api.get(f"{API}/presets/{ref}"), 404, "not_found")
        _fails(api.patch(f"{API}/presets/{ref}", json={"version": 1, "name": "Yours"}), 404, "not_found")
        _fails(api.delete(f"{API}/presets/{ref}"), 404, "not_found")
        _fails(api.patch(f"{API}/presets/{ref}/marks", json={"favorite": True}), 404, "not_found")
    _ok(world.ana.patch(f"{API}/presets/{ref}", json={"version": 1, "visibility": "server"}))
    seen = _ok(world.ben.get(f"{API}/presets/{ref}"))
    assert seen["mine"] is False and seen["shared_by"] == world.users["ana"].display_name
    assert [p["ref"] for p in _ok(world.ben.get(f"{API}/presets", params={"origin": "shared"}))["items"]] == [
        ref
    ]
    assert _ok(world.ana.get(f"{API}/presets", params={"origin": "shared"}))["items"] == []
    for answer in (world.ben.patch(f"{API}/presets/{ref}", json={"version": 2, "name": "Yours"}),
                   world.ben.delete(f"{API}/presets/{ref}")):  # fmt: skip
        assert _fails(answer, 409, "conflict")["details"]["reason"] == "not_yours"
    builtin = catalog.default_ref()
    _fails(world.ana.delete(f"{API}/presets/{builtin}"), 409, "conflict")
    _fails(world.ana.get(f"{API}/presets/builtin:nope"), 404, "not_found")
    _fails(world.ana.get(f"{API}/presets/nonsense"), 422, "validation_error")


def test_pictures_have_to_be_ones_own(world: World) -> None:
    kind, spec = v.layer_with("image")
    mine, theirs = v.make_image(world.db, world.users["ana"]), v.make_image(world.db, world.users["ben"])
    value = document()
    value["scene"]["layers"].append(
        {"id": "p", "type": kind.type, "params": {spec["key"]: f"asset:{theirs.id}"}}
    )
    _fails(world.ana.post(f"{API}/presets", json={"document": value}), 422, "validation_error")
    value["scene"]["layers"][1]["params"][spec["key"]] = f"asset:{mine.id}"
    _ok(world.ana.post(f"{API}/presets", json={"document": value}), 201)
    world.db.refresh(mine)
    assert mine.attached_at is not None  # the tick keeps it now


def test_filters_and_pages(world: World) -> None:
    ana = world.users["ana"]
    for n in range(5):
        v.make_preset(
            world.db, ana, f"Rain {n}", tags=["rain"] if n % 2 else ["sun"], description="100% wet_day"
        )
    everything = [p["ref"] for page in v.pages(world.ana, f"{API}/presets", limit=2) for p in page]
    assert len(everything) == len(set(everything)) == len(catalog.catalog().builtin) + 5

    def refs_of(**params: Any) -> list[str]:
        return [p["name"] for page in v.pages(world.ana, f"{API}/presets", limit=3, **params) for p in page]

    assert refs_of(q="rain", origin="mine") == [f"Rain {n}" for n in (4, 3, 2, 1, 0)]
    assert refs_of(tag="rain") == ["Rain 3", "Rain 1"]
    assert (
        refs_of(q="0% wet_") == refs_of(origin="own") and refs_of(q="0%_wet") == []
    )  # % and _ are letters here
    category = next(iter(catalog.catalog().categories))
    assert len(refs_of(category=category)) >= 5
    quiet = _ok(world.ana.get(f"{API}/presets", params={"flashing": "none", "motion": "still"}))["items"]
    assert all(p["flashing"] == "none" and p["motion"] == "still" for p in quiet)
    v.set_preferences(world.db, ana, disabled_categories=[category])
    assert (
        "Rain 0" not in refs_of()
        and "Rain 0" in refs_of(disabled=True)
        and "Rain 0" in refs_of(category=category)
    )
    for wrong in ({"cursor": "nonsense"}, {"limit": 1000}, {"origin": "stolen"}, {"flashing": "a lot"}):
        assert world.ana.get(f"{API}/presets", params=wrong).status_code in (400, 422), wrong


def test_marks_are_each_persons_own(world: World) -> None:
    ref = catalog.default_ref()
    control = catalog.builtin_documents()[refs.parse(ref).id]["controls"][0]
    marked = _ok(
        world.ana.patch(f"{API}/presets/{ref}/marks", json={"favorite": True, "skip_rotation": True})
    )
    assert (
        marked["marks"]["favorite"] and marked["marks"]["skip_rotation"] and marked["marks"]["controls"] == {}
    )
    value = {control["id"]: 0.25}
    if control["type"] == "number":
        assert (
            _ok(world.ana.patch(f"{API}/presets/{ref}/marks", json={"controls": value}))["marks"]["controls"]
            == value
        )
        back = _ok(world.ana.patch(f"{API}/presets/{ref}/marks", json={"controls": None}))["marks"]
        assert back["controls"] == {} and back["favorite"] is True
    _fails(
        world.ana.patch(f"{API}/presets/{ref}/marks", json={"controls": {"nope": 1}}),
        422,
        "validation_error",
    )
    favorites = _ok(world.ana.get(f"{API}/presets", params={"favorite": True}))["items"]
    assert [p["ref"] for p in favorites] == [ref]
    assert _ok(world.ben.get(f"{API}/presets", params={"favorite": True}))["items"] == []
    row = world.db.scalar(select(VisualizerMark))
    assert row is not None and row.user_id == world.users["ana"].id


def test_recently_used_ones(world: World) -> None:
    from datetime import timedelta

    from sonara.core.timeutil import utcnow

    ana, now = world.users["ana"], utcnow()
    mine = refs.to_row(v.make_preset(world.db, ana, "Mine").id)
    used = [refs.builtin(str(b["id"])) for b in catalog.catalog().builtin][:2]
    for n, ref in enumerate([used[0], mine, used[1], f"preset:{uuid.uuid4()}", "builtin:gone"]):
        v.mark(world.db, ana, ref, uses=1, last_used_at=now - timedelta(minutes=n))
    found = [p["ref"] for page in v.pages(world.ana, f"{API}/presets", limit=2, recent=True) for p in page]
    assert found == [used[0], mine, used[1]]


def test_how_many_somebody_can_keep(world: World) -> None:
    v.set_settings(world.db, max_presets=1)
    _ok(world.ana.post(f"{API}/presets", json={"document": document("One")}), 201)
    error = _fails(world.ana.post(f"{API}/presets", json={"document": document("Two")}), 409, "conflict")
    assert error["details"]["limit"] == 1
    _ok(world.ben.post(f"{API}/presets", json={"document": document("Theirs")}), 201)


# --- keys, guests, bodies --------------------------------------------------------------------------------------------------------


def test_a_key_reads_presets_and_nothing_else(world: World) -> None:
    mine = v.api_key(world.ana, registry.SCOPE)
    other = v.api_key(world.ana, "library:read")
    with TestClient(world.app, base_url="http://testserver") as raw:
        assert raw.get(f"{API}/presets", headers=mine).status_code == 200
        assert raw.get(f"{API}/presets/{catalog.default_ref()}", headers=mine).status_code == 200
        assert raw.get(f"{API}/presets", headers=other).status_code == 403
        for method, path in (("GET", "settings"), ("GET", "capabilities"), ("PATCH", "settings"), ("POST", "presets"),
                             ("PATCH", f"presets/{catalog.default_ref()}/marks")):  # fmt: skip
            assert raw.request(method, f"{API}/{path}", headers=mine, json={}).status_code == 403, path


def test_a_guest_of_the_demo_makes_presets_but_shares_none(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    guest = v.demo_guest(world.app, monkeypatch)
    ref = _ok(guest.post(f"{API}/presets", json={"document": document()}), 201)["preset"]["ref"]
    _fails(
        guest.patch(f"{API}/presets/{ref}", json={"version": 1, "visibility": "server"}),
        403,
        "demo_restricted",
    )
    assert (
        _ok(guest.patch(f"{API}/presets/{ref}", json={"version": 1, "name": "Ours"}))["preset"]["name"]
        == "Ours"
    )


def _raw(api: ApiClient, method: str, path: str, body: Any) -> Any:
    headers = {"X-CSRF-Token": api.csrf or "", "Content-Type": "application/json"}
    return api.client.request(method, f"{API}/{path}", content=body, headers=headers)


def test_bodies_are_looked_at_before_they_are_parsed(world: World) -> None:
    deep = b'{"document":' * 5000 + b"1" + b"}" * 5000
    _fails(_raw(world.ana, "POST", "presets", deep), 422, "validation_error")
    _fails(_raw(world.ana, "PATCH", "settings", b"[" * 10_000), 422, "validation_error")
    large = b'{"document": "' + b"x" * (registry.BODY_DOCUMENT + 1) + b'"}'
    assert _fails(_raw(world.ana, "POST", "presets", large), 413, "payload_too_large")["details"] == {
        "max_bytes": registry.BODY_DOCUMENT
    }
    chunks = (b" " * 10_000 for _ in range(1000))  # no length said
    _fails(_raw(world.ana, "PATCH", "settings", chunks), 413, "payload_too_large")
    _fails(
        _raw(world.ana, "PATCH", f"presets/{catalog.default_ref()}/marks", b" " * 40_000),
        413,
        "payload_too_large",
    )
    assert _raw(world.ana, "POST", "presets", b"{broken").status_code == 422
    assert _raw(world.ana, "POST", "presets", b"\xff\xfe\x00").status_code in (400, 422)


def test_writes_are_limited_per_person(world: World) -> None:
    answers = [world.ana.patch(f"{API}/settings", json={}).status_code for _ in range(62)]
    assert answers[:60] == [200] * 60 and answers[60:] == [429, 429]
    _ok(world.ben.patch(f"{API}/settings", json={}))


# --- elsewhere ---------------------------------------------------------------------------------------------------------------------


def test_presets_are_found_by_name_and_stay_in_the_sidebar(world: World) -> None:
    # a word that no preset coming with Sonara has in its name or description
    ref = refs.to_row(v.make_preset(world.db, world.users["ana"], "Shelf 4711").id)
    found = _ok(world.ana.get("/api/v1/search/extras", params={"q": "4711"}))["visualizer_presets"]
    assert [(p["ref"], p["name"]) for p in found] == [(ref, "Shelf 4711")]
    assert _ok(world.ben.get("/api/v1/search/extras", params={"q": "4711"}))["visualizer_presets"] == []
    url, key = "/api/v1/me/library", f"visualizer:{ref}"

    def pages(api: ApiClient) -> list[str]:
        return [d["id"] for d in _ok(api.get(f"{url}/destinations"))["items"]]

    assert "visualizer" in pages(world.ana)
    assert world.ana.put(f"{url}/items", params={"key": key}).status_code == 204
    assert world.ben.put(f"{url}/items", params={"key": key}).status_code == 404
    (item,) = [i for i in _ok(world.ana.get(url))["items"] if i["key"] == key]
    assert item["kind"] == "visualizer" and item["title"] == "Shelf 4711"
    v.set_preferences(world.db, world.users["ana"], enabled=False)
    assert "visualizer" not in pages(world.ana)
    assert key not in [i["key"] for i in _ok(world.ana.get(url))["items"]]


def test_what_a_person_has_goes_with_their_account(world: World) -> None:
    from sonara.models import VisualizerLight
    from sonara.services.visualizer import accounts

    ana: User = world.users["ana"]
    v.make_preset(world.db, ana)
    v.mark(world.db, ana, catalog.default_ref(), favorite=True)
    light = VisualizerLight(name="Shelf", kind="wled", address="http://10.0.0.2", allowed="chosen",
                            allowed_users=[str(ana.id), "other"])  # fmt: skip
    world.db.add(light)
    world.db.commit()
    folder = accounts.images_dir() / str(ana.id)
    folder.mkdir(parents=True)
    (folder / "a.webp").write_bytes(b"x")
    admin = world.db.scalar(select(User).where(User.username == "admin"))
    assert admin is not None
    account_service.delete_user(world.db, ana, actor=admin)
    world.db.commit()
    world.db.expire_all()
    assert (
        world.db.scalar(select(VisualizerPreset)) is None and world.db.scalar(select(VisualizerMark)) is None
    )
    assert not folder.exists()
    assert world.db.scalar(select(VisualizerLight.allowed_users)) == ["other"]
