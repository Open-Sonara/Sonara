"""The Python SDK: signatures, the module dispatcher, UI blocks, manifests, the client and the mock server."""

from __future__ import annotations

import json
import time

import httpx
import pytest

from sonara_sdk import Manifest, Module, SonaraAPIError, SonaraClient, sign, ui, verify
from sonara_sdk.testing import MockSonara, SonaraHarness


def make_module() -> Module:
    module = Module("community.example.hello", secret=None, api_key=None, api_url=None)

    @module.on("track.discovered")
    def discovered(event):  # type: ignore[no-untyped-def]
        module.state.setdefault("tracks", []).append(event.payload["track_id"])

    @module.ui("/cards/status")
    def status(request):  # type: ignore[no-untyped-def]
        return ui.page("Hello", ui.stats(("Tracks seen", str(len(module.state.get("tracks", []))))))

    @module.action("count")
    def count(request):  # type: ignore[no-untyped-def]
        return ui.result(f"{len(request.body['target_ids'])} selected")

    @module.provider("search_tracks")
    def search(request):  # type: ignore[no-untyped-def]
        return {"tracks": [{"id": "1", "title": request.body["query"].title(), "artists": ["Someone"]}]}

    return module


def test_signatures() -> None:
    now = time.time()
    ts = str(int(now))
    sig = sign("s3cret", ts, "POST", "/sonara/v1/hooks", b"{}")
    headers = {"X-Sonara-Timestamp": ts, "X-Sonara-Signature": sig}
    assert verify("s3cret", headers, "POST", "/sonara/v1/hooks", b"{}", now=now)
    assert not verify("other", headers, "POST", "/sonara/v1/hooks", b"{}", now=now)
    assert not verify("s3cret", headers, "POST", "/sonara/v1/hooks", b'{"x":1}', now=now)
    assert not verify("s3cret", headers, "POST", "/sonara/v1/hooks", b"{}", now=now + 3600)  # stale


def test_module_protocol_through_the_harness() -> None:
    module = make_module()
    harness = SonaraHarness(module, config={"folder": "/nas"})
    assert module.secret == harness.secret and module.config == {"folder": "/nas"}
    assert harness.health() == {"version": "1.0.0", "status": "ok"}
    assert harness.hook("track.discovered", {"track_id": "t1"}) == (200, {"ok": True})
    assert harness.ui("/cards/status")["blocks"][0]["items"][0]["value"] == "1"
    assert harness.action("count", "track", ["a", "b"]) == {"message": "2 selected", "blocks": []}
    status, data = harness.call("POST", "/provider/search_tracks", {"query": "road", "limit": 5})
    assert status == 200 and data["tracks"][0]["title"] == "Road"
    assert harness.call("POST", "/provider/get_album", {"id": "x"})[0] == 404
    assert harness.call("POST", "/hooks", {"type": "x"}, signed=False)[0] == 401  # unsigned requests are refused


def test_ui_and_manifest_helpers() -> None:
    with pytest.raises(ValueError):
        ui.link("Docs", "javascript:alert(1)")
    block = ui.list_(ui.item("Song", "Artist", track_id="t1", badge="new"))
    assert block["items"][0] == {"title": "Song", "subtitle": "Artist", "track_id": "t1", "badge": "new"}
    manifest = Manifest(id="community.example.hello", name="Hello", version="1.0.0", entrypoint="http://hello:8080",
                        permissions=["library:read"], events=["track.discovered"])  # fmt: skip
    assert manifest.check() == ["events need the events:subscribe permission"]
    manifest.permissions.append("events:subscribe")
    assert manifest.check() == [] and manifest.to_dict()["sonara_api_version"] == "1"


def test_client_and_mock_server() -> None:
    with MockSonara() as sonara:
        sonara.tracks.append({"id": "t1", "title": "Open Road", "artists": [{"name": "Highway Band"}]})
        with SonaraClient(sonara.url, sonara.api_key) as client:
            assert client.tracks()[0]["title"] == "Open Road"
            assert client.search("road")["tracks"][0]["id"] == "t1"
            playlist = client.create_playlist("Mix", ["t1"])
            assert sonara.playlists[playlist["id"]]["track_ids"] == ["t1"]
            with pytest.raises(SonaraAPIError) as missing:
                client.track("nope")
            assert missing.value.status == 404 and missing.value.code == "not_found"
        with SonaraClient(sonara.url, "wrong") as client, pytest.raises(SonaraAPIError) as denied:
            client.tracks()
        assert denied.value.status == 401


def test_client_retries_and_errors() -> None:
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "0"})
        return httpx.Response(422, json={"error": {"code": "validation_error", "message": "bad",
                                                   "details": {"fields": {"name": ["required"]}}}})  # fmt: skip

    client = SonaraClient("https://music.example.org", "snr_x", transport=httpx.MockTransport(handler))
    with pytest.raises(SonaraAPIError) as exc:
        client.post("playlists", {})
    assert calls == ["/api/v1/playlists", "/api/v1/playlists"] and exc.value.fields == {"name": ["required"]}
    assert json.dumps(exc.value.details)


def test_manifest_document_is_served_unsigned() -> None:
    module = Module("community.example.hello", secret="s", manifest={"id": "community.example.hello"})
    assert module.handle("GET", "/manifest.json", {}, b"") == (200, {"id": "community.example.hello"})
    assert module.handle("GET", "/sonara/v1/health", {}, b"")[0] == 401


def test_registry_tools(tmp_path) -> None:  # type: ignore[no-untyped-def]
    from sonara_sdk import registry

    pem, public = registry.generate_key()
    raw = json.dumps({"id": "community.example.hello", "version": "1.2.0", "sonara_api_version": "1",
                      "minimum_sonara_version": "1.0.0"}).encode()  # fmt: skip
    entry = registry.release_entry(raw, "https://example.org/hello/1.2.0/manifest.json", private_pem=pem, notes="Fixes")
    assert entry["manifest_sha256"] == registry.checksum(raw) and entry["version"] == "1.2.0"
    assert registry.verify(raw, entry["manifest_signature"], public)
    with pytest.raises(ValueError):
        registry.release_entry(raw, "http://example.org/manifest.json")
    index = {"registry_version": 1, "name": "Mine", "modules": [{"id": "community.example.hello", "name": "Hello",
                                                                   "releases": [entry]}]}  # fmt: skip
    path = tmp_path / "registry.json"
    path.write_text(json.dumps(index), encoding="utf-8")
    key = tmp_path / "key.pem"
    key.write_bytes(pem)
    assert registry.main(["sign", str(path), "--key", str(key)]) == 0
    assert registry.main(["verify", str(path), "--public-key", public]) == 0
    path.write_text(json.dumps(index) + " ", encoding="utf-8")  # changed after signing
    assert registry.main(["verify", str(path), "--public-key", public]) == 1
    assert registry.check_index({"registry_version": 1, "modules": [{"id": "x", "releases": [{}]}]}) == [
        "modules[0]: name is required", "modules[0].releases[0]: manifest_url must be https",
        "modules[0].releases[0]: manifest_sha256 is required"]  # fmt: skip


def test_signature_vector_shared_with_the_server_and_typescript() -> None:
    assert (
        sign("k", "1", "post", "/p", b"b") == "sha256=c72820576ec1464f7e3adfe2de0f8e1ad5111ce5f0ab80e2f0f75e9066604844"
    )
