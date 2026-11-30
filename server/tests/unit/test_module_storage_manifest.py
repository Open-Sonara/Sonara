"""The manifest's storage section (Phase 31: module storage adapters) is validated like the SDKs check it."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from sonara.core.errors import ValidationFailed
from sonara.services.modules import manifest as mf
from sonara.services.storage import module_adapter
from sonara.services.storage.base import Capability

PROVIDER = {"key": "webdav", "name": "WebDAV", "description": "A WebDAV server.",
            "config_schema": {"url": {"type": "string", "title": "Address", "required": True},
                              "password": {"type": "string", "title": "Password", "secret": True}},
            "capabilities": ["list", "head", "read", "range_read", "write", "delete", "usage"], "max_object_mb": 0}  # fmt: skip
BASE: dict[str, Any] = {"id": "community.example.webdav", "name": "WebDAV storage", "version": "1.0.0",
                        "sonara_api_version": "1", "runtime": "container", "entrypoint": "http://webdav-module:8080",
                        "capabilities": ["storage_integration"], "permissions": ["storage:adapter"],
                        "storage": {"providers": [PROVIDER]}}  # fmt: skip


def _with(**patch: Any) -> dict[str, Any]:
    data = copy.deepcopy(BASE)
    data.update(patch)
    return data


def _provider(**patch: Any) -> dict[str, Any]:
    return _with(storage={"providers": [{**copy.deepcopy(PROVIDER), **patch}]})


def test_a_valid_storage_section() -> None:
    m = mf.validate(BASE)
    assert m.storage is not None and m.storage.providers[0].key == "webdav"
    assert "storage_integration" not in mf.UNSUPPORTED_CAPABILITIES
    assert any("storage adapter" in w for w in mf.warnings(m))
    spec = m.model_dump(mode="json")["storage"]["providers"][0]
    assert module_adapter.declared_capabilities(spec) == frozenset(
        {Capability.LIST, Capability.HEAD, Capability.READ, Capability.RANGE_READ, Capability.WRITE,
         Capability.DELETE, Capability.USAGE_REPORT})  # fmt: skip


@pytest.mark.parametrize(
    ("data", "message"),
    [
        (_with(permissions=[]), "storage:adapter"),
        (_with(capabilities=[]), "storage_integration"),
        (_with(storage=None), "needs the storage section"),
        ({**_with(storage=None), "capabilities": []}, "storage:adapter needs the storage section"),
        (_with(runtime="static", entrypoint=None), "static"),
        (_provider(key="Web-DAV"), "key"),
        (_provider(key="w"), "key"),
        (_provider(capabilities=["list", "head"]), "needs read"),
        (_provider(capabilities=["list", "head", "read", "presign"]), "unknown storage capabilities"),
        (_provider(capabilities=["list", "head", "read", "read"]), "listed twice"),
        (_provider(max_object_mb=-1), "max_object_mb"),
        (_provider(max_object_mb=True), "max_object_mb"),
        (_provider(name=""), "name"),
        (_provider(description="x" * 301), "description"),
        (_provider(config_schema={"Bad Key": {"type": "string", "title": "x"}}), "config key"),
        (_provider(config_schema={"x": {"type": "string"}}), "title"),
        (_provider(extra=1), "extra"),
        (_with(storage={"providers": []}), "providers"),
        (_with(storage={"providers": [PROVIDER, PROVIDER]}), "used twice"),
        (_with(storage={"providers": [{**PROVIDER, "key": f"k{i:02}"} for i in range(11)]}), "providers"),
        (_with(id="community." + "a" * 50 + ".webdav"), "at most 64 characters"),
    ],
)  # fmt: skip
def test_invalid_storage_sections(data: dict[str, Any], message: str) -> None:
    with pytest.raises(ValidationFailed) as exc:
        mf.validate(data)
    text = str(exc.value.details)
    assert message in text, text


def test_flavor_and_settings_of_a_module_adapter() -> None:
    class FakeModule:
        id, name, version = "community.example.webdav", "WebDAV storage", "1.0.0"

    flavor = module_adapter.flavor_of(FakeModule(), {**PROVIDER, "max_object_mb": 100})  # type: ignore[arg-type]
    assert (flavor.kind, flavor.flavor) == ("module", "community.example.webdav:webdav")
    fields = {f.key: f for f in flavor.fields}
    assert fields["url"].target == "options" and fields["url"].required
    assert fields["password"].type == "secret" and fields["password"].target == "credential"
    assert any("100 MB" in n for n in flavor.notes) and flavor.module == {
        "id": FakeModule.id,
        "name": FakeModule.name,
    }
    assert module_adapter.split_flavor(flavor.flavor) == ("community.example.webdav", "webdav")
