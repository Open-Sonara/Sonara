"""Phase 26: themes choose every part's variant, module slots and markers, sandboxed custom components, static
modules, and themes that require modules."""

from __future__ import annotations

import copy
import hashlib
import json
import socket
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.db.session import session_scope
from sonara.models import LibraryScan, Module, ModuleAsset
from sonara.services import hooks, themes
from sonara.services.modules import assets, extensions
from sonara.services.modules import manifest as mf
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

MODULE_ID = "community.example.visuals"
STATIC_ID = "community.example.spectrum"
INDEX = b"<!doctype html><title>bars</title><script src='app.js'></script>"
APP_JS = b"addEventListener('message', e => {});parent.postMessage({sonara: 1, type: 'ready'}, '*');"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


MANIFEST: dict[str, Any] = {
    "id": MODULE_ID, "name": "Visuals", "version": "1.0.0", "sonara_api_version": "1", "runtime": "container",
    "entrypoint": "http://visuals-module:8080", "capabilities": ["ui_extension"],
    "permissions": ["library:read", "playback:read", "ui:custom_code"],
    "assets": {"files": [{"path": "index.html", "sha256": sha(INDEX)}, {"path": "js/app.js", "sha256": sha(APP_JS)}]},
    "frontend": {
        "page_actions": [{"id": "save", "title": "Save", "action": "save"}],
        "slots": [{"id": "facts", "title": "Album facts", "slot": "album.header", "source": "/slots/facts"},
                  {"id": "lyrics-meter", "title": "Now", "slot": "now_playing.bottom", "source": "/slots/now"},
                  {"id": "embed", "title": "Embedded", "slot": "home.top", "component": "board"}],
        "seek_bar_markers": [{"id": "chapters", "title": "Chapters", "source": "/markers/chapters"}],
        "components": [
            {"id": "bars", "title": "Bars", "target": "seek_bar", "entry": "index.html",
             "capabilities": ["playback.state", "track.waveform"]},
            {"id": "scope", "title": "Scope", "target": "visualizer", "entry": "index.html",
             "capabilities": ["audio.spectrum", "module.actions"]},
            {"id": "board", "title": "Board", "target": "embed", "entry": "index.html", "height": 200,
             "capabilities": ["navigate", "storage"]},
        ],
    },
}  # fmt: skip

STATIC: dict[str, Any] = {
    "id": STATIC_ID, "name": "Spectrum", "version": "1.0.0", "sonara_api_version": "1", "runtime": "static",
    "capabilities": ["ui_extension"], "permissions": ["ui:custom_code"],
    "assets": {"base_url": "https://files.example.org/spectrum/1.0.0/",
               "files": [{"path": "index.html", "sha256": sha(INDEX)}, {"path": "js/app.js", "sha256": sha(APP_JS)}]},
    "frontend": {"components": [{"id": "spectrum", "title": "Spectrum", "target": "visualizer", "entry": "index.html",
                                 "capabilities": ["audio.spectrum"]}]},
}  # fmt: skip


