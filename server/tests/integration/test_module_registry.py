"""Phase 22: the official and community module directories (signatures, checksums, explicit installs, updates)."""

from __future__ import annotations

import base64
import copy
import hashlib
import json
import socket
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.core.config import get_settings
from sonara.core.redis import get_redis
from sonara.models import Module, ModuleVersion
from sonara.services.modules import registry
from tests.helpers import ApiClient, complete_setup

pytestmark = pytest.mark.integration

INDEX_URL = "https://registry.example.org/registry.json"  # the official directory
COMMUNITY_URL = "https://community.example.org/registry.json"
MODULE_ID = "community.example.hello"


def manifest(version: str, **extra: Any) -> dict[str, Any]:
    return {"id": MODULE_ID, "name": "Hello Sonara", "version": version, "sonara_api_version": "1",
            "minimum_sonara_version": "0.1.0", "runtime": "container", "entrypoint": "http://hello:8080",
            "capabilities": ["ui_extension"], "permissions": ["library:read"], **extra}  # fmt: skip


class Directory:
    """A registry host and a release host behind fake DNS."""

    def __init__(self) -> None:
        self.key = Ed25519PrivateKey.generate()
        self.files: dict[str, bytes] = {}
        self.requests: list[str] = []
        self.publish({"1.0.0": manifest("1.0.0")})

    @property
    def public_key(self) -> str:
        raw = self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        return base64.b64encode(raw).decode()

    def publish(self, manifests: dict[str, dict[str, Any]], *, official: bool = True, tamper: bool = False,
                extra_releases: list[dict[str, Any]] | None = None) -> None:  # fmt: skip
        releases = []
        for version, data in manifests.items():
            url = f"https://modules.example.org/hello/{version}/manifest.json"
            raw = json.dumps(data).encode()
            self.files[url] = raw
            releases.append({"version": version, "manifest_url": url, "sonara_api_version": data["sonara_api_version"],
                             "minimum_sonara_version": data["minimum_sonara_version"],
                             "manifest_sha256": hashlib.sha256(raw).hexdigest(),
                             "manifest_signature": base64.b64encode(self.key.sign(raw)).decode()})  # fmt: skip
        index = {
            "registry_version": 1, "name": "Test directory", "updated_at": "2026-11-28T00:00:00Z",
            "modules": [
                {"id": MODULE_ID, "name": "Hello Sonara", "description": "Says hello.", "author": "Zoey Hart",
                 "license": "MIT", "official": official, "categories": ["ui_extension", "not_a_category"],
                 "repository": "https://github.com/example/hello", "documentation": "https://example.org/docs",
                 "security_review": {"status": "reviewed", "reviewer": "Sonara maintainers"},
                 "releases": releases + (extra_releases or [])},
                {"id": "Broken Entry", "name": "x", "releases": []},
            ],
        }  # fmt: skip
        raw_index = json.dumps(index).encode()
        self.files[INDEX_URL] = raw_index
        signature = self.key.sign(raw_index if not tamper else raw_index + b" ")
        self.files[INDEX_URL + ".sig"] = base64.b64encode(signature)

    def publish_community(self, *entries: dict[str, Any]) -> None:
        index = {"registry_version": 1, "name": "Community", "modules": list(entries)}
        self.files[COMMUNITY_URL] = json.dumps(index).encode()

    def resolve(self, host: str, port: int, **_: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = f"https://{request.headers['host']}{request.url.path}"
        self.requests.append(url)
        if url in self.files:
            return httpx.Response(200, content=self.files[url])
        return httpx.Response(404)


@pytest.fixture
def directory(monkeypatch: pytest.MonkeyPatch) -> Directory:
    fake = Directory()
    monkeypatch.setattr(outbound, "resolver", fake.resolve)
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(fake.handle))
    monkeypatch.setattr(get_settings(), "official_modules_url", INDEX_URL)
    monkeypatch.setattr(get_settings(), "official_modules_public_key", fake.public_key)
    monkeypatch.setattr(get_settings(), "community_modules_url", None)
    monkeypatch.setattr(get_settings(), "community_modules_public_key", None)
    for kind in registry.KINDS:
        get_redis().delete(f"{registry.CACHE_KEY}:{kind}")
    return fake


