"""Phase 25: one registry for modules, themes and templates (official entries signed), themes as data, templates."""

from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import socket
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from PIL import Image
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.core.config import get_settings
from sonara.core.redis import get_redis
from sonara.models import Theme
from sonara.services import themes
from sonara.services.modules import registry
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration

REGISTRY = "https://registry.example.org/registry.json"
DARK = {"background": "#0b0d10", "surface": "#14171c", "surface_alt": "#1b1f26", "text": "#f2f4f7",
        "text_muted": "#a3acb9", "accent": "#a78bfa", "accent_text": "#0b0d10", "border": "#262b33",
        "danger": "#ff6b6b", "success": "#3ecf8e", "warning": "#ffb020", "focus": "#a78bfa"}  # fmt: skip
LIGHT = {"background": "#ffffff", "surface": "#f5f6f8", "surface_alt": "#eceef2", "text": "#14171c",
         "text_muted": "#5b6472", "accent": "#5b21b6", "accent_text": "#ffffff", "border": "#d8dce3",
         "danger": "#c62828", "success": "#1b7f4b", "warning": "#8a5a00", "focus": "#5b21b6"}  # fmt: skip


def theme(
    theme_id: str = "io.github.open-sonara.midnight", version: str = "1.0.0", **extra: Any
) -> dict[str, Any]:
    return {"id": theme_id, "type": "theme", "name": "Midnight", "version": version, "author": "Zoey Hart",
            "license": "MIT", "description": "Deep blue-black with violet.", "modes": {"dark": DARK, "light": LIGHT},
            "radius": 12, "font": "rounded", **extra}  # fmt: skip


def png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (32, 20), (90, 40, 160)).save(out, format="PNG")
    return out.getvalue()


class Registry:
    """A Sonara registry (v2) and its release files behind fake DNS, signed with an official key."""

    def __init__(self) -> None:
        self.key = Ed25519PrivateKey.generate()
        self.files: dict[str, bytes] = {"https://files.example.org/midnight.png": png()}
        self.entries: list[dict[str, Any]] = []

    @property
    def public_key(self) -> str:
        raw = self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        return base64.b64encode(raw).decode()

    def release(self, path: str, data: dict[str, Any], *, sign: bool = True) -> dict[str, Any]:
        url = f"https://files.example.org/{path}"
        raw = json.dumps(data).encode()
        self.files[url] = raw
        release = {"version": data["version"], "manifest_url": url, "manifest_sha256": hashlib.sha256(raw).hexdigest(),
                   "minimum_sonara_version": "0.1.0"}  # fmt: skip
        if sign:
            release["manifest_signature"] = base64.b64encode(self.key.sign(raw)).decode()
        return release

    def add(self, entry: dict[str, Any], *, official: bool, forged: bool = False) -> None:
        if official:
            entry["official_signature"] = base64.b64encode(self.key.sign(registry.canonical(entry))).decode()
        if forged:
            entry["official_signature"] = base64.b64encode(
                Ed25519PrivateKey.generate().sign(registry.canonical(entry))
            ).decode()
        self.entries.append(entry)

    def publish(self) -> None:
        raw = json.dumps({"registry_version": 2, "name": "Sonara registry", "entries": self.entries}).encode()
        self.files[REGISTRY] = raw
        self.files[REGISTRY + ".sig"] = base64.b64encode(self.key.sign(raw))

    def resolve(self, host: str, port: int, **_: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    def handle(self, request: httpx.Request) -> httpx.Response:
        host = request.headers.get("host") or request.url.host
        url = f"https://{host}{request.url.path}"
        return httpx.Response(200, content=self.files[url]) if url in self.files else httpx.Response(404)


@pytest.fixture
def reg(monkeypatch: pytest.MonkeyPatch) -> Registry:
    fake = Registry()
    monkeypatch.setattr(outbound, "resolver", fake.resolve)
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(fake.handle))
    cfg = get_settings()
    monkeypatch.setattr(cfg, "registry_url", REGISTRY)
    monkeypatch.setattr(cfg, "registry_public_key", fake.public_key)
    monkeypatch.setattr(cfg, "official_public_key", fake.public_key)
    get_redis().delete(*(list(get_redis().keys("modules:registry*")) or ["none"]))
    return fake


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


