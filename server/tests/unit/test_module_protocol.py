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


def test_protocol_phase27_additions() -> None:
    data = protocol.describe()
    assert "get_music_videos" in data["provider_operations"] and data["music_videos"]["hosts"] == [
        "youtube", "vimeo", "dailymotion"]  # fmt: skip
    for permission in ("library:scan", "inbox:upload", "analysis:write", "notifications:read"):
        assert permission in data["permissions"]
    assert data["permissions"]["inbox:upload"]["scopes"] == ["inbox:write"]
    assert data["events"]["notification.created"] == {"scope": "user", "needs": "notifications:read"}
    assert data["settings_panels"]["source"] == "optional" and data["module_only_scopes"] == [
        "analysis:write",
        "automation:events",
        "versions:write",
    ]
    assert data["config_schema"]["max_fields"] == 40 and data["activation"]["signed"] is True
    assert data["realtime"]["module_channels"] == {"playback": "playback:read", "playlist": "playlists:read"}


def test_protocol_automation() -> None:
    """Phase 29: modules declare workflow triggers and actions (manifest automation) with two new permissions."""
    data = protocol.describe()
    automation = data["automation"]
    assert data["permissions"]["automation:triggers"]["scopes"] == ["automation:events"]
    assert data["permissions"]["automation:actions"]["scopes"] == []
    assert "automation" in data["static"]["forbidden"]
    assert automation["node_types"]["action"] == "module.<module_id>.<action_id>"
    assert (
        automation["actions"]["path"] == "/automation/actions/{action_id}" and automation["actions"]["signed"]
    )
    assert automation["actions"]["context_fields"][:4] == [
        "execution_id",
        "workflow_id",
        "node_id",
        "step_id",
    ]
    assert automation["events"]["path"] == "/api/v1/modules/self/automation/events"
    assert {"key", "type", "secret", "show_if"} <= set(automation["field_keys"])
    assert "condition" not in automation["field_types"] and "track" in automation["field_types"]


def test_protocol_storage_adapters() -> None:
    """Phase 31: storage adapters (the manifest's storage section, storage:adapter, storage_integration supported)."""
    data = protocol.describe()
    storage = data["storage"]
    assert data["capabilities"]["storage_integration"]["supported"] is True
    assert data["permissions"]["storage:adapter"] == {
        "description": data["permissions"]["storage:adapter"]["description"],
        "sonara_permissions": [],
        "scopes": [],
    }
    assert (storage["needs"], storage["capability"]) == ("storage:adapter", "storage_integration")
    assert storage["required_capabilities"] == ["list", "head", "read"] and storage["max_providers"] == 10
    assert (
        storage["calls"]["read"]["path"] == "/storage/{key}/read"
        and storage["calls"]["write"]["method"] == "PUT"
    )
    assert (
        storage["calls"]["write"]["header"] == "X-Sonara-Storage-Request"
        and storage["errors"]["not_found"] == 404
    )
    assert storage["presigned_urls"] is False and storage["streaming"] == "proxied"
    assert storage["flavor_max_length"] == 64
    for event in ("storage.provider_unavailable", "storage.integrity_failed"):
        assert data["events"][event] == {"scope": "system", "needs": "events:subscribe"}


def test_protocol_version_types() -> None:
    """Phase 33: modules add version types (manifest version_types) and suggest types for tracks (versions:write)."""
    data = protocol.describe()
    section = data["version_types"]
    assert section["needs"] == "versions:write" and data["permissions"]["versions:write"]["scopes"] == [
        "versions:write"
    ]
    assert section["keys"] == ["slug", "name", "description", "category", "same_performance", "keywords"]
    assert section["assign"]["path"] == "/api/v1/tracks/{track_id}/version-types/module"
    assert "original" not in section["categories"] and section["max_types"] == 20
