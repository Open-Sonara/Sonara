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
from sonara.models import LibraryScan, Module, ModuleFieldValue, User, WebhookDelivery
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
        if self.secret is not None and path != "/sonara/v1/activate":
            expected = client.signature(self.secret, request.headers["x-sonara-timestamp"], request.method, path,
                                        request.content)  # fmt: skip
            assert hmac.compare_digest(expected, request.headers["x-sonara-signature"]), "bad signature"
        body = json.loads(request.content) if request.content else {}
        if path == "/sonara/v1/health":
            return httpx.Response(200, json={"status": "ok", "version": "1.0.0"})
        if path == "/sonara/v1/activate":
            self.activations.append(body)
            self.secret = body["secret"]
            return httpx.Response(200, json={})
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
    assert admin.get(f"/api/v1/modules/{MODULE_ID}/ui/cards/broken").status_code == 502  # no HTML, ever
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
    assert admin.get("/api/v1/tracks").status_code == 200
    from sonara.core.redis import get_redis

    get_redis().delete(f"modules:paused:{MODULE_ID}")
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