def test_themes_are_validated_and_contrast_checked(admin: ApiClient, db: Session) -> None:
    assert themes.contrast("#ffffff", "#000000") == 21.0
    bad = theme(modes={"dark": {**DARK, "text_muted": "#2a2f38"}})
    r = admin.post("/api/v1/themes", json={"theme": bad})
    assert r.status_code == 422
    assert any(
        "text_muted on background" in m
        for msgs in r.json()["error"]["details"]["fields"].values()
        for m in msgs
    )
    assert admin.post("/api/v1/themes", json={"theme": {**theme(), "css": "body{}"}}).status_code == 422
    assert admin.post("/api/v1/themes", json={"theme": {**theme(), "font": "comic"}}).status_code == 422
    check = admin.post("/api/v1/themes/check", json={"theme": theme()}).json()
    assert check["contrast"]["dark"]["ok"] and check["contrast"]["light"]["ok"]

    r = admin.post("/api/v1/themes", json={"theme": theme()})
    assert r.status_code == 201 and r.json()["action"] == "installed"
    body = r.json()["theme"]
    assert (body["source"], body["official"], body["radius"], body["font"]) == (
        "upload",
        False,
        12,
        "rounded",
    )
    # Everyone can pick it; unknown or switched-off themes can't be chosen.
    prefs = admin.get("/api/v1/me/preferences").json()
    assert (
        admin.put(
            "/api/v1/me/preferences", json={**prefs, "theme_id": "io.github.open-sonara.midnight"}
        ).json()["theme_id"]
        == "io.github.open-sonara.midnight"
    )
    assert (
        admin.put("/api/v1/me/preferences", json={**prefs, "theme_id": "nope.nope.nope"}).status_code == 422
    )
    assert admin.get("/api/v1/themes").json()["selected"] == "io.github.open-sonara.midnight"
    admin.patch("/api/v1/themes/io.github.open-sonara.midnight", json={"enabled": False})
    # resending the unchanged choice is fine (clients send the whole object); choosing it anew is not
    midnight = {**prefs, "theme_id": "io.github.open-sonara.midnight"}
    assert admin.put("/api/v1/me/preferences", json=midnight).status_code == 200
    assert admin.put("/api/v1/me/preferences", json={**prefs, "theme_id": None}).status_code == 200
    assert admin.put("/api/v1/me/preferences", json=midnight).status_code == 422
    assert admin.delete("/api/v1/themes/io.github.open-sonara.midnight").status_code == 204
    db.expire_all()
    assert (
        admin.get("/api/v1/me/preferences").json()["theme_id"] is None
    )  # the choice is cleared with the theme


