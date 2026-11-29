"""Sonara Flow notification actions: stored Discord and generic webhooks, administrator alerts, review requests."""

from __future__ import annotations

import json
import socket
import uuid
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

import sonara.services.flow.nodes.actions_notify  # noqa: F401  (registers the nodes)
from sonara.core import outbound
from sonara.models import Notification, Role, RolePermission, User, Webhook
from tests.helpers import ApiClient, complete_setup
from tests.integration.flow_action_helpers import (
    FLOW,
    action_graph,
    build_library,
    dry_run,
    make_user,
    one_action,
)
from tests.integration.flow_helpers import create, run, steps

pytestmark = pytest.mark.integration

DISCORD = "https://discord.com/api/webhooks/123456789012345678/abcdefghijklmnopqrstuvwxyz0123456789ABCD"


class FakeInternet:
    def __init__(self) -> None:
        self.status = 204
        self.requests: list[httpx.Request] = []

    def resolve(self, host: str, port: int, **_: Any) -> list[Any]:
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port))]

    def handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return httpx.Response(self.status)


@pytest.fixture
def net(monkeypatch: pytest.MonkeyPatch) -> FakeInternet:
    fake = FakeInternet()
    monkeypatch.setattr(outbound, "resolver", fake.resolve)
    monkeypatch.setattr(outbound, "transport", httpx.MockTransport(fake.handle))
    return fake


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    return complete_setup(client)


def _notifications(db: Session, user_id: Any) -> list[Notification]:
    db.expire_all()
    return list(db.scalars(select(Notification).where(Notification.user_id == uuid.UUID(str(user_id)))))


def test_webhooks_go_through_stored_hooks(admin: ApiClient, client: TestClient, net: FakeInternet, db: Session,
                                          dispatched: list[Any]) -> None:  # fmt: skip
    discord = admin.post(
        "/api/v1/me/webhooks", json={"name": "Music", "kind": "discord", "url": DISCORD}
    ).json()
    generic = admin.post("/api/v1/me/webhooks", json={"name": "Home", "kind": "generic",
                                                     "url": "https://hooks.example.com/in"}).json()  # fmt: skip

    step = one_action(admin, dispatched, "action.notify.discord", body={"input": {"name": "Ann"}},
                      webhook_id=discord["id"], title="Hi {{trigger.input.name}}")  # fmt: skip
    assert step["state"] == "completed", step
    assert step["output"] == {"sent": True, "status": 204, "webhook": "Music"}
    embed = json.loads(net.requests[-1].content)["embeds"][0]
    assert embed["title"] == "Hi Ann" and embed["footer"]["text"] == "Sonara · Automations"

    step = one_action(admin, dispatched, "action.notify.webhook", webhook_id=generic["id"], title="Done",
                      data={"count": "{{trigger.input.n}}"}, body={"input": {"n": 3}})  # fmt: skip
    assert step["state"] == "completed", step
    sent = net.requests[-1]
    doc = json.loads(sent.content)
    assert sent.headers["x-sonara-signature"].startswith("sha256=")
    assert doc["notification"]["title"] == "Done" and doc["notification"]["category"] == "flow"
    assert doc["notification"]["data"]["count"] == 3 and doc["notification"]["data"]["workflow_id"]

    # the wrong kind of webhook, and someone else's webhook, fail without sending anything
    count = len(net.requests)
    wrong = one_action(admin, dispatched, "action.notify.discord", webhook_id=generic["id"], title="x")
    assert wrong["state"] == "failed" and wrong["error"]["code"] == "config_invalid"
    uma, _ = make_user(admin, client, "uma")
    theirs = one_action(uma, dispatched, "action.notify.discord", webhook_id=discord["id"], title="x")
    assert theirs["state"] == "failed" and theirs["error"]["code"] == "not_found"
    assert len(net.requests) == count

    # a dry run says what it would send and sends nothing
    test = dry_run(admin, dispatched, "action.notify.discord", webhook_id=discord["id"], title="Hello")
    assert test["simulated"] and test["output"]["would"] == "Send “Hello” to “Music”"
    assert len(net.requests) == count

    # a failed delivery fails the step and is recorded on the webhook (despite the step's rollback)
    net.status = 400
    failed = one_action(admin, dispatched, "action.notify.discord", webhook_id=discord["id"], title="x")
    assert failed["state"] == "failed" and failed["error"]["code"] == "webhook_failed"
    db.expire_all()
    row = db.get(Webhook, uuid.UUID(discord["id"]))
    assert row is not None and row.last_status == "failed" and row.failures == 1

    # system workflows may use webhooks of people who manage automations
    net.status = 204
    system = one_action(admin, dispatched, "action.notify.discord", scope="system", webhook_id=discord["id"],
                        title="System")  # fmt: skip
    assert system["state"] == "completed", system


def test_admin_alert_and_review(admin: ApiClient, client: TestClient, db: Session, music_dir: Path,
                                dispatched: list[Any]) -> None:  # fmt: skip
    me = admin.get("/api/v1/auth/me").json()["user"]["id"]
    lib = build_library(admin, db, music_dir)
    uma, _ = make_user(admin, client, "uma")

    wf = create(
        uma, action_graph("action.notify.admin_alert", title="Disk {{trigger.input.d}}", severity="critical")
    )
    for _ in range(2):
        ex = run(uma, wf["id"], dispatched, input={"d": "full"})
        assert ex["state"] == "completed", ex
        assert steps(ex)["act"]["output"] == {"sent": 1, "title": "Critical: Disk full"}
    alerts = [n for n in _notifications(db, me) if n.title == "Critical: Disk full"]
    assert len(alerts) == 1 and alerts[0].count == 2  # one workflow's alerts merge into one entry

    # personal workflows can't choose who is alerted (a static error on publish)
    wf = uma.post(f"{FLOW}/workflows", json={"name": "Spam", "scope": "personal", "graph": action_graph(
        "action.notify.admin_alert", title="x", permission="library.manage")}).json()  # fmt: skip
    assert uma.post(f"{FLOW}/workflows/{wf['id']}/publish").status_code == 422

    alpha = lib["tracks"]["Alpha"]["id"]
    step = one_action(uma, dispatched, "action.notify.request_review", entity="track",
                      body={"entity_type": "track", "entity_id": alpha}, reason="Sounds wrong")  # fmt: skip
    assert step["state"] == "completed" and step["output"] == {"sent": 1, "track_id": alpha}
    review = next(n for n in _notifications(db, me) if n.data.get("review"))
    assert review.title == "Review “Alpha” by Band A" and review.body == "Sounds wrong"
    assert review.data["track_id"] == alpha

    # the node's permission (library.view) is checked when it runs
    role = Role(code="flow_only", name="Flow only")
    db.add(role)
    db.flush()
    db.add(RolePermission(role_id=role.id, permission_code="flow.use"))
    db.commit()
    fay, fay_id = make_user(admin, client, "fay", roles=["flow_only"])
    assert db.get(User, uuid.UUID(fay_id)) is not None
    denied = one_action(fay, dispatched, "action.notify.request_review", reason="x", track_id=None)
    assert denied["state"] == "failed" and denied["error"]["code"] == "permission_missing"
