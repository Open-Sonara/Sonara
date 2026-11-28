"""Webhooks (Discord and generic), their delivery and safety rules, and notifications from background work."""

from __future__ import annotations

import hashlib
import hmac
import json
import socket
import uuid
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from sonara.core import outbound
from sonara.models import Webhook
from sonara.services import webhooks
from tests.helpers import ApiClient, complete_setup

pytestmark = pytest.mark.integration

DISCORD = "https://discord.com/api/webhooks/123456789012345678/abcdefghijklmnopqrstuvwxyz0123456789ABCD"


class FakeInternet:
    """Answers DNS with a chosen address and records the requests sent to it."""

    def __init__(self) -> None:
        self.address = "93.184.216.34"
        self.status = 204
        self.headers: dict[str, str] = {}
        self.requests: list[httpx.Request] = []

    def resolve(self, host: str, port: int, **_: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (self.address, port))]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status, headers=self.headers)


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> FakeInternet:
    fake = FakeInternet()
    monkeypatch.setattr(outbound, "resolver", fake.resolve)
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(fake.handle))
    return fake


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


def _share_with_self_notification(admin: ApiClient, client: TestClient) -> None:
    """Make something notify the admin: another user shares a playlist with them."""
    admin.post("/api/v1/users", json={"username": "sam", "password": "sam-password-1", "display_name": "Sam",
                                      "roles": ["user"]})  # fmt: skip
    me = admin.get("/api/v1/auth/me").json()["user"]["id"]
    from tests.helpers import login

    with TestClient(client.app, base_url="http://testserver") as c:
        sam = login(c, "sam", "sam-password-1")
        pl = sam.post("/api/v1/playlists", json={"name": "Gift"}).json()
        assert (
            sam.put(f"/api/v1/playlists/{pl['id']}/members/{me}", json={"role": "viewer"}).status_code == 200
        )


def test_create_validate_and_mask(admin: ApiClient, net: FakeInternet) -> None:
    bad = admin.post(
        "/api/v1/me/webhooks",
        json={"name": "D", "kind": "discord", "url": "https://evil.example/api/webhooks/1/2"},
    )
    assert bad.status_code == 422
    r = admin.post("/api/v1/me/webhooks", json={"name": "Music channel", "kind": "discord", "url": DISCORD})
    assert r.status_code == 201, r.text
    hook = r.json()
    assert hook["secret"] is None and hook["signed"] is False
    assert hook["url_hint"] == "discord.com/api/webhooks/123456789012345678/•••"
    assert "abcdefghij" not in json.dumps(admin.get("/api/v1/me/webhooks").json())

    # Generic: https only and public addresses only, unless the administrator allows private networks.
    for url in ("http://hooks.example.com/x", "https://10.0.0.5/hook", "https://127.0.0.1/hook",
                "https://user:pw@hooks.example.com/x"):  # fmt: skip
        assert (
            admin.post("/api/v1/me/webhooks", json={"name": "G", "kind": "generic", "url": url}).status_code
            == 422
        )
    generic = admin.post("/api/v1/me/webhooks", json={"name": "G", "kind": "generic",
                                                     "url": "https://hooks.example.com/sonara?key=1"}).json()  # fmt: skip
    assert generic["signed"] is True and len(generic["secret"]) > 30
    assert generic["url_hint"] == "https://hooks.example.com/sonara?…"
    assert admin.post("/api/v1/me/webhooks", json={"name": "G", "kind": "generic", "url": "https://hooks.example.com/x",
                                                  "categories": ["nope"]}).status_code == 422  # fmt: skip

    settings = admin.get("/api/v1/settings/notifications").json()
    assert settings == {"webhooks_enabled": True, "allow_private_networks": False}
    admin.put(
        "/api/v1/settings/notifications", json={"webhooks_enabled": True, "allow_private_networks": True}
    )
    lan = admin.post(
        "/api/v1/me/webhooks", json={"name": "LAN", "kind": "generic", "url": "http://192.168.1.20:8123/hook"}
    )
    assert lan.status_code == 201, lan.text
    # Loopback stays refused even then.
    assert admin.post("/api/v1/me/webhooks", json={"name": "L", "kind": "generic",
                                                  "url": "http://127.0.0.1:9000/x"}).status_code == 422  # fmt: skip
    admin.put(
        "/api/v1/settings/notifications", json={"webhooks_enabled": False, "allow_private_networks": False}
    )
    assert (
        admin.post("/api/v1/me/webhooks", json={"name": "D", "kind": "discord", "url": DISCORD}).status_code
        == 403
    )


