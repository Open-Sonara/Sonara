"""Phase 40 revisions (BV), configuration (spec 55.25): settings groups, quality profiles, module configurations and
Flow workflows keep revisions without secrets; restores validate, go through the owning services and are themselves
undoable; a Flow version restore keeps encrypted secrets working and leaves a risky graph off and to be reviewed."""

from __future__ import annotations

import json
import uuid
from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from sonara.models import FlowWorkflow, Module, ModuleConfiguration, User, VaultRevision
from sonara.services import settings as settings_service
from sonara.services.flow import graph as graphs
from sonara.services.vault import revisions, revisions_config
from tests.helpers import ApiClient, complete_setup, login
from tests.integration.flow_helpers import create, graph, node
from tests.integration.test_quality_profiles import LADDER

pytestmark = pytest.mark.integration
FLOW = "/api/v1/flow"


@pytest.fixture
def admin(client: TestClient) -> ApiClient:
    api = complete_setup(client)
    current = api.get("/api/v1/settings/vault").json()
    assert api.put("/api/v1/settings/vault", json={**current, "revision_window_min": 0}).status_code == 200
    return api


def _person(admin: ApiClient, client: TestClient, name: str, role: str) -> ApiClient:
    r = admin.post("/api/v1/users", json={"username": name, "password": f"{name}-password-1", "display_name": name,
                                          "roles": [role]})  # fmt: skip
    assert r.status_code == 201, r.text
    return login(TestClient(client.app, base_url="http://testserver"), name, f"{name}-password-1")


def _revisions(api: ApiClient, entity_type: str, entity_id: str) -> list[dict[str, Any]]:
    r = api.get("/api/v1/vault/revisions", params={"entity_type": entity_type, "entity_id": entity_id})
    assert r.status_code == 200, r.text
    return list(r.json()["items"])


def _no_secrets(db: Session, *needles: str) -> None:
    """Every stored revision passes the secret scan and holds none of ``needles``."""
    for state in db.scalars(select(VaultRevision.state)):
        revisions.clean(state)
        text = json.dumps(state)
        assert "enc:v1:" not in text
        for needle in needles:
            assert needle not in text


def test_settings_revisions_restore_validated_and_undoable(admin: ApiClient, db: Session) -> None:
    before = admin.get("/api/v1/settings/lyrics").json()
    assert before["prefetch"] is True
    changed = admin.put(
        "/api/v1/settings/lyrics", json={**before, "prefetch": False, "lrcred_contact": "a@b.example"}
    )
    assert changed.status_code == 200, changed.text
    found = _revisions(admin, "settings", "lyrics")
    assert len(found) == 1 and found[0]["entity_type"] == "settings"
    detail = admin.get(f"/api/v1/vault/revisions/{found[0]['id']}").json()
    assert detail["state"]["values"]["prefetch"] is True and detail["state"]["redacted"] == []

    restored = admin.post(f"/api/v1/vault/revisions/{found[0]['id']}/restore", json={})
    assert restored.status_code == 200, restored.text
    after = admin.get("/api/v1/settings/lyrics").json()
    assert after["prefetch"] is True and after["lrcred_contact"] is None
    undo = restored.json()["undo_revision_id"]
    assert undo is not None
    # the restore is itself undoable: the revision taken before it brings the change back
    assert admin.post(f"/api/v1/vault/revisions/{undo}/restore", json={}).status_code == 200
    assert admin.get("/api/v1/settings/lyrics").json()["prefetch"] is False

    # a revision that no longer validates is refused, and nothing changes
    db.execute(update(VaultRevision).where(VaultRevision.id == uuid.UUID(found[0]["id"]))
               .values(state={"group": "lyrics", "values": {"provider_order": ["lrclib", "lrclib"]}, "redacted": []}))  # fmt: skip
    db.commit()
    bad = admin.post(f"/api/v1/vault/revisions/{found[0]['id']}/restore", json={})
    assert bad.status_code == 422, bad.text
    assert admin.get("/api/v1/settings/lyrics").json()["prefetch"] is False

    # only public groups keep revisions
    groups = set(db.scalars(select(VaultRevision.entity_id).where(VaultRevision.entity_type == "settings")))
    assert groups <= set(settings_service.GROUPS)
    _no_secrets(db)


