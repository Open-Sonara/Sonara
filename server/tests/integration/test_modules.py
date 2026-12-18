"""Phase 19: modules (manifest, review, service accounts, hooks, extensions, providers) and event webhooks."""

from __future__ import annotations

import base64
import contextlib
import copy
import hashlib
import hmac
import json
import logging
import socket
import uuid
from pathlib import Path
from typing import Any

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.models import AcquisitionLog, LibraryScan, Module, ModuleFieldValue, User, WebhookDelivery
from sonara.models import ApiKey as ApiKeyModel
from sonara.services import hooks
from sonara.services.library import scanner
from sonara.services.modules import client
from sonara.services.recognition import remote
from sonara.services.recognition.base import Sample
from sonara.services.recognition.modules import ModuleRecognizer
from tests.audio import make_mp3
from tests.helpers import ApiClient, complete_setup, login

pytestmark = pytest.mark.integration
MODULE_ID = "community.example.scanner"
MANIFEST: dict[str, Any] = {
    "id": MODULE_ID, "name": "Example Scanner", "version": "1.0.0", "description": "Scans a NAS.",
    "author": "Community Developer", "license": "MIT", "sonara_api_version": "1", "minimum_sonara_version": "0.1.0",
    "runtime": "container",
    "capabilities": ["library_scanner", "ui_extension", "external_service", "recognition_provider"],
    "permissions": ["library:read", "library:write", "events:subscribe", "playlists:read"],
    "events": ["track.discovered", "playlist.created"],
    "entrypoint": "http://example-module:8080",
    "config_schema": {
        "folder": {"type": "string", "title": "Folder", "required": True},
        "token": {"type": "string", "title": "Token", "secret": True},
        "depth": {"type": "integer", "title": "Depth", "minimum": 1, "maximum": 5, "default": 2},
    },
    "provider": {"name": "Example Music", "capabilities": ["track_search", "playlist_import"],
                 "url_patterns": [{"kind": "playlist", "pattern": r"^https://music\.example\.com/p/(?P<id>[a-z0-9]+)$"}]},
    "frontend": {
        "sidebar": [{"id": "scanner", "title": "Scanner", "source": "/pages/scanner"}],
        "dashboard_cards": [{"id": "status", "title": "Scanner status", "source": "/cards/status"},
                            {"id": "broken", "title": "Broken", "source": "/cards/broken"}],
        "context_actions": [{"id": "tag", "title": "Tag with scanner", "targets": ["track"], "action": "tag"}],
        "page_actions": [{"id": "rescan", "title": "Rescan", "action": "rescan", "confirm": "Scan the NAS again?"}],
        "metadata_fields": [{"id": "anidb", "title": "AniDB id", "entity": "track", "type": "number"}],
        "themes": [{"id": "night", "name": "Night", "colors": {"accent": "#FF00AA"}}],
    },
}  # fmt: skip