def test_discord_delivery_through_the_checked_address(
    admin: ApiClient, client: TestClient, net: FakeInternet, dispatched: list[Any]
) -> None:
    hook = admin.post("/api/v1/me/webhooks", json={"name": "Music", "kind": "discord", "url": DISCORD}).json()
    only_imports = admin.post("/api/v1/me/webhooks", json={"name": "Imports", "kind": "discord", "url": DISCORD,
                                                          "categories": ["imports"]}).json()  # fmt: skip
    _share_with_self_notification(admin, client)
    jobs = [kw for name, kw in dispatched if name == "notifications.webhook"]
    assert [j["webhook_id"] for j in jobs] == [hook["id"]]  # the imports-only webhook isn't interested
    assert only_imports["id"] not in {j["webhook_id"] for j in jobs}

    assert webhooks.deliver(uuid.UUID(jobs[0]["webhook_id"]), jobs[0]["notification"], attempt=0) == "ok"
    sent = net.requests[0]
    assert str(sent.url).startswith("https://93.184.216.34/api/webhooks/123456789012345678/")
    assert sent.headers["host"] == "discord.com"
    assert sent.extensions["sni_hostname"] == "discord.com"
    body = json.loads(sent.content)
    assert body["allowed_mentions"] == {"parse": []}
    assert body["embeds"][0]["title"] == "Sam shared “Gift” with you"
    assert body["embeds"][0]["footer"]["text"] == "Sonara · Playlists"
    listed = {h["id"]: h for h in admin.get("/api/v1/me/webhooks").json()["items"]}
    assert listed[hook["id"]]["last_status"] == "ok" and listed[hook["id"]]["last_sent_at"]


def test_generic_delivery_is_signed(admin: ApiClient, net: FakeInternet, db: Session) -> None:
    created = admin.post("/api/v1/me/webhooks", json={"name": "Home", "kind": "generic",
                                                     "url": "https://hooks.example.com/in"}).json()  # fmt: skip
    r = admin.post(f"/api/v1/me/webhooks/{created['id']}/test")
    assert r.status_code == 200 and r.json()["ok"] is True
    sent = net.requests[0]
    stamp = sent.headers["x-sonara-timestamp"]
    expected = hmac.new(
        created["secret"].encode(), stamp.encode() + b"." + sent.content, hashlib.sha256
    ).hexdigest()
    assert sent.headers["x-sonara-signature"] == f"sha256={expected}"
    doc = json.loads(sent.content)
    assert doc["type"] == "notification" and doc["notification"]["title"] == "Test notification from Sonara"
    assert doc["user"]["username"] == "admin"
    # A new secret replaces the old one.
    rotated = admin.post(f"/api/v1/me/webhooks/{created['id']}/secret").json()["secret"]
    assert rotated != created["secret"]