def test_signed_directory_install_and_updates(client: TestClient, db: Session, directory: Directory) -> None:
    admin: ApiClient = complete_setup(client)
    listing = admin.get("/api/v1/modules/registry").json()
    registry_dir, official, community = listing["directories"]
    assert registry_dir["kind"] == "registry" and registry_dir["configured"] is False
    assert listing["configured"] and official["kind"] == "official" and community["configured"] is False
    assert official["verified"] and official["error"] is None and official["module_count"] == 1
    (entry,) = listing["modules"]
    assert (
        entry["official"] is True
        and entry["directory"] == "official"
        and entry["categories"] == ["ui_extension"]
    )
    assert entry["security_review"]["status"] == "reviewed" and entry["installed_version"] is None
    assert entry["latest_compatible"] == "1.0.0" and official["skipped"][0]["id"] == "Broken Entry"
    assert listing["server_version"]
    # A preview shows what the release asks for, checked like an install, and registers nothing.
    preview = admin.get(f"/api/v1/modules/registry/{MODULE_ID}/preview").json()
    assert (
        preview["version"] == "1.0.0" and preview["official"] is True and preview["signature_checked"] is True
    )
    assert [p["id"] for p in preview["permissions"]] == ["library:read"] and preview["compatible"] is True
    # Nothing is installed until an administrator asks; the module then waits, switched off, for review.
    assert db.get(Module, MODULE_ID) is None
    installed = admin.post(f"/api/v1/modules/registry/{MODULE_ID}/install", json={})
    assert installed.status_code == 200, installed.text
    body = installed.json()
    assert body["action"] == "installed" and body["module"]["status"] == "registered"
    assert body["module"]["official"] is True
    assert [p["status"] for p in body["module"]["permissions"]] == ["requested"]
    db.expire_all()
    (version,) = db.query(ModuleVersion).filter(ModuleVersion.module_id == MODULE_ID).all()
    assert version.source == "registry"
    assert (
        admin.post(f"/api/v1/modules/registry/{MODULE_ID}/install", json={}).status_code == 409
    )  # same version

    # A newer release is flagged, never installed by the scheduled check.
    directory.publish(
        {"1.0.0": manifest("1.0.0"), "1.1.0": manifest("1.1.0", description="Now says goodbye.")}
    )
    assert registry.check() == {"modules": 1, "themes": 0, "templates": 0, "updates": 1, "failed": 0}
    db.expire_all()
    module = db.get(Module, MODULE_ID)
    assert module is not None and module.version == "1.0.0" and module.update_available == "1.1.0"
    listing = admin.get("/api/v1/modules/registry").json()
    assert listing["modules"][0]["update_available"] == "1.1.0"
    updated = admin.post(f"/api/v1/modules/registry/{MODULE_ID}/install", json={"version": "1.1.0"}).json()
    assert updated["action"] == "updated" and updated["module"]["version"] == "1.1.0"
    assert updated["module"]["update_available"] is None

    # Releases for newer servers are listed but not offered.
    directory.publish({"1.1.0": manifest("1.1.0", description="Now says goodbye."),
                       "9.0.0": manifest("9.0.0", minimum_sonara_version="99.0.0")})  # fmt: skip
    listing = admin.post("/api/v1/modules/registry/refresh").json()
    entry = listing["modules"][0]
    assert (
        entry["latest"] == "9.0.0"
        and entry["latest_compatible"] == "1.1.0"
        and entry["update_available"] is None
    )
    assert entry["releases"][0]["problems"]
    refused = admin.post(f"/api/v1/modules/registry/{MODULE_ID}/install", json={"version": "9.0.0"})
    assert refused.status_code == 409


