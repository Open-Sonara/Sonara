"""Module manifests, declarative UI blocks and provider answers are validated strictly."""

from __future__ import annotations

import copy

import pytest
from pydantic import ValidationError

from sonara.core.errors import ValidationFailed
from sonara.providers.catalog.module import ModuleProvider, parse_track
from sonara.services.modules import manifest as mf
from sonara.services.modules.extensions import Page

BASE = {"id": "community.example.mod", "name": "Mod", "version": "1.2.3", "sonara_api_version": "1",
        "runtime": "container", "entrypoint": "http://mod:8080"}  # fmt: skip


def test_minimal_manifest_and_defaults() -> None:
    m = mf.validate(BASE)
    assert m.hooks.timeout_ms == 5000 and m.frontend.sidebar == [] and m.permissions == []
    assert mf.compatibility(m) == []


@pytest.mark.parametrize(
    ("patch", "field"),
    [
        ({"id": "nodots"}, "manifest.id"),
        ({"version": "1.0"}, "manifest.version"),
        ({"runtime": "in-process"}, "manifest.runtime"),
        ({"entrypoint": "file:///etc/passwd"}, "manifest.entrypoint"),
        ({"permissions": ["root"]}, "manifest.permissions"),
        ({"capabilities": ["mind_control"]}, "manifest.capabilities"),
        ({"events": ["track.discovered"]}, "manifest"),  # needs events:subscribe
        ({"unknown": 1}, "manifest.unknown"),
        ({"config_schema": {"Bad Key": {"type": "string", "title": "x"}}}, "manifest.config_schema"),
        ({"frontend": {"themes": [{"id": "t", "name": "T", "colors": {"accent": "red"}}]}}, "manifest.frontend.themes.0.colors"),
        ({"provider": {"capabilities": ["track_search"]}}, "manifest"),  # needs a provider capability
        ({"capabilities": ["external_service"], "provider": {"capabilities": ["track_search"],
                                                             "url_patterns": [{"kind": "track", "pattern": "^http://x/(?P<id>.+)$"}]}},
         "manifest.provider.url_patterns.0.pattern"),
    ],
)  # fmt: skip
def test_invalid_manifests(patch: dict[str, object], field: str) -> None:
    data = {**copy.deepcopy(BASE), **patch}
    with pytest.raises(ValidationFailed) as exc:
        mf.validate(data)
    assert any(key.startswith(field) for key in exc.value.details["fields"]), exc.value.details


def test_compatibility() -> None:
    newer = mf.validate({**BASE, "minimum_sonara_version": "99.0.0"})
    assert "99.0.0 or newer" in mf.compatibility(newer, "1.0.0")[0]
    older = mf.validate({**BASE, "maximum_sonara_version": "0.9.0"})
    assert "up to 0.9.0" in mf.compatibility(older, "1.0.0")[0]
    assert mf.compatibility(mf.validate({**BASE, "sonara_api_version": "2"}))
    assert mf.checksum({"b": 1, "a": 2}) == mf.checksum({"a": 2, "b": 1})


def test_ui_blocks_are_data_only() -> None:
    page = Page.model_validate({"blocks": [{"type": "heading", "text": "Hi"}, {"type": "link", "text": "Docs",
                                                                              "href": "https://example.org"}]})  # fmt: skip
    assert page.blocks[1].href == "https://example.org"  # type: ignore[union-attr]
    for bad in ({"type": "html", "html": "<b>x</b>"}, {"type": "link", "text": "x", "href": "javascript:alert(1)"},
                {"type": "text", "text": "x" * 3000}, {"type": "list", "items": [{"title": "x", "href": "http://x"}]}):  # fmt: skip
        with pytest.raises(ValidationError):
            Page.model_validate({"blocks": [bad]})


def test_provider_answers_and_url_patterns() -> None:
    provider = ModuleProvider("community.example.mod", "Mod", {
        "capabilities": ["track_search"],
        "url_patterns": [{"kind": "playlist", "pattern": r"^https://music\.example\.com/p/(?P<id>[a-z0-9]+)$"}]})  # fmt: skip
    ref = provider.parse_url("https://music.example.com/p/abc123")
    assert ref is not None and (ref.kind, ref.id, ref.provider) == ("playlist", "abc123", provider.id)
    assert provider.parse_url("https://evil.example.com/p/abc") is None
    track = parse_track(provider.id, {"id": "1", "title": "T", "artists": ["A", 5], "isrc": "usabc1234567",
                                      "artwork_url": "http://insecure", "duration_ms": -5})  # fmt: skip
    assert track is not None and track.artists == ["A"] and track.isrc == "USABC1234567"
    assert track.artwork_url is None and track.duration_ms is None
    assert parse_track(provider.id, {"title": "no id"}) is None


def test_signature_matches_the_sdks() -> None:
    from sonara.services.modules.client import signature

    # The same vector is pinned in sdk/python and sdk/typescript tests.
    assert signature("k", "1", "post", "/p", b"b") == (
        "sha256=c72820576ec1464f7e3adfe2de0f8e1ad5111ce5f0ab80e2f0f75e9066604844"
    )


def test_the_example_module_manifest_is_valid_here() -> None:
    import json
    from pathlib import Path

    example = Path(__file__).resolve().parents[3] / "examples" / "sonara-example-module"
    if not example.is_dir():
        pytest.skip("the examples folder isn't part of this checkout")
    data = json.loads((example / "manifest.json").read_text(encoding="utf-8"))
    data["frontend"] = json.loads((example / "frontend" / "extension.json").read_text(encoding="utf-8"))
    manifest = mf.validate(data)
    assert mf.compatibility(manifest) == [] and manifest.provider is not None
    assert [a.action for a in manifest.frontend.context_actions] == ["pin", "unpin"]
