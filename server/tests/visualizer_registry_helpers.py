"""A Sonara registry behind fake DNS for tests of the Visualizer's packages (Phase 44). Nothing here contacts the internet.

``fake = fake_registry(monkeypatch)``, ``fake.publish(package("io.github.ana.dusk", "1.0.0", document("Dusk")))``: a release
can be installed (``POST /registry/templates/{id}/apply``); publishing another version of it keeps the older ones.
``fake.forget()``: as if nobody had looked at the registry yet.
"""

from __future__ import annotations

import base64
import hashlib
import json
import socket
from typing import Any

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from sonara.core import outbound
from sonara.core.config import get_settings
from sonara.core.redis import get_redis

__all__ = ["REGISTRY", "Registry", "collection_file", "fake_registry", "package"]

REGISTRY = "https://registry.example.org/registry.json"


def package(ident: str, version: str, content: dict[str, Any], **more: Any) -> dict[str, Any]:
    """A template file of a preset or a collection."""
    kind = "visualizer_preset" if "scene" in content else "visualizer_collection"
    name = more.pop("name", None) or content.get("name") or content.get("meta", {}).get("name") or "Package"
    return {"id": ident, "type": "template", "kind": kind, "name": str(name), "version": version, "author": "Ana",
            "license": "CC0-1.0", "description": "From a test.", "tags": ["test"], "content": content, **more}  # fmt: skip


def collection_file(name: str, presets: dict[str, dict[str, Any]], **more: Any) -> dict[str, Any]:
    """A collection as a file: all of ``presets``, in their order."""
    return {"format": "sonara.visualizer.collection", "version": 1, "name": name,
            "items": [{"preset": key} for key in presets], "presets": presets, **more}  # fmt: skip


class Registry:
    def __init__(self) -> None:
        self.key = Ed25519PrivateKey.generate()
        self.files: dict[str, bytes] = {}
        self.entries: dict[str, dict[str, Any]] = {}
        self.asked: list[str] = []

    @property
    def public_key(self) -> str:
        raw = self.key.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
        return base64.b64encode(raw).decode()

    def publish(self, *files: dict[str, Any], minimum: str = "0.1.0", **entry: Any) -> None:
        for file in files:
            url = f"https://files.example.org/{file['id']}/{file['version']}.json"
            raw = json.dumps(file).encode()
            self.files[url] = raw
            there = self.entries.setdefault(file["id"], {"releases": []})
            shown = ("id", "type", "kind", "name", "author", "license", "description")
            there.update({k: file[k] for k in shown}, **entry)
            there["releases"].append({"version": file["version"], "manifest_url": url, "minimum_sonara_version": minimum,
                                      "manifest_sha256": hashlib.sha256(raw).hexdigest()})  # fmt: skip
        listed = {"registry_version": 2, "name": "Test registry", "entries": list(self.entries.values())}
        raw = json.dumps(listed).encode()
        self.files[REGISTRY], self.files[f"{REGISTRY}.sig"] = raw, base64.b64encode(self.key.sign(raw))
        self.forget()

    def forget(self) -> None:
        get_redis().delete(*(list(get_redis().keys("modules:registry*")) or ["none"]))

    def resolve(self, host: str, port: int, **_: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    def handle(self, request: httpx.Request) -> httpx.Response:
        url = f"https://{request.headers.get('host') or request.url.host}{request.url.path}"
        self.asked.append(url)
        return httpx.Response(200, content=self.files[url]) if url in self.files else httpx.Response(404)


def fake_registry(monkeypatch: pytest.MonkeyPatch) -> Registry:
    fake = Registry()
    monkeypatch.setattr(outbound, "resolver", fake.resolve)
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(fake.handle))
    settings = get_settings()
    for name, value in (("registry_url", REGISTRY), ("registry_public_key", fake.public_key),
                        ("official_public_key", fake.public_key)):  # fmt: skip
        monkeypatch.setattr(settings, name, value)
    fake.forget()
    return fake