def test_checksums_signatures_and_unsigned_directories(client: TestClient, db: Session, directory: Directory,
                                                        monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    admin: ApiClient = complete_setup(client)
    # A manifest that doesn't match its checksum is refused.
    directory.publish({"1.0.0": manifest("1.0.0")})
    url = "https://modules.example.org/hello/1.0.0/manifest.json"
    directory.files[url] = json.dumps(
        manifest("1.0.0", permissions=["library:read", "library:write"])
    ).encode()
    response = admin.post(f"/api/v1/modules/registry/{MODULE_ID}/install", json={})
    assert response.status_code == 409 and "checksum" in response.json()["error"]["message"]
    assert db.get(Module, MODULE_ID) is None

    # A tampered index signature hides the directory.
    directory.publish({"1.0.0": manifest("1.0.0")}, tamper=True)
    listing = admin.post("/api/v1/modules/registry/refresh").json()
    assert "signature" in listing["directories"][1]["error"]
    get_redis().delete(f"{registry.CACHE_KEY}:official")
    listing = admin.get("/api/v1/modules/registry").json()
    assert listing["modules"] == [] and "signature" in listing["directories"][1]["error"]

    # Without a key the directory is shown unverified, and nothing in it counts as official.
    monkeypatch.setattr(get_settings(), "official_modules_public_key", None)
    listing = admin.post("/api/v1/modules/registry/refresh").json()
    assert listing["directories"][1]["verified"] is False and listing["directories"][1]["error"] is None
    assert listing["modules"][0]["official"] is False
    installed = admin.post(f"/api/v1/modules/registry/{MODULE_ID}/install", json={}).json()
    assert installed["module"]["official"] is False

    # Release manifests must be public https addresses.
    bad = copy.deepcopy(manifest("2.0.0"))
    directory.publish({"1.0.0": manifest("1.0.0")}, extra_releases=[{
        "version": "2.0.0", "manifest_url": "https://127.0.0.1/manifest.json",
        "manifest_sha256": hashlib.sha256(json.dumps(bad).encode()).hexdigest()}])  # fmt: skip
    admin.post("/api/v1/modules/registry/refresh")
    response = admin.post(f"/api/v1/modules/registry/{MODULE_ID}/install", json={"version": "2.0.0"})
    assert response.status_code == 422


def test_official_and_community_directories(client: TestClient, db: Session, directory: Directory,
                                             monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    admin: ApiClient = complete_setup(client)
    other = manifest("0.3.0", id="community.example.other", name="Other")
    raw = json.dumps(other).encode()
    directory.files["https://modules.example.org/other/0.3.0/manifest.json"] = raw
    release = {
        "version": "0.3.0",
        "manifest_url": "https://modules.example.org/other/0.3.0/manifest.json",
        "manifest_sha256": hashlib.sha256(raw).hexdigest(),
        "minimum_sonara_version": "0.1.0",
    }
    directory.publish_community(
        # A community entry can't make itself official, and can't take over an official module's id.
        {"id": "community.example.other", "name": "Other", "official": True, "repository": "https://github.com/x/o",
         "releases": [release]},
        {"id": MODULE_ID, "name": "Impostor", "releases": [release]},
    )  # fmt: skip
    monkeypatch.setattr(get_settings(), "community_modules_url", COMMUNITY_URL)
    listing = admin.get("/api/v1/modules/registry").json()
    _registry, _official, community = listing["directories"]
    assert community["configured"] and community["verified"] is False and community["module_count"] == 2
    assert {
        "id": MODULE_ID,
        "position": None,
        "problems": ["also listed in the official directory"],
    } in community["skipped"]
    by_id = {m["id"]: m for m in listing["modules"]}
    assert by_id[MODULE_ID]["directory"] == "official" and by_id[MODULE_ID]["name"] == "Hello Sonara"
    assert by_id["community.example.other"]["directory"] == "community"
    assert by_id["community.example.other"]["official"] is False
    # Installing takes each module from its own directory.
    done = admin.post("/api/v1/modules/registry/community.example.other/install", json={}).json()
    assert done["action"] == "installed" and done["module"]["official"] is False
    assert (
        admin.post(
            f"/api/v1/modules/registry/{MODULE_ID}/install", json={"directory": "community"}
        ).status_code
        == 404
    )
    assert (
        admin.post(f"/api/v1/modules/registry/{MODULE_ID}/install", json={}).json()["module"]["official"]
        is True
    )
    assert registry.check()["modules"] == 2


def test_no_directory_configured(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "official_modules_url", None)
    monkeypatch.setattr(get_settings(), "community_modules_url", None)
    admin: ApiClient = complete_setup(client)
    listing = admin.get("/api/v1/modules/registry").json()
    assert listing["configured"] is False and listing["modules"] == []
    assert admin.post(f"/api/v1/modules/registry/{MODULE_ID}/install", json={}).status_code == 409
    assert registry.check() == {"disabled": 1}


def test_directories_set_on_the_page(client: TestClient, db: Session, directory: Directory) -> None:
    """An administrator sets the directories on the website; that replaces their environment variables, and "use the
    server's setting" goes back to them."""
    from sonara.models import AuditLog
    from sonara.services.modules import directory_settings
    from tests.helpers import login

    admin: ApiClient = complete_setup(client)
    url = "/api/v1/modules/directories"
    official = next(d for d in admin.get(url).json()["directories"] if d["kind"] == "official")
    assert official["source"] == "environment" and official["url"] == INDEX_URL
    assert official["public_key"] == directory.public_key and official["environment"]["url"] == INDEX_URL
    assert official["env"] == {
        "url": "SONARA_OFFICIAL_MODULES_URL",
        "public_key": "SONARA_OFFICIAL_MODULES_PUBLIC_KEY",
    }
    listing = admin.get(url).json()
    assert [d["kind"] for d in listing["directories"]] == ["registry", "official", "community"]
    assert "official_public_key" in listing["directories"][0] and listing["project_registry"]["url"].endswith(
        "/Sonara-Registry/main/registry.json"
    )

    # Off on the page, though the environment sets it.
    saved = admin.put(f"{url}/official", json={"url": "", "public_key": ""}).json()
    official = saved["directories"][1]
    assert official["source"] == "settings" and official["url"] is None
    assert official["environment"]["url"] == INDEX_URL
    state = admin.get("/api/v1/modules/registry").json()
    assert state["configured"] is False and state["modules"] == []

    # The same address with another key: checked again at once (not the cached copy), and refused.
    other = (
        Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    )
    admin.put(f"{url}/official", json={"url": INDEX_URL, "public_key": base64.b64encode(other).decode()})
    state = admin.get("/api/v1/modules/registry").json()
    assert "signature" in state["directories"][1]["error"] and state["modules"] == []

    # Back to the environment: signed and listed again.
    back = admin.delete(f"{url}/official").json()
    assert back["directories"][1]["source"] == "environment"
    state = admin.get("/api/v1/modules/registry").json()
    assert state["directories"][1]["verified"] is True and state["modules"][0]["id"] == MODULE_ID

    # The community directory set here only (nothing in the environment); workers read it too.
    admin.put(f"{url}/community", json={"url": COMMUNITY_URL})
    directory_settings.invalidate()
    assert registry.configured_url("community") == COMMUNITY_URL
    assert registry.public_key("community") is None

    # Checked before anything is saved.
    for kind, body in (
        ("official", {"url": "ftp://registry.example.org/registry.json"}),
        ("official", {"url": "https://user:secret@registry.example.org/registry.json"}),
        ("official", {"url": INDEX_URL, "public_key": "not a key"}),
        ("official", {"url": INDEX_URL, "official_public_key": directory.public_key}),
    ):
        assert admin.put(f"{url}/{kind}", json=body).status_code == 422, body
    assert admin.put(f"{url}/elsewhere", json={"url": INDEX_URL}).status_code == 422
    assert admin.get(url).json()["directories"][1]["source"] == "environment"
    actions = db.scalars(select(AuditLog.action).where(AuditLog.action == "modules.directories.update")).all()
    assert len(actions) == 4

    admin.post("/api/v1/users", json={"username": "bob", "password": "bob-password-1", "roles": ["user"]})
    bob = login(client, "bob", "bob-password-1")
    assert bob.get(url).status_code == 403
    assert bob.put(f"{url}/official", json={"url": ""}).status_code == 403
    assert bob.delete(f"{url}/official").status_code == 403


def test_official_directories_are_the_default(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """With nothing configured anywhere, the three directories are the Sonara project's; a variable that is set (even
    to nothing) or a directory saved on the page takes over, and a directory set in the environment never borrows the
    default keys."""
    from sonara.services.modules import directory_settings

    admin: ApiClient = complete_setup(client)
    for name in ("SONARA_REGISTRY_URL", "SONARA_OFFICIAL_MODULES_URL", "SONARA_COMMUNITY_MODULES_URL"):
        monkeypatch.delenv(name, raising=False)
    for attr in ("registry_url", "official_modules_url", "community_modules_url"):
        monkeypatch.setattr(get_settings(), attr, None)
    key = directory_settings.OFFICIAL_KEY
    listing = admin.get("/api/v1/modules/directories").json()
    by_kind = {d["kind"]: d for d in listing["directories"]}
    raw = "https://raw.githubusercontent.com/Open-Sonara"
    assert by_kind["registry"]["source"] == "default"
    assert by_kind["registry"]["url"] == f"{raw}/Sonara-Registry/main/registry.json"
    assert by_kind["registry"]["public_key"] == key and by_kind["registry"]["official_public_key"] == key
    assert by_kind["official"]["url"] == f"{raw}/Sonara-Modules/main/registry.json"
    assert by_kind["community"]["url"] == f"{raw}/Sonara-Registry/main/community.json"
    assert all(d["source"] == "default" and d["environment_source"] == "default" for d in by_kind.values())
    assert listing["defaults"]["official"] == {
        "url": f"{raw}/Sonara-Modules/main/registry.json",
        "public_key": key,
    }
    assert registry.configured_url("official") == f"{raw}/Sonara-Modules/main/registry.json"
    assert registry.public_key("community") is not None and registry.official_key() is not None

    # Set but empty in the environment (an empty line in .env with docker-compose.yml): off.
    monkeypatch.setenv("SONARA_COMMUNITY_MODULES_URL", "")
    assert registry.configured_url("community") is None
    community = next(
        d for d in admin.get("/api/v1/modules/directories").json()["directories"] if d["kind"] == "community"
    )
    assert community["source"] == "environment" and community["url"] is None

    # An address of one's own in the environment: its keys come from the environment only (none here).
    monkeypatch.setattr(get_settings(), "official_modules_url", INDEX_URL)
    assert registry.configured_url("official") == INDEX_URL and registry.public_key("official") is None

    # Saved on the page beats both.
    admin.put("/api/v1/modules/directories/registry", json={"url": ""})
    directory_settings.invalidate()
    assert registry.configured_url("registry") is None
