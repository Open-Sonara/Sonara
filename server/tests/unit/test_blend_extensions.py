"""Sonara Blend (Phase 42), the manifest's ``blend_extensions`` (permission ``blend:extend``) and what the module protocol
says about them."""

from __future__ import annotations

from typing import Any, get_args

import pytest
from pydantic import ValidationError

from sonara.services.blend import extensions, registry
from sonara.services.modules import manifest as mf
from sonara.services.modules import protocol


def _manifest(**changes: Any) -> dict[str, Any]:
    return {"id": "community.example.blender", "name": "Blender", "version": "1.0.0", "sonara_api_version": "1",
            "runtime": "container", "entrypoint": "http://blender:8080", "permissions": ["blend:extend"],
            "blend_extensions": [{"key": "short", "kind": "rule", "label": "Short songs"}], **changes}  # fmt: skip


def _one(**changes: Any) -> dict[str, Any]:
    return _manifest(blend_extensions=[{"key": "short", "kind": "rule", "label": "Short songs", **changes}])


def test_a_module_declares_what_it_adds() -> None:
    (found,) = mf.Manifest.model_validate(_manifest()).blend_extensions
    assert (found.key, found.kind, found.timeout_ms, found.fields) == ("short", "rule", 5000, {})


@pytest.mark.parametrize(
    ("manifest", "why"),
    [
        (_manifest(permissions=[]), "blend:extend"),
        (_manifest(blend_extensions=[]), "needs blend_extensions"),
        (_manifest(runtime="static", entrypoint=None), "static"),
        (_manifest(blend_extensions=_manifest()["blend_extensions"] * 2), "used twice"),
        (_one(kind="mood_ring"), "kind"),
        (_one(key="Short Songs"), "key"),
        (_one(timeout_ms=60_000), "timeout_ms"),
        (_one(timeout_ms=10), "timeout_ms"),
        (_one(fields={"token": {"type": "string", "title": "Token", "secret": True}}), "never secret"),
        (_one(fields={"Bad Key": {"type": "string", "title": "x"}}), "lower case"),
        (_one(kind="taste_profile", fields={"x": {"type": "string", "title": "x"}}), "no fields"),
        (_one(colour="red"), "colour"),
    ],
)
def test_a_declaration_is_checked(manifest: dict[str, Any], why: str) -> None:
    with pytest.raises(ValidationError, match=why):
        mf.Manifest.model_validate(manifest)


def test_the_kinds_agree_everywhere() -> None:
    spec = get_args(mf.BlendExtensionSpec.model_fields["kind"].annotation)
    assert set(spec) == set(mf.BLEND_KINDS) == set(extensions.KINDS)
    assert set(extensions.PAYLOADS) == set(extensions.PARTS) == set(extensions.KINDS) - {extensions.PERSONAL}
    assert set(extensions.NEEDS) <= set(extensions.PARTS) and set(extensions.SINGLE) < set(extensions.PARTS)
    assert all(needs <= set(registry.SWITCHES) for needs in extensions.NEEDS.values())
    assert all(set(parts) - {"sound", "habits"} <= set(extensions.TOP) for parts in extensions.PARTS.values())


def test_the_protocol_describes_them() -> None:
    section = protocol.describe()["blend_extensions"]
    assert section["needs"] == "blend:extend" and section["path"] == "/sonara/v1/blend/{key}/{operation}"
    assert {k: v["operation"] for k, v in section["kinds"].items()} == mf.BLEND_KINDS
    assert section["participants"]["switches"]["challenge"] == ["modules", "attribution", "statistics"]
    assert section["one_per_blend"] == ["compatibility", "strategy", "voting", "artwork"]