class Net:
    """The module (visuals-module) and a file host (files.example.org) behind fake DNS."""

    def __init__(self) -> None:
        self.files = {"/spectrum/1.0.0/index.html": INDEX, "/spectrum/1.0.0/js/app.js": APP_JS}
        self.module_files = {"/sonara/v1/assets/index.html": INDEX, "/sonara/v1/assets/js/app.js": APP_JS}
        self.requests: list[httpx.Request] = []

    def resolve(self, host: str, port: int, **_: Any) -> list[Any]:
        address = "172.18.0.9" if host == "visuals-module" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path
        if request.headers.get("host", "").startswith("files.example.org"):
            data = self.files.get(path)
            return httpx.Response(200, content=data) if data is not None else httpx.Response(404)
        if path in self.module_files:
            return httpx.Response(200, content=self.module_files[path])
        if path == "/sonara/v1/health":
            return httpx.Response(200, json={"status": "ok"})
        if path in ("/sonara/v1/activate", "/sonara/v1/deactivate", "/sonara/v1/configure"):
            return httpx.Response(200, json={})
        if path == "/sonara/v1/ui/slots/facts":
            album = request.url.params.get("album_id")
            return httpx.Response(200, json={"blocks": [
                {"type": "chips", "items": [{"text": "FLAC"}, {"text": "Jazz", "href": "/genres/jazz"}]},
                {"type": "properties", "items": [{"label": "Album", "value": str(album)}]},
                {"type": "progress", "label": "Listened", "value": 3, "max": 10},
                {"type": "callout", "tone": "good", "title": "Tip", "text": "Try the vinyl edition."},
                {"type": "columns", "columns": [[{"type": "text", "text": "left"}], [{"type": "divider"}]]},
                {"type": "input", "action": "save", "placeholder": "A note", "button": "Save"},
                {"type": "albums", "album_ids": []}, {"type": "artists", "artist_ids": []}]})  # fmt: skip
        if path == "/sonara/v1/ui/slots/now":
            return httpx.Response(
                200, json={"blocks": [{"type": "text", "text": request.url.params["track_id"]}]}
            )
        if path == "/sonara/v1/ui/markers/chapters":
            return httpx.Response(200, json={
                "markers": [{"position_ms": 1000, "label": "Intro"}, {"position_ms": 30000, "label": "Verse", "kind": "cue"}],
                "ranges": [{"start_ms": 0, "end_ms": 5000, "label": "Silence", "tone": "warning"}]})  # fmt: skip
        return httpx.Response(404, json={"error": "unknown"})


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> Net:
    fake = Net()
    monkeypatch.setattr(outbound, "resolver", fake.resolve)
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(fake.handle))
    hooks.forget_targets()
    return fake


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session, net: Net) -> dict[str, Any]:
    from sonara.services.library import scanner

    make_mp3(music_dir / "road.mp3", title="Open Road", artist="Highway Band", album="Somewhere", seconds=30)
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    track = admin.get("/api/v1/tracks").json()["items"][0]
    return {"admin": admin, "track": track}


def install(admin: ApiClient, manifest: dict[str, Any], *, grant: list[str] | None = None) -> dict[str, Any]:
    r = admin.post("/api/v1/modules", json={"manifest": manifest})
    assert r.status_code == 201, r.text
    granted = manifest["permissions"] if grant is None else grant
    denied = [p for p in manifest["permissions"] if p not in granted]
    r = admin.post(f"/api/v1/modules/{manifest['id']}/permissions", json={"grant": granted, "deny": denied})
    assert r.status_code == 200, r.text
    r = admin.post(f"/api/v1/modules/{manifest['id']}/enable")
    assert r.status_code == 200, r.text
    return r.json()


# --- manifests --------------------------------------------------------------------------------------------------


def broken(change: Any) -> dict[str, Any]:
    data = copy.deepcopy(MANIFEST)
    change(data)
    return data


@pytest.mark.parametrize(
    ("change", "message"),
    [
        (lambda d: d["permissions"].remove("ui:custom_code"), "ui:custom_code"),
        (lambda d: d.pop("assets"), "need assets"),
        (lambda d: d["frontend"]["components"][0].update(entry="missing.html"), "isn't in assets.files"),
        (lambda d: d["frontend"]["components"][0].update(entry="js/app.js"), "an .html file"),
        (
            lambda d: d["frontend"]["components"][0].update(capabilities=["camera"]),
            "unknown component capabilities",
        ),
        (lambda d: d["frontend"]["slots"][2].update(component="bars"), "isn't an embed component"),
        (lambda d: d["frontend"]["slots"][0].update(slot="footer.left"), "unknown slot"),
        (lambda d: d["frontend"]["slots"][0].update(component="board"), "either source"),
        (lambda d: d["permissions"].remove("playback:read"), "playback:read"),
        (lambda d: d["permissions"].remove("library:read"), "library:read"),
        (lambda d: d["frontend"].pop("page_actions"), "module.actions needs frontend.page_actions"),
        (
            lambda d: d["assets"]["files"].append({"path": "x.exe", "sha256": "0" * 64}),
            "file type not allowed",
        ),
        (lambda d: d["assets"]["files"].append({"path": "../x.js", "sha256": "0" * 64}), "manifest.assets"),
        (lambda d: d.pop("entrypoint"), "entrypoint"),
        (
            lambda d: d["frontend"].update(rewind_cards=[{"id": "r", "title": "R", "component": "board"}]),
            "declarative",
        ),
    ],
)
def test_manifest_rules(change: Any, message: str) -> None:
    with pytest.raises(Exception) as caught:  # noqa: PT011 - ValidationFailed carries the field messages
        mf.validate(broken(change))
    assert message in json.dumps(getattr(caught.value, "details", {}) or str(caught.value)), caught.value


