"""What modules add to the Visualizer (Phase 44): the presets they bring along follow the module, importers read a file and
their answer is checked, and module visualizers are listed with what they may hear."""

from __future__ import annotations

import copy
import hashlib
import json
import re
import socket
from collections.abc import Callable
from functools import partial
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.models import (
    Module,
    ModuleAsset,
    ModuleHealthRecord,
    ModulePermission,
    Permission,
    Role,
    VisualizerMark,
    VisualizerPreset,
)
from sonara.services import hooks
from sonara.services.modules import manifest as mf
from sonara.services.visualizer import registry
from tests import visualizer_helpers as v
from tests.helpers import ApiClient, complete_setup

pytestmark = pytest.mark.integration
VIZ, MODULES = "/api/v1/visualizer", "/api/v1/modules"
SHIPS, READS = "community.example.pictures", "community.example.milk"
HTML = b"<!doctype html><title>stage</title>"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def as_file(value: Any) -> bytes:
    return json.dumps(value).encode()


def changed(change: Callable[[dict[str, Any]], Any], base: dict[str, Any]) -> dict[str, Any]:
    data = copy.deepcopy(base)
    change(data)
    return data


class Net:
    """A file host (files.example.org) and a module with a service (milk-module), behind fake DNS."""

    def __init__(self) -> None:
        self.files: dict[str, bytes] = {}
        self.requests: list[httpx.Request] = []
        self.answer: Any = None  # a response, an exception, or what the importer answers

    def resolve(self, host: str, port: int, **_: Any) -> list[Any]:
        address = "172.18.0.9" if host == "milk-module" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if request.headers.get("host", "").startswith("files.example.org"):
            data = self.files.get(path.rsplit("/", 1)[-1])
            return httpx.Response(200, content=data) if data is not None else httpx.Response(404)
        if path == "/sonara/v1/visualizer/milkdrop/import":
            if isinstance(self.answer, Exception):
                raise self.answer
            if isinstance(self.answer, httpx.Response):
                return self.answer
            return httpx.Response(200, text=json.dumps(self.answer))  # Infinity too, as a module could
        return httpx.Response(200, json={"status": "ok"})

    def asked(self) -> list[httpx.Request]:
        return [r for r in self.requests if r.url.path.endswith("/import")]


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> Net:
    fake = Net()
    monkeypatch.setattr(outbound, "resolver", fake.resolve)
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(fake.handle))
    # these modules ask for the version this phase is released as
    monkeypatch.setattr(mf, "compatibility", partial(mf.compatibility, current="1.16.0"))
    hooks.forget_targets()
    return fake


@pytest.fixture
def admin(client: TestClient, net: Net) -> ApiClient:
    return complete_setup(client)


def shipping(net: Net, version: str = "1.0.0", component: bool = False, **presets: Any) -> dict[str, Any]:
    """A static module with these presets (name → document, or bytes as they are)."""
    files = {f"{name}.json": d if isinstance(d, bytes) else as_file(d) for name, d in presets.items()}
    net.files.update(files)
    manifest: dict[str, Any] = {
        "id": SHIPS, "name": "Pictures", "version": version, "sonara_api_version": "1", "runtime": "static",
        "minimum_sonara_version": "1.16.0", "capabilities": ["ui_extension"], "permissions": ["visualizer:extend"],
        "visualizer_extensions": [{"key": "all", "kind": "presets", "label": "Pictures", "files": sorted(files)}],
        "frontend": {},
    }  # fmt: skip
    if component:
        net.files["index.html"] = files["index.html"] = HTML
        manifest["permissions"].append("ui:custom_code")
        manifest["frontend"]["components"] = [
            {"id": "stage", "title": "Stage", "target": "visualizer", "entry": "index.html",
             "capabilities": ["audio.analysis", "playback.state"]},
            {"id": "plain", "title": "Plain", "target": "visualizer", "entry": "index.html"}]  # fmt: skip
    manifest["assets"] = {
        "base_url": "https://files.example.org/pictures/",
        "files": [{"path": p, "sha256": sha(d)} for p, d in sorted(files.items())],
    }
    return manifest


READING: dict[str, Any] = {
    "id": READS, "name": "Milk reader", "version": "1.0.0", "sonara_api_version": "1", "runtime": "container",
    "minimum_sonara_version": "1.16.0", "entrypoint": "http://milk-module:8080", "capabilities": ["ui_extension"],
    "permissions": ["visualizer:extend"],
    "visualizer_extensions": [{"key": "milkdrop", "kind": "importer", "label": "MilkDrop presets",
                               "description": "Reads the simple ones.", "suffixes": [".milk", ".prjm"],
                               "timeout_ms": 2000}],
}  # fmt: skip