def test_retries_failures_and_safety(admin: ApiClient, net: FakeInternet, db: Session) -> None:
    hook_id = uuid.UUID(admin.post("/api/v1/me/webhooks", json={"name": "Flaky", "kind": "discord",
                                                                "url": DISCORD}).json()["id"])  # fmt: skip
    note = {"id": str(uuid.uuid4()), "category": "playlists", "title": "Hello", "body": "", "data": {}, "count": 1,
            "read": False, "created_at": "2026-11-28T10:00:00+00:00", "updated_at": "2026-11-28T10:00:00+00:00"}  # fmt: skip

    # Temporary trouble is retried with growing delays; Retry-After is honored.
    net.status = 503
    assert webhooks.deliver(hook_id, note, attempt=0) == 30
    net.status, net.headers = 429, {"Retry-After": "300"}
    assert webhooks.deliver(hook_id, note, attempt=1) == 300
    net.headers = {}
    net.status = 500
    assert webhooks.deliver(hook_id, note, attempt=3) == "failed"  # out of retries
    db.expire_all()
    hook = db.get(Webhook, hook_id)
    assert hook is not None and (hook.failures, hook.last_status) == (1, "failed")

    # A 404 (deleted on Discord) is permanent at once. Five final failures in a row turn the webhook off.
    net.status = 404
    for _ in range(4):
        assert webhooks.deliver(hook_id, note, attempt=0) == "failed"
    db.expire_all()
    hook = db.get(Webhook, hook_id)
    assert hook is not None and hook.enabled is False and hook.failures == 5
    assert webhooks.deliver(hook_id, note, attempt=0) == "skipped"
    told = admin.get("/api/v1/notifications").json()["items"][0]
    assert told["category"] == "account" and told["title"] == "Webhook “Flaky” was turned off"

    # Turning it back on resets the failure count.
    back = admin.patch(f"/api/v1/me/webhooks/{hook_id}", json={"enabled": True}).json()
    assert back["enabled"] is True and back["failures"] == 0

    # DNS pointing somewhere internal is refused at send time, and redirects are never followed.
    net.address = "169.254.169.254"
    result = admin.post(f"/api/v1/me/webhooks/{hook_id}/test").json()
    assert result["ok"] is False and "this server or a reserved network" in result["error"]
    assert result["webhook"]["failures"] == 0  # tests don't count toward turning it off
    net.address, net.status, net.headers = "93.184.216.34", 302, {"Location": "http://127.0.0.1/"}
    result = admin.post(f"/api/v1/me/webhooks/{hook_id}/test").json()
    assert result["ok"] is False and result["status_code"] == 302
    assert len([r for r in net.requests if r.url.host == "127.0.0.1"]) == 0

    assert admin.delete(f"/api/v1/me/webhooks/{hook_id}").status_code == 204
    db.expire_all()
    assert db.scalar(select(Webhook).where(Webhook.id == hook_id)) is None


def test_background_notifications(admin: ApiClient, db: Session) -> None:
    from sonara.services import scheduling

    # A scheduled task that fails twice in a row tells the administrators, merged while unread.
    scheduling.ensure_system_schedules(db)
    db.commit()
    for _ in range(3):
        scheduling.record_result(db, "metadata.enrich", None, error="MusicBrainz is down")
        db.commit()
    notes = [n for n in admin.get("/api/v1/notifications").json()["items"] if n["category"] == "system"]
    assert len(notes) == 1
    assert notes[0]["title"] == "Background task “metadata.enrich” keeps failing" and notes[0]["count"] == 2
    scheduling.record_result(db, "metadata.enrich", None, error=None)
    db.commit()

    # Changing the password is always reported.
    r = admin.post("/api/v1/auth/password", json={"current_password": "correct-horse-battery",
                                                 "new_password": "another-good-password"})  # fmt: skip
    assert r.status_code == 204
    first = admin.get("/api/v1/notifications").json()["items"][0]
    assert first["category"] == "account" and first["title"] == "Your password was changed"


def test_new_sign_in_notice(admin: ApiClient, client: TestClient) -> None:
    from tests.helpers import login

    agents = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0 Safari/537.36",
              "Mozilla/5.0 (X11; Linux x86_64; rv:133.0) Gecko/20100101 Firefox/133.0")  # fmt: skip
    for agent in agents:
        with TestClient(client.app, base_url="http://testserver", headers={"User-Agent": agent}) as c:
            login(c, "admin", "correct-horse-battery")
    with TestClient(client.app, base_url="http://testserver", headers={"User-Agent": agents[1]}) as c:
        login(c, "admin", "correct-horse-battery")  # the same browser again: no new notice
    notes = [n for n in admin.get("/api/v1/notifications").json()["items"] if n["category"] == "account"]
    assert [n["body"].split(".")[0] for n in notes] == ["Firefox on Linux", "Chrome on Windows"]