def test_static_module_rules() -> None:
    mf.validate(STATIC)
    for change, message in (
        (lambda d: d.update(entrypoint="http://x:8080"), "entrypoint"),
        (lambda d: d["permissions"].append("library:read"), "only ask for ui:custom_code"),
        (lambda d: d["assets"].pop("base_url"), "base_url"),
        (lambda d: d["frontend"].update(sidebar=[{"id": "p", "title": "P", "source": "/p"}]), "p (source)"),
    ):
        data = copy.deepcopy(STATIC)
        change(data)
        with pytest.raises(Exception) as caught:  # noqa: PT011
            mf.validate(data)
        assert message in json.dumps(getattr(caught.value, "details", {})), caught.value


def test_new_blocks_validate() -> None:
    page = extensions.Page.model_validate({"blocks": [
        {"type": "columns", "columns": [[{"type": "heading", "text": "a"}], [{"type": "chips", "items": [{"text": "x"}]}]]},
    ]})  # fmt: skip
    assert page.blocks[0].type == "columns"
    for bad in (
        {"type": "columns", "columns": [[{"type": "columns", "columns": [[], []]}], []]},  # one level only
        {"type": "chips", "items": [{"text": "x", "href": "javascript:alert(1)"}]},
        {"type": "progress", "label": "x", "value": 5, "max": 0},
        {"type": "input", "action": "Not An Action", "placeholder": "x", "button": "Go"},
    ):
        with pytest.raises(ValueError):  # noqa: PT011
            extensions.Page.model_validate({"blocks": [bad]})


# --- custom components ------------------------------------------------------------------------------------------


def test_component_files_are_fetched_checked_and_served_in_a_sandbox(lib: dict[str, Any], net: Net, db: Session,
                                                                     client: TestClient) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    install(admin, MANIFEST)
    stored = {
        a.path: a.size for a in db.scalars(select(ModuleAsset).where(ModuleAsset.module_id == MODULE_ID))
    }
    assert stored == {"index.html": len(INDEX), "js/app.js": len(APP_JS)}
    detail = admin.get(f"/api/v1/modules/{MODULE_ID}").json()
    assert detail["assets"]["stored"] == 2 and detail["assets"]["error"] is None

    ext = admin.get("/api/v1/modules/extensions").json()["items"]
    entry = next(e for e in ext if e["module"]["id"] == MODULE_ID)
    components = {c["id"]: c for c in entry["components"]}
    assert components["bars"]["target"] == "seek_bar" and components["board"]["height"] == 200
    url = components["bars"]["url"]
    assert url.startswith(f"/api/v1/modules/{MODULE_ID}/ui-assets/") and url.endswith("/index.html")
    # without shared listening, a component that sees the music can't send data to the module
    assert components["scope"]["capabilities"] == ["audio.spectrum"]
    assert admin.put("/api/v1/me/module-sharing", json={"share_activity": True}).status_code == 200
    ext = admin.get("/api/v1/modules/extensions").json()["items"]
    scope = next(c for e in ext for c in e["components"] if c["id"] == "scope")
    assert scope["capabilities"] == ["audio.spectrum", "module.actions"]

    # served without signing in (the address carries the token), with the sandbox policy
    anonymous = TestClient(client.app, base_url="https://testserver")
    r = anonymous.get(url)
    assert r.status_code == 200 and r.content == INDEX
    assert r.headers["content-type"].startswith("text/html")
    policy = r.headers["content-security-policy"]
    assert policy.startswith("sandbox allow-scripts;") and "connect-src 'none'" in policy
    assert "allow-same-origin" not in policy and r.headers["x-content-type-options"] == "nosniff"
    r = anonymous.get(url.replace("index.html", "js/app.js"))
    assert r.status_code == 200 and r.headers["content-type"].startswith("text/javascript")
    assert r.headers["access-control-allow-origin"] == "*"
    assert anonymous.get(url.replace("index.html", "nope.js")).status_code == 404
    token = url.split("/")[-2]
    assert anonymous.get(url.replace(token, "0" * 32)).status_code == 404

    # revoking ui:custom_code removes the files and the components
    r = admin.post(f"/api/v1/modules/{MODULE_ID}/permissions", json={"grant": [], "deny": ["ui:custom_code"]})
    assert r.status_code == 200
    assert db.scalars(select(ModuleAsset).where(ModuleAsset.module_id == MODULE_ID)).all() == []
    assert anonymous.get(url).status_code == 404
    ext = admin.get("/api/v1/modules/extensions").json()["items"]
    assert all(e["components"] == [] for e in ext if e["module"]["id"] == MODULE_ID)