def install(admin: ApiClient, manifest: dict[str, Any], *, grant: list[str] | None = None) -> dict[str, Any]:
    r = admin.post(MODULES, json={"manifest": manifest})
    assert r.status_code == 201, r.text
    granted = manifest["permissions"] if grant is None else grant
    denied = [p for p in manifest["permissions"] if p not in granted]
    r = admin.post(f"{MODULES}/{manifest['id']}/permissions", json={"grant": granted, "deny": denied})
    assert r.status_code == 200, r.text
    r = admin.post(f"{MODULES}/{manifest['id']}/enable")
    assert r.status_code == 200, r.text
    return dict(r.json())


def listed(api: ApiClient, **params: Any) -> dict[str, dict[str, Any]]:
    r = api.get(f"{VIZ}/presets", params={"origin": "module", **params})
    assert r.status_code == 200, r.text
    return {p["name"]: p for p in r.json()["items"]}


def said(db: Session, module_id: str) -> list[str]:
    stmt = select(ModuleHealthRecord.detail).where(
        ModuleHealthRecord.module_id == module_id, ModuleHealthRecord.status == "error"
    )
    return [str(d) for d in db.scalars(stmt.order_by(ModuleHealthRecord.created_at))]


# --- what a manifest may say ------------------------------------------------------------------------------------------------


def test_audio_analysis_is_for_visualizers_and_new_servers(net: Net) -> None:
    good = shipping(net, component=True, a=v.document("A"))
    assert mf.validate(good).frontend.components[0].capabilities == ["audio.analysis", "playback.state"]
    assert "audio.analysis" in mf.LISTENING_CAPABILITIES
    cases: list[tuple[Callable[[dict[str, Any]], Any], str]] = [
        (lambda d: d["frontend"]["components"][0].update(target="seek_bar"), "with the target visualizer"),
        (lambda d: d["frontend"]["components"][0].update(target="embed"), "with the target visualizer"),
        (lambda d: d.update(minimum_sonara_version="1.15.0"), "1.16.0 or later"),
    ]  # fmt: skip
    for change, message in cases:
        with pytest.raises(Exception) as caught:  # noqa: PT011 - ValidationFailed carries the field messages
            mf.validate(changed(change, good))
        assert message in json.dumps(getattr(caught.value, "details", {})), caught.value

    def only_analysis(d: dict[str, Any]) -> None:
        d["permissions"] = ["ui:custom_code"]
        d.pop("visualizer_extensions")
        d["minimum_sonara_version"] = "1.15.0"

    with pytest.raises(Exception) as caught:  # noqa: PT011
        mf.validate(changed(only_analysis, good))
    assert "components with audio.analysis need" in json.dumps(getattr(caught.value, "details", {}))


# --- presets a module brings along --------------------------------------------------------------------------------------------