class FakeNetwork:
    """The module (example-module) and a webhook receiver (hooks.example.org), behind fake DNS."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.events: list[dict[str, Any]] = []
        self.webhook_events: list[tuple[dict[str, str], bytes]] = []
        self.activations: list[dict[str, Any]] = []
        self.secret: str | None = None
        self.fail_hooks = False
        self.webhook_status = 200
        self.recognitions: list[dict[str, Any]] = []
        self.secrets: dict[
            str, str
        ] = {}  # per module: what it was activated with, or started with (pre-shared)
        self.verify_activation = (
            False  # like the SDKs: refuse an activation that isn't signed with a known secret
        )
        self.timeout_paths: set[str] = set()
        self.videos: list[Any] = []
        self.video_requests: list[dict[str, Any]] = []

    def resolve(self, host: str, port: int, **_: Any) -> list[Any]:
        address = "172.18.0.5" if host == "example-module" else "93.184.216.34"
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (address, port))]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        host = request.headers.get("host", "")
        if host.startswith("hooks.example.org"):
            self.webhook_events.append((dict(request.headers), request.content))
            return httpx.Response(self.webhook_status)
        path = request.url.path
        if path in self.timeout_paths:
            raise httpx.ReadTimeout("no answer", request=request)
        known = self.secrets.get(request.headers.get("x-sonara-module", ""), self.secret)
        if known is not None and (path != "/sonara/v1/activate" or self.verify_activation):
            expected = client.signature(known, request.headers["x-sonara-timestamp"], request.method, path,
                                        request.content)  # fmt: skip
            signed = hmac.compare_digest(expected, request.headers["x-sonara-signature"])
            if not signed and (path == "/sonara/v1/activate" or self.verify_activation):
                return httpx.Response(401, json={"error": "bad signature"})  # like the SDKs
            assert signed, "bad signature"
        elif path == "/sonara/v1/activate" and self.verify_activation:
            return httpx.Response(401, json={"error": "no secret yet"})
        body = json.loads(request.content) if request.content else {}
        if path == "/sonara/v1/health":
            return httpx.Response(200, json={"status": "ok", "version": "1.0.0"})
        if path == "/sonara/v1/activate":
            self.activations.append(body)
            self.secret = self.secrets[body["module_id"]] = body["secret"]
            return httpx.Response(200, json={})
        if path == "/sonara/v1/ui/settings/me":
            return httpx.Response(200, json={"title": "Your scanner settings", "blocks": [
                {"type": "text", "text": f"Settings for {request.headers.get('x-sonara-user')}"},
                {"type": "input", "action": "save-folder", "placeholder": "Folder", "button": "Save"}]})  # fmt: skip
        if path == "/sonara/v1/provider/get_music_videos":
            self.video_requests.append(body)
            if self.videos == "fail":
                return httpx.Response(500, json={"error": "down"})
            return httpx.Response(200, json={"videos": self.videos})
        if path in ("/sonara/v1/configure", "/sonara/v1/deactivate", "/sonara/v1/uninstall"):
            return httpx.Response(200, json={})
        if path == "/sonara/v1/hooks":
            if self.fail_hooks:
                return httpx.Response(503, json={"error": "busy"})
            self.events.append(body)
            return httpx.Response(200, json={"ok": True})
        if path == "/sonara/v1/ui/cards/status":
            return httpx.Response(200, json={"title": "Scanner", "blocks": [
                {"type": "stats", "items": [{"label": "Files", "value": "42"}]},
                {"type": "list", "items": [{"title": "Last scan", "subtitle": "a minute ago", "href": "/manage"}]}]})  # fmt: skip
        if path == "/sonara/v1/ui/cards/broken":
            return httpx.Response(
                200, json={"blocks": [{"type": "html", "html": "<script>alert(1)</script>"}]}
            )
        if path == "/sonara/v1/actions/rescan":
            return httpx.Response(200, json={"message": f"Rescan started ({body['kind']})"})
        if path == "/sonara/v1/actions/tag":
            return httpx.Response(200, json={"message": f"Tagged {len(body['target_ids'])} track"})
        if path == "/sonara/v1/provider/search_tracks":
            return httpx.Response(200, json={"tracks": [{"id": "t1", "title": "Open Road", "artists": ["Highway Band"]},
                                                        {"title": "no id"}]})  # fmt: skip
        if path == "/sonara/v1/provider/get_playlist":
            return httpx.Response(200, json={"collection": {"id": body["id"], "name": "Road trip", "owner": "Sam",
                                                            "tracks": [{"id": "t1", "title": "Open Road",
                                                                        "artists": ["Highway Band"],
                                                                        "duration_ms": 60000}]}})  # fmt: skip
        if path == "/sonara/v1/recognition/identify":
            self.recognitions.append(body)
            return httpx.Response(200, json={"candidates": [
                {"score": 0.93, "title": "Open Road", "artist": "Highway Band", "isrc": "us-aaa-26-00001",
                 "link": "https://www.shazam.com/track/1"}, {"score": 7}]})  # fmt: skip
        return httpx.Response(404, json={"error": "unknown"})


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> FakeNetwork:
    fake = FakeNetwork()
    monkeypatch.setattr(outbound, "resolver", fake.resolve)
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(fake.handle))
    hooks.forget_targets()
    from sonara.providers.catalog import registry

    registry.forget_modules()
    return fake


@pytest.fixture
def lib(client: TestClient, music_dir: Path, db: Session, net: FakeNetwork) -> dict[str, Any]:
    make_mp3(music_dir / "road.mp3", title="Open Road", artist="Highway Band", album="Somewhere", seconds=60)
    admin = complete_setup(client)
    assert admin.post("/api/v1/library/roots", json={"name": "M", "path": str(music_dir)}).status_code == 201
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    track = admin.get("/api/v1/tracks").json()["items"][0]
    return {"admin": admin, "track": track, "music": music_dir}


def deliver_all(dispatched: list[tuple[str, dict[str, Any]]]) -> list[str]:
    out = []
    while dispatched:
        name, kwargs = dispatched.pop(0)
        if name == "hooks.deliver":
            out.append(hooks.deliver(uuid.UUID(kwargs["delivery_id"])))
    return out


def test_manifest_validation_and_review(lib: dict[str, Any], net: FakeNetwork) -> None:
    admin: ApiClient = lib["admin"]
    bad = copy.deepcopy(MANIFEST)
    bad["id"] = "Not Valid"
    bad["frontend"]["sidebar"][0]["source"] = "javascript:alert(1)"
    response = admin.post("/api/v1/modules/validate", json={"manifest": bad})
    assert response.status_code == 422
    fields = response.json()["error"]["details"]["fields"]
    assert "manifest.id" in fields and "manifest.frontend.sidebar.0.source" in fields
    for broken, field in ((["events"], "manifest"), (["permissions"], None)):
        _ = broken, field
    no_sub = copy.deepcopy(MANIFEST)
    no_sub["permissions"].remove("events:subscribe")
    assert admin.post("/api/v1/modules/validate", json={"manifest": no_sub}).status_code == 422
    future = copy.deepcopy(MANIFEST)
    future["sonara_api_version"] = "2"
    report = admin.post("/api/v1/modules/validate", json={"manifest": future}).json()
    assert report["compatible"] is False and "API version 2" in report["problems"][0]
    report = admin.post("/api/v1/modules/validate", json={"manifest": MANIFEST}).json()
    assert report["compatible"] is True and {p["id"] for p in report["permissions"]} == set(
        MANIFEST["permissions"]
    )
    assert any("edit your library" in w for w in report["warnings"])

    module = admin.post("/api/v1/modules", json={"manifest": MANIFEST})
    assert module.status_code == 201, module.text
    assert module.json()["status"] == "registered"
    assert {p["status"] for p in module.json()["permissions"]} == {"requested"}
    assert admin.post("/api/v1/modules", json={"manifest": MANIFEST}).status_code == 409
    assert admin.post(f"/api/v1/modules/{MODULE_ID}/enable").status_code == 409  # permissions first
    # An incompatible module registers but can't be enabled.
    future["id"] = "community.example.future"
    assert admin.post("/api/v1/modules", json={"manifest": future}).json()["status"] == "incompatible"
    assert admin.post("/api/v1/modules/community.example.future/enable").status_code == 409


def test_module_lifecycle_hooks_extensions_and_isolation(lib: dict[str, Any], net: FakeNetwork, db: Session,
                                                         dispatched: list[Any], app: Any,
                                                         caplog: pytest.LogCaptureFixture,
                                                         monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    admin: ApiClient = lib["admin"]
    track = lib["track"]
    admin.post("/api/v1/modules", json={"manifest": MANIFEST})
    decided = admin.post(f"/api/v1/modules/{MODULE_ID}/permissions", json={
        "grant": ["library:read", "events:subscribe", "playlists:read"], "deny": ["library:write"]}).json()  # fmt: skip
    assert {p["id"]: p["status"] for p in decided["permissions"]}["library:write"] == "denied"
    enabled = admin.post(f"/api/v1/modules/{MODULE_ID}/enable").json()
    assert enabled["warning"] is None and enabled["module"]["status"] == "enabled"
    assert enabled["module"]["health"] == "healthy"

    # The service account: a scoped API key pushed to the module; it can read the library and nothing else.
    activation = net.activations[-1]
    assert activation["module_id"] == MODULE_ID and set(activation["granted"]) == {"library:read", "events:subscribe",
                                                                                  "playlists:read"}  # fmt: skip
    key = activation["api_key"]
    assert key.startswith("snr_") and activation["config"] == {"depth": 2}
    bearer = {"Authorization": f"Bearer {key}"}
    assert admin.client.get("/api/v1/tracks", headers=bearer).status_code == 200
    assert admin.client.get("/api/v1/me/workspace", headers=bearer).status_code == 403
    assert admin.client.put(f"/api/v1/me/favorites/track/{track['id']}", headers=bearer).status_code == 403
    users = admin.get("/api/v1/users").json()["items"]
    assert all(not u["username"].startswith("mod_") for u in users)
    service = db.scalar(select(User).where(User.kind == "module"))
    assert service is not None and service.username.startswith("mod_")
    with TestClient(app, base_url="http://testserver") as c:
        assert (
            c.post(
                "/api/v1/auth/login", json={"username": service.username, "password": "x" * 12}
            ).status_code
            == 401
        )
    connection = admin.get(f"/api/v1/modules/{MODULE_ID}/connection").json()
    assert connection["api_key"] == key and connection["secret"] == net.secret

    # Configuration is validated; secrets are masked when read back and pushed to the module.
    bad = admin.put(f"/api/v1/modules/{MODULE_ID}/config", json={"depth": 9, "nope": 1})
    assert bad.status_code == 422 and {"config.depth", "config.nope", "config.folder"} <= set(
        bad.json()["error"]["details"]["fields"]
    )
    saved = admin.put(
        f"/api/v1/modules/{MODULE_ID}/config", json={"folder": "/nas", "token": "s3cret", "depth": 3}
    ).json()
    assert saved["config"] == {"folder": "/nas", "token": "••••••", "depth": 3} and saved["warning"] is None
    configure = next(r for r in reversed(net.requests) if r.url.path == "/sonara/v1/configure")
    assert json.loads(configure.content)["config"]["token"] == "s3cret"

    # Hooks: system events reach the module; personal ones only for people who share their activity.
    make_mp3(
        lib["music"] / "night.mp3", title="Night Drive", artist="Neon Coast", album="Afterglow", seconds=60
    )
    admin.post("/api/v1/library/scan", json={})
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    db.expire_all()
    assert "delivered" in deliver_all(dispatched)
    assert any(e["type"] == "track.discovered" for e in net.events)
    admin.post("/api/v1/playlists", json={"name": "Private"})
    deliver_all(dispatched)
    assert not any(e["type"] == "playlist.created" for e in net.events)
    assert admin.put("/api/v1/me/module-sharing", json={"share_activity": True}).json() == {
        "share_activity": True
    }
    # A preferences save from a copy without the flag doesn't turn sharing off again.
    stale = admin.get("/api/v1/me/preferences").json()
    stale["preferences"] = {k: v for k, v in stale["preferences"].items() if k != "modules"} | {"x": 1}
    assert admin.put("/api/v1/me/preferences", json=stale).status_code == 200
    assert admin.get("/api/v1/me/module-sharing").json() == {"share_activity": True}
    admin.post("/api/v1/playlists", json={"name": "Shared"})
    deliver_all(dispatched)
    created = [e for e in net.events if e["type"] == "playlist.created"]
    assert len(created) == 1 and created[0]["payload"]["name"] == "Shared" and created[0]["version"] == 1

    # Extensions: listed for people, rendered from validated blocks, actions, fields and sidebar shortcuts.
    ext = admin.get("/api/v1/modules/extensions").json()["items"][0]
    assert (
        ext["sidebar"][0]["key"] == f"module:{MODULE_ID}:scanner"
        and ext["themes"][0]["colors"]["accent"] == "#ff00aa"
    )
    card = admin.get(f"/api/v1/modules/{MODULE_ID}/ui/cards/status").json()
    assert card["blocks"][0]["items"][0]["value"] == "42"
    assert admin.get(f"/api/v1/modules/{MODULE_ID}/ui/cards/broken").status_code == 424  # no HTML, ever
    assert admin.get(f"/api/v1/modules/{MODULE_ID}/ui/not/declared").status_code == 404
    done = admin.post(
        f"/api/v1/modules/{MODULE_ID}/actions/tag", json={"target_type": "track", "target_ids": [track["id"]]}
    )
    assert done.json()["message"] == "Tagged 1 track"
    assert admin.post(f"/api/v1/modules/{MODULE_ID}/actions/tag", json={"target_type": "album",
                                                                       "target_ids": [track["id"]]}).status_code == 422  # fmt: skip
    # Buttons on module pages run page actions, which take no targets.
    assert ext["page_actions"][0]["confirm"] == "Scan the NAS again?"
    rescan = admin.post(f"/api/v1/modules/{MODULE_ID}/actions/rescan", json={})
    assert rescan.status_code == 200 and rescan.json()["message"] == "Rescan started (page_action)"
    assert (
        admin.put("/api/v1/me/library/items", params={"key": f"module:{MODULE_ID}:scanner"}).status_code
        == 204
    )
    library = {i["key"]: i for i in admin.get("/api/v1/me/library").json()["items"]}
    assert library[f"module:{MODULE_ID}:scanner"]["kind"] == "module"
    url = f"/api/v1/modules/{MODULE_ID}/fields/anidb/track/{track['id']}"
    assert admin.put(url, json={"value": "abc"}).status_code == 422
    assert admin.put(url, json={"value": "1234"}).status_code == 204
    fields = admin.get(f"/api/v1/modules/fields/track/{track['id']}").json()["items"]
    assert fields == [{"module_id": MODULE_ID, "module": "Example Scanner", "id": "anidb", "label": "AniDB id",
                       "type": "number", "description": None, "value": "1234"}]  # fmt: skip

    # A music service: listed with the others; its links resolve and match the library.
    providers = {p["id"]: p for p in admin.get("/api/v1/integrations/providers").json()["items"]}
    module_provider = next(p for p in providers.values() if p["name"] == "Example Music")
    assert module_provider["capabilities"] == ["playlist_import", "track_search"]
    preview = admin.post("/api/v1/integrations/resolve", json={"url": "https://music.example.com/p/road1"})
    assert preview.status_code == 200, preview.text
    assert (
        preview.json()["name"] == "Road trip" and preview.json()["items"][0]["match"]["status"] == "matched"
    )
    found = admin.get(
        f"/api/v1/integrations/providers/{module_provider['id']}/search", params={"q": "road"}
    ).json()
    assert [t["title"] for t in found["items"]] == ["Open Road"]  # the malformed one is dropped

    # A recognition provider.
    module = db.get(Module, MODULE_ID)
    assert module is not None
    sample = Sample(track_id=uuid.uuid4(), audio_file_id=uuid.uuid4(), path=Path("x"), duration_s=60.0,
                    fingerprint=np.arange(10, dtype=np.uint32), content_hash=b"\x01" * 32)  # fmt: skip
    candidates = ModuleRecognizer(MODULE_ID, "Example Scanner").identify(db, sample)
    assert [(c.title, c.score) for c in candidates] == [("Open Road", 0.93)]
    assert (
        candidates[0].values["isrc"] == "USAAA2600001"
        and candidates[0].link == "https://www.shazam.com/track/1"
    )
    first = net.recognitions[-1]
    assert first["source"] == "library" and "audio" not in first and first["checksum"] == "01" * 32
    assert (
        ModuleRecognizer(MODULE_ID, "Example Scanner").identify_clip(db, b"mic", 10.0) == []
    )  # no permission
    # With recognition:audio, a clip goes along with the fingerprint, and microphone recordings are asked about.
    monkeypatch.setattr(remote, "clip_of", lambda path, duration_s, **kw: b"ID3-library-clip")
    ModuleRecognizer(MODULE_ID, "Example Scanner", audio=True).identify(db, sample)
    assert net.recognitions[-1]["audio"] == {"format": "mp3", "data": base64.b64encode(b"ID3-library-clip").decode(),
                                             "duration_s": 15.0}  # fmt: skip
    found = ModuleRecognizer(MODULE_ID, "Example Scanner", audio=True).identify_clip(db, b"ID3-mic", 20.0)
    assert found[0].title == "Open Road"
    assert net.recognitions[-1] == {"source": "microphone", "duration_s": None, "fingerprint": None, "checksum": None,
                                    "audio": {"format": "mp3", "data": base64.b64encode(b"ID3-mic").decode(),
                                              "duration_s": 20.0}}  # fmt: skip

    # Failures stay with the module: deliveries are retried, then the module is paused; Sonara keeps working.
    caplog.set_level(logging.INFO, logger="sonara.services.modules.client")
    net.fail_hooks = True
    make_mp3(lib["music"] / "late.mp3", title="Late", artist="Neon Coast", album="Afterglow", seconds=60)
    admin.post("/api/v1/library/scan", json={})
    for scan_id in list(db.scalars(select(LibraryScan.id).where(LibraryScan.state == "queued"))):
        assert scanner.run_scan(scan_id) == "completed"
    assert "retrying" in deliver_all(dispatched)
    retry = db.scalar(select(WebhookDelivery).where(WebhookDelivery.status == "retrying"))
    assert retry is not None and retry.next_attempt_at is not None and retry.response_status == 503
    for _ in range(5):
        with contextlib.suppress(client.ModuleCallError):
            client.call(db, module, "POST", "/hooks", {"type": "ping"}, kind="hook")
    with pytest.raises(client.ModuleCallError) as paused:
        client.call(db, module, "GET", "/health")
    assert paused.value.code == "paused"
    db.commit()  # keep what the direct calls logged
    # A failing, paused module doesn't touch playback: the library answers, the track streams (whole and in ranges),
    # and playback reports are taken; none of it waits for the module or even calls it.
    asked = len(net.requests)
    assert admin.get("/api/v1/tracks").status_code == 200
    whole = admin.get(f"/api/v1/tracks/{track['id']}/stream")
    assert (
        whole.status_code == 200
        and whole.headers["content-type"].startswith("audio/")
        and len(whole.content) > 1000
    )
    part = admin.get(f"/api/v1/tracks/{track['id']}/stream", headers={"Range": "bytes=0-1023"})
    assert part.status_code == 206 and part.content == whole.content[:1024]
    from datetime import UTC, datetime

    played = admin.post("/api/v1/playback/events", json={"client_event_id": "broken-1", "track_id": track["id"],
                                                          "started_at": datetime.now(UTC).isoformat(), "played_ms": 0})  # fmt: skip
    assert played.status_code in (200, 201, 202), played.text
    assert (
        admin.get(f"/api/v1/modules/{MODULE_ID}/ui/cards/status").status_code == 424
    )  # its own card fails fast
    assert len(net.requests) == asked  # paused: nothing was sent to it
    from sonara.core.redis import get_redis

    get_redis().delete(f"modules:paused:{MODULE_ID}")
    # A module that stops answering (timeouts) is paused the same way, and playback still doesn't notice.
    net.fail_hooks = False
    net.timeout_paths = {"/sonara/v1/hooks", "/sonara/v1/health"}
    db.refresh(module)
    module.consecutive_failures = 0
    for _ in range(client.PAUSE_AFTER):
        with pytest.raises(client.ModuleCallError) as slow:
            client.call(db, module, "POST", "/hooks", {"type": "ping"}, kind="hook", timeout=0.5)
        assert slow.value.code == "timeout"
    with pytest.raises(client.ModuleCallError) as paused:
        client.call(db, module, "GET", "/health")
    assert paused.value.code == "paused" and module.health == "unhealthy"
    db.commit()
    again = admin.get(f"/api/v1/tracks/{track['id']}/stream", headers={"Range": "bytes=0-1023"})
    assert again.status_code == 206 and again.content == whole.content[:1024]
    assert admin.post("/api/v1/playback/events", json={"client_event_id": "broken-2", "track_id": track["id"],
                                                       "started_at": datetime.now(UTC).isoformat(),
                                                       "played_ms": 0}).status_code in (200, 201, 202)  # fmt: skip
    get_redis().delete(f"modules:paused:{MODULE_ID}")
    net.timeout_paths = set()
    net.fail_hooks = False
    logs = admin.get(f"/api/v1/modules/{MODULE_ID}/logs").json()["items"]
    assert any(r["status"] == "error" and "HTTP 503" in (r["detail"] or "") for r in logs)
    assert admin.get(f"/api/v1/modules/{MODULE_ID}/deliveries").json()["items"]

    # Disabling stops it at once: the key is dead, extensions and providers disappear.
    assert admin.post(f"/api/v1/modules/{MODULE_ID}/disable").json()["status"] == "disabled"
    assert admin.client.get("/api/v1/tracks", headers=bearer).status_code == 401
    assert admin.get("/api/v1/modules/extensions").json()["items"] == []
    assert all(
        p["name"] != "Example Music" for p in admin.get("/api/v1/integrations/providers").json()["items"]
    )
    assert f"module:{MODULE_ID}:scanner" not in {
        i["key"] for i in admin.get("/api/v1/me/library").json()["items"]
    }

    # Updating to a version that asks for more: the new permission waits; the others are kept.
    newer = copy.deepcopy(MANIFEST)
    newer["version"] = "1.1.0"
    newer["permissions"].append("statistics:read")
    updated = admin.post(f"/api/v1/modules/{MODULE_ID}/update", json={"manifest": newer}).json()
    perms = {p["id"]: p["status"] for p in updated["permissions"]}
    assert (
        updated["version"] == "1.1.0"
        and perms["statistics:read"] == "requested"
        and perms["library:read"] == "granted"
    )
    assert [v["version"] for v in updated["versions"]] == ["1.1.0", "1.0.0"]

    # Unregistering removes the account and, on request, the data Sonara kept for it.
    assert admin.delete(f"/api/v1/modules/{MODULE_ID}", params={"remove_data": "true"}).status_code == 204
    db.expire_all()
    assert db.scalar(select(User).where(User.kind == "module")) is None
    assert db.scalar(select(ModuleFieldValue)) is None
    assert admin.get(f"/api/v1/modules/{MODULE_ID}").status_code == 404


def test_event_webhooks(
    lib: dict[str, Any], net: FakeNetwork, db: Session, dispatched: list[Any], app: Any
) -> None:
    admin: ApiClient = lib["admin"]
    events = {e["type"] for e in admin.get("/api/v1/me/event-webhooks/events").json()["items"]}
    assert {"playback.started", "track.discovered", "user.created", "system.started"} <= events
    created = admin.post("/api/v1/me/event-webhooks", json={"name": "Site", "url": "https://hooks.example.org/sonara",
                                                            "event_types": ["playback.started", "user.created"]})  # fmt: skip
    assert created.status_code == 201, created.text
    secret = created.json()["secret"]
    assert secret and created.json()["url_hint"].startswith("https://hooks.example.org")
    assert admin.post("/api/v1/me/event-webhooks", json={"name": "x", "url": "https://hooks.example.org/x",
                                                         "event_types": ["nope"]}).status_code == 422  # fmt: skip
    assert admin.post("/api/v1/me/event-webhooks", json={"name": "x", "url": "http://10.0.0.1/x",
                                                         "event_types": ["user.created"]}).status_code == 422  # fmt: skip
    test = admin.post(f"/api/v1/me/event-webhooks/{created.json()['id']}/test").json()
    assert test == {"ok": True, "status": 200, "error": None}

    track = lib["track"]
    from datetime import UTC, datetime

    admin.post("/api/v1/playback/events", json={"client_event_id": "e1", "track_id": track["id"],
                                                "started_at": datetime.now(UTC).isoformat(), "played_ms": 0})  # fmt: skip
    admin.post("/api/v1/users", json={"username": "user1", "password": "user1-password", "roles": ["user"]})
    assert deliver_all(dispatched) == ["delivered", "delivered"]
    headers, body = net.webhook_events[-1]
    event = json.loads(body)
    assert event["type"] == "user.created" and event["payload"]["username"] == "user1"
    expected = "sha256=" + hmac.new(secret.encode(), f"{headers['x-sonara-timestamp']}.".encode() + body,
                                    hashlib.sha256).hexdigest()  # fmt: skip
    assert headers["x-sonara-signature"] == expected and headers["x-sonara-event"] == "user.created"
    started = json.loads(net.webhook_events[-2][1])
    assert started["type"] == "playback.started" and started["payload"]["track_id"] == track["id"]

    # A standard user can't subscribe to administrators' events, and never sees other people's activity.
    with TestClient(app, base_url="http://testserver") as c:
        user = login(c, "user1", "user1-password")
        allowed = {e["type"] for e in user.get("/api/v1/me/event-webhooks/events").json()["items"]}
        assert "user.created" not in allowed and "playback.started" in allowed
        assert user.post("/api/v1/me/event-webhooks", json={"name": "x", "url": "https://hooks.example.org/u",
                                                            "event_types": ["user.created"]}).status_code == 422  # fmt: skip

    # Five failed deliveries in a row turn the webhook off.
    net.webhook_status = 410
    for n in range(5):
        admin.post(
            "/api/v1/users", json={"username": f"extra{n}", "password": "extra-password-1", "roles": ["user"]}
        )
        deliver_all(dispatched)
    hooks_list = admin.get("/api/v1/me/event-webhooks").json()["items"]
    assert hooks_list[0]["enabled"] is False and hooks_list[0]["failures"] == 5
    deliveries = admin.get(f"/api/v1/me/event-webhooks/{hooks_list[0]['id']}/deliveries").json()["items"]
    assert deliveries[0]["status"] == "failed" and deliveries[0]["response_status"] == 410
    assert admin.delete(f"/api/v1/me/event-webhooks/{hooks_list[0]['id']}").status_code == 204


# --- Phase 27: completing §43 -------------------------------------------------------------------------------------


def register_and_enable(admin: ApiClient, manifest: dict[str, Any], *, grant: list[str] | None = None,
                        secret: str | None = None) -> dict[str, Any]:  # fmt: skip
    body: dict[str, Any] = {"manifest": manifest}
    if secret is not None:
        body["secret"] = secret
    registered = admin.post("/api/v1/modules", json=body)
    assert registered.status_code == 201, registered.text
    wanted = manifest.get("permissions") or []
    granted = wanted if grant is None else grant
    if wanted:
        decided = admin.post(f"/api/v1/modules/{manifest['id']}/permissions",
                             json={"grant": granted, "deny": [p for p in wanted if p not in granted]})  # fmt: skip
        assert decided.status_code == 200, decided.text
    enabled = admin.post(f"/api/v1/modules/{manifest['id']}/enable")
    assert enabled.status_code == 200, enabled.text
    return dict(enabled.json())


def service_key(admin: ApiClient, module_id: str) -> dict[str, str]:
    return {
        "Authorization": f"Bearer {admin.get(f'/api/v1/modules/{module_id}/connection').json()['api_key']}"
    }


def test_settings_panels_network_and_pre_shared_secret(
    lib: dict[str, Any], net: FakeNetwork, app: Any
) -> None:
    admin: ApiClient = lib["admin"]
    manifest = copy.deepcopy(MANIFEST)
    manifest["frontend"]["settings_panels"] = [
        {"id": "mine", "title": "Scanner for you", "source": "/settings/me"},  # each person's own panel
        {"id": "server", "title": "Scanner settings"},  # the module's own settings form, for administrators
    ]
    manifest["frontend"]["page_actions"].append(
        {"id": "save-folder", "title": "Save", "action": "save-folder"}
    )
    bad = copy.deepcopy(manifest)
    bad["frontend"]["settings_panels"][0]["component"] = "x"
    fields = admin.post("/api/v1/modules/validate", json={"manifest": bad}).json()["error"]["details"][
        "fields"
    ]
    assert "manifest.frontend.settings_panels.0.component" in fields
    report = admin.post("/api/v1/modules/validate", json={"manifest": manifest}).json()
    assert report["network"]["required"] is True and report["network"]["enforced"] is False
    assert "can't enforce" in report["network"]["note"]
    offline = copy.deepcopy(manifest)
    offline["network"] = {"required": False}
    assert (
        admin.post("/api/v1/modules/validate", json={"manifest": offline}).json()["network"]["required"]
        is False
    )

    # The module was started with its own secret and refuses activations it can't verify (like the SDKs do).
    net.verify_activation = True
    secret = "s3cret-the-module-was-started-with-0123456789"
    net.secrets[MODULE_ID] = secret
    assert admin.post("/api/v1/modules", json={"manifest": manifest, "secret": "short"}).status_code == 422
    enabled = register_and_enable(admin, manifest, grant=["library:read", "events:subscribe", "playlists:read"],
                                  secret=secret)  # fmt: skip
    assert enabled["warning"] is None and net.activations[-1]["secret"] == secret
    assert enabled["module"]["network"]["required"] is True
    # A module that doesn't know the secret refuses, and the administrator is told what to do.
    net.secrets[MODULE_ID] = "another-secret-the-module-has-0123456789abcdef"
    reloaded = admin.post(f"/api/v1/modules/{MODULE_ID}/reload").json()
    assert "SONARA_MODULE_SECRET" in reloaded["warning"]
    assert admin.put(f"/api/v1/modules/{MODULE_ID}/secret", json={"secret": "x"}).status_code == 422
    fixed = admin.put(f"/api/v1/modules/{MODULE_ID}/secret", json={"secret": net.secrets[MODULE_ID]})
    assert fixed.status_code == 200 and fixed.json() == {"warning": None}
    assert net.activations[-1]["secret"] == net.secrets[MODULE_ID]
    assert admin.get(f"/api/v1/modules/{MODULE_ID}/connection").json()["secret"] == net.secrets[MODULE_ID]

    # Settings panels: administrators see both; people only the module's own panel, with their own content.
    panels = admin.get("/api/v1/modules/extensions").json()["items"][0]["settings_panels"]
    assert [p["id"] for p in panels] == ["mine", "server"]
    page = admin.get(f"/api/v1/modules/{MODULE_ID}/ui/settings/me").json()
    assert page["title"] == "Your scanner settings" and page["blocks"][1]["type"] == "input"
    admin.post(
        "/api/v1/users", json={"username": "listener", "password": "listener-password", "roles": ["user"]}
    )
    with TestClient(app, base_url="http://testserver") as c:
        person = login(c, "listener", "listener-password")
        mine = person.get("/api/v1/modules/extensions").json()["items"][0]["settings_panels"]
        assert [p["id"] for p in mine] == ["mine"]
        shown = person.get(f"/api/v1/modules/{MODULE_ID}/ui/settings/me").json()
        assert shown["blocks"][0]["text"].startswith("Settings for ")
        assert (
            person.get(f"/api/v1/modules/{MODULE_ID}").status_code == 403
        )  # the settings form stays admin-only


VIDEO_MODULE = "community.example.videos"
VIDEO_MANIFEST: dict[str, Any] = {
    "id": VIDEO_MODULE, "name": "Anime Videos", "version": "1.0.0", "sonara_api_version": "1", "runtime": "container",
    "capabilities": ["music_video_provider"], "entrypoint": "http://example-module:8080",
    "provider": {"name": "Anime Videos", "capabilities": ["music_videos"]},
}  # fmt: skip


def test_music_videos_from_a_module(lib: dict[str, Any], net: FakeNetwork, db: Session,
                                    monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.models import MusicVideo, Track, TrackVideoLink
    from sonara.providers.catalog.module import provider_id
    from sonara.services.settings import IntegrationSettings, get_group, put_group
    from sonara.services.videos import service as videos

    admin: ApiClient = lib["admin"]
    monkeypatch.setattr(
        videos, "_youtube_matches", lambda *a, **k: []
    )  # YouTube's own search finds nothing here
    report = admin.post("/api/v1/modules/validate", json={"manifest": VIDEO_MANIFEST}).json()
    assert report["compatible"] and report["capabilities"][0]["id"] == "music_video_provider"
    register_and_enable(admin, VIDEO_MANIFEST)
    net.videos = [
        {
            "url": "https://www.youtube.com/watch?v=abcdefghijk",
            "title": "Highway Band - Open Road (Official Video)",
            "channel": "HighwayBandVEVO",
            "duration_ms": 61_000,
            "confidence": 0.9,
            "official": True,
        },
        {
            "url": "https://vimeo.com/123456789",
            "title": "Highway Band - Open Road (Lyric Video)",
            "channel": "fan uploads",
            "duration_ms": 60_000,
        },
        {"url": "https://videos.example.com/watch/1", "title": "Open Road"},  # not a service Sonara can embed
        {"url": "http://www.youtube.com/watch?v=zzzzzzzzzzz", "title": "Open Road"},  # not https
        {
            "url": "https://www.dailymotion.com/video/x8abcd1",
            "title": "Another Song (Official Video)",
            "channel": "HighwayBandVEVO",
        },  # another song: Sonara's own score refuses it
        {"title": "no address"},
    ]
    track = db.get(Track, uuid.UUID(lib["track"]["id"]))
    assert track is not None
    found = videos.match_track(db, track)
    db.commit()
    asked = net.video_requests[-1]["track"]
    assert asked["title"] == "Open Road" and asked["artists"] == ["Highway Band"]
    rows = {(v.source_kind, v.source_ref): row for row, v in db.execute(
        select(TrackVideoLink, MusicVideo).join(MusicVideo, MusicVideo.id == TrackVideoLink.video_id))}  # fmt: skip
    assert set(rows) == {("youtube", "abcdefghijk"), ("vimeo", "123456789")} and len(found) == 2
    official, lyric = rows[("youtube", "abcdefghijk")], rows[("vimeo", "123456789")]
    # Clearly the official video: confirmed, but never above the module's own confidence. The rest waits for review.
    assert official.status == "confirmed" and official.confidence == 0.9 and official.same_recording is True
    assert lyric.status == "suggested" and 0.5 <= lyric.confidence < 0.85
    assert {item["video"]["source"] for item in videos.links_for(db, track.id)} == {"youtube", "vimeo"}
    official_id = official.video_id

    # A video service switched off here isn't suggested; a failing module is skipped without breaking matching.
    cfg = get_group(db, "integrations", IntegrationSettings)
    cfg.disabled_providers = ["vimeo"]
    put_group(db, "integrations", cfg)
    db.execute(TrackVideoLink.__table__.delete())
    assert {r.video_id for r in videos.match_track(db, track)} == {official_id}
    net.videos = "fail"  # type: ignore[assignment]
    assert videos.match_track(db, track) == []
    # The module's own service can be switched off like any integration.
    cfg.disabled_providers = [provider_id(VIDEO_MODULE)]
    put_group(db, "integrations", cfg)
    before = len(net.video_requests)
    assert videos.match_track(db, track) == [] and len(net.video_requests) == before


SCANNER = "community.example.nas"
SCANNER_MANIFEST: dict[str, Any] = {
    "id": SCANNER, "name": "NAS Scanner", "version": "1.0.0", "sonara_api_version": "1", "runtime": "container",
    "capabilities": ["library_scanner", "acquisition_provider"], "entrypoint": "http://example-module:8080",
    "permissions": ["library:read", "library:scan", "inbox:upload"],
}  # fmt: skip


def test_modules_start_scans_and_hand_files_to_the_inbox(lib: dict[str, Any], net: FakeNetwork, db: Session,
                                                         tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    from sonara.core.config import get_settings
    from sonara.services.inbox import service as inbox

    admin: ApiClient = lib["admin"]
    monkeypatch.setattr(get_settings(), "inbox_dir", tmp_path / "inbox")
    register_and_enable(admin, SCANNER_MANIFEST)
    assert set(net.activations[-1]["scopes"]) == {"library:read", "library:scan", "inbox:write"}
    key = service_key(admin, SCANNER)
    c = admin.client

    # Library scans: started and followed with library:scan (Sonara permission library.scan), nothing more.
    started = c.post("/api/v1/library/scan", json={}, headers=key)
    assert started.status_code == 202, started.text
    assert c.get("/api/v1/library/scans", headers=key).status_code == 200
    assert (
        c.get("/api/v1/library/browse", params={"path": "/"}, headers=key).status_code == 403
    )  # no host folders

    # Files go to the Inbox over the API: refused while the Inbox is off, then checked and stored for processing.
    song = tmp_path / "song.mp3"
    make_mp3(song, title="Uploaded", artist="Upload Band", album="Sent", seconds=30)
    data = song.read_bytes()

    def upload(name: str, content: bytes, headers: dict[str, str] = key, **form: str) -> httpx.Response:
        return c.post("/api/v1/inbox/uploads", files={"file": (name, content, "audio/mpeg")}, data=form,
                      headers=headers)  # fmt: skip

    assert upload("song.mp3", data).status_code == 409
    current = admin.get("/api/v1/settings/inbox").json()
    assert admin.put("/api/v1/settings/inbox", json={**current, "enabled": True}).status_code == 200
    first = upload("../../etc/song.mp3", data)
    assert first.status_code == 201, first.text
    stored = first.json()
    assert stored["batch"] == f"upload-{SCANNER}" and stored["path"] == f"upload-{SCANNER}/song.mp3"
    assert stored["size_bytes"] == len(data) and stored["sha256"] == hashlib.sha256(data).hexdigest()
    root = tmp_path / "inbox"
    assert (root / stored["path"]).read_bytes() == data
    second = upload("song.mp3", data, batch="Upload Band - Sent").json()  # an album's files share a batch
    third = upload("song.mp3", data, batch="Upload Band - Sent").json()
    assert (
        second["path"] == "Upload Band - Sent/song.mp3" and third["path"] == "Upload Band - Sent/song (2).mp3"
    )
    # Phase 43: the download log knows which module delivered what, without its name
    log = list(db.scalars(select(AcquisitionLog)))
    assert [(s.event, s.module_id, s.bytes) for s in log] == [("requested", SCANNER, len(data))] * 3
    assert len({s.job_id for s in log}) == 3
    assert upload("notes.txt", b"hello").status_code == 422
    assert upload("empty.mp3", b"").status_code == 422
    assert upload("song.mp3", data, batch="../outside").status_code == 422
    assert not list(root.glob(".sonara-uploads/*"))  # no partial files left behind
    # The Inbox finds them like any file dropped into its folder.
    found = inbox.scan(inbox.settings(db))
    assert {f.relative for f in found.ready + found.waiting} == {
        stored["path"],
        second["path"],
        third["path"],
    }
    # When the Inbox waits for a marker, "complete" marks the batch.
    current = admin.get("/api/v1/settings/inbox").json()
    assert admin.put("/api/v1/settings/inbox", json={**current, "readiness": "marker"}).status_code == 200
    assert upload("song.mp3", data, batch="Marked", complete="true").status_code == 201
    assert (root / "Marked" / current["marker_name"]).exists()
    assert upload("song.mp3", data, batch="Open", complete="false").status_code == 201
    assert not (root / "Open" / current["marker_name"]).exists()

    # Without the grant there's no way in; personal keys with inbox:write work for people allowed to upload.
    reader = admin.post("/api/v1/me/api-keys", json={"name": "r", "scopes": ["library:read"]}).json()["token"]
    assert upload("song.mp3", data, headers={"Authorization": f"Bearer {reader}"}).status_code == 403
    writer = admin.post("/api/v1/me/api-keys", json={"name": "w", "scopes": ["inbox:write"]}).json()["token"]
    assert upload("song.mp3", data, headers={"Authorization": f"Bearer {writer}"}).status_code == 201
    assert (
        admin.post("/api/v1/me/api-keys", json={"name": "a", "scopes": ["analysis:write"]}).status_code == 422
    )
    # Keys made before library:scan existed keep starting scans with library:write.
    legacy = admin.post("/api/v1/me/api-keys", json={"name": "l", "scopes": ["library:write"]}).json()[
        "token"
    ]
    assert (
        c.post("/api/v1/library/scan", json={}, headers={"Authorization": f"Bearer {legacy}"}).status_code
        == 202
    )


ANALYZER = "community.example.ai-genres"
ANALYZER_MANIFEST: dict[str, Any] = {
    "id": ANALYZER, "name": "AI Genres", "version": "2.1.0", "sonara_api_version": "1", "runtime": "container",
    "capabilities": ["audio_analysis"], "entrypoint": "http://example-module:8080",
    "permissions": ["library:read", "analysis:write"],
}  # fmt: skip


def test_analysis_results_from_modules(lib: dict[str, Any], net: FakeNetwork, db: Session) -> None:
    from sonara.core.timeutil import utcnow
    from sonara.models import AudioFeatures, ModuleAnalysisResult, Track

    admin: ApiClient = lib["admin"]
    track_id = lib["track"]["id"]
    track = db.get(Track, uuid.UUID(track_id))
    assert track is not None and track.primary_audio_file_id is not None
    db.add(AudioFeatures(audio_file_id=track.primary_audio_file_id, analyzer_version=2, status="ok", file_size=1,
                         file_mtime=utcnow(), bpm=120.0, musical_key="A", mode="minor", energy=0.4))  # fmt: skip
    db.commit()
    register_and_enable(admin, ANALYZER_MANIFEST)
    key = service_key(admin, ANALYZER)
    url = f"/api/v1/tracks/{track_id}/analysis/module"
    c = admin.client
    values = {"bpm": 128.0, "key": "A", "mode": "minor", "energy": 0.8, "danceability": 0.7,
              "labels": ["Anime", "J-Pop", "Anime"], "extra": {"model": "genres-v3"}}  # fmt: skip
    stored = c.put(url, json=values, headers=key)
    assert stored.status_code == 200, stored.text
    result = stored.json()
    assert (
        result["module_id"] == ANALYZER
        and result["module"] == "AI Genres"
        and result["module_version"] == "2.1.0"
    )
    assert result["values"]["labels"] == ["Anime", "J-Pop"]
    # Where it disagrees with Sonara's own analysis, that's shown, not resolved silently; Sonara's values stay.
    conflicts = {(x["field"], x["module"], x["sonara"]) for x in result["conflicts"]}
    assert conflicts == {("bpm", 128.0, 120.0), ("energy", 0.8, 0.4)}
    db.expire_all()
    own = db.get(AudioFeatures, track.primary_audio_file_id)
    assert own is not None and own.bpm == 120.0 and own.energy == 0.4
    assert c.put(url, json={"bpm": 1000}, headers=key).status_code == 422
    assert c.put(url, json={"tempo": 120}, headers=key).status_code == 422  # unknown fields are refused
    assert c.put(url, json={"key": "H"}, headers=key).status_code == 422
    # Only modules store results: not people, and not modules without the grant.
    assert admin.put(url, json=values).status_code == 403
    listed = admin.get(f"/api/v1/tracks/{track_id}/analysis/modules").json()["items"]
    assert len(listed) == 1 and listed[0]["values"]["bpm"] == 128.0
    assert c.get(f"/api/v1/tracks/{track_id}/analysis/modules", headers=key).status_code == 200
    # A newer result replaces the module's own; removing it leaves nothing behind.
    assert c.put(url, json={"bpm": 120.5}, headers=key).json()["conflicts"] == []
    assert c.delete(url, headers=key).status_code == 204
    db.expire_all()
    assert db.scalar(select(ModuleAnalysisResult)) is None
    admin.post(
        f"/api/v1/modules/{ANALYZER}/permissions",
        json={"grant": ["library:read"], "deny": ["analysis:write"]},
    )
    assert c.put(url, json=values, headers=service_key(admin, ANALYZER)).status_code == 403


def test_removing_module_data(lib: dict[str, Any], net: FakeNetwork, db: Session) -> None:
    from sonara.models import (
        DiscoveryCandidate,
        ExternalRecording,
        ExternalRecordingIdentifier,
        FollowedArtist,
        ModuleAnalysisResult,
        TrackExternalId,
        TrackRecognition,
    )
    from sonara.providers.catalog.module import provider_id
    from sonara.services.settings import IntegrationSettings, get_group, put_group

    admin: ApiClient = lib["admin"]
    grant = ["library:read", "events:subscribe", "playlists:read"]
    register_and_enable(admin, MANIFEST, grant=grant)
    pid = provider_id(MODULE_ID)
    track_id = uuid.UUID(lib["track"]["id"])
    user = db.scalar(select(User).where(User.username == "admin"))
    assert user is not None
    recognizer = f"module:{MODULE_ID}"

    rec = ExternalRecording(
        title="Open Road", artists=["Highway Band"], title_key="open road", artist_key="highway band"
    )
    other = ExternalRecording(title="Other", artists=["X"], title_key="other", artist_key="x")
    db.add_all([rec, other])
    db.flush()
    db.add_all([
        ModuleFieldValue(module_id=MODULE_ID, field_id="anidb", entity_type="track", entity_id=track_id, value="1"),
        ModuleAnalysisResult(module_id=MODULE_ID, track_id=track_id, module_version="1.0.0", values={"bpm": 1.0}),
        TrackExternalId(provider=pid, external_id="t1", track_id=track_id, source="url_import"),
        TrackExternalId(provider="deezer", external_id="d1", track_id=track_id, source="url_import"),
        ExternalRecordingIdentifier(provider=pid, external_id="t1", recording_id=rec.id),
        DiscoveryCandidate(user_id=user.id, recording_id=rec.id, section="for_you", providers=[pid]),
        DiscoveryCandidate(user_id=user.id, recording_id=other.id, section="for_you", providers=[pid, "deezer"]),
        FollowedArtist(user_id=user.id, name="Highway Band", name_key="highway band", provider=pid, external_id="a1"),
        TrackRecognition(track_id=track_id, status="review", reason="untagged", best_score=0.9,
                         providers=["acoustid", recognizer[:24]],
                         candidates=[{"provider": recognizer, "providers": [recognizer], "score": 0.9},
                                     {"provider": "acoustid", "providers": ["acoustid", recognizer], "score": 0.6}]),
    ])  # fmt: skip
    cfg = get_group(db, "integrations", IntegrationSettings)
    cfg.disabled_providers = [pid, "vimeo"]
    put_group(db, "integrations", cfg)
    db.commit()

    # Unregistering without removing data keeps all of it.
    assert admin.delete(f"/api/v1/modules/{MODULE_ID}").status_code == 204
    db.expire_all()
    assert (
        db.scalar(select(ModuleFieldValue)) is not None
        and db.scalar(select(ModuleAnalysisResult)) is not None
    )
    assert db.scalar(select(TrackExternalId).where(TrackExternalId.provider == pid)) is not None

    register_and_enable(admin, MANIFEST, grant=grant)
    assert admin.delete(f"/api/v1/modules/{MODULE_ID}", params={"remove_data": "true"}).status_code == 204
    db.expire_all()
    assert db.scalar(select(ModuleFieldValue)) is None and db.scalar(select(ModuleAnalysisResult)) is None
    assert [r.provider for r in db.scalars(select(TrackExternalId))] == [
        "deezer"
    ]  # other services' links stay
    assert db.scalar(select(ExternalRecordingIdentifier)) is None
    assert [c.providers for c in db.scalars(select(DiscoveryCandidate))] == [["deezer"]]
    followed = db.scalar(select(FollowedArtist))
    assert followed is not None and followed.name == "Highway Band" and followed.provider is None
    recognition = db.scalar(select(TrackRecognition))
    assert recognition is not None and recognition.providers == ["acoustid"] and recognition.best_score == 0.6
    assert [c["providers"] for c in recognition.candidates] == [["acoustid"]]
    assert get_group(db, "integrations", IntegrationSettings).disabled_providers == ["vimeo"]
    assert db.scalar(select(Module)) is None


def test_module_service_accounts_receive_events(lib: dict[str, Any], net: FakeNetwork, db: Session) -> None:
    from sonara.services import api_keys, events

    admin: ApiClient = lib["admin"]
    manifest = copy.deepcopy(MANIFEST)
    manifest["permissions"] = ["library:read", "playback:read", "events:subscribe", "playlists:read"]
    register_and_enable(admin, manifest)
    module = db.get(Module, MODULE_ID)
    assert module is not None and module.service_user_id is not None
    account = module.service_user_id
    key = service_key(admin, MODULE_ID)
    person = db.scalar(select(User).where(User.username == "admin"))
    assert person is not None

    # Library events reach the module's account like everyone who sees the library.
    assert account in events.library_users(db)
    # People's playback reaches it only when they share their activity with modules, with whose it was.
    start = events.current_seq(account)
    events.publish(person.id, "playback.started", {"track_id": lib["track"]["id"], "playing": True})
    assert events.since(account, start)[0] == []
    admin.put("/api/v1/me/module-sharing", json={"share_activity": True})
    events.publish(person.id, "playback.started", {"track_id": lib["track"]["id"], "playing": True})
    events.publish(person.id, "workspace.updated", {"what": "layout"})  # never for modules
    copies, _ = events.since(account, start)
    assert [(e["type"], e["payload"]["user_id"]) for e in copies] == [("playback.started", str(person.id))]

    # Its service key opens the WebSocket with exactly the channels its grants cover, and gets what it missed.
    with admin.client.websocket_connect("/api/v1/ws", headers=key) as ws:
        hello = ws.receive_json()
        assert hello["type"] == "hello" and set(hello["channels"]) == {
            "library",
            "playback",
            "playlist",
            "watch",  # Sonara Watch's hints go to the people concerned only: a module's account gets none
            "workspace",
        }
        ws.receive_json()  # snapshot
        ws.send_json({"type": "subscribe", "channels": ["library", "playback", "download"], "since": start})
        assert ws.receive_json() == {
            "type": "subscribed",
            "channels": ["library", "playback"],
            "denied": ["download"],
        }
        replayed = ws.receive_json()
        assert replayed["type"] == "playback.started" and replayed["payload"]["user_id"] == str(person.id)
        events.bus.deliver(
            account, {"type": "library.track_added", "seq": 10_000, "payload": {"track_id": "t"}}
        )
        assert ws.receive_json()["type"] == "library.track_added"
    # A key with only library:read (no playback) can use the event stream too; one without any channel can't.
    reader = admin.post("/api/v1/me/api-keys", json={"name": "r", "scopes": ["library:read"]}).json()["token"]
    with admin.client.websocket_connect("/api/v1/ws", headers={"Authorization": f"Bearer {reader}"}) as ws:
        assert ws.receive_json()["channels"] == [
            "collection",
            "library",
            "quality",
            "watch",
            "workspace",
        ]  # the admin may use Collections, Quality and Watch
    library_only = db.scalar(select(ApiKeyModel).where(ApiKeyModel.name == "r"))
    assert library_only is not None
    api_keys.check(library_only, "GET", "/api/v1/events")  # no longer needs playback:read
    stats = admin.post("/api/v1/me/api-keys", json={"name": "s", "scopes": ["statistics:read"]}).json()[
        "token"
    ]
    assert admin.client.get("/api/v1/events", headers={"Authorization": f"Bearer {stats}"}).status_code == 403


NOTIFIER = "community.example.discord"
NOTIFIER_MANIFEST: dict[str, Any] = {
    "id": NOTIFIER, "name": "Discord", "version": "1.0.0", "sonara_api_version": "1", "runtime": "container",
    "capabilities": ["notification_integration"], "entrypoint": "http://example-module:8080",
    "permissions": ["events:subscribe", "notifications:read"], "events": ["notification.created"],
}  # fmt: skip


def test_notification_modules(
    lib: dict[str, Any], net: FakeNetwork, db: Session, dispatched: list[Any]
) -> None:
    from sonara.services import notifications

    admin: ApiClient = lib["admin"]
    register_and_enable(admin, NOTIFIER_MANIFEST)
    person = db.scalar(select(User).where(User.username == "admin"))
    assert person is not None
    notifications.notify(db, person.id, "rewind", "Your Rewind is ready", "2026")
    db.commit()
    deliver_all(dispatched)
    assert not [e for e in net.events if e["type"] == "notification.created"]  # not shared: nothing goes out
    admin.put("/api/v1/me/module-sharing", json={"share_activity": True})
    db.expire_all()
    notifications.notify(db, person.id, "rewind", "Your Rewind is ready", "2027")
    notifications.notify(db, person.id, "account", "New sign-in", "From a new device")  # never to modules
    db.commit()
    assert deliver_all(dispatched) == ["delivered"]
    sent = [e for e in net.events if e["type"] == "notification.created"]
    assert len(sent) == 1 and sent[0]["user_id"] == str(person.id)
    assert {k: sent[0]["payload"][k] for k in ("category", "title", "body")} == {
        "category": "rewind", "title": "Your Rewind is ready", "body": "2027"}  # fmt: skip
    # Without notifications:read the module isn't asked.
    admin.post(f"/api/v1/modules/{NOTIFIER}/permissions", json={"grant": ["events:subscribe"],
                                                                "deny": ["notifications:read"]})  # fmt: skip
    notifications.notify(db, person.id, "rewind", "Again", "")
    db.commit()
    assert deliver_all(dispatched) == []