def test_a_wrong_checksum_keeps_components_off(lib: dict[str, Any], net: Net, db: Session) -> None:
    admin: ApiClient = lib["admin"]
    net.module_files["/sonara/v1/assets/js/app.js"] = b"tampered"
    result = install(admin, MANIFEST)
    assert "checksum" in (result.get("warning") or "")
    module = db.get(Module, MODULE_ID)
    assert module is not None and "checksum" in str(module.assets_error)
    assert admin.get(f"/api/v1/modules/{MODULE_ID}").json()["assets"]["error"]
    ext = admin.get("/api/v1/modules/extensions").json()["items"]
    assert all(e["components"] == [] for e in ext if e["module"]["id"] == MODULE_ID)
    net.module_files["/sonara/v1/assets/js/app.js"] = APP_JS
    assert admin.post(f"/api/v1/modules/{MODULE_ID}/reload").status_code == 200
    db.expire_all()
    assert db.get(Module, MODULE_ID).assets_error is None  # type: ignore[union-attr]


def test_static_modules_need_no_service(lib: dict[str, Any], net: Net, db: Session) -> None:
    admin: ApiClient = lib["admin"]
    result = install(admin, STATIC)
    assert result.get("warning") is None
    detail = admin.get(f"/api/v1/modules/{STATIC_ID}").json()
    assert detail["runtime"] == "static" and detail["entrypoint"] is None and detail["health"] == "healthy"
    assert detail["assets"]["source"] == "https://files.example.org/spectrum/1.0.0/"
    assert not any(r.headers.get("host", "").startswith("visuals-module") for r in net.requests)
    ext = admin.get("/api/v1/modules/extensions").json()["items"]
    spectrum = next(c for e in ext for c in e["components"] if c["id"] == "spectrum")
    assert spectrum["target"] == "visualizer"


# --- slots and markers ------------------------------------------------------------------------------------------


def test_slots_carry_their_context(lib: dict[str, Any], net: Net, client: TestClient) -> None:
    admin: ApiClient = lib["admin"]
    install(admin, MANIFEST)
    album_id = lib["track"]["album"]["id"]
    ext = admin.get("/api/v1/modules/extensions").json()["items"]
    slots = {s["id"]: s for e in ext for s in e["slots"]}
    assert slots["facts"]["slot"] == "album.header" and slots["facts"]["context"] == "album_id"
    assert "lyrics-meter" not in slots  # what's playing: only for people who share their listening
    r = admin.get(f"/api/v1/modules/{MODULE_ID}/slots/facts", params={"album_id": album_id})
    assert r.status_code == 200, r.text
    blocks = r.json()["blocks"]
    assert [b["type"] for b in blocks][:3] == ["chips", "properties", "progress"]
    assert blocks[1]["items"][0]["value"] == album_id
    assert admin.get(f"/api/v1/modules/{MODULE_ID}/slots/facts").status_code == 422  # context missing
    r = admin.get(
        f"/api/v1/modules/{MODULE_ID}/slots/facts", params={"album_id": album_id, "track_id": album_id}
    )
    assert r.status_code == 422  # only the slot's own context
    # now playing slots and markers need shared listening
    track_id = lib["track"]["id"]
    assert (
        admin.get(
            f"/api/v1/modules/{MODULE_ID}/slots/lyrics-meter", params={"track_id": track_id}
        ).status_code
        == 403
    )
    assert (
        admin.get(f"/api/v1/modules/{MODULE_ID}/markers/chapters", params={"track_id": track_id}).status_code
        == 403
    )
    assert admin.put("/api/v1/me/module-sharing", json={"share_activity": True}).status_code == 200
    r = admin.get(f"/api/v1/modules/{MODULE_ID}/slots/lyrics-meter", params={"track_id": track_id})
    assert r.status_code == 200 and r.json()["blocks"][0]["text"] == track_id
    r = admin.get(f"/api/v1/modules/{MODULE_ID}/markers/chapters", params={"track_id": track_id})
    assert r.status_code == 200, r.text
    assert r.json()["markers"][1] == {"position_ms": 30000, "label": "Verse", "kind": "cue"}
    assert r.json()["ranges"][0]["tone"] == "warning"