def test_presets_come_and_go_with_the_module(app: Any, admin: ApiClient, net: Net, db: Session) -> None:
    v.make_user(db, "ana")
    ana = v.as_user(app, "ana")
    broken = v.document("Broken")
    broken["scene"]["layers"] = "none"
    first = shipping(net, calm=v.document("Calm"), wild=v.document("Wild"), broken=broken, noise=b"\xff{")
    install(admin, first)
    found = listed(ana)
    assert sorted(found) == ["Calm", "Wild"]
    calm = found["Calm"]
    assert calm["origin"] == "module" and calm["shared_by"] == "Pictures" and calm["mine"] is False
    assert calm["visibility"] == "server"
    assert calm["package"].items() >= {"id": f"module:{SHIPS}/all/calm.json", "version": "1.0.0"}.items()
    problems = " | ".join(said(db, SHIPS))
    assert "broken.json isn't a preset this version of Sonara can use" in problems
    assert "noise.json isn't a preset: it can't be read as JSON" in problems
    # listed with everybody's, but nobody here shared them
    everything = ana.get(f"{VIZ}/presets", params={"limit": 100}).json()["items"]
    assert {"Calm", "Wild"} <= {p["name"] for p in everything}
    assert ana.get(f"{VIZ}/presets", params={"origin": "shared"}).json()["items"] == []
    # used and marked like any other, changed by nobody
    ref = calm["ref"]
    assert ana.get(f"{VIZ}/presets/{ref}").json()["document"]["meta"]["name"] == "Calm"
    assert ana.patch(f"{VIZ}/presets/{ref}/marks", json={"favorite": True}).status_code == 200
    assert ana.patch(f"{VIZ}/presets/{ref}", json={"version": 1, "name": "Mine"}).status_code == 409
    assert admin.delete(f"{VIZ}/presets/{ref}").status_code == 409

    # a new version: the same preset with other content, one more, one less
    newer = v.document("Calm")
    newer["meta"]["description"] = "Slower now."
    second = shipping(net, "1.1.0", calm=newer, third=v.document("Third"))
    r = admin.post(f"{MODULES}/{SHIPS}/update", json={"manifest": second})
    assert r.status_code == 200, r.text
    after = listed(ana)
    assert sorted(after) == ["Calm", "Third"]
    assert after["Calm"]["ref"] == ref and after["Calm"]["version"] == 2
    assert after["Calm"]["package"]["version"] == "1.1.0" and after["Calm"]["description"] == "Slower now."
    assert after["Calm"]["marks"]["favorite"] is True

    # off: nobody sees them; on again: the same ones, still a favorite
    assert admin.post(f"{MODULES}/{SHIPS}/disable").status_code == 200
    assert listed(ana) == {} and listed(admin) == {}
    assert ana.get(f"{VIZ}/presets/{ref}").status_code == 404
    assert admin.post(f"{MODULES}/{SHIPS}/enable").status_code == 200
    assert listed(ana)["Calm"]["ref"] == ref and listed(ana, favorite=True).keys() == {"Calm"}

    # without the permission they are hidden and the files are gone; with it they are back
    decide = f"{MODULES}/{SHIPS}/permissions"
    assert admin.post(decide, json={"grant": [], "deny": ["visualizer:extend"]}).status_code == 200
    assert listed(ana) == {}
    db.expire_all()
    assert db.scalars(select(ModuleAsset)).all() == []
    assert admin.post(decide, json={"grant": ["visualizer:extend"], "deny": []}).status_code == 200
    assert listed(ana)["Calm"]["ref"] == ref

    # removed with the module. What somebody marked stays theirs, about nothing
    assert admin.delete(f"{MODULES}/{SHIPS}").status_code in (200, 204)
    db.expire_all()
    assert db.scalars(select(VisualizerPreset)).all() == []
    assert ana.get(f"{VIZ}/presets/{ref}").status_code == 404
    assert [m.preset_ref for m in db.scalars(select(VisualizerMark))] == [ref]


def test_files_that_dont_come_leave_what_was_there(admin: ApiClient, net: Net, db: Session) -> None:
    install(admin, shipping(net, calm=v.document("Calm"), wild=v.document("Wild")))
    before = listed(admin)["Calm"]
    newer = shipping(net, "1.1.0", calm=v.document("Calmer"), third=v.document("Third"))
    net.files["calm.json"] = b"{}"  # not what the manifest promised
    assert admin.post(f"{MODULES}/{SHIPS}/update", json={"manifest": newer}).status_code == 200
    assert listed(admin).keys() == {
        "Calm"
    }  # what the new version doesn't have any more is gone, the rest waits
    assert listed(admin)["Calm"] == before
    assert any("doesn't match its checksum" in s for s in said(db, SHIPS))
    net.files["calm.json"] = as_file(v.document("Calmer"))
    r = admin.post(f"{MODULES}/{SHIPS}/reload")
    assert r.status_code == 200, r.text
    assert listed(admin).keys() == {"Calmer", "Third"} and listed(admin)["Calmer"]["ref"] == before["ref"]


def test_only_the_files_a_permission_needs(admin: ApiClient, net: Net, db: Session) -> None:
    """visualizer:extend alone brings the presets, not the module's code; with ui:custom_code all of it is there."""
    manifest = shipping(net, component=True, calm=v.document("Calm"))
    install(admin, manifest, grant=["visualizer:extend"])
    stored = select(ModuleAsset.path).where(ModuleAsset.module_id == SHIPS)
    assert set(db.scalars(stored)) == {"calm.json"}
    assert listed(admin).keys() == {"Calm"}
    state = admin.get(f"{MODULES}/{SHIPS}").json()["assets"]
    assert state["allowed"] is True and state["declared"] == state["stored"] == 1
    assert admin.get(f"{VIZ}/modules").json()["visualizers"] == []
    decide = f"{MODULES}/{SHIPS}/permissions"
    assert admin.post(decide, json={"grant": ["ui:custom_code"], "deny": []}).status_code == 200
    db.expire_all()
    assert set(db.scalars(stored)) == {"calm.json", "index.html"}
    shown = {c["component_id"]: c for c in admin.get(f"{VIZ}/modules").json()["visualizers"]}
    stage = shown["stage"]
    assert stage["ref"] == f"{SHIPS}:stage" and stage["module_name"] == "Pictures"
    assert stage["hears"] == "analysis" and shown["plain"]["hears"] is None
    assert stage["capabilities"] == ["audio.analysis", "playback.state"]
    assert admin.get(stage["url"]).content == HTML
    # and back: the code goes, the presets stay
    assert admin.post(decide, json={"grant": [], "deny": ["ui:custom_code"]}).status_code == 200
    db.expire_all()
    assert set(db.scalars(stored)) == {"calm.json"} and listed(admin).keys() == {"Calm"}
    assert admin.get(stage["url"]).status_code == 404


