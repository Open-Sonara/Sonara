"""docs/module-protocol-v1.json matches what the server accepts (the SDK repository tests against a copy)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from sonara.services.modules import protocol

DOC = Path(__file__).resolve().parents[3] / "docs" / "module-protocol-v1.json"


def test_protocol_description_is_current() -> None:
    if not DOC.is_file():
        pytest.skip("the docs folder isn't part of this checkout")
    assert json.loads(DOC.read_text(encoding="utf-8")) == protocol.describe(), (
        "regenerate it: uv run python -m sonara.services.modules.protocol > ../docs/module-protocol-v1.json"
    )


def test_protocol_description_contents() -> None:
    data = protocol.describe()
    assert data["protocol_version"] == "1" and "page_actions" in data["frontend_keys"]
    assert data["signature"]["vector"]["signature"].startswith("sha256=c7282057")
    assert data["events"]["playback.completed"] == {"scope": "user", "needs": "playback:read"}
    assert data["capabilities"]["authentication_integration"]["supported"] is False


def test_tracklist_provider_operation() -> None:
    """Modules can supply tracklists for the compilation importer (capability, operation and fields)."""
    from sonara.services.modules import manifest as mf

    data = protocol.describe()
    assert "tracklists" in data["provider_capabilities"] and "get_tracklist" in data["provider_operations"]
    assert data["tracklists"]["request_fields"] == ["url", "title", "duration_ms", "artist"]
    spec = mf.ProviderSpec.model_validate({"name": "Tracklists", "capabilities": ["tracklists"]})
    assert spec.capabilities == ["tracklists"]