# --- themes -----------------------------------------------------------------------------------------------------

DARK = {"background": "#0b0d10", "surface": "#14171c", "surface_alt": "#1b1f26", "text": "#f2f4f7",
        "text_muted": "#a3acb9", "accent": "#a78bfa", "accent_text": "#0b0d10", "border": "#262b33",
        "danger": "#ff6b6b", "success": "#3ecf8e", "warning": "#ffb020", "focus": "#a78bfa"}  # fmt: skip


def theme(**extra: Any) -> dict[str, Any]:
    return {"id": "community.example.neon", "type": "theme", "name": "Neon", "version": "1.0.0",
            "modes": {"dark": dict(DARK)}, **extra}  # fmt: skip


def test_theme_components_and_extra_tokens(lib: dict[str, Any]) -> None:
    admin: ApiClient = lib["admin"]
    data = theme(components={"seek_bar": {"style": "mirrored", "bars": 120}, "cards": {"shadow": "glow"},
                             "typography": {"heading_font": "serif", "scale": 1.1}, "icons": {"stroke": "bold"}})  # fmt: skip
    data["modes"]["dark"].update(sidebar="#08090b", player="#101216", glow="#7c3aed", waveform_played="#c4b5fd",
                                 waveform_rest="#14171c")  # fmt: skip
    r = admin.post("/api/v1/themes", json={"theme": data})
    assert r.status_code == 201, r.text
    out = r.json()["theme"]
    assert out["components"]["seek_bar"] == {"style": "mirrored", "bars": 120, "gap": 1, "rounded": True,
                                             "component": None, "fallback": "plain"}  # fmt: skip
    assert out["components"]["player_bar"]["layout"] == "standard"  # defaults fill in
    from sonara.models import Theme

    with session_scope() as db:
        stored = db.get(Theme, "community.example.neon")
        assert stored is not None and stored.components["seek_bar"] == {"style": "mirrored", "bars": 120}
    assert out["modes"]["dark"]["glow"] == "#7c3aed"
    checks = {(c["foreground"], c["background"]) for c in out["contrast"]["dark"]["checks"]}
    assert ("text", "sidebar") in checks and ("waveform_played", "player") in checks
    assert any("unplayed part of the waveform" in w for w in out["contrast"]["dark"]["warnings"])
    listing = admin.get("/api/v1/themes").json()
    assert listing["defaults"]["seek_bar"]["style"] == "plain"  # a slim line by default
    assert listing["defaults"]["typography"]["heading_weight"] is None  # Sonara's own weight

    low = theme()
    low["modes"]["dark"]["sidebar"] = "#e0e0e0"
    r = admin.post("/api/v1/themes/check", json={"theme": low})
    assert r.status_code == 422 and "text on sidebar" in json.dumps(r.json())
    r = admin.post(
        "/api/v1/themes/check", json={"theme": theme(components={"seek_bar": {"style": "module"}})}
    )
    assert r.status_code == 422
    r = admin.post(
        "/api/v1/themes/check", json={"theme": theme(components={"background": {"style": "image"}})}
    )
    assert r.status_code == 422 and "images.background" in json.dumps(r.json())