def test_one_registry_for_modules_themes_and_templates(admin: ApiClient, client: TestClient, db: Session,
                                                       reg: Registry) -> None:  # fmt: skip
    module = {"id": "io.github.open-sonara.hello", "name": "Hello", "version": "1.0.0", "sonara_api_version": "1",
              "minimum_sonara_version": "0.1.0", "runtime": "container", "entrypoint": "http://hello:8080",
              "capabilities": ["ui_extension"], "permissions": ["library:read"]}  # fmt: skip
    image = {
        "url": "https://files.example.org/midnight.png",
        "sha256": hashlib.sha256(reg.files["https://files.example.org/midnight.png"]).hexdigest(),
    }
    midnight = theme(images={"preview": image})
    layout = {"id": "io.github.open-sonara.focus-layout", "type": "template", "kind": "layout", "name": "Focus",
              "version": "1.0.0", "content": {"left": {"style": "simple", "width": 240}, "right": {"open": False}}}  # fmt: skip
    smart = {"id": "community.someone.late-night", "type": "template", "kind": "smart_playlist", "name": "Late night",
             "version": "1.0.0", "content": {"rules": {"match": "all", "rules": [{"field": "title", "op": "contains", "value": "night"}]},
                                             "sort": "added", "limit_tracks": 50}}  # fmt: skip
    naming = {"id": "io.github.open-sonara.year-folders", "type": "template", "kind": "organization", "name": "Years",
              "version": "1.0.0", "content": {"template": "{album_artist}/{year} - {album}/{disc_track} - {title}"}}  # fmt: skip
    common = {"description": "", "author": "Zoey Hart", "license": "MIT"}
    reg.add(
        {
            "type": "module",
            "id": module["id"],
            "name": "Hello",
            **common,
            "releases": [reg.release("hello.json", module)],
        },
        official=True,
    )
    reg.add(
        {
            "type": "theme",
            "id": midnight["id"],
            "name": "Midnight",
            **common,
            "releases": [reg.release("midnight.json", midnight)],
        },
        official=True,
    )
    reg.add({"type": "template", "kind": "layout", "id": layout["id"], "name": "Focus", **common,
             "releases": [reg.release("focus.json", layout)]}, official=True)  # fmt: skip
    reg.add({"type": "template", "kind": "smart_playlist", "id": smart["id"], "name": "Late night", **common,
             "releases": [reg.release("late.json", smart, sign=False)]}, official=False)  # fmt: skip
    reg.add({"type": "template", "kind": "organization", "id": naming["id"], "name": "Years", **common,
             "releases": [reg.release("years.json", naming)]}, official=True)  # fmt: skip
    forged = theme("community.mallory.official", name="Totally Official")
    reg.add({"type": "theme", "id": forged["id"], "name": "Totally Official", **common,
             "releases": [reg.release("forged.json", forged)]}, official=False, forged=True)  # fmt: skip
    reg.add({"type": "widget-thing", "id": "x.y.z", "name": "?", "releases": []}, official=False)
    reg.add({"type": "template", "kind": "future_kind", "id": "x.y.future", "name": "Later", **common,
             "releases": []}, official=False)  # fmt: skip
    reg.add({"type": "template", "kind": "Not a kind!", "id": "x.y.broken", "name": "Broken", **common,
             "releases": []}, official=False)  # fmt: skip
    reg.publish()

    # Modules from the registry show up with the other directories; official by the entry's signature.
    modules = admin.get("/api/v1/modules/registry").json()
    directory = next(d for d in modules["directories"] if d["kind"] == "registry")
    assert directory["verified"] and directory["theme_count"] == 2 and directory["template_count"] == 3
    # A type or template kind from a newer Sonara is counted, not reported as unreadable; a broken one is.
    assert directory["newer"] == 2
    assert [s["id"] for s in directory["skipped"]] == ["x.y.broken"]
    [hello] = modules["modules"]
    assert hello["official"] and hello["directory"] == "registry"

    catalog = admin.get("/api/v1/registry").json()
    assert {t["id"]: t["official"] for t in catalog["themes"]} == {midnight["id"]: True, forged["id"]: False}
    assert {t["id"]: (t["kind"], t["official"]) for t in catalog["templates"]} == {
        layout["id"]: ("layout", True), smart["id"]: ("smart_playlist", False), naming["id"]: ("organization", True)}  # fmt: skip

    # Installing a theme: checksum, official signature, image stored as artwork.
    r = admin.post(f"/api/v1/registry/themes/{midnight['id']}/install", json={})
    assert r.status_code == 200, r.text
    installed = r.json()["theme"]
    assert (
        installed["official"]
        and installed["source"] == "registry"
        and installed["preview_url"].startswith("/api/v1/artwork/")
    )
    assert (
        admin.post(f"/api/v1/registry/themes/{midnight['id']}/install", json={}).status_code == 409
    )  # already installed
    assert db.get(Theme, midnight["id"]) is not None

    # Templates: previewed, then applied as something you own.
    preview = admin.get(f"/api/v1/registry/templates/{layout['id']}").json()
    assert preview["kind"] == "layout" and preview["can_apply"] and preview["official"]
    done = admin.post(f"/api/v1/registry/templates/{layout['id']}/apply", json={"name": "My focus"}).json()
    assert done["kind"] == "layout" and done["name"] == "My focus"
    assert any(saved["name"] == "My focus" and saved["config"]["left"]["style"] == "simple"
               for saved in admin.get("/api/v1/me/workspace").json()["layouts"])  # fmt: skip
    playlist = admin.post(f"/api/v1/registry/templates/{smart['id']}/apply", json={}).json()
    assert (
        playlist["kind"] == "smart_playlist"
        and admin.get(f"/api/v1/playlists/{playlist['playlist_id']}").json()["kind"] == "smart"
    )
    assert (
        admin.post(f"/api/v1/registry/templates/{naming['id']}/apply", json={})
        .json()["organization_template"]
        .startswith("{album_artist}/{year}")
    )
    assert (
        admin.get("/api/v1/settings/library").json()["organization_template"] == naming["content"]["template"]
    )

    # Server-wide templates are for administrators only.
    admin.post(
        "/api/v1/users", json={"username": "lee", "password": "listener-password-1", "roles": ["user"]}
    )
    lee = login(TestClient(client.app, base_url="http://testserver"), "lee", "listener-password-1")
    assert lee.get(f"/api/v1/registry/templates/{naming['id']}").json()["can_apply"] is False
    assert lee.post(f"/api/v1/registry/templates/{naming['id']}/apply", json={}).status_code == 403
    assert lee.post(f"/api/v1/registry/themes/{midnight['id']}/install", json={}).status_code == 403