def test_quality_profile_restore_and_permissions(admin: ApiClient, client: TestClient, db: Session) -> None:
    sam = _person(admin, client, "sam", "user")
    lea = _person(admin, client, "lea", "user")
    made = sam.post("/api/v1/quality/profiles", json={"name": "Mine", "settings": {"tiers": LADDER}})
    assert made.status_code == 201, made.text
    pid = made.json()["id"]
    assert sam.patch(f"/api/v1/quality/profiles/{pid}", json={"name": "Renamed"}).status_code == 200
    found = _revisions(sam, "quality_profile", pid)
    assert len(found) == 1
    # another person's profile history answers 404
    assert lea.get(f"/api/v1/vault/revisions/{found[0]['id']}").status_code == 404
    assert lea.post(f"/api/v1/vault/revisions/{found[0]['id']}/restore", json={}).status_code == 404
    assert _revisions(lea, "quality_profile", pid) == []

    restored = sam.post(f"/api/v1/vault/revisions/{found[0]['id']}/restore", json={})
    assert restored.status_code == 200, restored.text
    assert sam.get(f"/api/v1/quality/profiles/{pid}").json()["name"] == "Mine"
    assert (
        sam.post(
            f"/api/v1/vault/revisions/{restored.json()['undo_revision_id']}/restore", json={}
        ).status_code
        == 200
    )
    assert sam.get(f"/api/v1/quality/profiles/{pid}").json()["name"] == "Renamed"
    compare = sam.get("/api/v1/vault/revisions/compare", params={"a": found[0]["id"]})
    assert compare.status_code == 200, compare.text
    assert {"field": "name", "before": "Mine", "after": "Renamed"} in compare.json()["fields"]

    # an invalid stored ladder is refused by the profile service
    db.execute(update(VaultRevision).where(VaultRevision.id == uuid.UUID(found[0]["id"]))
               .values(state={"name": "Mine", "description": None, "scope": "personal",
                              "settings": {"tiers": [{"key": "x", "label": "X", "kind": "nope", "rules": []}]}}))  # fmt: skip
    db.commit()
    assert sam.post(f"/api/v1/vault/revisions/{found[0]['id']}/restore", json={}).status_code == 422
    assert sam.get(f"/api/v1/quality/profiles/{pid}").json()["name"] == "Renamed"
    _no_secrets(db)


def test_module_configuration_revisions_leave_secrets_out(admin: ApiClient, db: Session) -> None:
    owner = db.scalar(select(User).where(User.username == "admin"))
    assert owner is not None
    manifest = {"config_schema": {"folder": {"type": "string"}, "token": {"type": "string", "secret": True},
                                  "mirror": {"type": "string"}, "depth": {"type": "integer"}}}  # fmt: skip
    module = Module(id="community.example.vaulted", name="Vaulted", version="1.0.0", sonara_api_version="1",
                    minimum_sonara_version="0.1.0", runtime="remote", manifest=manifest,
                    secret_encrypted=b"gAAAAA-module-secret")  # fmt: skip
    db.add(module)
    db.flush()
    db.add(ModuleConfiguration(module_id=module.id, secrets_encrypted=b"gAAAAA-not-really",
                               values={"folder": "/nas", "token": "plain-token-value", "depth": 3,
                                       "mirror": "https://ana:pa55word@mirror.example.org/x"}))  # fmt: skip
    db.commit()
    revisions_config.capture_module_config(db, module, owner)
    db.commit()
    stored = db.scalar(select(VaultRevision).where(VaultRevision.entity_type == "module_config"))
    assert stored is not None
    assert stored.state["values"] == {"folder": "/nas", "depth": 3} and stored.state["redacted"] == ["mirror"]
    _no_secrets(db, "plain-token-value", "pa55word", "gAAAAA")