def test_pictures_in_a_modules_preset(app: Any, admin: ApiClient, net: Net, db: Session) -> None:
    """Stored as the module's own where this server keeps pictures; otherwise that one preset is left out."""
    from importlib.util import find_spec

    install(admin, shipping(net, plain=v.document("Plain"), pictured=v.with_picture(v.document("Pictured"))))
    if find_spec("sonara.services.visualizer.images") is None:
        assert listed(admin).keys() == {"Plain"}
        assert any("can't keep a module's pictures yet" in s for s in said(db, SHIPS))
    else:
        assert listed(admin).keys() == {"Plain", "Pictured"}
        found = admin.get(f"{VIZ}/presets/{listed(admin)['Pictured']['ref']}").json()
        assert "assets" not in found["document"]
        [picture] = re.findall(r"asset:([0-9a-f-]{36})", json.dumps(found["document"]))
        v.make_user(db, "ana")
        assert v.as_user(app, "ana").get(f"{VIZ}/images/{picture}").status_code == 200


# --- importers ------------------------------------------------------------------------------------------------------------------


def _import(api: ApiClient, **body: Any) -> httpx.Response:
    sent = {"name": "Slow Tide.milk", "text": "[preset00]\nfRating=3.0", **body}
    return api.post(f"{VIZ}/modules/{READS}/milkdrop/import", json=sent)


def test_a_module_reads_a_file(app: Any, admin: ApiClient, net: Net, db: Session) -> None:
    install(admin, READING)
    v.make_user(db, "ana")
    ana = v.as_user(app, "ana")
    offered = ana.get(f"{VIZ}/modules").json()["importers"]
    assert offered == [{"module_id": READS, "module_name": "Milk reader", "key": "milkdrop", "label": "MilkDrop presets",
                        "description": "Reads the simple ones.", "suffixes": [".milk", ".prjm"], "healthy": True}]  # fmt: skip
    made = v.document("Slow Tide")
    made["scene"]["unknown_part"] = 1
    net.answer = {"document": made, "notes": ["Warp code was left out.", "<b>Waves</b> became lines.", 7, ""]}
    answer = _import(ana)
    assert answer.status_code == 200, answer.text
    found = answer.json()
    assert found["name"] == "Slow Tide" and found["module_name"] == "Milk reader"
    assert (
        found["document"]["meta"]["name"] == "Slow Tide" and "unknown_part" not in found["document"]["scene"]
    )
    assert found["said"] == ["Warp code was left out.", "Waves became lines."]
    assert [n["code"] for n in found["notes"]] == ["dropped"]
    # nothing is kept, and the module learned what is in the file and nothing about who asked
    assert db.scalars(select(VisualizerPreset)).all() == []
    [request] = net.asked()
    assert json.loads(request.content) == {
        "version": 1,
        "name": "Slow Tide.milk",
        "text": "[preset00]\nfRating=3.0",
    }
    assert "x-sonara-signature" in request.headers and "x-sonara-user" not in request.headers
    # what it made can be saved like any other
    assert ana.post(f"{VIZ}/presets", json={"document": found["document"]}).status_code == 201