def test_themes_require_modules(lib: dict[str, Any], net: Net) -> None:
    admin: ApiClient = lib["admin"]
    data = theme(requires=[{"id": MODULE_ID, "minimum_version": "1.0.0"}, {"id": STATIC_ID}],
                 suggests=[{"type": "template", "id": "io.github.open-sonara.nocturne-layout"}],
                 components={"seek_bar": {"style": "module", "component": f"{MODULE_ID}:bars", "fallback": "waveform"},
                             "now_playing": {"visualizer": f"{STATIC_ID}:spectrum"}})  # fmt: skip
    unlisted = copy.deepcopy(data)
    unlisted["requires"] = unlisted["requires"][:1]
    r = admin.post("/api/v1/themes/check", json={"theme": unlisted})
    assert r.status_code == 422 and "requires" in json.dumps(r.json())
    r = admin.post("/api/v1/themes", json={"theme": data})
    assert r.status_code == 201, r.text
    assert [(q["id"], q["status"]) for q in r.json()["theme"]["requires"]] == [(MODULE_ID, "missing"),
                                                                                (STATIC_ID, "missing")]  # fmt: skip
    install(admin, MANIFEST)
    admin.post("/api/v1/modules", json={"manifest": STATIC})
    got = admin.get("/api/v1/themes/community.example.neon").json()
    assert {q["id"]: q["status"] for q in got["requires"]} == {MODULE_ID: "enabled", STATIC_ID: "installed"}
    assert got["suggests"] == [{"type": "template", "id": "io.github.open-sonara.nocturne-layout"}]


def test_albums_and_artists_by_ids(lib: dict[str, Any]) -> None:
    admin: ApiClient = lib["admin"]
    album, artist = lib["track"]["album"]["id"], lib["track"]["artists"][0]["id"]
    missing = "0190f5a4-0000-7000-8000-00000000abcd"
    r = admin.get("/api/v1/albums", params=[("ids", missing), ("ids", album)])
    assert r.status_code == 200 and [a["id"] for a in r.json()["items"]] == [album]
    r = admin.get("/api/v1/artists", params=[("ids", artist)])
    assert [a["id"] for a in r.json()["items"]] == [artist]
    assert admin.get("/api/v1/albums", params=[("ids", album)] * 51).status_code == 422


def test_layout_home_can_be_a_module_page(lib: dict[str, Any], net: Net) -> None:
    admin: ApiClient = lib["admin"]
    manifest = copy.deepcopy(MANIFEST)
    manifest["frontend"]["sidebar"] = [{"id": "board", "title": "Board", "component": "board"}]
    install(admin, manifest)
    r = admin.post(
        "/api/v1/me/workspace/layouts", json={"name": "Mine", "config": {"home": f"module:{MODULE_ID}:board"}}
    )
    assert r.status_code == 201, r.text
    r = admin.post(
        "/api/v1/me/workspace/layouts", json={"name": "Bad", "config": {"home": "module:Bad Id:x"}}
    )
    assert r.status_code == 422


def test_protocol_and_theme_schema_documents_are_current() -> None:
    from sonara.services.modules import protocol

    root = Path(__file__).resolve().parents[3] / "docs"
    assert (root / "module-protocol-v1.json").read_text(encoding="utf-8") == protocol.render()
    assert (root / "theme-schema-v1.json").read_text(encoding="utf-8") == themes.schema_document()
    described = protocol.describe()
    assert set(described["slots"]) == set(mf.SLOTS)
    assert described["components"]["targets"] == list(mf.COMPONENT_TARGETS)


def test_token_rotates_daily_and_yesterday_still_works(lib: dict[str, Any], net: Net, db: Session) -> None:
    admin: ApiClient = lib["admin"]
    install(admin, MANIFEST)
    module = db.get(Module, MODULE_ID)
    assert module is not None
    import time

    today = int(time.time() // assets.DAY)
    assert assets.token(module, day=today) != assets.token(module, day=today - 1)
    assert assets._valid(module, assets.token(module, day=today - 1))
    assert not assets._valid(module, assets.token(module, day=today - 2))


def test_a_person_with_the_permission_sees_components_others_dont(lib: dict[str, Any], net: Net,
                                                                  client: TestClient) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    manifest = copy.deepcopy(MANIFEST)
    manifest["frontend"]["components"][2]["permission"] = "system.manage"
    install(admin, manifest)
    r = admin.post(
        "/api/v1/users", json={"username": "listener", "password": "a-long-password-1", "roles": ["user"]}
    )
    assert r.status_code == 201
    with TestClient(client.app, base_url="https://testserver") as c:
        user = login(c, "listener", "a-long-password-1")
        ext = user.get("/api/v1/modules/extensions").json()["items"]
        ids = {comp["id"] for e in ext for comp in e["components"]}
        assert "board" not in ids and "bars" in ids