def test_flow_version_restore_keeps_secrets_and_turns_a_risky_graph_off(
    admin: ApiClient, db: Session
) -> None:
    risky = graph([node("hook", "trigger.webhook", secret="hunter2-secret"),
                   node("move", "action.library.organize", track_id=str(uuid.uuid4()), confirm_permanent=True)],
                  [("hook", "move")])  # fmt: skip
    wf = create(admin, risky, scope="system", name="Tidy", publish=True, enable=True)
    wid = wf["id"]
    safe = graph([node("hook", "trigger.webhook", secret="__set__")], [])
    draft = admin.get(f"{FLOW}/workflows/{wid}").json()
    r = admin.put(f"{FLOW}/workflows/{wid}/draft", json={"graph": safe, "revision": draft["draft_revision"]})
    assert r.status_code == 200, r.text
    assert admin.post(f"{FLOW}/workflows/{wid}/publish").status_code == 200

    # compare: the destructive node went away; secrets never show
    diff = admin.get(f"/api/v1/vault/revisions/flow/{wid}/versions/compare", params={"a": 1, "b": 2})
    assert diff.status_code == 200, diff.text
    assert [n["node_id"] for n in diff.json()["nodes"]["removed"]] == ["move"]
    assert "hunter2" not in diff.text and "enc:v1:" not in diff.text

    # restoring version 1: the workflow is turned off, the graph waits for review, the secret still works
    restored = admin.post(f"/api/v1/vault/revisions/flow/{wid}/versions/1/restore", json={})
    assert restored.status_code == 200, restored.text
    body = restored.json()
    assert body["review_required"] is True and body["risky"] is True
    assert body["enabled"] is False and body["turned_off"] is True
    db.expire_all()
    stored = db.get(FlowWorkflow, uuid.UUID(wid))
    assert stored is not None and stored.enabled is False
    hook = next(n for n in stored.draft["nodes"] if n["id"] == "hook")
    assert (
        graphs.is_encrypted(hook["config"]["secret"])
        and graphs.decrypt(hook["config"]["secret"]) == "hunter2-secret"
    )
    move = next(n for n in stored.draft["nodes"] if n["id"] == "move")
    assert move["config"].get("confirm_permanent") is False  # confirmations come back off

    # the draft now differs from what's published: another restore needs discard_draft
    again = admin.post(f"/api/v1/vault/revisions/flow/{wid}/versions/2/restore", json={})
    assert again.status_code == 409 and again.json()["error"]["details"]["reason"] == "draft_unpublished"
    assert admin.post(f"/api/v1/vault/revisions/flow/{wid}/versions/2/restore",
                      json={"discard_draft": True}).status_code == 200  # fmt: skip

    # the revisions: rename, restore the name; the restore never turns the workflow on
    assert admin.patch(f"{FLOW}/workflows/{wid}", json={"name": "Renamed"}).status_code == 200
    found = _revisions(admin, "flow_workflow", wid)
    assert any(r["summary"] == "Before version 1 was restored" for r in found)
    newest = found[0]
    assert admin.get(f"/api/v1/vault/revisions/{newest['id']}").json()["state"]["name"] == "Tidy"
    named = admin.post(f"/api/v1/vault/revisions/{newest['id']}/restore", json={})
    assert named.status_code == 200, named.text
    current = admin.get(f"{FLOW}/workflows/{wid}").json()
    assert current["name"] == "Tidy" and current["enabled"] is False
    _no_secrets(db, "hunter2")


def test_retention_never_removes_the_newest_revision(
    admin: ApiClient, client: TestClient, db: Session
) -> None:
    sam = _person(admin, client, "sam", "user")
    pid = sam.post("/api/v1/quality/profiles", json={"name": "P0", "settings": {"tiers": LADDER}}).json()[
        "id"
    ]
    for n in range(1, 5):
        assert sam.patch(f"/api/v1/quality/profiles/{pid}", json={"name": f"P{n}"}).status_code == 200
    assert len(_revisions(sam, "quality_profile", pid)) == 4
    current = admin.get("/api/v1/settings/vault").json()
    assert (
        admin.put("/api/v1/settings/vault", json={**current, "revision_max_per_entity": 3}).status_code == 200
    )
    revisions.trim(db)
    db.commit()
    assert [r["summary"] for r in _revisions(sam, "quality_profile", pid)] == [
        "Before the profile changed"
    ] * 3
    # everything expired: the newest stays
    db.execute(update(VaultRevision).where(VaultRevision.entity_id == pid)
               .values(created_at=VaultRevision.created_at - timedelta(days=4000)))  # fmt: skip
    db.commit()
    result = revisions.trim(db)
    db.commit()
    left = db.scalars(select(VaultRevision.number).where(VaultRevision.entity_id == pid)).all()
    assert left == [4] and result["expired"] == 2