def test_what_goes_wrong_is_explained(
    app: Any, admin: ApiClient, net: Net, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sonara.api.v1 import visualizer_modules
    from sonara.services.modules import client as module_client

    monkeypatch.setattr(module_client, "_paused", lambda module_id: False)
    monkeypatch.setattr(visualizer_modules, "limit_imports", lambda limiter, user: None)
    install(admin, READING)
    v.make_user(db, "ana")
    ana = v.as_user(app, "ana")

    def refused(answer: Any, status: int, **body: Any) -> dict[str, Any]:
        net.answer = answer
        r = _import(ana, **body)
        assert r.status_code == status, r.text
        return dict(r.json()["error"])

    wrong_name = refused({}, 422, name="song.mp3")
    assert "MilkDrop presets reads .milk and .prjm files" in json.dumps(wrong_name)
    assert net.asked() == []
    assert "too large" in json.dumps(refused({}, 422, text="ü" * (registry.MAX_SOURCE_TEXT // 2 + 1)))
    assert net.asked() == []
    # the module looked at it and says why not
    no = refused({"error": "This preset needs <i>pixel shaders</i>."}, 422)
    assert no["details"]["fields"]["text"] == ["This preset needs pixel shaders."]
    # the module fails
    late = refused(httpx.ReadTimeout("no answer"), 424)
    assert (
        late["code"] == "module_unavailable"
        and "did not answer in time. The file wasn't imported." in late["message"]
    )
    assert "answered with an error (500)" in refused(httpx.Response(500, text="secret trace"), 424)["message"]
    assert "can't read" in refused(httpx.Response(200, text="<html>"), 424)["message"]
    assert (
        "can't read"
        in refused(httpx.Response(200, text='{"document":' + "[" * 200_000 + "]" * 200_000 + "}"), 424)[
            "message"
        ]
    )
    # it answers with something that isn't a preset, or one that asks for more than a preset may
    hostile = [d for name, d in v.HOSTILE.items() if name != "pictures smuggled in"]  # a file may have them
    for bad in (None, [], "x", {"format": "sonara.visualizer.preset"}, *hostile):
        said_so = refused({"document": bad}, 424)["message"]
        assert "read the file, but Sonara can't use what it made of it" in said_so, bad
    assert db.scalars(select(VisualizerPreset)).all() == []
    assert not any("fRating" in s for s in said(db, READS))  # never what is in somebody's file


def test_who_may_let_a_module_read_a_file(
    app: Any, admin: ApiClient, net: Net, db: Session, monkeypatch: pytest.MonkeyPatch
) -> None:
    install(admin, READING)
    net.answer = {"document": v.document("Tide")}
    v.make_user(db, "ana")
    ana = v.as_user(app, "ana")
    assert _import(ana).status_code == 200
    assert _import(v.demo_guest(app, monkeypatch)).status_code == 403
    with TestClient(app) as nobody:
        assert nobody.get(f"{VIZ}/modules").status_code == 401
        key = v.api_key(ana, "visualizer:read")
        assert nobody.get(f"{VIZ}/modules", headers=key).status_code == 403
        sent = {"name": "a.milk", "text": "x"}
        assert (
            nobody.post(f"{VIZ}/modules/{READS}/milkdrop/import", json=sent, headers=key).status_code == 403
        )
    # looking is allowed without visualizer.use, making isn't, and nothing is offered that can't be used
    role = db.scalar(select(Role).where(Role.code == "user"))
    assert role is not None
    permission = db.scalar(select(Permission).where(Permission.code == "visualizer.use"))
    role.permissions = [p for p in role.permissions if p is not permission]
    db.commit()
    assert ana.get(f"{VIZ}/modules").json()["importers"] == [] and _import(ana).status_code == 403
    role.permissions = [*role.permissions, permission]  # type: ignore[list-item]
    db.commit()
    # another key, another module, the module without its permission, and off
    assert (
        ana.post(f"{VIZ}/modules/{READS}/other/import", json={"name": "a.milk", "text": "x"}).status_code
        == 404
    )
    assert (
        ana.post(f"{VIZ}/modules/no.such/milkdrop/import", json={"name": "a.milk", "text": "x"}).status_code
        == 404
    )
    grant = db.scalar(select(ModulePermission).where(ModulePermission.module_id == READS))
    assert grant is not None
    grant.status = "denied"
    db.commit()
    assert _import(ana).status_code == 404 and ana.get(f"{VIZ}/modules").json()["importers"] == []
    grant.status = "granted"
    db.commit()
    assert admin.post(f"{MODULES}/{READS}/disable").status_code == 200
    assert _import(ana).status_code == 404
    v.set_settings(db, enabled=False)
    off = _import(ana)
    assert off.status_code == 409 and off.json()["error"]["code"] == "visualizer_disabled"


def test_imports_are_counted(app: Any, admin: ApiClient, net: Net, db: Session) -> None:
    install(admin, READING)
    net.answer = {"document": v.document("Tide")}
    v.make_user(db, "ana")
    ana = v.as_user(app, "ana")
    codes = [_import(ana).status_code for _ in range(31)]
    assert codes == [200] * 30 + [429]


def test_a_module_that_doesnt_answer_says_so_in_the_list(admin: ApiClient, net: Net, db: Session) -> None:
    install(admin, READING)
    module = db.get(Module, READS)
    assert module is not None
    module.health = "unhealthy"
    db.commit()
    assert admin.get(f"{VIZ}/modules").json()["importers"][0]["healthy"] is False