def test_official_releases_must_be_signed(admin: ApiClient, reg: Registry) -> None:
    unsigned = theme("io.github.open-sonara.paper")
    entry = {
        "type": "theme",
        "id": unsigned["id"],
        "name": "Paper",
        "releases": [reg.release("paper.json", unsigned, sign=False)],
    }
    reg.add(entry, official=True)
    tampered = theme("io.github.open-sonara.tampered")
    release = reg.release("tampered.json", tampered)
    reg.files[release["manifest_url"]] = json.dumps({**tampered, "radius": 0}).encode()
    reg.add({"type": "theme", "id": tampered["id"], "name": "Tampered", "releases": [release]}, official=True)
    reg.publish()
    r = admin.post(f"/api/v1/registry/themes/{unsigned['id']}/install", json={})
    assert r.status_code == 409 and "signature" in r.json()["error"]["message"]
    r = admin.post(f"/api/v1/registry/themes/{tampered['id']}/install", json={})
    assert r.status_code == 409 and "checksum" in r.json()["error"]["message"]
    # An official signature over a changed entry no longer verifies.
    raw = json.loads(reg.files[REGISTRY])
    changed = copy.deepcopy(raw)
    changed["entries"][0]["name"] = "Paper (changed)"
    reg.files[REGISTRY] = json.dumps(changed).encode()
    monkey = get_settings()
    state = registry.parse(reg.files[REGISTRY], kind="registry", verified=False)
    assert state["themes"][0]["official"] is False and monkey.registry_url == REGISTRY


def test_a_long_report_fits_through_the_registry(admin: ApiClient, reg: Registry) -> None:
    """A template is its own manifest: a dashboard or a report of Insights can be longer than any module's."""
    widgets = [{"id": f"t{n}", "type": "text", "options": {"text": "A" * 3900}} for n in range(18)]
    content = {"format": "sonara-insights", "format_version": 1, "kind": "report", "name": "Long",
               "config": {"widgets": widgets}}  # fmt: skip
    template = {"id": "community.someone.long", "type": "template", "kind": "insights_report", "name": "Long",
                "version": "1.0.0", "content": content}  # fmt: skip
    assert len(json.dumps(template)) > registry.MAX_MANIFEST_BYTES
    reg.add({"type": "template", "kind": "insights_report", "id": template["id"], "name": "Long",
             "releases": [reg.release("long.json", template)]}, official=False)  # fmt: skip
    big = theme("community.someone.big", description="B" * registry.MAX_MANIFEST_BYTES)
    reg.add({"type": "theme", "id": big["id"], "name": "Big", "releases": [reg.release("big.json", big)]}, official=False)  # fmt: skip
    reg.publish()
    r = admin.get(f"/api/v1/registry/templates/{template['id']}")
    assert r.status_code == 200, r.text
    assert admin.get(f"/api/v1/registry/themes/{big['id']}").status_code >= 400
